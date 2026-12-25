import Foundation
@testable import CodeMurphyKit

let saoPaulo = TimeZone(identifier: "America/Sao_Paulo")!

func isolatedDefaults() -> UserDefaults {
    let name = "codemurphy.tests.\(UUID().uuidString)"
    let defaults = UserDefaults(suiteName: name)!
    defaults.removePersistentDomain(forName: name)
    return defaults
}

func runError(_ id: String, repo: String = "acme/web", active: Bool = true) -> RunError {
    RunError(id: id, repo: repo, title: id, cause: "", message: "", prompt: "", active: active, count: 1, first: nil,
             last: nil, runs: [])
}

func makeRun(_ number: Int, _ state: RunState, at: String, seconds: Double? = nil, repo: String = "acme/web") -> Run {
    Run(number: number, repo: repo, pr: number, title: "PR", branch: nil, state: state,
        at: ISO8601DateFormatter().date(from: at), seconds: seconds, url: nil, review: nil)
}

let noBrowser: PanelBrowser = { _, _ in throw PanelFailure.unexpected }

/// A panel whose answers a test changes between refreshes.
final class FakePanel: PanelAPI, @unchecked Sendable {
    var active: [RunError] = []
    var runsFailure: PanelFailure?
    var errorsFailure: PanelFailure?
    var stateFailure: PanelFailure?
    var history = RunHistory(runs: [], sources: [], telemetryError: nil)
    var signIns = 0
    var onRuns: (@Sendable (Int) async -> Void)?

    func state() async throws -> PanelState {
        if let stateFailure { throw stateFailure }
        return PanelState(version: "1", repos: ["acme/web", "acme/payments"], metrics: false, github: true)
    }

    func signIn(with browser: PanelBrowser) async throws {
        _ = try await browser(URL(string: "https://vps01/_gate/app")!, "codemurphy")
        signIns += 1
        stateFailure = nil
    }

    func runs(days: Int) async throws -> RunHistory {
        await onRuns?(days)
        if let runsFailure { throw runsFailure }
        return history
    }

    func errors(days: Int) async throws -> ErrorReport {
        if let errorsFailure { throw errorsFailure }
        return ErrorReport(errors: active, inspected: 1, finished: 1, telemetryError: nil)
    }

    func metrics(days: Int, repo: String?) async throws -> MetricsSummary { throw PanelFailure.unexpected }
    func run(repo: String, id: Int) async throws -> RunDetail { throw PanelFailure.unexpected }
    func judges() async throws -> JudgeOptions { throw PanelFailure.unexpected }
    func evaluate(_ request: EvaluationRequest) async throws -> Evaluation { throw PanelFailure.unexpected }
    func config(repo: String) async throws -> RepoConfig { throw PanelFailure.unexpected }
    func propose(repo: String, config: JSONValue, summary: String) async throws -> ProposedPull { throw PanelFailure.unexpected }
}
