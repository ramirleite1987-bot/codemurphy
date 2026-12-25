import Foundation

/// Sample data written by apps/demo/generate.py with the real panel code. Nothing leaves the device.
public struct DemoPanel: PanelAPI {
    /// The sample history ends on this day, so the screens must not use today's date with it.
    public static let now = ISO8601DateFormatter().date(from: "2026-12-23T17:05:00Z")!

    public init() {}

    static func data(_ name: String) throws -> Data {
        guard let url = Bundle.module.url(forResource: name, withExtension: "json", subdirectory: "Demo") else {
            throw PanelFailure.unexpected
        }
        return try Data(contentsOf: url)
    }

    private func answer<T: Decodable>(_ name: String) throws -> T { try PanelClient.decode(Self.data(name)) }

    public func state() async throws -> PanelState { try answer("state") }
    public func runs(days: Int) async throws -> RunHistory { try answer("runs") }
    public func errors(days: Int) async throws -> ErrorReport { try answer("errors") }
    public func metrics(days: Int, repo: String?) async throws -> MetricsSummary { try answer("metrics") }

    public func run(repo: String, id: Int) async throws -> RunDetail {
        switch id {
        case 998: return try answer("run-reviewed")
        case 1000, 997: return try answer("run-failed")
        default: return RunDetail(issues: [], report: nil)
        }
    }

    public func judges() async throws -> JudgeOptions { try answer("judges") }
    public func evaluate(_ request: EvaluationRequest) async throws -> Evaluation { try answer("evaluation") }
    public func config(repo: String) async throws -> RepoConfig { try RepoConfig(data: Self.data("config")) }

    public func propose(repo: String, config: JSONValue, summary: String) async throws -> ProposedPull {
        throw PanelFailure.refused(status: 0, message: "Estes são dados de exemplo: conecte o seu painel para abrir o PR.")
    }
}
