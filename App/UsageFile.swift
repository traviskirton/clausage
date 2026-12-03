import Foundation

/// The app's latest numbers, written as a plain file for the clausage MCP (`mcp/server.py` `src_app`) and any script
/// that reads usage through it: `~/.clausage-mcp/app-usage.json`.
///
/// The app is the one thing that asks claude.ai (every Settings → Refresh every); everything else reads this file.
/// It sits outside the App Group on purpose: macOS guards another app's container, so a background program that opens
/// it (a launchd job, a headless `claude -p`) gets an access prompt and waits for a click. This file has no such guard.
///
/// Contents: the App Group snapshot's JSON (`SharedStore.encode`), plus `refreshMinutes` so readers know how old is too
/// old. `MCPContractTests` checks the shape against `mcp/tests/fixtures/app-usage.json`.
enum UsageFile {
    static let name = "app-usage.json"
    static let refreshKey = "refreshMinutes"

    /// The real home folder (in the sandbox, `NSHomeDirectory()` is the app's container).
    static var folder: URL {
        let home = getpwuid(getuid()).flatMap { String(validatingUTF8: $0.pointee.pw_dir) } ?? NSHomeDirectory()
        return URL(fileURLWithPath: home).appendingPathComponent(".clausage-mcp", isDirectory: true)
    }

    static func data(_ snapshot: SharedStore.Snapshot, refreshMinutes: Int) -> Data? {
        guard let snap = SharedStore.encode(snapshot),
              var obj = (try? JSONSerialization.jsonObject(with: snap)) as? [String: Any] else { return nil }
        obj[refreshKey] = refreshMinutes
        return try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
    }

    /// Writes atomically (temp file + rename), owner-only. Failures are silent: the MCP then asks claude.ai itself.
    static func write(_ snapshot: SharedStore.Snapshot) {
        #if DEBUG
        // Fixture modes must never overwrite the real numbers other programs rely on.
        let args = CommandLine.arguments
        if args.contains("--demo") || args.contains("--render-gallery") || args.contains(where: { $0.hasPrefix("--demo-") }) { return }
        #endif
        let minutes = max(1, UserDefaults.standard.integer(forKey: refreshKey))
        guard let data = data(snapshot, refreshMinutes: minutes) else { return }
        let fm = FileManager.default
        try? fm.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let url = folder.appendingPathComponent(name)
        let tmp = folder.appendingPathComponent(name + ".tmp")
        guard fm.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600]) else { return }
        if rename(tmp.path, url.path) != 0 { try? fm.removeItem(at: tmp) }
    }
}
