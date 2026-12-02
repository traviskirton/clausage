import Foundation

/// Sample mode: the app runs on a `SampleData` scenario instead of a claude.ai account, so anyone (App Review included)
/// can see every screen and widget without signing in. No network: a refresh just rebuilds the scenario around "now".
/// The snapshot carries the scenario id (`Snapshot.sample`), which is what keeps sample mode on across launches.
enum SampleMode {
    static var scenarioID: String? { SharedStore.load()?.sample }
    static var isOn: Bool { scenarioID != nil }

    /// Starts sample mode, or switches scenario: writes the scenario's snapshot and a week of running-total history.
    /// The real history is set aside first (`stashKey`) and comes back on `stop()`, so trying the sample never costs the
    /// user their readings. The archive (`History/`) is never touched.
    static func start(_ id: String = SampleData.maxMixed.id) {
        if !isOn { stashRealHistory() }
        write(id)
    }

    /// Rebuilds the current scenario around now (pull to refresh, background refresh, the widget's ↻).
    static func refresh() { if let id = scenarioID { write(id) } }

    /// Back to signed out, with the real history put back.
    static func stop() {
        restoreRealHistory()
        UsageSource.markSignedOut()
    }

    /// Where the real `weeklyHistory` waits while sample mode borrows that key.
    static let stashKey = "weeklyHistory.beforeSample"

    private static func stashRealHistory() {
        let d = SharedStore.defaults
        if let real = d.data(forKey: HistoryStore.key) { d.set(real, forKey: stashKey) } else { d.removeObject(forKey: stashKey) }
    }

    private static func restoreRealHistory() {
        let d = SharedStore.defaults
        if let real = d.data(forKey: stashKey) { d.set(real, forKey: HistoryStore.key) } else { d.removeObject(forKey: HistoryStore.key) }
        d.removeObject(forKey: stashKey)
    }

    private static func write(_ id: String) {
        guard let s = SampleData.scenario(id) else { return }
        let snap = SampleData.snapshot(s, now: Date())
        SharedStore.save(snap)
        if snap.weekly != nil { HistoryStore.save(UsageFixtures.history(for: snap)) }
        else { SharedStore.defaults.removeObject(forKey: HistoryStore.key) }
    }
}
