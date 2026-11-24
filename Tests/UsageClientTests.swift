import XCTest

/// UsageClient's parsing helpers, and its read-only calls against canned claude.ai responses (no network).
final class UsageClientTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_791_000_000)

    private func json(_ s: String) -> Any { try! JSONSerialization.jsonObject(with: Data(s.utf8)) }

    func testOrgPicksTheChatOrgAndTrimsItsName() throws {
        let orgs = try XCTUnwrap(json(#"""
        [{"uuid":"api-org","name":"Sample's Organization","capabilities":["api"]},
         {"uuid":"chat-org","name":"Sample’s Organization","capabilities":["chat","claude_max"],"rate_limit_tier":"default_claude_max_20x"}]
        """#) as? [[String: Any]])
        let org = try XCTUnwrap(UsageClient.org(from: orgs))
        XCTAssertEqual(org.id, "chat-org")
        XCTAssertEqual(org.name, "Sample")
        XCTAssertEqual(org.plan, Plan(badge: "Max 20×", orgName: nil))
        // The straight apostrophe is trimmed too.
        XCTAssertEqual(UsageClient.org(from: [["uuid": "x", "name": "Sample's Organization", "capabilities": ["chat"]]])?.name, "Sample")

        // No chat org: the first one, named "Claude" if it has no name.
        let first = try XCTUnwrap(UsageClient.org(from: [["uuid": "a"], ["uuid": "b", "name": "B"]]))
        XCTAssertEqual(first.id, "a")
        XCTAssertEqual(first.name, "Claude")
        XCTAssertNil(first.plan)

        let team = UsageClient.org(from: [["uuid": "t", "name": "Sample Studio", "capabilities": ["chat", "raven"], "raven_type": "team"]])
        XCTAssertEqual(team?.plan, Plan(badge: "Team", orgName: "Sample Studio"))
        XCTAssertNil(UsageClient.org(from: []))
        XCTAssertNil(UsageClient.org(from: [["name": "No uuid", "capabilities": ["chat"]]]))
    }

    func testProductBreakdown() throws {
        let b = try XCTUnwrap(UsageClient.productBreakdown(json(#"""
        {"as_of":"2026-10-06T05:45:15Z","window_started_at":"2026-09-29T12:00:00Z",
         "rows":[{"key":"chat","percent":10},{"key":"design_studio","display_name":"Design Studio","percent":25},
                 {"key":"new_thing","percent":5},{"display_name":"No key","percent":50},{"key":"claude_code","percent":"57"}]}
        """#)))
        // Biggest first; rows without a key or a numeric percent are dropped.
        XCTAssertEqual(b.rows.map(\.key), ["design_studio", "chat", "new_thing"])
        XCTAssertEqual(b.rows.map(\.name), ["Design Studio", "Chat", "New Thing"])
        XCTAssertEqual(b.asOf, UsageClient.date("2026-10-06T05:45:15Z"))
        XCTAssertEqual(b.windowStart, UsageClient.date("2026-09-29T12:00:00Z"))

        XCTAssertNil(UsageClient.productBreakdown(json(#"{"rows":[]}"#)))
        XCTAssertNil(UsageClient.productBreakdown(json(#"{"rows":[{"key":"chat"}]}"#)))
        XCTAssertNil(UsageClient.productBreakdown(json(#"{"as_of":null}"#)))
        XCTAssertNil(UsageClient.productBreakdown(nil))
    }

    func testDisplayNames() {
        XCTAssertEqual(ProductBreakdown.displayName("claude_code", fallback: "Ignored"), "Claude Code")
        XCTAssertEqual(ProductBreakdown.displayName("cowork", fallback: nil), "Cowork")
        XCTAssertEqual(ProductBreakdown.displayName("brand_new", fallback: nil), "Brand New")
        XCTAssertEqual(ProductBreakdown.displayName("brand_new", fallback: "Brand-new"), "Brand-new")
    }

    func testParseLimitsArray() {
        let limits = UsageClient.parse(json(#"""
        {"limits":[{"kind":"weekly_scoped","percent":12.5,"scope":null},
                   {"kind":"monthly_extra","percent":3,"resets_at":"2026-11-12T08:15:00Z","severity":"critical","is_active":true},
                   {"kind":"session"},
                   {"percent":40}]}
        """#))
        // Ids keep the entry's index; entries without a kind or percent are skipped.
        XCTAssertEqual(limits.map(\.id), ["weekly_scoped-0", "monthly_extra-1"])
        XCTAssertEqual(limits.map(\.title), ["Weekly · Scoped", "Monthly Extra"])
        XCTAssertEqual(limits.map(\.shortTitle), ["Weekly · Scoped", "Monthly Extra"])
        XCTAssertEqual(limits.map(\.severity), ["normal", "critical"])
        XCTAssertEqual(limits.map(\.isActive), [nil, true])
        XCTAssertEqual(limits[1].resetsAt, UsageClient.date("2026-11-12T08:15:00Z"))
        XCTAssertNil(limits[0].resetsAt)
    }

    func testParseLegacyKeys() {
        let limits = UsageClient.parse(json(#"""
        {"five_hour":{"utilization":15,"resets_at":"2026-10-06T10:20:00Z"},"seven_day":null,
         "seven_day_sonnet":{"utilization":2.5},"seven_day_opus":{"resets_at":"2026-10-06T10:20:00Z"}}
        """#))
        XCTAssertEqual(limits.map(\.id), ["five_hour", "seven_day_sonnet"])
        XCTAssertEqual(limits.map(\.kind), ["session", "weekly_scoped"])
        XCTAssertEqual(limits.map(\.percent), [15, 2.5])
        XCTAssertEqual(limits[1].title, "Weekly · Sonnet")
        XCTAssertEqual(UsageClient.parse(json("[1,2]")), [])
    }

    func testNumbers() {
        XCTAssertEqual(UsageClient.number(3), 3)
        XCTAssertEqual(UsageClient.number(2.5), 2.5)
        XCTAssertEqual(UsageClient.number(NSNumber(value: 7)), 7)
        XCTAssertNil(UsageClient.number("7"))
        XCTAssertNil(UsageClient.number(NSNull()))
        XCTAssertNil(UsageClient.number(nil))
    }

    func testReportWeeklyWindowAndUnparsed() throws {
        // No seven_day block: the weekly window comes from the weekly_all limit.
        let r = try XCTUnwrap(UsageClient.report(json(#"""
        {"limits":[{"kind":"weekly_all","percent":40,"resets_at":"2026-10-06T12:00:00Z"},{"kind":"session","percent":"x"},{"percent":5}],
         "spend":{"enabled":true}}
        """#)))
        let reset = try XCTUnwrap(UsageClient.date("2026-10-06T12:00:00Z"))
        XCTAssertEqual(r.weekly, WeeklyWindow(start: reset.addingTimeInterval(-7 * 86_400), resetsAt: reset, percent: 40))
        XCTAssertEqual(r.unparsed, ["session", "limits[2]"])
        XCTAssertEqual(r.spendEnabled, true)

        // The breakdown's window start replaces the computed one when it's within the hour.
        func weeklyStart(_ breakdownStart: String) -> Date? {
            UsageClient.report(json(#"""
            {"seven_day":{"utilization":10,"resets_at":"2026-10-06T12:00:00Z"},
             "seven_day_breakdown":{"window_started_at":"\#(breakdownStart)","rows":[{"key":"chat","percent":100}]}}
            """#))?.weekly?.start
        }
        XCTAssertEqual(weeklyStart("2026-09-29T12:30:00Z"), UsageClient.date("2026-09-29T12:30:00Z"))
        XCTAssertEqual(weeklyStart("2026-09-29T14:00:00Z"), UsageClient.date("2026-09-29T12:00:00Z"))
    }

    // MARK: Read-only calls, against canned responses

    /// Canned (status, body) by path; any other path is a 404.
    private struct CannedTransport: UsageTransport {
        var responses: [String: (Int, String)] = [:]
        func get(_ path: String) async throws -> (status: Int, body: String) {
            let r = responses[path] ?? (404, "")
            return (status: r.0, body: r.1)
        }
    }

    @MainActor
    func testFetchMapsStatusCodes() async throws {
        func failure(_ status: Int, _ body: String = "") async -> String? {
            let t = CannedTransport(responses: ["/api/organizations/o/usage": (status, body)])
            do { _ = try await UsageClient.fetch(session: t, orgID: "o"); return nil } catch { return error.localizedDescription }
        }
        var e = await failure(401)
        XCTAssertEqual(e, UsageError.unauthorized.localizedDescription)
        e = await failure(403)
        XCTAssertEqual(e, UsageError.unauthorized.localizedDescription)
        e = await failure(500)
        XCTAssertEqual(e, UsageError.http(500).localizedDescription)
        e = await failure(200, "<html>")
        XCTAssertEqual(e, UsageError.unexpected("<html>").localizedDescription)
        e = await failure(200, #"{"limits":[]}"#)
        XCTAssertNil(e)
    }

    @MainActor
    func testResolveOrg() async throws {
        let ok = CannedTransport(responses: ["/api/organizations": (200, #"[{"uuid":"o","name":"Sample","capabilities":["chat","claude_pro"]}]"#)])
        let org = try await UsageClient.resolveOrg(ok)
        XCTAssertEqual(org.id, "o")
        XCTAssertEqual(org.plan?.badge, "Pro")
        do {
            _ = try await UsageClient.resolveOrg(CannedTransport(responses: ["/api/organizations": (401, "")]))
            XCTFail("401 should throw")
        } catch {
            XCTAssertEqual(error.localizedDescription, UsageError.unauthorized.localizedDescription)
        }
    }

    @MainActor
    func testCredits() async throws {
        // The spend limit's currency wins over the cap's (the usage `spend` block can say USD for a CAD org).
        let both = CannedTransport(responses: [
            "/api/organizations/o/overage_spend_limit":
                (200, #"{"is_enabled":true,"used_credits":1240,"currency":"CAD","cap":{"money":{"amount_minor":7000,"currency":"USD","exponent":2}}}"#),
            "/api/organizations/o/prepaid/credits":
                (200, #"{"balance":{"money":{"amount_minor":500,"currency":"CAD"}},"auto_reload_settings":{"enabled":true}}"#),
        ])
        let c = await UsageClient.credits(both, orgID: "o", now: now)
        XCTAssertEqual(c, UsageCredits(enabled: true, spentMinor: 1240, limitMinor: 7000, balanceMinor: 500, currency: "CAD",
                                       exponent: 2, autoReload: true, fetched: now))

        // Only prepaid answers: off, currency from the prepaid block, auto-reload off when it doesn't say.
        let prepaid = CannedTransport(responses: ["/api/organizations/o/prepaid/credits": (200, #"{"amount":300,"currency":"EUR"}"#)])
        let p = await UsageClient.credits(prepaid, orgID: "o", now: now)
        XCTAssertEqual(p, UsageCredits(enabled: false, spentMinor: nil, limitMinor: nil, balanceMinor: 300, currency: "EUR",
                                       exponent: 2, autoReload: false, fetched: now))

        let none = await UsageClient.credits(CannedTransport(), orgID: "o", now: now)
        XCTAssertNil(none)
    }

    @MainActor
    func testAccountEmail() async {
        var email = await UsageClient.accountEmail(CannedTransport(responses: ["/api/account": (200, #"{"email_address":"a@example.com"}"#)]))
        XCTAssertEqual(email, "a@example.com")
        email = await UsageClient.accountEmail(CannedTransport(responses: ["/api/account": (200, #"{"email":"b@example.com"}"#)]))
        XCTAssertEqual(email, "b@example.com")
        email = await UsageClient.accountEmail(CannedTransport())
        XCTAssertNil(email)
    }
}
