#if os(iOS)
import CodeMurphyKit
import SwiftUI

struct MainView: View {
    @Environment(PanelStore.self) private var store
    @Environment(Router.self) private var router
    @State private var showingSettings = false

    var body: some View {
        @Bindable var router = router
        TabView(selection: $router.screen) {
            Tab(Screen.overview.title, systemImage: Screen.overview.symbol, value: Screen.overview) {
                NavigationStack {
                    OverviewView().toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("Ajustes", systemImage: "gearshape") { showingSettings = true }
                        }
                        filter
                    }
                }
            }
            Tab(Screen.runs.title, systemImage: Screen.runs.symbol, value: Screen.runs) {
                NavigationStack(path: $router.runsPath) { destinations(RunsView().toolbar { filter }) }
            }
            Tab(Screen.errors.title, systemImage: Screen.errors.symbol, value: Screen.errors) {
                NavigationStack(path: $router.errorsPath) { destinations(ErrorsView().toolbar { filter }) }
            }
            .badge(store.activeErrors.count)
            Tab(Screen.models.title, systemImage: Screen.models.symbol, value: Screen.models) {
                NavigationStack { ModelsView() }
            }
        }
        .sheet(isPresented: $showingSettings) {
            NavigationStack {
                SettingsView().toolbar { Button("Fechar") { showingSettings = false } }
            }
        }
    }

    private var filter: some ToolbarContent {
        ToolbarItem(placement: .topBarTrailing) { FilterMenu() }
    }

    private func destinations(_ content: some View) -> some View {
        content.navigationDestination(for: Router.Destination.self) { destination in
            switch destination {
            case .run(let run): RunDetailView(run: run)
            case .error(let error): ErrorDetailView(error: error)
            }
        }
    }
}
#endif
