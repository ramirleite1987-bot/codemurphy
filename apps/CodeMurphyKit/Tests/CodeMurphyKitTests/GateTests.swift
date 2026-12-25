import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Testing
@testable import CodeMurphyKit

/// The pair of RFC 7636, appendix B.
private let attempt = GateSignIn(verifier: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
                                 challenge: "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")

struct GateSignInTests {
    @Test func startsAtTheGateOfThePanel() {
        #expect(attempt.page(at: URL(string: "https://vps01.x.ts.net:6811")!).absoluteString
            == "https://vps01.x.ts.net:6811/_gate/app?challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
    }

    @Test func readsTheCodeOnlyFromItsOwnScheme() throws {
        #expect(try GateSignIn.code(in: URL(string: "codemurphy://signed-in?code=abc")!) == "abc")
        for text in ["https://signed-in?code=abc", "codemurphy://signed-in", "codemurphy://signed-in?code="] {
            #expect(throws: PanelFailure.unexpected) { try GateSignIn.code(in: URL(string: text)!) }
        }
    }

    #if canImport(CryptoKit)
    @Test func everyAttemptIsNew() {
        let (one, two) = (GateSignIn(), GateSignIn())
        #expect(one.verifier.count == 43 && one.challenge.count == 43)
        #expect(one.verifier != two.verifier && one.challenge != one.verifier)
    }
    #endif

    @Test(arguments: [("https://a.ts.net:6811", "https://a.ts.net:6811"), ("https://a.ts.net:443", "https://a.ts.net"),
                      ("http://vps01:6811", "http://vps01:6811")])
    func postsCarryTheOrigin(base: String, origin: String) {
        #expect(PanelClient(base: URL(string: base)!).origin == origin)
    }
}

private let environment = ProcessInfo.processInfo.environment

/// Runs against the real gate over HTTPS, when CODEMURPHY_TEST_GATE has its address and CODEMURPHY_TEST_GATE_CODE a code
/// it gave for the challenge above. See apps/README.md.
@Suite(.enabled(if: environment["CODEMURPHY_TEST_GATE"] != nil))
struct LiveGateTests {
    @Test func aCodeOpensASessionThatEndsAtSignOut() async throws {
        let client = PanelClient(base: try PanelAddress.parse(environment["CODEMURPHY_TEST_GATE"]!))
        await #expect(throws: PanelFailure.signInNeeded) { try await client.state() }
        let code = try #require(environment["CODEMURPHY_TEST_GATE_CODE"])
        try await client.signIn(attempt) { start, scheme in
            #expect(start.path == "/_gate/app")
            return URL(string: "\(scheme)://signed-in?code=\(code)")!
        }
        #expect(try await client.state().repos.isEmpty == false)
        // A POST needs the origin at the gate and the header at the panel.
        await #expect(throws: PanelFailure.refused(status: 400, message: "Nothing changed")) {
            let config = try #require(try await client.config(repo: "acme/payments").config)
            _ = try await client.propose(repo: "acme/payments", config: config, summary: "")
        }
        await client.signOut()
        await #expect(throws: PanelFailure.signInNeeded) { try await client.state() }
    }
}
