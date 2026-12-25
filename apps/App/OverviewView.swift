import Charts
import CodeMurphyKit
import SwiftUI

struct OverviewView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        Group {
            if store.history == nil {
                EmptyState(title: "Nenhuma execução", symbol: "chart.bar", problem: store.problem, loading: store.isLoading)
            } else {
                content
            }
        }
        .navigationTitle("Visão geral")
    }

    #if os(macOS)
    private var content: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 28) {
                StaleNotice()
                attention
                HStack(alignment: .top, spacing: 40) {
                    VStack(alignment: .leading, spacing: 24) {
                        success
                        ForEach(facts, id: \.0) { fact in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(fact.0).foregroundStyle(.secondary)
                                Text(fact.1).font(.title3.weight(.medium)).monospacedDigit()
                            }
                        }
                    }
                    .frame(width: 190, alignment: .leading)
                    RunsChart(days: overview.days).frame(height: 300)
                }
                if !store.runs.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Execuções recentes").font(.headline)
                        ForEach(store.runs.prefix(5)) { run in
                            Divider()
                            Button { router.open(run) } label: { RunRow(run: run).contentShape(.rect) }
                                .buttonStyle(.plain)
                        }
                    }
                }
                notes
            }
            .padding(32)
            .frame(maxWidth: 980, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
    }
    #else
    private var content: some View {
        List {
            if store.problem != nil { StaleNotice() }
            Section { attention }
            Section {
                VStack(alignment: .leading, spacing: 12) {
                    success
                    RunsChart(days: overview.days).frame(height: 170)
                }
                .padding(.vertical, 6)
            }
            Section {
                ForEach(facts, id: \.0) { fact in
                    LabeledContent(fact.0) { Text(fact.1).monospacedDigit() }
                }
            } footer: {
                notes
            }
        }
        .listSectionSpacing(20)
        .refreshesPanel(store)
    }
    #endif

    private var overview: Overview { store.overview }

    private var facts: [(String, String)] {
        var facts = [("Duração mediana", Labels.duration(overview.medianSeconds))]
        if let metrics = store.metrics {
            facts.append(("Achados", Labels.number(metrics.findings)))
            facts.append(("Custo estimado", Labels.usd(metrics.usd)))
        }
        return facts
    }

    private var success: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(overview.successPercent.map { "\($0)%" } ?? "—")
                .font(.system(size: 40, weight: .semibold))
                .monospacedDigit()
            Text("das execuções com sucesso").foregroundStyle(.secondary).font(.rowDetail)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var attention: some View {
        if let error = store.activeErrors.first {
            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(error.title).font(.headline)
                    Text("Falhou na última execução de \(error.repo). \(Labels.count(error.count, "vez", "vezes")) no período.")
                        .font(.rowDetail)
                        .foregroundStyle(.secondary)
                }
                Button { router.open(error) } label: {
                    Text("Corrigir")
                    #if os(iOS)
                        .frame(maxWidth: .infinity)
                    #endif
                }
                .mainButton()
                if store.activeErrors.count > 1 {
                    Button(Labels.count(store.activeErrors.count - 1, "outro erro ativo", "outros erros ativos")) { router.screen = .errors }
                        .buttonStyle(.borderless)
                }
            }
            .padding(.vertical, 6)
        } else if let problem = store.reportProblem, store.report == nil {
            Label("Não consegui ler os erros. \(problem)", systemImage: "wifi.slash").foregroundStyle(.secondary)
        } else if store.report == nil {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("Lendo os erros das execuções…").foregroundStyle(.secondary)
            }
        } else if overview.successPercent == nil {
            Text("Nenhuma execução concluída no período.").foregroundStyle(.secondary)
        } else {
            Label("A última execução de cada repositório passou.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
        }
    }

    private var notes: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(store.notes, id: \.self) { Text($0) }
            if let updated = store.updatedAt {
                Text(store.isDemo ? "Dados de exemplo." : "Atualizado em \(Labels.when(updated)).")
            }
        }
        .font(.footnote)
        .foregroundStyle(.secondary)
    }
}

struct RunsChart: View {
    let days: [Overview.Day]

    private static let series = ["Concluídas", "Falhas", "Outras"]

    private struct Bar: Identifiable {
        let date: Date
        let name: String
        let count: Int
        var id: String { "\(name)\(date.timeIntervalSince1970)" }
    }

    /// Failures on top of the stack.
    private var bars: [Bar] {
        days.flatMap { [Bar(date: $0.date, name: "Concluídas", count: $0.ok), Bar(date: $0.date, name: "Outras", count: $0.other),
                        Bar(date: $0.date, name: "Falhas", count: $0.failed)] }
    }

    private var ticks: [Date] {
        let step = max(1, (days.count - 1) / 3)
        return days.indices.filter { (days.count - 1 - $0) % step == 0 }.map { days[$0].date }
    }

    private var top: Int { max(3, days.map { $0.ok + $0.failed + $0.other }.max() ?? 0) }

    var body: some View {
        Chart(bars) { bar in
            BarMark(x: .value("Dia", bar.date, unit: .day), y: .value("Execuções", bar.count), width: .ratio(0.64))
                .foregroundStyle(by: .value("Resultado", bar.name))
        }
        .chartForegroundStyleScale(domain: Self.series, range: [Theme.barOK, Theme.barFailed, Theme.barOther])
        .chartYScale(domain: 0...top)
        // Room for the last day, whose label is dropped when it does not fit.
        .chartXScale(range: .plotDimension(endPadding: 14))
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: min(4, top + 1))) { value in
                AxisGridLine()
                if let count = value.as(Int.self) { AxisValueLabel("\(count)") }
            }
        }
        .chartXAxis {
            AxisMarks(values: ticks) { value in
                AxisValueLabel(centered: true) {
                    if let date = value.as(Date.self) { Text(Labels.day(date)) }
                }
            }
        }
        .chartLegend(position: .bottom, alignment: .leading, spacing: 12)
        .accessibilityLabel("Execuções por dia")
    }
}
