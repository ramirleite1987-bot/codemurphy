import CodeMurphyKit
import SwiftUI

enum Screen: String, CaseIterable, Identifiable {
    case overview, runs, errors, evaluate, models

    var id: String { rawValue }

    var title: String {
        switch self {
        case .overview: "Visão geral"
        case .runs: "Execuções"
        case .errors: "Erros"
        case .evaluate: "Avaliar"
        case .models: "Modelos"
        }
    }

    var symbol: String {
        switch self {
        case .overview: "chart.bar"
        case .runs: "list.bullet"
        case .errors: "exclamationmark.triangle"
        case .evaluate: "checkmark.seal"
        case .models: "slider.horizontal.3"
        }
    }
}

/// Where the person is. Errors and runs are opened from several places: overview, menu bar and alerts.
@MainActor
@Observable
final class Router {
    var screen: Screen = .overview
    /// The Mac shows the selection beside the list; the iPhone pushes it.
    var run: Run?
    var error: RunError?
    var runsPath: [Destination] = []
    var errorsPath: [Destination] = []
    /// Changes when something outside the window asks to see it.
    var windowRequests = 0
    let evaluation = EvaluationModel()

    enum Destination: Hashable {
        case run(Run)
        case error(RunError)
    }

    func open(_ error: RunError) {
        self.error = error
        errorsPath = [.error(error)]
        screen = .errors
    }

    func open(_ run: Run) {
        self.run = run
        runsPath = [.run(run)]
        screen = .runs
    }

    func showWindow() { windowRequests += 1 }
}
