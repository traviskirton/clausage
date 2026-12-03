import SwiftUI
import WebKit
import ServiceManagement
import WidgetKit

struct AccountState {
    var limits: [UsageLimit] = []
    var error: String?
    var updated: Date?
    var signedOut = false
    var breakdown: ProductBreakdown?
    var weekly: WeeklyWindow?
    var plan: Plan?
    /// When the plan was last read from `/api/organizations` (at sign-in, then daily).
    var planFetched: Date?
    var credits: UsageCredits?
}

@MainActor
final class UsageModel: ObservableObject {
    static let shared = UsageModel()

    @Published var accounts: [Account] = []
    @Published var activeID: UUID?
    @Published var states: [UUID: AccountState] = [:]
    @Published var generalError: String?
    @Published var loading = false
    /// Result of the last refresh (drives the footer's "Updated just now" / "Couldn't update" states).
    /// `manual` is false for scheduled refreshes, which skip the success hold.
    @Published var outcome: (id: Int, ok: Bool, manual: Bool)?
    private var outcomeCounter = 0
    @Published var launchAtLogin = SMAppService.mainApp.status == .enabled

    private var sessions: [UUID: ClaudeSession] = [:]
    private var timer: Timer?
    private var timerMinutes = 0

    // Views read the active account through these.
    var connected: Bool { !accounts.isEmpty }
    var active: Account? { accounts.first { $0.id == activeID } ?? accounts.first }
    var limits: [UsageLimit] { active.flatMap { states[$0.id]?.limits } ?? [] }
    var activeState: AccountState? { active.flatMap { states[$0.id] } }
    var updated: Date? { active.flatMap { states[$0.id]?.updated } }
    var error: String? { active.flatMap { states[$0.id]?.error } ?? generalError }
    var activeSignedOut: Bool { active.flatMap { states[$0.id]?.signedOut } ?? false }
    /// The shown account is on Free: claude.ai has no usage page, so the Free state replaces the bars.
    var activeIsFree: Bool { activeState?.plan?.isFree == true && !activeSignedOut }

    private init() {
        Prefs.register()
        #if DEBUG
        if CommandLine.arguments.contains("--demo") || CommandLine.arguments.contains("--render-gallery") {
            // Fixture mode for screenshots: one fake account, no network, no onboarding.
            let s = UsageFixtures.mixedLive()
            let a = Account(id: UUID(), name: "Demo", orgID: "demo")
            accounts = [a]; activeID = a.id
            var st = AccountState(limits: s.limits, error: nil, updated: s.updated, signedOut: false)
            st.plan = s.plan; st.breakdown = s.breakdown; st.weekly = s.weekly
            st.credits = UsageFixtures.screen.credits
            demoHistory = UsageFixtures.history(for: s, values: [10, 24, 38, 50, 62, 76])
            if CommandLine.arguments.contains("--demo-free") {
                // The Free plan state: no usage page, nothing to count.
                accounts[0].name = "travis@postfl.com"
                st = AccountState(limits: [], error: nil, updated: s.updated, signedOut: false)
                st.plan = Plan(badge: "Free", orgName: nil)
            }
            states[a.id] = st
            if let i = CommandLine.arguments.firstIndex(of: "--render-gallery"), i + 1 < CommandLine.arguments.count {
                let dir = CommandLine.arguments[i + 1]
                DispatchQueue.main.async { MacGallery.render(into: dir, model: self); exit(0) }
            }
            if let i = CommandLine.arguments.firstIndex(of: "--demo-open"), i + 1 < CommandLine.arguments.count,
               CommandLine.arguments[i + 1] == "settings" {
                DispatchQueue.main.async { SettingsWindow.shared.show() }
            }
            return
        }
        #endif
        // `--reset` behaves like a first launch: forgets accounts, consent and the login item.
        if CommandLine.arguments.contains("--reset") {
            try? SMAppService.mainApp.unregister()
            if let data = UserDefaults.standard.data(forKey: "accounts"),
               let old = try? JSONDecoder().decode([Account].self, from: data) {
                for a in old {
                    Task { await ClaudeSession.removeStore(for: a.id) }
                    HistoryStore.clear(key: Self.historyKey(a.id))
                }
                HistoryStore.clear()
            }
            for k in ["accounts", "activeAccount", "onboarded", "firedThresholds", "thresholdsSeeded",
                      "seenIncidents", "incidentsSeeded"] {
                UserDefaults.standard.removeObject(forKey: k)
            }
            launchAtLogin = false
            Notifier.cancelAll()
            let signedOut = SharedStore.Snapshot(limits: [], updated: Date(), connected: false)
            SharedStore.save(signedOut)
            UsageFile.write(signedOut)
            UsageFile.writeHistory(WeeklyHistory(), keepWeeks: HistoryRetention.weeks())
        } else if let data = UserDefaults.standard.data(forKey: "accounts"),
                  let saved = try? JSONDecoder().decode([Account].self, from: data) {
            accounts = saved
        }
        activeID = UserDefaults.standard.string(forKey: "activeAccount").flatMap(UUID.init) ?? accounts.first?.id

        #if DEBUG
        // `--dump-usage <file>`: writes claude.ai's raw organizations + usage responses for every account, then quits.
        // For diagnosing plans whose responses don't parse. The file must be inside the app's container (sandbox).
        if let i = CommandLine.arguments.firstIndex(of: "--dump-usage"), i + 1 < CommandLine.arguments.count {
            let file = CommandLine.arguments[i + 1]
            Task { @MainActor in
                var out = ""
                for a in self.accounts {
                    let s = self.session(for: a.id)
                    for path in ["/api/organizations", "/api/organizations/\(a.orgID ?? "")/usage"] {
                        let r = try? await s.get(path)
                        out += "== \(a.name) \(path) → HTTP \(r?.status ?? -1)\n\(r?.body ?? "request failed")\n\n"
                    }
                }
                try? out.write(toFile: file, atomically: true, encoding: .utf8)
                exit(0)
            }
            return
        }
        #endif

        Notifier.setup()
        StatusMenu.shared.install()
        Hotkey.install { [weak self] in Task { @MainActor in self?.openPopover() } }
        applyPrefs()
        NotificationCenter.default.addObserver(forName: UserDefaults.didChangeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.applyPrefs() }
        }

        if connected {
            refresh()
            Task { await Notifier.requestAuthorization() }
        } else if !UserDefaults.standard.bool(forKey: "onboarded") {
            DispatchQueue.main.async { self.runOnboarding() }
        }
    }

    // MARK: Prefs

    /// Re-applies settings that need action (the refresh interval).
    private func applyPrefs() {
        let d = UserDefaults.standard
        let minutes = max(1, d.integer(forKey: "refreshMinutes"))
        if minutes != timerMinutes {
            timerMinutes = minutes
            timer?.invalidate()
            timer = Timer.scheduledTimer(withTimeInterval: Double(minutes) * 60, repeats: true) { [weak self] _ in
                Task { @MainActor in
                    self?.refresh()
                    await StatusMonitor.check()
                }
            }
        }
    }

    private func saveAccounts() {
        if let data = try? JSONEncoder().encode(accounts) { UserDefaults.standard.set(data, forKey: "accounts") }
        UserDefaults.standard.set(activeID?.uuidString, forKey: "activeAccount")
    }

    func setActive(_ id: UUID) {
        activeID = id
        saveAccounts()
        publishSnapshot()
    }

    // MARK: Onboarding / accounts

    /// First-run prompt: the user explicitly chooses whether to link their account and launch at login.
    private func runOnboarding() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.icon = NSApp.applicationIconImage
        alert.messageText = "Show your Claude usage in the menubar?"
        alert.informativeText = """
            Click Connect to sign in to your Claude account in a window. Your session stays on this Mac and \
            is only used to read your plan usage from claude.ai. Nothing is accessed until you sign in.
            """
        alert.addButton(withTitle: "Connect")
        alert.addButton(withTitle: "Not Now")
        let box = NSButton(checkboxWithTitle: "Launch at login", target: nil, action: nil)
        box.state = .on
        alert.accessoryView = box
        let response = alert.runModal()
        UserDefaults.standard.set(true, forKey: "onboarded")
        if response == .alertFirstButtonReturn {
            connect()
            setLaunchAtLogin(box.state == .on)
        }
    }

    private func session(for id: UUID) -> ClaudeSession {
        if let s = sessions[id] { return s }
        let s = ClaudeSession(accountID: id)
        sessions[id] = s
        return s
    }

    /// Signs in a new account (a fresh, isolated web session). On macOS 13 there's only one account (one shared
    /// cookie store), so signing in another replaces it.
    func connect() {
        if !ClaudeSession.supportsMultipleAccounts, !accounts.isEmpty {
            // Clear the shared store before the sign-in window loads, or claude.ai would still see the old session.
            for a in accounts { disconnect(a, clearStore: false) }
            Task { await ClaudeSession.removeStore(for: UUID()); self.beginSignIn() }
            return
        }
        beginSignIn()
    }

    private func beginSignIn() {
        generalError = nil
        let id = UUID()
        let s = session(for: id)
        s.signIn { [weak self] ok in
            guard let self else { return }
            guard ok else { self.sessions[id] = nil; return }
            Task {
                do {
                    let org = try await UsageClient.resolveOrg(s)
                    if let dup = self.accounts.first(where: { $0.orgID == org.id }) {
                        // Same account signed in twice: keep the original, drop the new session (its own store only).
                        if ClaudeSession.supportsMultipleAccounts { await s.signOut() }
                        self.sessions[id] = nil
                        self.setActive(dup.id); self.refresh(thenOpenPopover: true)
                        return
                    }
                    self.accounts.append(Account(id: id, name: org.name, orgID: org.id))
                    self.activeID = id
                    self.saveAccounts()
                    Task { await Notifier.requestAuthorization() }
                    self.refresh(thenOpenPopover: true)
                } catch {
                    self.generalError = error.localizedDescription
                    await s.signOut(); self.sessions[id] = nil
                }
            }
        }
    }

    /// Re-authenticates an account whose session expired.
    func reconnect(_ account: Account) {
        session(for: account.id).signIn { [weak self] ok in
            guard let self, ok else { return }
            self.states[account.id] = AccountState()
            self.refresh(thenOpenPopover: true)
        }
    }

    func disconnect(_ account: Account, clearStore: Bool = true) {
        let s = session(for: account.id)
        sessions[account.id] = nil
        states[account.id] = nil
        HistoryStore.clear(key: Self.historyKey(account.id))
        accounts.removeAll { $0.id == account.id }
        if activeID == account.id { activeID = accounts.first?.id }
        saveAccounts()
        if clearStore { Task { await s.signOut() } }
        if accounts.isEmpty { Notifier.cancelAll() } else { notify() }
        publishSnapshot()
    }

    /// "Use another account": signs this one out, then opens claude.ai sign-in for a new one.
    func switchAccount(from account: Account) {
        // macOS 13: connect() clears the one shared store itself, before the sign-in window loads.
        if ClaudeSession.supportsMultipleAccounts { disconnect(account) }
        connect()
    }

    func setLaunchAtLogin(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        } catch {
            generalError = "Launch at login: \(error.localizedDescription)"
        }
        launchAtLogin = SMAppService.mainApp.status == .enabled
    }

    // MARK: Refresh

    /// Results are applied together once "Updating…" has been on screen for at least 600 ms, so it never flickers
    /// and the bars animate to their new widths at the same moment the footer shows the result.
    func refresh(thenOpenPopover: Bool = false, userInitiated: Bool = false) {
        guard connected, !loading else { return }
        loading = true
        Task {
            let started = Date()
            var allOK = true
            var results: [(UUID, AccountState)] = []
            for var account in accounts {
                let s = session(for: account.id)
                let previous = states[account.id]
                do {
                    var plan = previous?.plan, planFetched = previous?.planFetched
                    // The org list carries the plan tier: read it at sign-in, then at most daily. While Free, read it on
                    // every refresh, so an upgrade shows up right away.
                    if account.orgID == nil || plan?.isFree == true || userInitiated
                        || planFetched.map({ Date().timeIntervalSince($0) > 86_400 }) ?? true {
                        let org = try await UsageClient.resolveOrg(s)
                        plan = org.plan; planFetched = Date()
                        if account.orgID == nil {
                            account.orgID = org.id
                            if let i = accounts.firstIndex(where: { $0.id == account.id }) { accounts[i].orgID = org.id }
                            saveAccounts()
                        }
                    }
                    if plan?.isFree == true {
                        // Free has no usage page: nothing to count. History already on this Mac stays as it is.
                        var st = AccountState(limits: [], error: nil, updated: Date(), signedOut: false)
                        st.plan = plan; st.planFetched = planFetched
                        results.append((account.id, st))
                        continue
                    }
                    let report = try await UsageClient.fetch(session: s, orgID: account.orgID!)
                    if let w = report.weekly {
                        // Each account keeps its own running total; the active one is copied for the widget in publishSnapshot.
                        HistoryStore.record(w, at: Date(), owner: account.orgID, key: Self.historyKey(account.id))
                    }
                    var st = AccountState(limits: report.limits, error: nil, updated: Date(), signedOut: false)
                    st.breakdown = report.breakdown
                    st.weekly = report.weekly
                    st.plan = plan; st.planFetched = planFetched
                    // Usage credits: two extra read-only requests, at most hourly; /usage's `spend.enabled` keeps on/off
                    // current in between.
                    var credits = previous?.credits
                    if credits != nil, let on = report.spendEnabled { credits?.enabled = on }
                    if credits.map({ Date().timeIntervalSince($0.fetched) > 3600 }) ?? true,
                       let fresh = await UsageClient.credits(s, orgID: account.orgID!) {
                        credits = fresh
                    }
                    st.credits = credits
                    results.append((account.id, st))
                } catch {
                    var st = states[account.id] ?? AccountState()
                    if case UsageError.unauthorized = error {
                        st.signedOut = true
                    } else if st.plan?.isFree == true {
                        // A Free account never shows "Couldn't update": it keeps the Free state and checks again later.
                        st.updated = Date()
                        results.append((account.id, st))
                        continue
                    }
                    allOK = false
                    st.error = error.localizedDescription
                    results.append((account.id, st))
                }
            }
            let remaining = 0.6 - Date().timeIntervalSince(started)
            if remaining > 0 { try? await Task.sleep(for: .seconds(remaining)) }
            for (id, st) in results { states[id] = st }
            loading = false
            outcomeCounter += 1
            outcome = (outcomeCounter, allOK, userInitiated)
            publishSnapshot()
            notify()
            if thenOpenPopover { openPopover() }
        }
    }

    private func notify() {
        let all = accounts.compactMap { a -> AccountLimits? in
            guard let st = states[a.id], !st.limits.isEmpty else { return nil }
            return AccountLimits(id: a.id, name: a.name, limits: st.limits)
        }
        if !all.isEmpty { Notifier.process(all) }
    }

    /// Hands the active account's numbers to the widget.
    static func historyKey(_ id: UUID) -> String { "\(HistoryStore.key).\(id.uuidString)" }

    /// The active account's running total.
    var history: WeeklyHistory {
        #if DEBUG
        if let demoHistory { return demoHistory }
        #endif
        return active.map { HistoryStore.load(key: Self.historyKey($0.id)) } ?? WeeklyHistory()
    }

    #if DEBUG
    /// Fixture mode: a running total for the Settings Usage chart.
    private var demoHistory: WeeklyHistory?
    #endif

    private func publishSnapshot() {
        HistoryStore.save(history)
        let st = activeState
        let snap = SharedStore.Snapshot(limits: limits, updated: updated ?? Date(), connected: connected,
                                        plan: st?.plan, planUpdated: st?.planFetched, breakdown: st?.breakdown,
                                        weekly: st?.weekly, credits: st?.credits)
        SharedStore.save(snap)
        // What the clausage MCP and background scripts read.
        UsageFile.write(snap)
        let archive = active.map { HistoryArchive.load(key: Self.historyKey($0.id)) } ?? WeeklyHistory()
        UsageFile.writeHistory(UsageFile.merged(recent: history, archive: archive), keepWeeks: HistoryRetention.weeks())
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// Closes the menubar popover (e.g. when opening Settings from it).
    func closePopover() {
        let popover = NSApp.windows.first { String(describing: type(of: $0)).contains("MenuBarExtraWindow") } ?? NSApp.keyWindow
        popover?.close()
    }

    /// Clicks the menubar item (used after connecting and by the global hotkey).
    func openPopover() {
        for w in NSApp.windows where String(describing: type(of: w)) == "NSStatusBarWindow" {
            func click(_ v: NSView) -> Bool {
                if let b = v as? NSStatusBarButton { b.performClick(nil); return true }
                return v.subviews.contains(where: click)
            }
            if let c = w.contentView, click(c) { return }
        }
    }
}
