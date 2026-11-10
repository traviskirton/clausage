import XCTest

/// Forecast: the pace projection and the display rules every screen shares (row level, order, names, row texts).
/// Formatted times depend on the Mac's locale and time zone, so texts are checked by their fixed parts only.
final class ForecastTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_791_000_000)

    private func limit(_ kind: String, _ pct: Double, resetsIn: TimeInterval? = nil, title: String? = nil,
                       active: Bool? = nil) -> UsageLimit {
        let t = title ?? (kind == "session" ? "Current session" : kind == "weekly_all" ? "Weekly · All models" : "Weekly · Fable")
        return UsageLimit(id: t, kind: kind, title: t, shortTitle: t, percent: pct,
                          resetsAt: resetsIn.map { now.addingTimeInterval($0) }, severity: "normal", isActive: active)
    }

    func testElapsed() throws {
        // Session: a 5-hour window resetting in 1 hour is 80% through. Weekly: resetting in 3.5 days is halfway.
        XCTAssertEqual(try XCTUnwrap(Forecast.elapsed(limit("session", 10, resetsIn: 3600), now: now)), 0.8, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(Forecast.elapsed(limit("weekly_all", 10, resetsIn: 3.5 * 86_400), now: now)), 0.5, accuracy: 1e-9)
        XCTAssertEqual(Forecast.elapsed(limit("session", 10, resetsIn: 6 * 3600), now: now), 0)     // reset beyond the window
        XCTAssertNil(Forecast.elapsed(limit("session", 10), now: now))                              // no reset time
        XCTAssertNil(Forecast.elapsed(limit("session", 10, resetsIn: 0), now: now))                 // already reset
        XCTAssertNil(Forecast.elapsed(limit("session", 10, resetsIn: -60), now: now))
    }

    func testHitDate() throws {
        // 60% after 2.5 of 5 hours is 24%/h, so the other 40% goes in 1h40m, before the reset in 2.5h.
        let hit = try XCTUnwrap(Forecast.hitDate(limit("session", 60, resetsIn: 2.5 * 3600), now: now))
        XCTAssertEqual(hit.timeIntervalSince(now), 100 * 60, accuracy: 1)
        XCTAssertNil(Forecast.hitDate(limit("session", 40, resetsIn: 2.5 * 3600), now: now))       // under pace: lasts to the reset
        XCTAssertNil(Forecast.hitDate(limit("session", 3, resetsIn: 4.9 * 3600), now: now))        // 2% in: too early to tell
        XCTAssertNil(Forecast.hitDate(limit("session", 0, resetsIn: 3600), now: now))
        XCTAssertNil(Forecast.hitDate(limit("session", 100, resetsIn: 3600), now: now))            // already full
        XCTAssertNil(Forecast.hitDate(limit("session", 60), now: now))
    }

    func testLevelThresholds() {
        XCTAssertEqual([0, 84.9, 85, 94.9, 95, 120].map { Forecast.level(limit("session", $0)) },
                       [.normal, .normal, .warning, .warning, .critical, .critical])
    }

    func testCrossings() {
        // 60% halfway through the week: 85% in 35 hours and 95% in 49, both before the reset in 84.
        let hours = { (l: UsageLimit) in Forecast.crossings(l, now: self.now).map { ($0.timeIntervalSince(self.now) / 3600).rounded() } }
        XCTAssertEqual(hours(limit("weekly_all", 60, resetsIn: 3.5 * 86_400)), [35, 49])
        XCTAssertEqual(hours(limit("weekly_all", 90, resetsIn: 3.5 * 86_400)).count, 1)            // only 95% left to cross
        XCTAssertEqual(hours(limit("weekly_all", 30, resetsIn: 3.5 * 86_400)), [])                 // 85% lands after the reset
        XCTAssertEqual(hours(limit("weekly_all", 96, resetsIn: 3.5 * 86_400)), [])
        XCTAssertEqual(hours(limit("weekly_all", 60)), [])
    }

    func testOrderAndNames() {
        let session = limit("session", 10), all = limit("weekly_all", 10)
        let fable = limit("weekly_scoped", 10, title: "Weekly · Fable"), opus = limit("weekly_scoped", 10, title: "Weekly · Opus")
        // Session, All models, then per-model limits in their original order.
        XCTAssertEqual(Forecast.ordered([fable, all, opus, session]).map(\.title),
                       ["Current session", "Weekly · All models", "Weekly · Fable", "Weekly · Opus"])
        XCTAssertEqual([session, all, fable].map(Forecast.fullName), ["Current session", "All models", "Fable"])
        XCTAssertEqual([session, all, fable].map(Forecast.shortName), ["Session", "All models", "Fable"])
        XCTAssertEqual([session, all, fable].map(Forecast.gaugeName), ["Session", "All", "Fable"])
    }

    func testMostPressing() {
        let warning = limit("session", 90), normal = limit("weekly_all", 80), critical = limit("weekly_scoped", 96)
        XCTAssertEqual(Forecast.mostPressing([warning, normal, critical])?.kind, "weekly_scoped")
        XCTAssertEqual(Forecast.mostPressing([normal, warning])?.kind, "session")
        XCTAssertEqual(Forecast.mostPressing([limit("session", 40), normal])?.kind, "weekly_all")
        XCTAssertNil(Forecast.mostPressing([]))
    }

    func testStaleAfterThreeHours() {
        XCTAssertFalse(Forecast.isStale(updated: now.addingTimeInterval(-3 * 3600), now: now))
        XCTAssertTrue(Forecast.isStale(updated: now.addingTimeInterval(-3 * 3600 - 1), now: now))
    }

    func testRowTexts() {
        // The popover forecast shows only on orange or red rows that run out before the reset.
        let early = limit("session", 60, resetsIn: 2.5 * 3600)
        XCTAssertNotNil(Forecast.hitDate(early, now: now))
        XCTAssertNil(Forecast.forecastText(early, now: now))
        XCTAssertEqual(Forecast.forecastText(limit("session", 90, resetsIn: 2 * 3600), now: now)?.hasPrefix("Out ~"), true)
        XCTAssertNil(Forecast.forecastText(limit("session", 90, resetsIn: 15 * 60), now: now))      // lasts the last 15 minutes

        // The iPhone chip follows `is_active` instead of the level.
        XCTAssertNil(Forecast.runoutChip(early, now: now))
        XCTAssertEqual(Forecast.runoutChip(limit("session", 60, resetsIn: 2.5 * 3600, active: true), now: now)?.hasPrefix("Out ~"), true)
        XCTAssertNil(Forecast.runoutChip(limit("session", 40, resetsIn: 2.5 * 3600, active: true), now: now))

        XCTAssertNil(Forecast.resetText(limit("session", 10)))
        XCTAssertEqual(Forecast.resetText(limit("session", 10, resetsIn: 3600))?.hasPrefix("Resets "), true)
        XCTAssertEqual(Forecast.screenResetText(limit("weekly_all", 100, resetsIn: 3600))?.hasPrefix("Back "), true)
        XCTAssertEqual(Forecast.screenResetText(limit("weekly_all", 99, resetsIn: 3600))?.hasPrefix("Resets "), true)
        XCTAssertNil(Forecast.screenResetText(limit("weekly_all", 100)))
        XCTAssertEqual(Forecast.idleText(limit("weekly_all", 0)), "Still in the package")
        XCTAssertTrue(Forecast.idleText(limit("weekly_all", 0, resetsIn: 86_400)).hasPrefix("Still in the package · Resets "))
    }

    /// Weekly runouts round to the nearest hour ("Sat 3 PM"); session runouts keep their minutes.
    func testRunoutTimeRounding() throws {
        let hour = try XCTUnwrap(Calendar.current.dateInterval(of: .hour, for: now)).start
        let week: TimeInterval = 7 * 86_400
        XCTAssertEqual(Forecast.runoutTime(hour.addingTimeInterval(40 * 60), window: week),
                       Forecast.runoutTime(hour.addingTimeInterval(3600), window: week))
        XCTAssertEqual(Forecast.runoutTime(hour.addingTimeInterval(20 * 60), window: week), Forecast.runoutTime(hour, window: week))
        XCTAssertFalse(Forecast.runoutTime(hour, window: week).contains(","))
        let session = hour.addingTimeInterval(40 * 60)
        XCTAssertEqual(Forecast.runoutTime(session, window: 5 * 3600), session.formatted(.dateTime.hour().minute()))
    }
}
