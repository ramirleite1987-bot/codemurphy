import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public struct EvaluationRequest: Sendable {
    public var repo: String
    public var pr: Int
    public var run: Int?
    public var judge: String
    /// Typed for this evaluation only, when the panel has no key for the judge. Never stored.
    public var key: String?
    public var focus: String?

    public init(repo: String, pr: Int, run: Int? = nil, judge: String, key: String? = nil, focus: String? = nil) {
        (self.repo, self.pr, self.run, self.judge, self.key, self.focus) = (repo, pr, run, judge, key, focus)
    }

    var body: JSONValue {
        var target = JSONValue.object([.init("repo", .string(repo)), .init("pr", .number(String(pr)))])
        if let run { target["run"] = .number(String(run)) }
        var chosen = JSONValue.object([.init("preset", .string(judge))])
        if let key, !key.isEmpty { chosen["key"] = .string(key) }
        var body = JSONValue.object([.init("target", target), .init("judge", chosen)])
        if let focus, !focus.isEmpty { body["focus"] = .string(focus) }
        return body
    }
}

/// What the screens need from a panel; the demo answers from bundled files.
public protocol PanelAPI: Sendable {
    func state() async throws -> PanelState
    func runs(days: Int) async throws -> RunHistory
    func errors(days: Int) async throws -> ErrorReport
    func metrics(days: Int, repo: String?) async throws -> MetricsSummary
    func run(repo: String, id: Int) async throws -> RunDetail
    func judges() async throws -> JudgeOptions
    func evaluate(_ request: EvaluationRequest) async throws -> Evaluation
    func config(repo: String) async throws -> RepoConfig
    func propose(repo: String, config: JSONValue, summary: String) async throws -> ProposedPull
    /// Answers `PanelFailure.signInNeeded` with a new session.
    func signIn(with browser: PanelBrowser) async throws
    func signOut() async
}

extension PanelAPI {
    public func signIn(with browser: PanelBrowser) async throws {}
    public func signOut() async {}
}

public enum PanelFailure: LocalizedError, Equatable {
    case refused(status: Int, message: String)
    case unreachable(host: String)
    case timedOut
    case unexpected
    /// The passkey gate in front of the panel has no valid session for this app.
    case signInNeeded
    case gateWithoutApps
    case needsHTTPS

    public var errorDescription: String? {
        switch self {
        case .refused(421, _): "O painel não reconhece esse nome de máquina. Inclua-o em allowed_hosts ou use o IP."
        case .refused(_, let message): message
        case .unreachable(let host): "Não consegui falar com \(host). Confira se o Tailscale está ligado neste aparelho."
        case .timedOut: "O painel demorou demais para responder."
        case .unexpected: "O endereço respondeu, mas não parece ser um painel do CodeMurphy."
        case .signInNeeded: "Entre com a sua passkey para ver o painel."
        case .gateWithoutApps: "O login desse servidor ainda não aceita os apps. Atualize o portão de passkey da VPS."
        case .needsHTTPS: "Esse endereço usa https. Escreva o nome completo, como https://vps01.sua-tailnet.ts.net:6811."
        }
    }
}

public final class PanelClient: PanelAPI {
    private let base: URL
    private let session: URLSession

    public init(base: URL, configuration: URLSessionConfiguration = .default) {
        self.base = base
        // Errors took 14 s in production and an evaluation can take minutes.
        configuration.timeoutIntervalForRequest = 60
        // The session cookie of the gate outlives the app; the answers of the panel do not.
        configuration.urlCache = nil
        session = URLSession(configuration: configuration, delegate: NoRedirects(), delegateQueue: nil)
    }

    deinit { session.finishTasksAndInvalidate() }

    public func state() async throws -> PanelState { try await get("/api/state") }

    public func runs(days: Int) async throws -> RunHistory { try await get("/api/runs", ["days": "\(days)"]) }

    public func errors(days: Int) async throws -> ErrorReport { try await get("/api/errors", ["days": "\(days)"]) }

    public func metrics(days: Int, repo: String?) async throws -> MetricsSummary {
        var query = ["days": "\(days)"]
        query["repo"] = repo
        return try await get("/api/metrics", query)
    }

    public func run(repo: String, id: Int) async throws -> RunDetail {
        try await get("/api/run", ["repo": repo, "id": "\(id)"])
    }

    public func judges() async throws -> JudgeOptions { try await get("/api/evaluate/options") }

    public func evaluate(_ request: EvaluationRequest) async throws -> Evaluation {
        try Self.decode(try await post("/api/evaluate", request.body, timeout: 900))
    }

    public func config(repo: String) async throws -> RepoConfig {
        let data = try await send(request("/api/config", ["repo": repo]))
        guard let config = try? RepoConfig(data: data) else { throw PanelFailure.unexpected }
        return config
    }

    public func propose(repo: String, config: JSONValue, summary: String) async throws -> ProposedPull {
        let body = JSONValue.object([.init("repo", .string(repo)), .init("config", config), .init("summary", .string(summary))])
        return try Self.decode(try await post("/api/propose", body, timeout: 120))
    }

    // MARK: Passkey gate

    public func signIn(with browser: PanelBrowser) async throws { try await signIn(GateSignIn(), with: browser) }

    func signIn(_ attempt: GateSignIn, with browser: PanelBrowser) async throws {
        // An older gate would show its error inside the browser, where the app cannot explain it.
        do { _ = try await send(request("/_gate/app", [:])) } catch PanelFailure.refused(status: 404, _) {
            throw PanelFailure.gateWithoutApps
        }
        let callback = try await browser(attempt.page(at: base), GateSignIn.scheme)
        let body = JSONValue.object([.init("code", .string(try GateSignIn.code(in: callback))),
                                     .init("verifier", .string(attempt.verifier))])
        // The answer sets the session cookie, which the URL session keeps.
        _ = try await post("/_gate/app/session", body, timeout: 30)
    }

    public func signOut() async {
        let storage = session.configuration.httpCookieStorage
        guard let cookies = storage?.cookies(for: base), !cookies.isEmpty else { return }
        _ = try? await post("/_gate/logout", .object([]), timeout: 10)
        cookies.forEach { storage?.deleteCookie($0) }
    }

    // MARK: HTTP

    private func get<T: Decodable>(_ path: String, _ query: [String: String] = [:]) async throws -> T {
        try Self.decode(try await send(request(path, query)))
    }

    private func post(_ path: String, _ body: JSONValue, timeout: TimeInterval) async throws -> Data {
        var request = request(path, [:])
        request.httpMethod = "POST"
        request.timeoutInterval = timeout
        request.httpBody = body.serialized()
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        // The panel refuses a POST without its own header (CSRF).
        request.setValue("1", forHTTPHeaderField: "X-CodeMurphy-Panel")
        // The gate refuses one without the origin of the panel.
        request.setValue(origin, forHTTPHeaderField: "Origin")
        return try await send(request)
    }

    var origin: String {
        var parts = URLComponents(url: base, resolvingAgainstBaseURL: false)!
        if parts.port == (parts.scheme == "https" ? 443 : 80) { parts.port = nil }
        return parts.string!
    }

    func request(_ path: String, _ query: [String: String]) -> URLRequest {
        var parts = URLComponents(url: base, resolvingAgainstBaseURL: false)!
        parts.path = path
        if !query.isEmpty {
            parts.queryItems = query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) }
        }
        var request = URLRequest(url: parts.url!)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        return request
    }

    private func send(_ request: URLRequest) async throws -> Data {
        let (data, response): (Data, URLResponse)
        do {
            (data, response) = try await session.data(for: request)
        } catch let error as URLError {
            switch error.code {
            case .cancelled: throw CancellationError()
            case .timedOut: throw PanelFailure.timedOut
            default: throw PanelFailure.unreachable(host: base.host ?? "o painel")
            }
        }
        guard let response = response as? HTTPURLResponse else { throw PanelFailure.unexpected }
        let status = response.statusCode
        guard status == 200 else {
            if status == 401, response.value(forHTTPHeaderField: "Server")?.hasPrefix("vps-passkey-gate") == true {
                throw PanelFailure.signInNeeded
            }
            // What Tailscale answers to plain HTTP on an HTTPS port.
            if status == 400, String(decoding: data, as: UTF8.self).contains("HTTP request to an HTTPS server") {
                throw PanelFailure.needsHTTPS
            }
            struct Refusal: Decodable { let error: String }
            guard let refusal = try? JSONDecoder().decode(Refusal.self, from: data) else { throw PanelFailure.unexpected }
            throw PanelFailure.refused(status: status, message: refusal.error)
        }
        return data
    }

    static func decode<T: Decodable>(_ data: Data) throws -> T {
        do { return try PanelJSON.decoder().decode(T.self, from: data) } catch { throw PanelFailure.unexpected }
    }

    /// The panel API never redirects, so a redirect would only take a typed key to another host.
    private final class NoRedirects: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }
}
