#if os(macOS)
import CodeMurphyKit
import SwiftUI
import UserNotifications

struct MainView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router

    private enum Item: Hashable {
        case screen(Screen)
        case repo(String)
    }

    var body: some View {
        NavigationSplitView {
            List(selection: Binding(get: { Item.screen(router.screen) }, set: select)) {
                Section {
                    ForEach(Screen.allCases) { screen in
                        Label(screen.title, systemImage: screen.symbol)
                            .badge(screen == .errors ? store.activeErrors.count : 0)
                            .tag(Item.screen(screen))
                    }
                    if let server = store.server {
                        Link(destination: server) { Label("Instalar pela web", systemImage: "arrow.up.forward.square") }
                            .buttonStyle(.plain)
                    }
                }
                Section("Repositórios") {
                    repository(nil, "Todos")
                    ForEach(store.repos, id: \.self) { repository($0, $0) }
                }
            }
            .navigationSplitViewColumnWidth(min: 190, ideal: 215)
        } detail: {
            detail
                .toolbar {
                    ToolbarItemGroup(placement: .navigation) {
                        if router.screen != .evaluate, router.screen != .models { FilterMenu() }
                    }
                    ToolbarItem(placement: .automatic) {
                        if store.isLoading {
                            ProgressView().controlSize(.small)
                        } else {
                            Button("Atualizar", systemImage: "arrow.clockwise") { Task { await store.refresh() } }
                        }
                    }
                }
        }
    }

    /// A repository filters the current section, so it is a button and not a place to go to.
    private func repository(_ repo: String?, _ name: String) -> some View {
        Button { store.select(repo: repo) } label: {
            HStack {
                Text(name).lineLimit(1)
                Spacer()
                if store.repo == repo { Image(systemName: "checkmark").foregroundStyle(Theme.accent) }
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(store.repo == repo ? .isSelected : [])
    }

    private func select(_ item: Item?) {
        if case .screen(let screen) = item { router.screen = screen }
    }

    @ViewBuilder private var detail: some View {
        switch router.screen {
        case .overview: OverviewView()
        case .runs: RunsView()
        case .errors: ErrorsView()
        case .evaluate: EvaluateView()
        case .models: ModelsView()
        }
    }
}

struct MenuBarLabel: View {
    let store: PanelStore
    let router: Router
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        HStack {
            Image("MenuBarIcon")
            if !store.allActiveErrors.isEmpty { Text("\(store.allActiveErrors.count)") }
        }
        .accessibilityLabel(store.allActiveErrors.isEmpty ? "CodeMurphy"
            : "CodeMurphy, \(Labels.count(store.allActiveErrors.count, "erro ativo", "erros ativos"))")
        // The label is always alive, so it opens the window for alerts even when no window exists.
        .onChange(of: router.windowRequests) {
            openWindow(id: "main")
            NSApp.activate()
        }
    }
}

struct MenuBarView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !store.isConnected {
                Text("Conecte o seu painel para acompanhar as revisões.")
            } else if store.needsSignIn {
                Text("O login venceu. Entre de novo para continuar recebendo avisos.")
                SignInButton()
            } else if let error = store.allActiveErrors.first {
                VStack(alignment: .leading, spacing: 2) {
                    Text(error.title).font(.headline)
                    Text("Falhou na última execução de \(error.repo).").foregroundStyle(.secondary)
                }
                Button { show { router.open(error) } } label: { Text("Corrigir").frame(maxWidth: .infinity) }
                    .mainButton()
                    .controlSize(.large)
            } else if store.report != nil {
                Label("Nenhum erro ativo", systemImage: "checkmark.circle").font(.headline)
            } else {
                Text(store.problem ?? store.reportProblem ?? "Lendo as execuções…").foregroundStyle(.secondary)
            }
            if let runs = store.history?.runs.prefix(3), !runs.isEmpty {
                Divider()
                ForEach(runs) { run in
                    Button { show { router.open(run) } } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(run.name).lineLimit(1)
                            HStack {
                                RunResult(run: run)
                                Spacer()
                                Text(Labels.when(run.at)).foregroundStyle(.secondary).monospacedDigit()
                            }
                        }
                        .contentShape(.rect)
                    }
                    .buttonStyle(.plain)
                }
            }
            Divider()
            HStack {
                Button("Abrir o CodeMurphy") { show {} }.foregroundStyle(Theme.accent)
                Spacer()
                Button("Encerrar") { NSApp.terminate(nil) }.foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
        }
        .padding(16)
        .frame(width: 336)
    }

    private func show(_ change: () -> Void) {
        change()
        dismiss()
        router.showWindow()
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let store = PanelStore()
    let router = Router()
    private let alerts = Alerts()
    private var polling: Task<Void, Never>?

    func applicationDidFinishLaunching(_ notification: Notification) {
        alerts.onOpen = { [store, router] id in
            if let error = store.report?.errors.first(where: { $0.id == id }) { router.open(error) }
            router.showWindow()
        }
        store.onNewErrors = { [alerts] errors in
            alerts.send(errors.map { ($0.id, $0.title, "Falhou na última execução de \($0.repo).") })
        }
        store.onSessionEnd = { [alerts] in
            alerts.send([("sign-in", "O login no painel venceu", "Entre de novo para continuar recebendo avisos de erros.")])
        }
        polling = Task { [store, router] in
            await start(store, router)
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(300))
                if !store.isDemo { await store.refresh() }
            }
        }
    }

    /// The menu bar keeps watching after the window is closed.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}

@MainActor
final class Alerts: NSObject, UNUserNotificationCenterDelegate {
    var onOpen: ((String) -> Void)?

    override init() {
        super.init()
        UNUserNotificationCenter.current().delegate = self
    }

    /// Asks for permission the first time there is something to say.
    func send(_ alerts: [(id: String, title: String, body: String)]) {
        let center = UNUserNotificationCenter.current()
        Task {
            guard (try? await center.requestAuthorization(options: [.alert, .sound])) == true else { return }
            for alert in alerts {
                let content = UNMutableNotificationContent()
                content.title = alert.title
                content.body = alert.body
                content.sound = .default
                try? await center.add(UNNotificationRequest(identifier: alert.id, content: content, trigger: nil))
            }
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let id = response.notification.request.identifier
        await MainActor.run { onOpen?(id) }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }
}
#endif
