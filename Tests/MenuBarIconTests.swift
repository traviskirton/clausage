import AppKit
import XCTest

/// The menu bar icon's rules (which limit it follows, rays filled, template or not) and the notification threshold list.
final class MenuBarIconTests: XCTestCase {
    private func limit(_ kind: String, _ pct: Double) -> UsageLimit {
        let title = kind == "session" ? "Current session" : kind == "weekly_all" ? "Weekly · All models" : "Weekly · Fable"
        return UsageLimit(id: kind, kind: kind, title: title, shortTitle: title, percent: pct, resetsAt: nil, severity: "normal")
    }

    func testRaysFilled() {
        XCTAssertEqual([-5, 0, 4, 4.2, 5, 50, 95.8, 100, 140].map(MenuBarIcon.raysFilled), [0, 0, 0, 1, 1, 6, 11, 12, 12])
    }

    func testFollowsAllModelsThenSession() {
        let session = limit("session", 99), all = limit("weekly_all", 10), fable = limit("weekly_scoped", 98)
        XCTAssertEqual(MenuBarIcon.shown([session, fable, all])?.kind, "weekly_all")      // never the fullest one
        XCTAssertEqual(MenuBarIcon.shown([fable, session])?.kind, "session")
        XCTAssertNil(MenuBarIcon.shown([fable]))
        XCTAssertNil(MenuBarIcon.shown([]))
    }

    func testPressureColor() {
        XCTAssertNil(MenuBarIcon.pressureColor(nil))
        XCTAssertNil(MenuBarIcon.pressureColor(limit("weekly_all", 84.9)))
        XCTAssertEqual(MenuBarIcon.pressureColor(limit("weekly_all", 85)), .systemOrange)
        XCTAssertEqual(MenuBarIcon.pressureColor(limit("weekly_all", 95)), .systemRed)
    }

    func testTemplateSizeAndDescription() {
        let hot = [limit("session", 40), limit("weekly_all", 90)]
        func image(_ d: MenuDisplay, _ limits: [UsageLimit], tint: Bool = false, pinned: Bool = false, accent: Bool = false,
                   free: Bool = false) -> NSImage {
            MenuBarIcon.image(display: d, limits: limits, tint: tint, pinnedBase: pinned, accentFill: accent, free: free)
        }
        // A template follows the menu bar's color; a pressure tint, a pinned Fill base or an accent Fill can't.
        XCTAssertTrue(image(.percent, hot).isTemplate)
        XCTAssertFalse(image(.percent, hot, tint: true).isTemplate)
        XCTAssertTrue(image(.percent, [limit("weekly_all", 50)], tint: true).isTemplate)
        XCTAssertTrue(image(.fill, hot).isTemplate)
        XCTAssertFalse(image(.fill, hot, pinned: true).isTemplate)
        XCTAssertFalse(image(.fill, hot, accent: true).isTemplate)
        XCTAssertTrue(image(.bars, hot, pinned: true).isTemplate)

        // 16pt logo, plus 4pt and two 22pt bars when there's a session; the percent adds its text.
        XCTAssertEqual(image(.off, hot).size.width, 16)
        XCTAssertEqual(image(.bars, hot).size.width, 42)
        XCTAssertEqual(image(.bars, [limit("weekly_all", 90)]).size.width, 16)
        XCTAssertGreaterThan(image(.percent, hot).size.width, 20)

        XCTAssertEqual(image(.percent, hot).accessibilityDescription, "Clausage, All models 90 percent")
        XCTAssertEqual(image(.fill, []).accessibilityDescription, "Clausage")
        // Free: the empty icon whatever the mode, never tinted.
        let free = image(.percent, hot, tint: true, free: true)
        XCTAssertEqual(free.accessibilityDescription, "Clausage, Free plan")
        XCTAssertTrue(free.isTemplate)
        XCTAssertEqual(free.size.width, 16)
    }

    func testThresholdParsing() {
        XCTAssertEqual(Prefs.parse("85,95"), [85, 95])
        XCTAssertEqual(Prefs.parse(" 50 , 75,,x, 90 "), [50, 75, 90])
        XCTAssertEqual(Prefs.parse(""), [])
    }
}
