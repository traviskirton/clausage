import XCTest

/// Widget timeline entries: when a widget redraws on its own (resets, going stale, crossing 85% and 95%).
final class UsageTimelineTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_791_000_000)

    private func limit(_ kind: String, _ pct: Double, resetsIn: TimeInterval) -> UsageLimit {
        UsageLimit(id: "\(kind)-\(resetsIn)", kind: kind, title: kind, shortTitle: kind, percent: pct,
                   resetsAt: now.addingTimeInterval(resetsIn), severity: "normal")
    }

    private func hours(_ dates: [Date]) -> [Double] { dates.map { ($0.timeIntervalSince(now) / 3600).rounded() } }

    func testNoSnapshotIsJustNow() {
        XCTAssertEqual(UsageTimeline.dates(nil, now: now), [now])
        XCTAssertEqual(UsageTimeline.refreshDate(now), now.addingTimeInterval(300))
    }

    func testResetsStaleCutoffAndCrossings() {
        let snap = SharedStore.Snapshot(limits: [
            limit("weekly_all", 60, resetsIn: 3.5 * 86_400),     // 85% in 35h, 95% in 49h, resets in 84h
            limit("session", 10, resetsIn: -60),                  // already reset: nothing ahead
        ], updated: now.addingTimeInterval(-3600), connected: true)
        // Now, stale 3 hours after the update (in 2h), the two crossings and the reset; oldest first.
        XCTAssertEqual(hours(UsageTimeline.dates(snap, now: now)), [0, 2, 35, 49, 84])

        let old = SharedStore.Snapshot(limits: [], updated: now.addingTimeInterval(-10 * 3600), connected: true)
        XCTAssertEqual(UsageTimeline.dates(old, now: now), [now])                      // already stale
    }

    func testAtMost24Entries() {
        let limits = (1...30).map { limit("session", 0, resetsIn: Double($0) * 600) }
        let dates = UsageTimeline.dates(SharedStore.Snapshot(limits: limits, updated: now, connected: true), now: now)
        XCTAssertEqual(dates.count, 24)
        XCTAssertEqual(dates, dates.sorted())
        XCTAssertEqual(dates.first, now)
    }
}
