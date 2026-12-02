import Foundation

/// Everything Clausage keeps on this iPhone, and what Settings → Sign Out removes. Sign Out keeps the weekly history
/// and settings; Sign Out and Delete Everything (`wipe`) removes all of it. The App Store review notes and clausage.ai/privacy promise
/// that, so anything new the app stores must live in one of these places (or be added here):
/// - the claude.ai login in the shared Keychain group (`SessionStore`);
/// - every App Group default: cached usage, weekly history, settings, notification and refresh state, sample mode;
/// - archived weeks in the App Group container (`History/`).
/// The claude.ai cookies live in the sign-in web view's data store, which `ClaudeWebView.clearCookies()` empties.
enum LocalData {
    /// Sign Out: the session and the widgets' cached usage go. Weekly history and settings stay for the next sign-in;
    /// history recorded under a different account starts over (`WeeklyHistory.record` checks the owner).
    static func signOut() {
        SessionStore.clear()
        UsageSource.markSignedOut()
    }

    /// Sign Out and Delete Everything.
    static func wipe() {
        SessionStore.clear()
        HistoryStore.clear()
        if let dir = HistoryArchive.directory { try? FileManager.default.removeItem(at: dir) }
        SharedStore.defaults.removePersistentDomain(forName: SharedStore.groupID)
        // Widgets then show "signed out" rather than "no data yet".
        UsageSource.markSignedOut()
    }
}
