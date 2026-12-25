import CodeMurphyKit
import SwiftUI
#if os(macOS)
import ServiceManagement
#endif

struct SettingsView: View {
    @Environment(PanelStore.self) private var store

    var body: some View {
        Form {
            Section("Painel") {
                if store.isDemo { Text("Você está vendo dados de exemplo.").foregroundStyle(.secondary) }
                AddressForm()
                if let version = store.state?.version, !store.isDemo { LabeledContent("Versão do painel", value: version) }
                if store.isConnected {
                    Button(store.isDemo ? "Sair dos dados de exemplo" : "Desconectar", role: .destructive) { store.disconnect() }
                }
            }
            #if os(macOS)
            ToolSettings()
            #endif
        }
        .formStyle(.grouped)
        .navigationTitle("Ajustes")
    }
}

#if os(macOS)
private struct ToolSettings: View {
    @AppStorage("tool") private var tool = Assistant.claudeCode
    @AppStorage("folder") private var folder = ""
    @State private var opensAtLogin = SMAppService.mainApp.status == .enabled
    @State private var problem: String?

    var body: some View {
        Section("Correção de erros") {
            Picker("Ferramenta", selection: $tool) { ForEach(Assistant.allCases) { Text($0.name).tag($0) } }
            TextField("Pasta dos repositórios", text: $folder, prompt: Text(verbatim: "/Users/voce/Workspace"))
        }
        Section {
            Toggle("Abrir ao iniciar o Mac", isOn: $opensAtLogin)
                .onChange(of: opensAtLogin) { _, enabled in
                    guard enabled != (SMAppService.mainApp.status == .enabled) else { return }
                    do {
                        try enabled ? SMAppService.mainApp.register() : SMAppService.mainApp.unregister()
                        problem = nil
                    } catch {
                        problem = error.localizedDescription
                        opensAtLogin = !enabled
                    }
                }
            if let problem { Text(problem).foregroundStyle(Theme.failure) }
        } footer: {
            Text("O ícone na barra de menus confere o painel a cada 5 minutos e avisa quando um erro novo aparece.")
        }
    }
}
#endif
