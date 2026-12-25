import Foundation
import Observation

/// State shared by the screens, the menu bar and the alerts.
@MainActor
@Observable
public final class PanelStore {
    public static let periods = [7, 14, 30, 90]

    public private(set) var state: PanelState?
    public private(set) var history: RunHistory?
    public private(set) var report: ErrorReport?
    public private(set) var metrics: MetricsSummary?
    public private(set) var updatedAt: Date?
    public private(set) var isLoading = false
    /// The panel did not answer. What was loaded before stays on screen.
    public private(set) var problem: String?
    /// Runs loaded but the errors did not; they are read apart because they take much longer.
    public private(set) var reportProblem: String?
    /// The session of the passkey gate ended. Only the person can open another.
    public private(set) var needsSignIn = false
    public private(set) var isDemo = false
    public private(set) var server: URL?

    public private(set) var days: Int
    /// Filters what is shown. Everything is loaded, so that a filter never hides a new failure from the alerts.
    public private(set) var repo: String?

    /// Called with the errors that started failing since the last check.
    @ObservationIgnored public var onNewErrors: (([RunError]) -> Void)?

    /// Called when a session ends, because nothing is watched until the person signs in again.
    @ObservationIgnored public var onSessionEnd: (() -> Void)?

    /// Observed: `isConnected` decides between the connection screen and the sections.
    public private(set) var api: (any PanelAPI)?
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let connect: (URL) -> any PanelAPI
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var watch: ErrorWatch

    public init(defaults: UserDefaults = .standard, connect: @escaping (URL) -> any PanelAPI = { PanelClient(base: $0) }) {
        self.defaults = defaults
        self.connect = connect
        let saved = defaults.integer(forKey: "days")
        days = Self.periods.contains(saved) ? saved : 30
        repo = defaults.string(forKey: "repo")
        watch = ErrorWatch(known: defaults.stringArray(forKey: "knownErrors").map(Set.init))
        if let text = defaults.string(forKey: "server"), let url = try? PanelAddress.parse(text) {
            server = url
            api = connect(url)
        }
    }

    // MARK: Connection

    public var isConnected: Bool { api != nil }
    public var now: Date { isDemo ? DemoPanel.now : .now }

    /// Saves the address only after a panel answers on it. The browser opens only when a passkey gate asks for a login.
    public func connect(to text: String, browser: PanelBrowser) async throws {
        let url = try PanelAddress.parse(text)
        let candidate = connect(url)
        let answer: PanelState
        do { answer = try await candidate.state() } catch PanelFailure.signInNeeded {
            try await candidate.signIn(with: browser)
            answer = try await candidate.state()
        }
        reset()
        (server, api, state) = (url, candidate, answer)
        defaults.set(url.absoluteString, forKey: "server")
        if let repo, !answer.repos.contains(repo) { select(repo: nil) }
        await refresh()
    }

    /// Opens a new session after the last one ended.
    public func signIn(with browser: PanelBrowser) async throws {
        guard let api else { return }
        try await api.signIn(with: browser)
        await refresh()
    }

    public func startDemo() async {
        reset()
        (api, isDemo, repo) = (DemoPanel(), true, nil)
        await refresh()
    }

    public func disconnect() {
        if let api { Task { await api.signOut() } }
        reset()
        defaults.removeObject(forKey: "server")
    }

    private func reset() {
        generation += 1
        (state, history, report, metrics, updatedAt) = (nil, nil, nil, nil, nil)
        (problem, reportProblem, isLoading, isDemo, server, api) = (nil, nil, false, false, nil, nil)
        needsSignIn = false
        // Another panel has other errors: the first answer is the new starting point.
        watch = ErrorWatch()
        defaults.removeObject(forKey: "knownErrors")
    }

    // MARK: Loading

    public func select(days: Int) async {
        guard days != self.days, Self.periods.contains(days) else { return }
        self.days = days
        defaults.set(days, forKey: "days")
        await refresh()
    }

    public func select(repo: String?) {
        guard repo != self.repo else { return }
        self.repo = repo
        metrics = nil
        if !isDemo { defaults.set(repo, forKey: "repo") }
        Task { await loadMetrics(generation) }
    }

    public func refresh() async {
        guard let api else { return }
        generation += 1
        let (current, days) = (generation, days)
        isLoading = true
        defer { if current == generation { isLoading = false } }
        do {
            async let runs = api.runs(days: days)
            async let errors = Self.attempt { try await api.errors(days: days) }
            let answer = try await api.state()
            guard current == generation else { return }
            (state, needsSignIn) = (answer, false)
            async let totals: Void = loadMetrics(current)
            let loaded = try await runs
            guard current == generation else { return }
            (history, problem, updatedAt) = (loaded, nil, now)
            await totals
            switch await errors {
            case .success(let loaded):
                guard current == generation else { return }
                (report, reportProblem) = (loaded, nil)
                let fresh = watch.update(active: loaded.errors.filter(\.active), days: days)
                if !isDemo { defaults.set(watch.known.map(Array.init), forKey: "knownErrors") }
                if !fresh.isEmpty { onNewErrors?(fresh) }
            case .failure(let error):
                guard current == generation, !(error is CancellationError) else { return }
                reportProblem = error.localizedDescription
            }
        } catch {
            guard current == generation, !(error is CancellationError) else { return }
            problem = error.localizedDescription
            if case PanelFailure.signInNeeded = error, !needsSignIn {
                needsSignIn = true
                onSessionEnd?()
            }
        }
    }

    private func loadMetrics(_ current: Int) async {
        guard let api, state?.metrics == true else { metrics = nil; return }
        let chosen = repo
        let loaded = try? await api.metrics(days: days, repo: chosen)
        if current == generation, chosen == repo { metrics = loaded }
    }

    private nonisolated static func attempt<T: Sendable>(_ work: @Sendable () async throws -> T) async -> Result<T, any Error> {
        do { return .success(try await work()) } catch { return .failure(error) }
    }

    // MARK: What the screens show

    public var repos: [String] { state?.repos ?? [] }
    public var runs: [Run] { (history?.runs ?? []).filter { repo == nil || $0.repo == repo } }
    public var errors: [RunError] { (report?.errors ?? []).filter { repo == nil || $0.repo == repo } }
    public var activeErrors: [RunError] { errors.filter(\.active) }
    public var overview: Overview { Overview(runs: runs, days: days, now: now) }

    /// The menu bar warns about every repository, whatever the window is filtering.
    public var allActiveErrors: [RunError] { (report?.errors ?? []).filter(\.active) }

    /// Why part of the history may be missing.
    public var notes: [String] {
        guard let history else { return [] }
        var notes: [String] = []
        let sources = history.sources.filter { repo == nil || $0.repo == repo }
        let missing = sources.filter(\.missing).map(\.repo)
        if !missing.isEmpty { notes.append("Sem o workflow codemurphy.yml, ou sem acesso do token: \(missing.joined(separator: ", ")).") }
        for source in sources {
            if let error = source.error { notes.append("\(source.repo): \(error)") }
            if source.total > 100 { notes.append("\(source.repo): mostrando as 100 execuções mais recentes de \(source.total).") }
        }
        if let error = history.telemetryError { notes.append("Sem custo e achados: \(error).") }
        return notes
    }

    /// The full run behind an entry of an error, when the period still includes it.
    public func run(for affected: AffectedRun, repo: String) -> Run? {
        history?.runs.first { $0.repo == repo && $0.number == affected.id && affected.id != nil }
    }
}

/// Tells which active errors are new, once each. An error that goes away and comes back is new again.
struct ErrorWatch: Equatable {
    /// nil until the first answer, which is only the starting point.
    private(set) var known: Set<String>?
    private var days: Int?

    init(known: Set<String>? = nil) { self.known = known }

    mutating func update(active: [RunError], days: Int) -> [RunError] {
        // Another period sees other runs, so a difference would not mean that something changed.
        let comparable = self.days == nil || self.days == days
        let fresh = known.map { known in comparable ? active.filter { !known.contains($0.id) } : [] } ?? []
        known = Set(active.map(\.id))
        self.days = days
        return fresh
    }
}
