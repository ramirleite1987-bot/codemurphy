import CodeMurphyKit
import SwiftUI

struct ErrorsView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        layout.navigationTitle("Erros")
    }

    #if os(macOS)
    private var layout: some View {
        HStack(spacing: 0) {
            List(selection: Binding(get: { router.error?.id }, set: { id in router.error = store.errors.first { $0.id == id } })) {
                sections { ErrorRow(error: $0).tag($0.id) }
            }
            .overlay { if store.errors.isEmpty { empty } }
            .frame(width: 360)
            Divider()
            Group {
                if let error = router.error {
                    // After a refresh the same error can have a new count and prompt.
                    ErrorDetailView(error: store.errors.first { $0.id == error.id } ?? error).id(error.id)
                } else {
                    ContentUnavailableView("Escolha um erro", systemImage: "exclamationmark.triangle")
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
    #else
    private var layout: some View {
        List {
            sections { error in NavigationLink(value: Router.Destination.error(error)) { ErrorRow(error: error) } }
        }
        .overlay { if store.errors.isEmpty { empty } }
        .refreshesPanel(store)
    }
    #endif

    @ViewBuilder private func sections<Row: View>(@ViewBuilder row: @escaping (RunError) -> Row) -> some View {
        let past = store.errors.filter { !$0.active }
        if !store.activeErrors.isEmpty {
            Section("Falhou na última execução") { ForEach(store.activeErrors) { row($0) } }
        }
        if !past.isEmpty {
            Section {
                ForEach(past) { row($0) }
            } header: {
                Text("Não voltou na última execução")
            } footer: {
                if let report = store.report, report.finished > report.inspected {
                    Text("O painel leu \(report.inspected) das \(report.finished) execuções concluídas no período.")
                }
            }
        }
    }

    private var empty: some View {
        EmptyState(title: "Nenhum erro no período", symbol: "checkmark.circle",
                   problem: store.report == nil ? store.reportProblem ?? store.problem : nil,
                   loading: store.report == nil && store.isLoading)
    }
}

struct ErrorRow: View {
    let error: RunError

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(error.title).fontWeight(.medium)
            HStack {
                Text(error.repo).lineLimit(1)
                Spacer()
                Text(Labels.when(error.last)).monospacedDigit()
            }
            .foregroundStyle(.secondary)
            Text(Labels.count(error.count, "vez", "vezes")).foregroundStyle(.secondary)
        }
        .font(.rowDetail)
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
    }
}

struct ErrorDetailView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router
    @AppStorage("tool") private var tool = Assistant.claudeCode
    @AppStorage("folder") private var folder = ""
    let error: RunError
    @State private var showingPrompt = false
    @State private var note: String?

    private var subtitle: String {
        "\(error.repo), \(Labels.count(error.count, "vez", "vezes")) desde \(Labels.day(error.first))"
    }

    #if os(macOS)
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(error.title).font(.title2.weight(.semibold))
                    Text(subtitle).foregroundStyle(.secondary)
                }
                Text(error.cause).font(.title3).textSelection(.enabled)
                CodeBox(text: error.message)
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Button(tool.usesTerminal ? "Copiar comando do \(tool.name)" : "Abrir no \(tool.name)") { send(to: tool) }
                            .mainButton()
                        Menu("Outras ferramentas") {
                            ForEach(Assistant.allCases.filter { $0 != tool }) { other in
                                Button(other.usesTerminal ? "Copiar comando do \(other.name)" : other.name) { send(to: other) }
                            }
                        }
                        .fixedSize()
                        Button("Copiar prompt") {
                            copyToPasteboard(error.prompt)
                            note = "Prompt copiado."
                        }
                    }
                    .controlSize(.large)
                    if let note { Text(note).foregroundStyle(.secondary) }
                }
                DisclosureGroup("Ver o prompt", isExpanded: $showingPrompt) { CodeBox(text: error.prompt).padding(.top, 8) }
                VStack(alignment: .leading, spacing: 8) {
                    Text("Execuções afetadas").font(.headline)
                    ForEach(error.runs, id: \.self) { affected in
                        Divider()
                        affectedRow(affected)
                    }
                }
            }
            .padding(32)
            .frame(maxWidth: 820, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
    }

    @ViewBuilder private func affectedRow(_ affected: AffectedRun) -> some View {
        if let run = store.run(for: affected, repo: error.repo) {
            Button { router.open(run) } label: { affectedLabel(affected, run).contentShape(.rect) }.buttonStyle(.plain)
        } else if let url = affected.url {
            Link(destination: url) { affectedLabel(affected, nil) }
        } else {
            affectedLabel(affected, nil)
        }
    }

    private func send(to tool: Assistant) {
        switch tool.open(error.prompt, repo: error.repo, base: folder) {
        case .command(let command):
            copyToPasteboard(command)
            note = "Comando copiado. Cole no terminal\(folder.isEmpty ? ", dentro da pasta do repositório." : ".")"
        case .link(let url, let cut):
            if NSWorkspace.shared.open(url) {
                note = cut ? "O prompt foi encurtado para caber no link." : nil
            } else {
                copyToPasteboard(error.prompt)
                note = "Não consegui abrir o \(tool.name) neste Mac. Copiei o prompt."
            }
        }
    }
    #else
    var body: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: 12) {
                    Text(error.cause)
                    CodeBox(text: error.message)
                }
                .padding(.vertical, 6)
            } header: {
                VStack(alignment: .leading, spacing: 4) {
                    Text(error.title).font(.title2.bold()).foregroundStyle(Color.primary)
                    Text(subtitle).font(.subheadline)
                }
                .textCase(nil)
                .padding(.bottom, 12)
                .listRowInsets(EdgeInsets(top: 0, leading: 4, bottom: 0, trailing: 4))
            }
            Section {
                VStack(spacing: 10) {
                    ShareLink(item: error.prompt) {
                        Text("Compartilhar prompt de correção").frame(maxWidth: .infinity)
                    }
                    .mainButton()
                    Button { showingPrompt = true } label: { Text("Ver o prompt").frame(maxWidth: .infinity) }
                        .buttonStyle(.bordered)
                        .buttonBorderShape(.capsule)
                        .controlSize(.large)
                }
                .listRowInsets(EdgeInsets())
                .listRowBackground(Color.clear)
            }
            Section("Execuções afetadas") {
                ForEach(error.runs, id: \.self) { affected in
                    if let run = store.run(for: affected, repo: error.repo) {
                        NavigationLink(value: Router.Destination.run(run)) { affectedLabel(affected, run) }
                    } else if let url = affected.url {
                        Link(destination: url) { affectedLabel(affected, nil) }
                    } else {
                        affectedLabel(affected, nil)
                    }
                }
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $showingPrompt) {
            NavigationStack {
                ScrollView {
                    Text(error.prompt).font(.footnote.monospaced()).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading).padding()
                }
                .navigationTitle("Prompt")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) { Button("Fechar") { showingPrompt = false } }
                    ToolbarItem(placement: .topBarTrailing) {
                        Button(note ?? "Copiar") {
                            copyToPasteboard(error.prompt)
                            note = "Copiado"
                        }
                    }
                }
            }
        }
    }
    #endif

    private func affectedLabel(_ affected: AffectedRun, _ run: Run?) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(run?.name ?? affected.name).lineLimit(1)
            Text(Labels.when(affected.at)).font(.rowDetail).foregroundStyle(.secondary).monospacedDigit()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
