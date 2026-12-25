import CodeMurphyKit
import SwiftUI

struct RunsView: View {
    enum Filter: String, CaseIterable {
        case all = "Todas", failed = "Falhas", ok = "Concluídas", other = "Outras"

        func includes(_ run: Run) -> Bool {
            switch self {
            case .all: true
            case .failed: run.state == .failed
            case .ok: run.state == .ok
            case .other: run.state != .failed && run.state != .ok
            }
        }
    }

    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router
    @State private var search = ""
    @State private var filter = Filter.all

    private var shown: [Run] { store.runs.filter { filter.includes($0) && $0.matches(search) } }

    var body: some View {
        layout.navigationTitle("Execuções")
    }

    #if os(macOS)
    private var layout: some View {
        @Bindable var router = router
        return HStack(spacing: 0) {
            VStack(spacing: 0) {
                filterPicker.labelsHidden().padding(12)
                List(shown, selection: Binding(get: { router.run?.id }, set: { id in router.run = store.runs.first { $0.id == id } })) {
                    RunRow(run: $0).tag($0.id)
                }
                .overlay { if shown.isEmpty { empty } }
            }
            .frame(width: 360)
            Divider()
            Group {
                if let run = router.run {
                    RunDetailView(run: run).id(run.id)
                } else {
                    ContentUnavailableView("Escolha uma execução", systemImage: "list.bullet")
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .searchable(text: $search, placement: .toolbar, prompt: "PR, título ou branch")
    }
    #else
    private var layout: some View {
        List {
            if !store.runs.isEmpty {
                Section { ForEach(shown) { run in NavigationLink(value: Router.Destination.run(run)) { RunRow(run: run) } } }
            }
        }
        .overlay { if shown.isEmpty { empty } }
        .searchable(text: $search, prompt: "PR, título ou branch")
        .toolbar {
            ToolbarItem(placement: .topBarLeading) {
                Menu { filterPicker } label: {
                    Image(systemName: filter == .all ? "line.3.horizontal.decrease" : "line.3.horizontal.decrease.circle.fill")
                }
                .accessibilityLabel("Resultado: \(filter.rawValue)")
            }
        }
        .refreshesPanel(store)
    }
    #endif

    private var filterPicker: some View {
        Picker("Resultado", selection: $filter) {
            ForEach(Filter.allCases, id: \.self) { Text($0.rawValue).tag($0) }
        }
        #if os(macOS)
        .pickerStyle(.segmented)
        #endif
    }

    private var empty: some View {
        EmptyState(title: store.runs.isEmpty ? "Nenhuma execução no período" : "Nada com esse filtro", symbol: "list.bullet",
                   problem: store.history == nil ? store.problem : nil, loading: store.history == nil && store.isLoading)
    }
}

struct RunDetailView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router
    @Environment(\.openURL) private var openURL
    let run: Run
    @State private var detail: RunDetail?
    @State private var problem: String?
    @State private var evaluating = false

    private var subtitle: String { "\(run.repo), \(Labels.when(run.at, separator: " às "))" }
    private var canEvaluate: Bool { run.pr != nil && run.state != .running }

    private var facts: [(String, String)] {
        var facts = [("Resultado", run.result), ("Duração", Labels.duration(run.seconds))]
        if let model = run.review?.model { facts.append(("Modelo", model)) }
        if let usd = run.review?.usd { facts.append(("Custo estimado", Labels.usd(usd))) }
        return facts
    }

    private var error: RunError? {
        guard let number = run.number else { return nil }
        return store.report?.errors.first { $0.repo == run.repo && $0.runs.contains { $0.id == number } }
    }

    var body: some View {
        layout.task(id: run.id) { await load() }
    }

    private func load() async {
        guard let id = run.number, let api = store.api else {
            problem = "Só há a telemetria desta execução."
            return
        }
        do {
            detail = try await api.run(repo: run.repo, id: id)
            problem = nil
        } catch is CancellationError {
        } catch {
            problem = error.localizedDescription
        }
    }

    #if os(macOS)
    private var layout: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                Text(run.name).font(.title2.weight(.semibold)).textSelection(.enabled)
                Text(subtitle).foregroundStyle(.secondary).padding(.top, 4)
                Divider().padding(.top, 20)
                HStack(alignment: .top) {
                    ForEach(facts, id: \.0) { fact in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(fact.0).foregroundStyle(.secondary)
                            Text(fact.1).fontWeight(.medium).monospacedDigit().textSelection(.enabled)
                        }
                        if fact.0 != facts.last?.0 { Spacer(minLength: 12) }
                    }
                }
                .padding(.vertical, 14)
                Divider().padding(.bottom, 24)
                issues
                findings
            }
            .padding(32)
            .frame(maxWidth: 820, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                if let url = run.url {
                    Button("Abrir no GitHub", systemImage: "arrow.up.forward.square") { openURL(url) }.help("Abrir no GitHub")
                }
                if canEvaluate {
                    Button("Avaliar respostas") {
                        router.evaluation.prepare(run)
                        router.screen = .evaluate
                    }
                }
            }
        }
    }

    @ViewBuilder private var issues: some View {
        if let detail, !detail.issues.isEmpty {
            Text("O que deu errado").font(.headline).padding(.bottom, 8)
            ForEach(detail.issues, id: \.self) { CodeBox(text: $0.message).padding(.bottom, 8) }
            if let error { Button("Corrigir") { router.open(error) }.mainButton().padding(.top, 4) }
            Spacer(minLength: 28)
        }
    }

    @ViewBuilder private var findings: some View {
        if let found = detail?.report?.findings, !found.isEmpty {
            Text(Labels.count(found.count, "achado", "achados")).font(.headline)
            ForEach(found) { finding in
                row(finding).padding(.vertical, 6)
                if finding.id != found.last?.id { Divider() }
            }
        } else {
            status
        }
    }
    #else
    private var layout: some View {
        List {
            Section {
                ForEach(facts, id: \.0) { fact in
                    LabeledContent(fact.0) { Text(fact.1).monospacedDigit() }
                }
            } header: {
                VStack(alignment: .leading, spacing: 4) {
                    Text(run.name).font(.title2.bold()).foregroundStyle(Color.primary)
                    Text(subtitle).font(.subheadline)
                }
                .textCase(nil)
                .padding(.bottom, 12)
                .listRowInsets(EdgeInsets(top: 0, leading: 4, bottom: 0, trailing: 4))
            }
            if let detail, !detail.issues.isEmpty {
                Section("O que deu errado") {
                    ForEach(detail.issues, id: \.self) { Text($0.message).font(.footnote.monospaced()).textSelection(.enabled) }
                    if let error { Button("Ver como corrigir") { router.open(error) } }
                }
            }
            if let found = detail?.report?.findings, !found.isEmpty {
                Section(Labels.count(found.count, "achado", "achados")) { ForEach(found) { row($0) } }
            } else {
                Section { status }
            }
            if canEvaluate {
                Section {
                    Button("Avaliar respostas") {
                        router.evaluation.prepare(run)
                        evaluating = true
                    }
                }
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if let url = run.url {
                ToolbarItem(placement: .topBarTrailing) {
                    Link(destination: url) { Image(systemName: "arrow.up.forward.square") }
                        .accessibilityLabel("Abrir no GitHub")
                }
            }
        }
        .sheet(isPresented: $evaluating) {
            NavigationStack {
                EvaluateView().toolbar { Button("Fechar") { evaluating = false } }
            }
        }
    }
    #endif

    private func row(_ finding: Finding) -> some View {
        FindingRow(title: finding.title, trailing: Labels.severity(finding.severity), location: finding.location, text: finding.text)
    }

    @ViewBuilder private var status: some View {
        Group {
            if let problem {
                Text(problem)
            } else if detail == nil {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("Lendo a execução…")
                }
            } else if let skipped = detail?.report?.skipped {
                Text("Revisão pulada: \(skipped)")
            } else if detail?.report != nil {
                Text("Nenhum achado nesta execução.")
            } else {
                Text("Sem achados para mostrar: a execução não guardou o relatório, ou ele expirou (7 dias por padrão).")
            }
        }
        .foregroundStyle(.secondary)
    }
}
