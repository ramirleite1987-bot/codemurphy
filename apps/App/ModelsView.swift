import CodeMurphyKit
import SwiftUI

struct ModelsView: View {
    @Environment(PanelStore.self) private var store
    @State private var repo = ""
    @State private var loaded: RepoConfig?
    @State private var draft: ConfigDraft?
    @State private var summary = ""
    @State private var problem: String?
    @State private var opened: ProposedPull?
    @State private var isSending = false

    var body: some View {
        Form {
            Section {
                Picker("Repositório", selection: $repo) { ForEach(store.repos, id: \.self) { Text($0).tag($0) } }
            }
            .disabled(isSending)
            if let loaded, loaded.repo == repo || store.isDemo {
                if !loaded.pending.isEmpty { pending(loaded.pending) }
                if let binding = Binding($draft) {
                    editor(binding, loaded)
                } else {
                    Text(loaded.error == nil ? "Este repositório ainda não tem \(loaded.path). Use a instalação pelo painel na web."
                        : "O \(loaded.path) da branch \(loaded.branch) não é um JSON válido.")
                        .foregroundStyle(.secondary)
                }
            } else if problem == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
            if let problem { Text(problem).foregroundStyle(Theme.failure) }
        }
        .formStyle(.grouped)
        .navigationTitle("Modelos")
        .onAppear { if repo.isEmpty { repo = store.repo ?? store.repos.first ?? "" } }
        .onChange(of: store.repos) { _, repos in if !repos.contains(repo) { repo = repos.first ?? "" } }
        .task(id: repo) { await load() }
    }

    private func load() async {
        guard !repo.isEmpty, let api = store.api else { return }
        (loaded, draft, problem, opened, summary) = (nil, nil, nil, nil, "")
        do {
            let config = try await api.config(repo: repo)
            (loaded, draft) = (config, config.config.map(ConfigDraft.init))
        } catch is CancellationError {
        } catch {
            problem = error.localizedDescription
        }
    }

    private func pending(_ pulls: [PendingPull]) -> some View {
        Section("PRs abertos pelo painel") {
            ForEach(pulls) { pull in Link("#\(pull.number) \(pull.title)", destination: pull.url) }
        }
    }

    @ViewBuilder private func editor(_ draft: Binding<ConfigDraft>, _ loaded: RepoConfig) -> some View {
        ForEach(draft.models) { $model in
            Section(model.name) {
                LabeledContent("Provedor", value: Labels.provider(model.provider))
                #if os(iOS)
                // A text field on the iPhone shows its title only while it is empty.
                LabeledContent("Modelo") {
                    TextField("Modelo", text: $model.model)
                        .multilineTextAlignment(.trailing)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                #else
                TextField("Modelo", text: $model.model).autocorrectionDisabled()
                #endif
                if model.provider != "anthropic" {
                    Picker("Raciocínio", selection: $model.reasoning) {
                        ForEach(ConfigDraft.reasoningLevels, id: \.self) { Text($0.isEmpty ? "Padrão" : $0).tag($0) }
                    }
                }
                NumberField(title: "Máximo de tokens de saída", value: $model.maxTokens)
                if let key = model.keyName, let exists = loaded.secrets[key] { keyStatus(key, exists) }
            }
        }
        Section("Revisão") {
            Picker("Modelo principal", selection: draft.primary) {
                ForEach(draft.wrappedValue.models) { Text($0.name).tag($0.name) }
            }
            Picker("Verificador", selection: draft.verifier) {
                Text("Nenhum").tag("")
                ForEach(draft.wrappedValue.models) { Text($0.name).tag($0.name) }
            }
            Picker("Severidade mínima", selection: draft.minSeverity) {
                if draft.wrappedValue.minSeverity.isEmpty { Text("Padrão").tag("") }
                ForEach(ConfigDraft.severityLevels, id: \.self) { Text(Labels.severity($0) ?? $0).tag($0) }
            }
            NumberField(title: "Máximo de comentários", value: draft.maxComments)
        }
        Section {
            TextField("Resumo da mudança (opcional)", text: $summary)
            Button { Task { await propose() } } label: {
                Text(isSending ? "Abrindo o PR…" : "Abrir PR com as mudanças")
                #if os(iOS)
                    .frame(maxWidth: .infinity)
                #endif
            }
            .mainButton()
            .disabled(!draft.wrappedValue.changed || isSending)
            if let opened {
                Link("PR #\(opened.number) aberto", destination: opened.url)
                if let warning = opened.warning { Text(warning).foregroundStyle(.secondary) }
            }
        } footer: {
            Text("A mudança vale depois do merge do PR na branch \(loaded.branch).")
        }
    }

    private func keyStatus(_ name: String, _ exists: Bool?) -> some View {
        LabeledContent(name) {
            switch exists {
            case true?: Text("Cadastrada")
            case false?: Text("Falta no GitHub").foregroundStyle(Theme.failure)
            case nil: Text("Não sei: falta permissão ao painel")
            }
        }
    }

    private func propose() async {
        guard let draft, let api = store.api else { return }
        (isSending, problem) = (true, nil)
        defer { isSending = false }
        do {
            let pull = try await api.propose(repo: repo, config: draft.config, summary: summary)
            await load()
            opened = pull
        } catch {
            problem = error.localizedDescription
        }
    }
}

/// A whole number that can be left empty for the default.
private struct NumberField: View {
    let title: String
    @Binding var value: Int?

    var body: some View {
        #if os(iOS)
        // LabeledContent gives half of the row to the field and cuts the title.
        HStack {
            Text(title).layoutPriority(1)
            field.keyboardType(.numberPad)
        }
        #else
        LabeledContent(title) { field }
        #endif
    }

    private var field: some View {
        TextField(title, value: $value, format: .number.grouping(.never), prompt: Text("Padrão"))
            .labelsHidden()
            .multilineTextAlignment(.trailing)
    }
}
