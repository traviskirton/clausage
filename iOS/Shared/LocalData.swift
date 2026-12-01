import Foundation

/// Everything Clausage keeps on this iPhone, and the one place that deletes it: Settings → Sign Out. The App Store
/// review notes and clausage.ai/privacy say Sign Out deletes everything, so anything new the app stores must live in
/// one of these places (or be added here):
/// - the claude.ai login in the shared Keychain group (`SessionStore`);
/// - every App Group default: cached usage, weekly history, settings, notification and refresh state, sample mode;
/// - archived weeks in the App Group container (`History/`).
/// The claude.ai cookies live in the sign-in web view's data store, which `ClaudeWebView.clearCookies()` empties.
enum LocalData {
    static func wipe() {
        SessionStore.clear()
        HistoryStore.clear()
        if let dir = HistoryArchive.directory { try? FileManager.default.removeItem(at: dir) }
        SharedStore.defaults.removePersistentDomain(forName: SharedStore.groupID)
        // Widgets then show "signed out" rather than "no data yet".
        UsageSource.markSignedOut()
    }
}
