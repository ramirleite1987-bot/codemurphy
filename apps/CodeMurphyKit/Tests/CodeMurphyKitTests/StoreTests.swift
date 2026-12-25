import Foundation
import Observation
import Testing
@testable import CodeMurphyKit

@MainActor
struct StoreTests {
    let panel = FakePanel()

    func store(_ defaults: UserDefaults = isolatedDefaults()) -> PanelStore {
        let panel = panel
        return PanelStore(defaults: defaults, connect: { _ in panel })
    }

    @Test func savesTheAddressOnlyWhenAPanelAnswers() async throws {
        let defaults = isolatedDefaults()
        let store = store(defaults)
        panel.stateFailure = .unreachable(host: "vps01")
        await #expect(throws: PanelFailure.unreachable(host: "vps01")) { try await store.connect(to: "vps01", browser: noBrowser) }
        #expect(!store.isConnected && defaults.string(forKey: "server") == nil)
        panel.stateFailure = nil
        try await store.connect(to: "vps01:6811", browser: noBrowser)
        #expect(store.repos.count == 2)
        #expect(self.store(defaults).server?.absoluteString == "http://vps01:6811")
    }

    @Test func signsInOnlyWhenTheGateAsks() async throws {
        let store = store()
        var ended = 0
        store.onSessionEnd = { ended += 1 }
        panel.stateFailure = .signInNeeded
        await #expect(throws: CancellationError.self) {
            try await store.connect(to: "vps01") { _, _ in throw CancellationError() }
        }
        #expect(!store.isConnected)
        let browser: PanelBrowser = { start, _ in start }
        try await store.connect(to: "vps01", browser: browser)
        #expect(store.isConnected && !store.needsSignIn && panel.signIns == 1)

        // A session that ends is told once and keeps what was loaded.
        panel.stateFailure = .signInNeeded
        await store.refresh()
        await store.refresh()
        #expect(store.needsSignIn && ended == 1 && store.history != nil)
        try await store.signIn(with: browser)
        #expect(!store.needsSignIn && store.problem == nil && panel.signIns == 2)
    }

    @Test func alertsOnceForEachNewError() async throws {
        let defaults = isolatedDefaults()
        let store = store(defaults)
        var alerts: [[String]] = []
        store.onNewErrors = { alerts.append($0.map(\.id)) }
        panel.active = [runError("old")]
        try await store.connect(to: "vps01", browser: noBrowser)
        #expect(alerts.isEmpty, "the first answer is the starting point")
        panel.active.append(runError("new"))
        await store.refresh()
        await store.refresh()
        #expect(alerts == [["new"]])

        // After a restart, what happened while the app was closed is still news.
        let restarted = self.store(defaults)
        restarted.onNewErrors = { alerts.append($0.map(\.id)) }
        panel.active = [runError("old"), runError("closed")]
        await restarted.refresh()
        #expect(alerts == [["new"], ["closed"]])
    }

    @Test func aFilterDoesNotHideAFailureFromTheAlerts() async throws {
        let store = store()
        var alerts: [String] = []
        store.onNewErrors = { alerts += $0.map(\.id) }
        try await store.connect(to: "vps01", browser: noBrowser)
        store.select(repo: "acme/payments")
        panel.active = [runError("web")]
        await store.refresh()
        #expect(alerts == ["web"])
        #expect(store.activeErrors.isEmpty && store.allActiveErrors.count == 1)
    }

    @Test func anotherPeriodIsNotAnAlert() async throws {
        let store = store()
        var alerts = 0
        store.onNewErrors = { _ in alerts += 1 }
        try await store.connect(to: "vps01", browser: noBrowser)
        panel.active = [runError("older run")]
        await store.select(days: 90)
        #expect(alerts == 0)
    }

    @Test func aFailedRefreshKeepsWhatWasLoaded() async throws {
        let store = store()
        panel.history = RunHistory(runs: [makeRun(1, .ok, at: "2026-12-23T01:00:00Z")], sources: [], telemetryError: nil)
        try await store.connect(to: "vps01", browser: noBrowser)
        panel.errorsFailure = .timedOut
        await store.refresh()
        #expect(store.problem == nil && store.reportProblem != nil && store.report != nil)
        panel.runsFailure = .timedOut
        await store.refresh()
        #expect(store.problem != nil && store.runs.count == 1 && !store.isLoading)
        (panel.runsFailure, panel.errorsFailure) = (nil, nil)
        await store.refresh()
        #expect(store.problem == nil && store.reportProblem == nil)
    }

    @Test func aSlowAnswerDoesNotReplaceANewerOne() async throws {
        let store = store()
        try await store.connect(to: "vps01", browser: noBrowser)
        let panel = panel
        panel.onRuns = { days in if days == 90 { try? await Task.sleep(for: .milliseconds(200)) } }
        async let slow: Void = store.select(days: 90)
        try await Task.sleep(for: .milliseconds(50))
        await store.select(days: 7)
        let updated = store.updatedAt
        await slow
        #expect(store.days == 7 && store.updatedAt == updated && !store.isLoading)
    }

    @Test func demoUsesItsOwnDateAndLeavesNoTrace() async {
        let defaults = isolatedDefaults()
        let store = store(defaults)
        await store.startDemo()
        #expect(store.activeErrors.count == 1)
        #expect(store.overview.days.last?.failed == 1)
        #expect(store.metrics?.findings == 29)
        #expect(defaults.string(forKey: "server") == nil && defaults.stringArray(forKey: "knownErrors") == nil)
    }

    /// The first screen reads only `isConnected`, so connecting must notify whoever read it.
    @Test func connectingNotifiesWhoReadsIsConnected() async {
        let store = store()
        await confirmation { changed in
            withObservationTracking { _ = store.isConnected } onChange: { changed() }
            await store.startDemo()
        }
        #expect(store.isConnected)
    }
}
