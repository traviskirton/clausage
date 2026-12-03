import Foundation

/// The app's latest numbers and weekly history, written as plain files for the clausage MCP (`mcp/server.py`) and any
/// script that reads usage through it:
///   `~/.clausage-mcp/app-usage.json`    the snapshot (`src_app`), written on every refresh
///   `~/.clausage-mcp/app-history.json`  the active account's weekly history, archive included (`get_history`),
///                                       written when it changes (one reading an hour)
///
/// The app is the one thing that asks claude.ai (every Settings → Refresh every); everything else reads these files.
/// They sit outside the App Group on purpose: macOS guards another app's container, so a background program that
/// opens it (a launchd job, a headless `claude -p`) gets an access prompt and waits for a click. These have no guard.
/// `MCPContractTests` checks both shapes against `mcp/tests/fixtures/`.
enum UsageFile {
    static let name = "app-usage.json"
    static let historyName = "app-history.json"
    /// Added to the snapshot JSON, so readers know how old is too old.
    static let refreshKey = "refreshMinutes"
    /// Added to the history JSON: Settings → Keep history in weeks (0 = forever).
    static let keepKey = "keepWeeks"

    /// The real home folder (in the sandbox, `NSHomeDirectory()` is the app's container).
    static var folder: URL {
        let home = getpwuid(getuid()).flatMap { String(validatingUTF8: $0.pointee.pw_dir) } ?? NSHomeDirectory()
        return URL(fileURLWithPath: home).appendingPathComponent(".clausage-mcp", isDirectory: true)
    }

    // MARK: Snapshot

    static func data(_ snapshot: SharedStore.Snapshot, refreshMinutes: Int) -> Data? {
        adding(refreshKey, refreshMinutes, to: SharedStore.encode(snapshot))
    }

    static func write(_ snapshot: SharedStore.Snapshot) {
        let minutes = max(1, UserDefaults.standard.integer(forKey: refreshKey))
        if let data = data(snapshot, refreshMinutes: minutes) { save(data, as: name) }
    }

    // MARK: History

    /// The archive's weeks plus the recent ones (the recent copy wins for the same week), oldest first.
    static func merged(recent: WeeklyHistory, archive: WeeklyHistory) -> WeeklyHistory {
        var weeks = archive.owner == recent.owner || archive.owner == nil ? archive.weeks : []
        for w in recent.weeks {
            weeks.removeAll { abs($0.resetsAt.timeIntervalSince(w.resetsAt)) < 3600 }
            weeks.append(w)
        }
        return WeeklyHistory(weeks: weeks.sorted { $0.resetsAt < $1.resetsAt }, owner: recent.owner)
    }

    static func historyData(_ history: WeeklyHistory, keepWeeks: Int) -> Data? {
        adding(keepKey, keepWeeks, to: HistoryStore.encode(history))
    }

    private static var lastHistory: Data?

    /// Writes only when the history changed since the last write.
    static func writeHistory(_ history: WeeklyHistory, keepWeeks: Int) {
        guard let data = historyData(history, keepWeeks: keepWeeks), data != lastHistory else { return }
        if save(data, as: historyName) { lastHistory = data }
    }

    // MARK: Files

    private static func adding(_ key: String, _ value: Int, to json: Data?) -> Data? {
        guard let json, var obj = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any] else { return nil }
        obj[key] = value
        return try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
    }

    /// Atomic (temp file + rename), owner-only. Failures are silent: the MCP then falls back or says there's no history.
    @discardableResult
    private static func save(_ data: Data, as file: String) -> Bool {
        #if DEBUG
        // Fixture modes must never overwrite the real numbers other programs rely on.
        let args = CommandLine.arguments
        if args.contains("--demo") || args.contains("--render-gallery") || args.contains(where: { $0.hasPrefix("--demo-") }) { return false }
        #endif
        let fm = FileManager.default
        try? fm.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let url = folder.appendingPathComponent(file)
        let tmp = folder.appendingPathComponent(file + ".tmp")
        guard fm.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600]) else { return false }
        if rename(tmp.path, url.path) != 0 { try? fm.removeItem(at: tmp); return false }
        return true
    }
}
