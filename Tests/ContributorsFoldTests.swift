import XCTest

/// ContributorsScan's line readers and fold, called directly (ContributorsScanTests covers them through `scan`).
final class ContributorsFoldTests: XCTestCase {
    /// 2026-10-03; the lines below are dated 2026-10-06, inside the window, or 2026-09-01, before it.
    private let since = Date(timeIntervalSince1970: 1_791_000_000)

    private func record(_ json: String) -> (ContributorsScan.Record, String)? {
        ContributorsScan.record(Data(json.utf8), since: since)
    }

    func testRecordReadsUsageAndAttribution() throws {
        let (r, key) = try XCTUnwrap(record(#"""
        {"type":"assistant","sessionId":"s","isSidechain":true,"timestamp":"2026-10-06T12:00:00.250Z","requestId":"req",
         "attributionAgent":"Explore","attributionSkill":"review","attributionPlugin":"plug","attributionMcpServer":"mcp",
         "message":{"id":"msg","model":"claude-opus-5-5","usage":{"input_tokens":2,"cache_creation_input_tokens":4,"cache_read_input_tokens":8,"output_tokens":1}}}
        """#))
        XCTAssertEqual(key, "req")
        XCTAssertEqual(r.session, "s")
        XCTAssertTrue(r.isSubagent)
        XCTAssertEqual(r.tier, 5)
        XCTAssertEqual([r.uncached, r.cacheCreate, r.cached, r.output], [2, 4, 8, 1])
        XCTAssertEqual(r.cost, 640)          // (read 8 + input 2×10 + write 4×12.5 + output 1×50) × Opus 5
        XCTAssertEqual([r.agent, r.skill, r.plugin, r.mcp], ["Explore", "review", "plug", "mcp"])
    }

    func testRecordDedupeKeyAndRejects() {
        func line(request: String? = nil, message: String? = nil, uuid: String? = nil, ts: String = "2026-10-06T12:00:00Z",
                  type: String = "assistant", usage: String = #""output_tokens":3"#) -> String {
            let top = (request.map { #","requestId":"\#($0)""# } ?? "") + (uuid.map { #","uuid":"\#($0)""# } ?? "")
            let id = message.map { #","id":"\#($0)""# } ?? ""
            return #"{"type":"\#(type)","sessionId":"s","timestamp":"\#(ts)"\#(top),"message":{"model":"claude-haiku-4-5"\#(id),"usage":{\#(usage)}}}"#
        }
        // requestId, then message.id, then uuid, else no key (not deduped).
        XCTAssertEqual(record(line(request: "req", message: "msg", uuid: "u"))?.1, "req")
        XCTAssertEqual(record(line(message: "msg", uuid: "u"))?.1, "msg")
        XCTAssertEqual(record(line(uuid: "u"))?.1, "u")
        XCTAssertEqual(record(line())?.1, "")
        XCTAssertEqual(record(line())?.0.tier, 1)

        XCTAssertNil(record(line(ts: "2026-09-01T00:00:00Z")))                       // before the window
        XCTAssertNil(record(line(type: "user")))
        XCTAssertNil(record(line(usage: #""output_tokens":0,"input_tokens":0"#)))      // no tokens (synthetic)
        XCTAssertNil(record(#"{"type":"assistant","timestamp":"2026-10-06T12:00:00Z","message":{"usage":{"output_tokens":3}}}"#)) // no session
        XCTAssertNil(record("not json"))
    }

    func testLimitHit() {
        func hit(_ quota: String, ts: String = "2026-10-06T12:00:00Z") -> String? {
            ContributorsScan.limitHit(Data(#"{"type":"assistant","timestamp":"\#(ts)","quotaLimits":\#(quota)}"#.utf8), since: since)
        }
        XCTAssertEqual(hit(#"{"status":"rejected","rateLimitType":"seven_day_opus"}"#), "seven_day_opus")
        XCTAssertEqual(hit(#"{"status":"rejected"}"#), "other")
        XCTAssertNil(hit(#"{"status":"allowed","rateLimitType":"five_hour"}"#))
        XCTAssertNil(hit(#"{"status":"rejected","rateLimitType":"five_hour"}"#, ts: "2026-09-01T00:00:00Z"))
        XCTAssertNil(ContributorsScan.limitHit(Data(#"{"type":"assistant","timestamp":"2026-10-06T12:00:00Z"}"#.utf8), since: since))
    }

    func testFoldAttribution() {
        func r(_ session: String, skill: String? = nil, agent: String? = nil, plugin: String? = nil, mcp: String? = nil) -> ContributorsScan.Record {
            ContributorsScan.Record(ts: since.addingTimeInterval(3600), session: session, cached: 1000, cacheCreate: 0, uncached: 0,
                                    output: 0, isSubagent: false, tier: 1, agent: agent, skill: skill, plugin: plugin, mcp: mcp)
        }
        let w = ContributorsScan.fold([
            r("a", skill: "loop", plugin: "p"),
            r("a", skill: "review", agent: "Explore", mcp: "m"),     // an agent running a skill counts under the skill, as an agent
            r("b", agent: "Plan"),
            r("b"),
        ])
        XCTAssertEqual(w.requests, 4)
        XCTAssertEqual(w.sessions, 2)
        XCTAssertEqual(w.skills, [.init(name: "loop", percent: 25)])
        XCTAssertEqual(Set(w.agents.map(\.name)), ["review", "Plan"])
        XCTAssertEqual(w.plugins, [.init(name: "p", percent: 25)])
        XCTAssertEqual(w.mcpServers, [.init(name: "m", percent: 25)])
        XCTAssertTrue(w.behaviors.allSatisfy { $0.1 == 0 })
        XCTAssertTrue(w.shown.isEmpty)
    }

    func testFoldEmptyAndShownThreshold() {
        let empty = ContributorsScan.fold([])
        XCTAssertEqual(empty, ContributorsScan.Window(behaviors: empty.behaviors))
        XCTAssertEqual(empty.behaviors.count, ContributorsScan.Behavior.allCases.count)
        XCTAssertTrue(empty.behaviors.allSatisfy { $0.1 == 0 })

        let w = ContributorsScan.Window(behaviors: [(.cacheMiss, 40), (.longContext, 10), (.highParallel, 9)])
        XCTAssertEqual(w.shown.map(\.0), [.cacheMiss, .longContext])        // `/usage` shows lines at 10% and up
    }
}
