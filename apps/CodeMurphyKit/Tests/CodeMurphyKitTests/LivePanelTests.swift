import Foundation
import Testing
@testable import CodeMurphyKit

private let address = ProcessInfo.processInfo.environment["CODEMURPHY_TEST_PANEL"]

/// Runs over HTTP against `python apps/demo/generate.py --serve 8787`, when CODEMURPHY_TEST_PANEL has its address.
@Suite(.enabled(if: address != nil))
struct LivePanelTests {
    func client() throws -> PanelClient { PanelClient(base: try PanelAddress.parse(address!)) }

    @Test func readsEveryEndpoint() async throws {
        let client = try client()
        #expect(try await client.state().repos == ["acme/payments", "acme/web"])
        #expect(try await client.runs(days: 30).runs.count == 23)
        #expect(try await client.errors(days: 30).errors.count == 3)
        #expect(try await client.metrics(days: 30, repo: "acme/web").usd != nil)
        #expect(try await client.run(repo: "acme/payments", id: 998).report?.findings.count == 3)
        #expect(try await client.judges().judges.isEmpty == false)
    }

    @Test func postsPassTheRequestChecksOfThePanel() async throws {
        let client = try client()
        let judge = try #require(try await client.judges().sorted.first?.id)
        #expect(try await client.evaluate(.init(repo: "acme/payments", pr: 119, run: 998, judge: judge)).score == 82)
        let config = try #require(try await client.config(repo: "acme/payments").config)
        // The unchanged file comes back exactly as it was read, so the panel finds nothing to propose.
        await #expect(throws: PanelFailure.refused(status: 400, message: "Nothing changed")) {
            try await client.propose(repo: "acme/payments", config: config, summary: "")
        }
        var draft = ConfigDraft(config)
        draft.maxComments = 3
        let pull = try await client.propose(repo: "acme/payments", config: draft.config, summary: "Menos comentários")
        #expect(pull.number == 121)
    }

    @Test func showsThePanelsReason() async throws {
        let client = try client()
        await #expect(throws: PanelFailure.refused(status: 403, message: "Repository not allowed in this panel")) {
            try await client.config(repo: "x/y")
        }
    }

    @Test func aClosedPortIsUnreachable() async throws {
        let client = PanelClient(base: URL(string: "http://127.0.0.1:9")!)
        await #expect(throws: PanelFailure.unreachable(host: "127.0.0.1")) { try await client.state() }
    }
}
