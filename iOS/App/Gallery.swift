import SwiftUI

/// Debug aid: renders every widget family (dark, light, tinted) with the sample states to PNGs, so the layout can be checked
/// without adding widgets by hand. Run the app with `--render-gallery <folder>`.
enum GalleryLauncher {
    @MainActor static func runIfRequested() {
        #if DEBUG
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--self-test"), i + 1 < args.count {
            SelfTest.run(writingTo: args[i + 1])
            exit(0)
        }
        if let i = args.firstIndex(of: "--self-test-wipe"), i + 1 < args.count {
            SelfTest.wipe(writingTo: args[i + 1])
            exit(0)
        }
        if let i = args.firstIndex(of: "--self-test-sample"), i + 1 < args.count {
            SelfTest.sampleRoundTrip(writingTo: args[i + 1])
            exit(0)
        }
        guard let i = args.firstIndex(of: "--render-gallery"), i + 1 < args.count else { return }
        GalleryRenderer.render(into: args[i + 1])
        exit(0)
        #endif
    }
}

#if DEBUG
private let lavender = Color(red: 0.70, green: 0.75, blue: 1.0)

struct GalleryVariant<Content: View>: View {
    let scheme: ColorScheme
    let style: UsageRenderStyle
    let size: CGSize
    let radius: CGFloat
    @ViewBuilder let content: Content

    private var wallpaper: Color {
        if style == .accented { return Color(red: 0.08, green: 0.10, blue: 0.22) }
        return scheme == .dark ? Color(red: 0.07, green: 0.07, blue: 0.09) : Color(red: 0.85, green: 0.86, blue: 0.90)
    }
    private var card: AnyShapeStyle {
        style == .accented ? AnyShapeStyle(Color.white.opacity(0.14))
            : AnyShapeStyle(LinearGradient(colors: [Color("Paper"), Color("WidgetBottom")], startPoint: .top, endPoint: .bottom))
    }

    var body: some View {
        content
            .padding(16)
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            .background(RoundedRectangle(cornerRadius: radius, style: .continuous).fill(card))
            .padding(24)
            .background(wallpaper)
            .environment(\.colorScheme, style == .accented ? .dark : scheme)
            .environment(\.usageStyle, style)
            .environment(\.usageTint, lavender)
    }
}

struct GalleryLock: View {
    let snapshot: SharedStore.Snapshot
    var body: some View {
        let limits = Array(Forecast.ordered(snapshot.limits).prefix(3))
        VStack(spacing: 14) {
            Text("Mon 5  \(UsageInline.text(snapshot, now: UsageFixtures.now))")
                .font(.system(size: 17, weight: .semibold))
            Text("9:41").font(.system(size: 96, weight: .bold))
            HStack(spacing: 14) {
                if SharedStore.isFree(snapshot) {
                    FreeGauge(plainBackground: true).frame(width: 72, height: 72)
                } else {
                    ForEach(limits) { UsageGauge(limit: $0, plainBackground: true).frame(width: 72, height: 72) }
                }
            }
        }
        .foregroundStyle(.white)
        .padding(40)
        .frame(width: 420)
        .background(LinearGradient(colors: [Color(red: 0.22, green: 0.24, blue: 0.38), Color(red: 0.07, green: 0.07, blue: 0.12)],
                                   startPoint: .top, endPoint: .bottom))
        .environment(\.colorScheme, .dark)
        .environment(\.usageStyle, .accented)
    }
}

@MainActor enum GalleryRenderer {
    static func render(into dir: String) {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let scenarios: [(String, SharedStore.Snapshot)] = [
            ("mixed", UsageFixtures.mixed), ("calm", UsageFixtures.calm),
            ("critical", UsageFixtures.allCritical), ("stale", UsageFixtures.stale), ("free", UsageFixtures.free)]
        let sizes: [(String, UsageSize, CGSize)] = [
            ("small", .small, CGSize(width: 158, height: 158)),
            ("medium", .medium, CGSize(width: 338, height: 158)),
            ("large", .large, CGSize(width: 338, height: 354))]
        for (name, snap) in scenarios {
            for (sizeName, size, dims) in sizes {
                let row = HStack(spacing: 0) {
                    ForEach(Array([(ColorScheme.dark, UsageRenderStyle.full), (.light, .full), (.dark, .accented)].enumerated()), id: \.offset) { _, v in
                        GalleryVariant(scheme: v.0, style: v.1, size: dims, radius: 22) {
                            UsageContent(size: size, snapshot: snap, history: UsageFixtures.history(for: snap), now: UsageFixtures.now)
                        }
                    }
                }
                write(row, to: "\(dir)/\(sizeName)-\(name).png")
            }
            write(GalleryLock(snapshot: snap), to: "\(dir)/lock-\(name).png")
        }
        // The weekly chart with today's dot at the plot's edges: the app's card chart and the large widget's compact one.
        for c in ChartEdgeSamples.cases {
            let chart = ChartEdgeSamples.chart(x: c.x, value: c.value)
            let row = HStack(spacing: 0) {
                ForEach(Array([(ColorScheme.dark, UsageRenderStyle.full), (.light, .full), (.dark, .accented)].enumerated()), id: \.offset) { _, v in
                    VStack(spacing: 0) {
                        GalleryVariant(scheme: v.0, style: v.1, size: CGSize(width: 361, height: 180), radius: 22) {
                            RunningTotalChart(chart: chart, level: .normal, now: UsageFixtures.now).frame(height: 148)
                        }
                        GalleryVariant(scheme: v.0, style: v.1, size: CGSize(width: 338, height: 124), radius: 22) {
                            RunningTotalChart(chart: chart, level: .normal, now: UsageFixtures.now, lineWidth: 4, compact: true)
                                .frame(height: 92)
                        }
                    }
                }
            }
            write(row, to: "\(dir)/chart-edges-\(c.name).png")
        }
    }

    private static func write<V: View>(_ view: V, to path: String) {
        let r = ImageRenderer(content: view)
        r.scale = 2
        if let png = r.uiImage?.pngData() { try? png.write(to: URL(fileURLWithPath: path)) }
    }
}
#endif

#if DEBUG
/// Checks that the shared Keychain group and the App Group work in this build (they need entitlements).
enum SelfTest {
    static func run(writingTo path: String) {
        var lines: [String] = []
        let record = ClaudeSessionRecord(sessionKey: "test-key", userAgent: "test-ua", orgID: "org", orgName: "Test")
        let saved = SessionStore.save(record)
        lines.append("keychain save: \(saved)")
        lines.append("keychain load matches: \(SessionStore.load() == record)")
        SessionStore.clear()
        lines.append("keychain cleared: \(SessionStore.load() == nil)")
        let before = SharedStore.load()
        SharedStore.save(.init(limits: [], updated: Date(), connected: false))
        lines.append("app group round trip: \(SharedStore.load()?.connected == false)")
        if let before { SharedStore.save(before) }
        try? lines.joined(separator: "\n").write(toFile: path, atomically: true, encoding: .utf8)
    }

    /// `--self-test-sample <file>`: real history survives trying sample mode (start, switch scenario, exit), and the archive
    /// isn't touched. Overwrites this install's history: simulator only.
    static func sampleRoundTrip(writingTo path: String) {
        let d = SharedStore.defaults
        let now = Date()
        HistoryStore.clear()
        HistoryStore.record(WeeklyWindow(start: now.addingTimeInterval(-86_400), resetsAt: now.addingTimeInterval(6 * 86_400), percent: 42),
                            at: now, owner: "real-org")
        let archive = HistoryArchive.directory?.appendingPathComponent("weeklyHistory.json")
        if let a = archive {
            try? FileManager.default.createDirectory(at: a.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? Data("{\"weeks\":[]}".utf8).write(to: a)
        }
        let before = d.data(forKey: HistoryStore.key)
        SampleMode.start()
        let duringIsSample = HistoryStore.load().owner != "real-org"
        SampleMode.start(SampleData.proCalm.id)   // switch scenario
        SampleMode.stop()
        let after = d.data(forKey: HistoryStore.key)
        let lines = [
            "real history before: \(before != nil)",
            "sample history while on: \(duringIsSample)",
            "real history restored: \(before == after)",
            "stash gone: \(d.object(forKey: SampleMode.stashKey) == nil)",
            "archive untouched: \(archive.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)"]
        try? lines.joined(separator: "\n").write(toFile: path, atomically: true, encoding: .utf8)
    }

    /// `--self-test-wipe <file>`: fills every place Clausage stores data, checks `LocalData.signOut()` (Sign Out) keeps the
    /// history and settings, then that `LocalData.wipe()` (Sign Out and Delete Everything) leaves nothing but the signed-out snapshot. **Destroys this install's data**: simulator only.
    static func wipe(writingTo path: String) {
        let d = SharedStore.defaults
        // Keys from the system's global and argument domains show up in any defaults lookup; only Clausage's count.
        let baseline = Set(d.dictionaryRepresentation().keys)
        _ = SessionStore.save(ClaudeSessionRecord(sessionKey: "k", userAgent: "ua", orgID: "org", orgName: "Test"))
        for key in ["notifyNear", "showPaceTick", "hiddenLimits", "backgroundRefresh", "notifyFired", HistoryRetention.key] {
            d.set(true, forKey: key)
        }
        d.set(13, forKey: HistoryRetention.key)
        let now = Date()
        HistoryStore.record(WeeklyWindow(start: now.addingTimeInterval(-86_400), resetsAt: now.addingTimeInterval(6 * 86_400), percent: 40),
                            at: now, owner: "org")
        if let dir = HistoryArchive.directory {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            try? Data("{}".utf8).write(to: dir.appendingPathComponent("weeklyHistory.json"))
        }
        let filled = Set(d.dictionaryRepresentation().keys).subtracting(baseline)
        LocalData.signOut()
        let afterSignOut = Set(d.dictionaryRepresentation().keys)
        let settingsKept = ["notifyNear", "showPaceTick", HistoryRetention.key].allSatisfy(afterSignOut.contains)
        let historyKept = afterSignOut.contains(HistoryStore.key)
            && (HistoryArchive.directory.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
        let signedOutClean = SessionStore.load() == nil
        _ = SessionStore.save(ClaudeSessionRecord(sessionKey: "k", userAgent: "ua", orgID: "org", orgName: "Test"))
        LocalData.wipe()
        let left = Set(d.dictionaryRepresentation().keys).subtracting(baseline).sorted()
        let archiveGone = HistoryArchive.directory.map { !FileManager.default.fileExists(atPath: $0.path) } ?? true
        let snap = SharedStore.load()
        let lines = [
            "filled: \(filled.sorted().joined(separator: ","))",
            "sign out keeps settings: \(settingsKept)",
            "sign out keeps history: \(historyKept)",
            "sign out clears session: \(signedOutClean)",
            "left: \(left.joined(separator: ","))",
            "only snapshot left: \(left == [SharedStore.snapshotKey])",
            "snapshot signed out: \(snap?.connected == false && snap?.limits.isEmpty == true)",
            "keychain empty: \(SessionStore.load() == nil)",
            "archive gone: \(archiveGone)"]
        try? lines.joined(separator: "\n").write(toFile: path, atomically: true, encoding: .utf8)
    }
}
#endif
