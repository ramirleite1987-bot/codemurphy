import CodeMurphyKit
import SwiftUI

/// Lives in the router: an evaluation takes minutes and costs money, so leaving the screen must not lose it.
@MainActor
@Observable
final class EvaluationModel {
    var repo = ""
    var pr = ""
    var judge = ""
    var key = ""
    var focus = ""
    private(set) var run: Run?
    private(set) var options: JudgeOptions?
    private(set) var result: Evaluation?
    private(set) var problem: String?
    private(set) var isRunning = false

    var canStart: Bool {
        guard let number = Int(pr), number > 0, !repo.isEmpty, let options, options.judges[judge] != nil, !isRunning else { return false }
        return options.missingKey(for: judge) == nil || !key.isEmpty
    }

    func prepare(_ run: Run) {
        guard !isRunning else { return }
        (repo, pr, self.run, result, problem) = (run.repo, run.pr.map(String.init) ?? "", run, nil, nil)
    }

    func load(_ store: PanelStore) async {
        if !store.repos.contains(repo) { repo = store.repo ?? store.repos.first ?? "" }
        do {
            let loaded = try await store.api?.judges()
            options = loaded
            if loaded?.judges[judge] == nil { judge = loaded?.sorted.first?.id ?? "" }
        } catch is CancellationError {
        } catch {
            problem = error.localizedDescription
        }
    }

    func start(_ store: PanelStore) {
        guard canStart, let api = store.api, let number = Int(pr) else { return }
        // The report belongs to one run; another PR typed by hand has no run.
        let id = run.flatMap { $0.repo == repo && $0.pr == number ? $0.number : nil }
        let typed = options?.missingKey(for: judge) == nil ? nil : key
        let request = EvaluationRequest(repo: repo, pr: number, run: id, judge: judge, key: typed, focus: focus)
        (isRunning, result, problem, key) = (true, nil, nil, "")
        Task {
            defer { isRunning = false }
            do { result = try await api.evaluate(request) } catch { problem = error.localizedDescription }
        }
    }
}

struct EvaluateView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        @Bindable var model = router.evaluation
        Form {
            Section {
                Picker("Repositório", selection: $model.repo) { ForEach(store.repos, id: \.self) { Text($0).tag($0) } }
                TextField("Número do PR", text: $model.pr)
                #if os(iOS)
                    .keyboardType(.numberPad)
                #endif
                if let options = model.options {
                    Picker("Quem avalia", selection: $model.judge) {
                        ForEach(options.sorted, id: \.id) { entry in
                            Text(entry.judge.label + (options.missingKey(for: entry.id) == nil ? "" : " (pede chave)")).tag(entry.id)
                        }
                    }
                    if let name = options.missingKey(for: model.judge) { SecureField(name, text: $model.key) }
                }
                TextField("Observar principalmente (opcional)", text: $model.focus)
                Button { model.start(store) } label: {
                    Text("Avaliar")
                    #if os(iOS)
                        .frame(maxWidth: .infinity)
                    #endif
                }
                .mainButton()
                .disabled(!model.canStart)
            } footer: {
                Text("Uma IA lê o diff e os achados e diz quais estão certos. O diff vai para o provedor escolhido, e a chamada é cobrada na conta da chave.")
            }
            if model.isRunning {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("Avaliando. Pode levar alguns minutos.")
                }
            }
            if let problem = model.problem { Text(problem).foregroundStyle(Theme.failure) }
            if let result = model.result { EvaluationResult(result: result) }
        }
        .formStyle(.grouped)
        .navigationTitle("Avaliar")
        .task { await model.load(store) }
    }
}

struct EvaluationResult: View {
    let result: Evaluation

    var body: some View {
        Section {
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline) {
                    Text(result.score.map(String.init) ?? "—").font(.system(size: 40, weight: .semibold)).monospacedDigit()
                    Text(result.score == nil ? "sem nota" : "de 100").foregroundStyle(.secondary)
                }
                Text(result.summary)
                Text("\(result.judge), a partir do \(Labels.origin(result.origin))").font(.footnote).foregroundStyle(.secondary)
                if result.omittedFiles > 0 {
                    Text("\(Labels.count(result.omittedFiles, "arquivo ficou", "arquivos ficaram")) fora do diff enviado.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
            }
            .padding(.vertical, 6)
        }
        if !result.items.isEmpty {
            Section("Achados") {
                ForEach(result.items) { item in
                    FindingRow(title: item.title, trailing: Labels.verdict(item.verdict),
                               location: Labels.location(item.path, item.line), text: reason(item))
                }
            }
        }
        if !result.missed.isEmpty {
            Section("Pode ter faltado") {
                ForEach(result.missed, id: \.self) {
                    FindingRow(title: $0.title, location: Labels.location($0.path, $0.line), text: $0.reason)
                }
            }
        }
    }

    private func reason(_ item: Evaluation.Item) -> String {
        let marks = [item.usefulness.map { "Utilidade \($0) de 5" }, Labels.severityFit(item.severityFit)].compactMap { $0 }
        return marks.isEmpty ? item.reason : "\(item.reason)\n\(marks.joined(separator: ", "))."
    }
}
