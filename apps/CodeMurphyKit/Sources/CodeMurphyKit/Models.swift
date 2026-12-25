import Foundation

// The answers of the panel API (codemurphy/panel.py). Only what the apps use is decoded.

public struct PanelState: Decodable, Sendable, Equatable {
    public let version: String
    public let repos: [String]
    /// Whether the panel can read PostHog, and whether it has a GitHub token.
    public let metrics: Bool
    public let github: Bool
}

public enum RunState: String, Decodable, Sendable {
    case ok, failed, running, skipped, cancelled

    public init(from decoder: Decoder) throws {
        // A state this version does not know must not hide the whole history.
        self = RunState(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .skipped
    }
}

public struct Review: Decodable, Sendable, Hashable {
    public let model: String?
    public let seconds: Double?
    public let usd: Double?
    public let findings: Double?
    public let publication: String?
}

public struct Run: Decodable, Sendable, Hashable, Identifiable {
    public let number: Int?
    public let repo: String
    public let pr: Int?
    public let title: String?
    public let branch: String?
    public let state: RunState
    public let at: Date?
    public let seconds: Double?
    public let url: URL?
    public let review: Review?

    /// Telemetry can bring a run without a GitHub id, so the number alone does not identify it.
    public var id: String { "\(repo)#\(number.map(String.init) ?? "-")#\(at?.timeIntervalSince1970 ?? 0)" }

    enum CodingKeys: String, CodingKey {
        case number = "id"
        case repo, pr, title, branch, state, at, seconds, url, review
    }
}

public struct Source: Decodable, Sendable, Equatable {
    public let repo: String
    public let missing: Bool
    public let error: String?
    public let total: Int
}

public struct RunHistory: Decodable, Sendable {
    public let runs: [Run]
    public let sources: [Source]
    public let telemetryError: String?

    enum CodingKeys: String, CodingKey {
        case runs, sources
        case telemetryError = "telemetry_error"
    }
}

public struct AffectedRun: Decodable, Sendable, Hashable {
    public let id: Int?
    public let pr: Int?
    public let at: Date?
    public let url: URL?
}

public struct RunError: Decodable, Sendable, Hashable, Identifiable {
    public let id: String
    public let repo: String
    public let title: String
    public let cause: String
    public let message: String
    public let prompt: String
    /// Seen in the latest finished run of the repository.
    public let active: Bool
    public let count: Int
    public let first: Date?
    public let last: Date?
    public let runs: [AffectedRun]
}

public struct ErrorReport: Decodable, Sendable {
    public let errors: [RunError]
    public let inspected: Int
    public let finished: Int
    public let telemetryError: String?

    enum CodingKeys: String, CodingKey {
        case errors, inspected, finished
        case telemetryError = "telemetry_error"
    }
}

public struct Finding: Decodable, Sendable, Hashable, Identifiable {
    public let id: String
    public let title: String
    public let severity: String?
    public let path: String?
    public let line: Int?
    public let text: String
}

public struct RunDetail: Decodable, Sendable {
    public struct Issue: Decodable, Sendable, Hashable {
        public let job: String?
        public let step: String?
        public let message: String
    }

    public struct Report: Decodable, Sendable {
        public let skipped: String?
        public let findings: [Finding]
        public let total: Int
    }

    public let issues: [Issue]
    /// Missing when the run kept no report or the artifact expired (7 days by default).
    public let report: Report?
}

/// The totals PostHog has for the period.
public struct MetricsSummary: Decodable, Sendable, Equatable {
    public let findings: Double?
    public let usd: Double?

    private struct Table: Decodable {
        let columns: [String]
        let rows: [[Double?]]
    }

    private enum CodingKeys: String, CodingKey { case configured, summary }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let table = try values.decode(Bool.self, forKey: .configured) ? values.decodeIfPresent(Table.self, forKey: .summary) : nil
        func value(_ name: String) -> Double? {
            guard let table, let row = table.rows.first, let index = table.columns.firstIndex(of: name),
                  index < row.count else { return nil }
            return row[index]
        }
        findings = value("findings")
        usd = value("usd")
    }
}

public struct Judge: Decodable, Sendable, Hashable {
    public let label: String
    public let provider: String
    public let model: String
}

public struct JudgeOptions: Decodable, Sendable {
    public let judges: [String: Judge]
    /// Provider to the name of its key, and the keys the panel already has.
    public let providers: [String: String]
    public let keys: [String]

    public func missingKey(for judge: String) -> String? {
        guard let provider = judges[judge]?.provider, let name = providers[provider], !keys.contains(name) else { return nil }
        return name
    }

    /// Judges that need no key first, then by name.
    public var sorted: [(id: String, judge: Judge)] {
        judges.map { (id: $0.key, judge: $0.value) }.sorted {
            let ready = (missingKey(for: $0.id) == nil, missingKey(for: $1.id) == nil)
            return ready.0 == ready.1 ? $0.judge.label < $1.judge.label : ready.0
        }
    }
}

public struct Evaluation: Decodable, Sendable {
    public struct Item: Decodable, Sendable, Identifiable {
        public let id: String
        public let title: String
        public let path: String?
        public let line: Int?
        public let verdict: String?
        public let usefulness: Int?
        public let severityFit: String?
        public let reason: String

        enum CodingKeys: String, CodingKey {
            case id, title, path, line, verdict, usefulness, reason
            case severityFit = "severity_fit"
        }
    }

    public struct Missed: Decodable, Sendable, Hashable {
        public let path: String?
        public let line: Int?
        public let title: String
        public let reason: String
    }

    public let repo: String?
    public let pr: Int?
    public let origin: String
    public let judge: String
    public let score: Int?
    public let items: [Item]
    public let total: Int
    public let missed: [Missed]
    public let summary: String
    public let omittedFiles: Int

    enum CodingKeys: String, CodingKey {
        case repo, pr, origin, judge, score, items, total, missed, summary
        case omittedFiles = "omitted_files"
    }
}

public struct PendingPull: Decodable, Sendable, Hashable, Identifiable {
    public let number: Int
    public let title: String
    public let url: URL
    public var id: Int { number }
}

public struct ProposedPull: Decodable, Sendable, Equatable {
    public let number: Int
    public let url: URL
    public let warning: String?

    public init(number: Int, url: URL, warning: String?) {
        self.number = number
        self.url = url
        self.warning = warning
    }
}

/// The model settings of one repository. `config` is kept as ordered JSON because it goes back to the panel.
public struct RepoConfig: Sendable {
    public let repo: String
    public let branch: String
    public let path: String
    public let config: JSONValue?
    public let error: String?
    public let pending: [PendingPull]
    /// Actions secret to whether it exists; nil when the panel's token cannot tell.
    public let secrets: [String: Bool?]

    private struct Plain: Decodable {
        let repo, branch, path: String
        let error: String?
        let pending: [PendingPull]
        let secrets: [String: Bool?]
    }

    public init(data: Data) throws {
        let plain = try PanelJSON.decoder().decode(Plain.self, from: data)
        (repo, branch, path, error) = (plain.repo, plain.branch, plain.path, plain.error)
        (pending, secrets) = (plain.pending, plain.secrets)
        let raw = try JSONValue(parsing: data)["config"]
        config = raw == .null ? nil : raw
    }
}

enum PanelJSON {
    static func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return decoder
    }
}
