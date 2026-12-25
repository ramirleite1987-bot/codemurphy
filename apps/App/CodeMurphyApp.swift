import CodeMurphyKit
import SwiftUI

#if os(macOS)
@main
struct CodeMurphyApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        Window("CodeMurphy", id: "main") {
            RootView()
                .environment(delegate.store)
                .environment(delegate.router)
                .tint(Theme.accent)
                .frame(minWidth: 900, minHeight: 560)
        }
        .defaultSize(width: 1230, height: 820)
        .commands {
            CommandGroup(after: .toolbar) {
                Button("Atualizar") { Task { await delegate.store.refresh() } }
                    .keyboardShortcut("r")
            }
        }

        MenuBarExtra {
            MenuBarView()
                .environment(delegate.store)
                .environment(delegate.router)
                .tint(Theme.accent)
        } label: {
            MenuBarLabel(store: delegate.store, router: delegate.router)
        }
        .menuBarExtraStyle(.window)

        Settings {
            SettingsView()
                .environment(delegate.store)
                .tint(Theme.accent)
                .frame(width: 480)
        }
    }
}
#else
@main
struct CodeMurphyApp: App {
    @State private var store = PanelStore()
    @State private var router = Router()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(store)
                .environment(router)
                .tint(Theme.accent)
                .task { await start(store, router) }
        }
        .onChange(of: phase) { _, phase in
            guard phase == .active, let updated = store.updatedAt, !store.isDemo, updated.timeIntervalSinceNow < -60 else { return }
            Task { await store.refresh() }
        }
    }
}
#endif

/// `-demo YES` opens the sample data and `-screen errors -first YES` a given screen, for screenshots and UI checks.
@MainActor
func start(_ store: PanelStore, _ router: Router) async {
    let defaults = UserDefaults.standard
    if defaults.bool(forKey: "demo") { await store.startDemo() } else { await store.refresh() }
    guard let screen = defaults.string(forKey: "screen").flatMap(Screen.init) else { return }
    router.screen = screen
    guard defaults.bool(forKey: "first") else { return }
    if screen == .errors, let error = store.errors.first { router.open(error) }
    if screen == .runs, let run = store.runs.first(where: { $0.review?.findings ?? 0 > 0 }) { router.open(run) }
}

/// Connection first; the sections need a panel.
struct RootView: View {
    @Environment(PanelStore.self) private var store

    var body: some View {
        if store.isConnected {
            MainView()
        } else {
            ConnectView()
        }
    }
}
