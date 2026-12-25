import Foundation
import Testing
@testable import CodeMurphyKit

struct AddressTests {
    @Test(arguments: [("vps01:6811", "http://vps01:6811"), (" http://vps01:6811/x?y#z ", "http://vps01:6811"),
                      ("vps01.tail1.ts.net:6811", "https://vps01.tail1.ts.net:6811"), ("http://vps01.tail1.ts.net", "http://vps01.tail1.ts.net"), ("100.101.2.3:6811", "http://100.101.2.3:6811"),
                      ("127.0.0.1:8787", "http://127.0.0.1:8787"), ("https://panel.example.com", "https://panel.example.com"),
                      ("[fd7a:115c::1]:6811", "http://[fd7a:115c::1]:6811")])
    func accepted(text: String, url: String) throws {
        #expect(try PanelAddress.parse(text).absoluteString == url)
    }

    @Test(arguments: ["http://panel.example.com", "8.8.8.8:80", "100.128.0.1", "172.32.0.1", "2130706433", "evil.ts.net.example.com"])
    func publicHostsNeedHTTPS(text: String) {
        #expect(throws: PanelAddress.Problem.publicHTTP) { try PanelAddress.parse(text) }
    }

    @Test(arguments: ["", "ftp://vps01", "http://user:pass@vps01", "http://"])
    func invalid(text: String) {
        #expect(throws: PanelAddress.Problem.invalid) { try PanelAddress.parse(text) }
    }
}

struct JSONValueTests {
    @Test func roundTripKeepsOrderNumbersAndText() throws {
        let text = #"{"z":1,"a":[0.10,1e3,-2],"t":"á \"x\"\n\\ 🐛","n":null,"b":true,"o":{},"l":[]}"#
        #expect(String(decoding: try JSONValue(parsing: Data(text.utf8)).serialized(), as: UTF8.self) == text)
    }

    @Test func decodesEscapesAndSpaces() throws {
        let value = try JSONValue(parsing: Data(" { \"k\" : \"\\u00e1\\ud83d\\udc1b\\/\" } ".utf8))
        #expect(value["k"]?.string == "á🐛/")
        #expect(String(decoding: JSONValue.string("\u{1}").serialized(), as: UTF8.self) == "\"\\u0001\"")
    }

    @Test(arguments: ["", "{", "[1,]", "{\"a\"}", "tru", "\"x", "\"x\\", "1 2", "{\"a\":1,}", "--1"])
    func refusesBrokenText(text: String) {
        #expect(throws: JSONValue.ParseError.self) { try JSONValue(parsing: Data(text.utf8)) }
    }

    @Test func refusesEndlessNesting() {
        #expect(throws: JSONValue.ParseError.self) {
            try JSONValue(parsing: Data(String(repeating: "[", count: 100_000).utf8))
        }
    }
}

struct ConfigDraftTests {
    let text = #"{"models":[{"id":"a","model":"x","extra":1.50,"reasoning_effort":"low"},{"id":"b","model":"y"}],"primary":"a","custom":{"z":1,"a":2}}"#

    func draft() throws -> ConfigDraft { ConfigDraft(try JSONValue(parsing: Data(text.utf8))) }
    func output(_ draft: ConfigDraft) -> String { String(decoding: draft.config.serialized(), as: UTF8.self) }

    @Test func untouchedDraftIsTheSameFile() throws {
        let draft = try draft()
        #expect(!draft.changed)
        #expect(output(draft) == text)
    }

    @Test func onlyTheEditedFieldsChange() throws {
        var draft = try draft()
        draft.models[0].model = " x2 "
        draft.models[0].reasoning = ""
        draft.models[1].maxTokens = 8000
        draft.primary = "b"
        draft.verifier = "a"
        draft.maxComments = 3
        #expect(draft.changed)
        #expect(output(draft) == #"{"models":[{"id":"a","model":"x2","extra":1.50},{"id":"b","model":"y","max_output_tokens":8000}],"primary":"b","custom":{"z":1,"a":2},"review":{"verify_with":"a","max_comments":3}}"#)
    }

    @Test func undoingAnEditIsNotAChange() throws {
        var draft = try draft()
        draft.verifier = "b"
        draft.verifier = ""
        #expect(!draft.changed)
    }
}

struct OverviewTests {
    var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = saoPaulo
        return calendar
    }

    @Test func countsByLocalDayAndIgnoresOldRuns() {
        let now = ISO8601DateFormatter().date(from: "2026-12-23T17:00:00Z")!
        // 01:00 UTC on the 23rd is still the 22nd in São Paulo.
        let runs = [makeRun(1, .ok, at: "2026-12-23T01:00:00Z", seconds: 10), makeRun(2, .ok, at: "2026-12-23T12:00:00Z", seconds: 30),
                    makeRun(3, .failed, at: "2026-12-23T12:00:00Z", seconds: 900), makeRun(4, .running, at: "2026-12-23T12:00:00Z"),
                    makeRun(5, .ok, at: "2026-11-01T12:00:00Z", seconds: 50)]
        let overview = Overview(runs: runs, days: 7, now: now, calendar: calendar)
        #expect(overview.days.count == 8)
        #expect(overview.days.suffix(2).map { [$0.ok, $0.failed, $0.other] } == [[1, 0, 0], [1, 1, 1]])
        #expect((overview.successPercent, overview.medianSeconds) == (75, 30))
    }

    @Test func emptyHistoryHasNoPercentage() {
        let overview = Overview(runs: [], days: 7)
        #expect((overview.successPercent, overview.medianSeconds) == (nil, nil))
    }

    @Test(arguments: [(nil, "—"), (38.4, "38 s"), (131, "2 min 11 s"), (120, "2 min"), (59.6, "1 min")] as [(Double?, String)])
    func duration(seconds: Double?, text: String) {
        #expect(Labels.duration(seconds) == text)
    }

    @Test func moneyInPortuguese() {
        #expect(Labels.usd(0.31) == "US$ 0,31")
        #expect(Labels.usd(0.0042) == "US$ 0,0042")
        #expect(Labels.usd(0) == "US$ 0,00")
    }
}

struct AssistantTests {
    let prompt = "Corrija: `a` & 'b' + ção\n1. leia"

    func href(_ handoff: Assistant.Handoff) -> (String, Bool)? {
        if case .link(let url, let cut) = handoff { (url.absoluteString, cut) } else { nil }
    }

    @Test(arguments: [Assistant.claudeCode, .claudeDesktop, .codex, .cursor])
    func linksCarryTheWholePrompt(tool: Assistant) throws {
        let (text, cut) = try #require(href(tool.open(prompt, repo: "acme/web", base: "/src/")))
        let items = try #require(URLComponents(string: text)?.queryItems)
        #expect(!cut)
        #expect(items.contains { $0.value == prompt })
        #expect(!text.contains("+"))
    }

    @Test(arguments: [(Assistant.claudeCode, 5000), (.claudeDesktop, 14000), (.codex, 8000)])
    func longPromptsFitTheLimit(tool: Assistant, limit: Int) throws {
        let long = String(repeating: "🐛a", count: 9000)
        let (text, cut) = try #require(href(tool.open(long, repo: "acme/web")))
        let sent = try #require(URLComponents(string: text)?.queryItems?.compactMap(\.value).first { $0.hasPrefix("🐛") })
        #expect(cut && sent.utf16.count <= limit && sent.utf16.count > limit - 3)
    }

    @Test func cursorLimitsTheWholeLink() throws {
        let (text, cut) = try #require(href(Assistant.cursor.open(String(repeating: "ç", count: 8000), repo: "acme/web")))
        #expect(cut && text.utf8.count <= 10000)
    }

    @Test func commandsAreSafeToPaste() {
        let tool = Assistant.gemini.open("it's\r\nok\u{1B}[0m; rm -rf $HOME", repo: "acme/web", base: "/my src")
        #expect(tool == .command("cd '/my src/web' && gemini -i 'it'\\''s\nok [0m; rm -rf $HOME'"))
        #expect(Assistant.opencode.open("x", repo: "acme/web", base: "relative") == .command("opencode --prompt 'x'"))
    }
}
