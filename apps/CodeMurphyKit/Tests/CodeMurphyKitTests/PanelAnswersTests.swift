import Foundation
import Testing
@testable import CodeMurphyKit

/// The files in Demo/ are written by the real panel code, so decoding them checks the contract.
struct PanelAnswersTests {
    let panel = DemoPanel()

    @Test func historyAndLabels() async throws {
        let runs = try await panel.runs(days: 30).runs
        #expect(runs.count == 23)
        #expect(runs.prefix(3).map(\.name) == ["#120 Trocar o cliente de cobrança", "#88 Filtrar pedidos por status",
                                               "#119 Paginar o extrato de transações"])
        #expect(runs.prefix(3).map(\.result) == ["Falhou", "Aprovado", "Alterações solicitadas"])
        #expect(runs[2].findingsText == "3 achados")
        #expect(runs[0].findingsText == nil)
        #expect(Labels.when(runs[2].at, timeZone: saoPaulo) == "22/12, 16:05")
        #expect(Set(runs.map(\.id)).count == runs.count)
    }

    @Test func errorsCarryThePrompt() async throws {
        let report = try await panel.errors(days: 30)
        #expect(report.errors.map(\.active) == [true, false, false])
        #expect(report.errors[0].title == "Chave do provedor recusada")
        #expect(report.errors[0].prompt.contains("gh run view 1000 --repo acme/payments --log-failed"))
        #expect(report.errors[0].runs.map(\.name) == ["PR #120", "PR #120"])
    }

    @Test func runDetailWithAndWithoutReport() async throws {
        let reviewed = try await panel.run(repo: "acme/payments", id: 998)
        #expect(reviewed.report?.findings.map(\.location) == ["src/statement/pagination.ts:42", "src/statement/repository.ts:88",
                                                             "src/statement/route.ts:19"])
        #expect(reviewed.report?.findings.map { Labels.severity($0.severity) } == ["Alta", "Média", "Baixa"])
        let failed = try await panel.run(repo: "acme/payments", id: 1000)
        #expect(failed.report == nil)
        #expect(failed.issues.first?.step == "Review")
    }

    @Test func metricsJudgesEvaluationAndConfig() async throws {
        let metrics = try await panel.metrics(days: 30, repo: nil)
        #expect((metrics.findings, metrics.usd) == (29, 0.23))
        let judges = try await panel.judges()
        #expect(judges.sorted.first?.judge.provider == "anthropic")
        #expect(judges.missingKey(for: "openai-mini") == "OPENAI_API_KEY")
        #expect(judges.missingKey(for: "anthropic-opus") == nil)
        let evaluation = try await panel.evaluate(.init(repo: "acme/payments", pr: 119, judge: "anthropic-opus"))
        #expect(evaluation.score == 82)
        #expect(evaluation.items.map { Labels.verdict($0.verdict) } == ["Correto", "Correto", "Parcial"])
        #expect(evaluation.missed.count == 1)
        let config = try await panel.config(repo: "acme/payments")
        #expect(config.secrets["OPENROUTER_API_KEY"] == true)
        #expect(config.secrets["ANTHROPIC_API_KEY"] == false)
    }

    @Test func toleratesWhatItDoesNotKnow() throws {
        let raw = #"{"runs":[{"id":null,"repo":"a/b","pr":null,"title":null,"branch":null,"state":"queued","at":null,"seconds":null,"url":null,"review":null}],"sources":[],"telemetry_error":null}"#
        let run = try PanelClient.decode(Data(raw.utf8)) as RunHistory
        #expect(run.runs[0].state == .skipped)
        #expect(run.runs[0].name == "Execução")
        let off = try PanelClient.decode(Data(#"{"configured": false}"#.utf8)) as MetricsSummary
        #expect(off.usd == nil)
        let unknown = #"{"repo":"a/b","branch":"main","path":"x","config":null,"error":null,"pending":[],"secrets":{"K":null}}"#
        let config = try RepoConfig(data: Data(unknown.utf8))
        #expect(config.config == nil)
        #expect(config.secrets["K"] == .some(nil))
    }
}
