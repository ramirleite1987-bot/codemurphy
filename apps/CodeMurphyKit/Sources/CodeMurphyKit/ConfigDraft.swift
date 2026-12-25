import Foundation

/// The fields of `.codemurphy.json` the apps edit. Everything else in the file is kept as it is.
public struct ConfigDraft: Equatable, Sendable {
    public struct Model: Identifiable, Equatable, Sendable {
        public let index: Int
        public var id: Int { index }
        public let name: String
        public let provider: String
        public let keyName: String?
        public var model: String
        /// Empty means the provider's default.
        public var reasoning: String
        public var maxTokens: Int?
    }

    public static let reasoningLevels = ["", "none", "minimal", "low", "medium", "high"]
    public static let severityLevels = ["low", "medium", "high", "critical"]

    public let original: JSONValue
    public var models: [Model]
    public var primary: String
    /// ID of the model that checks the findings; empty for none.
    public var verifier: String
    /// Empty and nil mean the field is not in the file, so CodeMurphy uses its default.
    public var minSeverity: String
    public var maxComments: Int?

    public init(_ config: JSONValue) {
        original = config
        models = (config["models"]?.array ?? []).enumerated().map { index, entry in
            Model(index: index, name: entry["id"]?.string ?? "", provider: entry["provider"]?.string ?? "openai-compatible",
                  keyName: entry["api_key_env"]?.string, model: entry["model"]?.string ?? "",
                  reasoning: entry["reasoning_effort"]?.string ?? "", maxTokens: entry["max_output_tokens"]?.int)
        }
        primary = config["primary"]?.string ?? ""
        let review = config["review"]
        verifier = review?["verify_with"]?.string ?? ""
        minSeverity = review?["min_severity"]?.string ?? ""
        maxComments = review?["max_comments"]?.int
    }

    public var changed: Bool { config != original }

    public var config: JSONValue {
        var result = original
        let before = ConfigDraft(original)
        if models != before.models, var entries = original["models"]?.array {
            for (old, new) in zip(before.models, models) where old != new && entries.indices.contains(new.index) {
                if old.model != new.model {
                    entries[new.index]["model"] = .string(new.model.trimmingCharacters(in: .whitespacesAndNewlines))
                }
                if old.reasoning != new.reasoning {
                    entries[new.index]["reasoning_effort"] = new.reasoning.isEmpty ? nil : .string(new.reasoning)
                }
                if old.maxTokens != new.maxTokens {
                    entries[new.index]["max_output_tokens"] = new.maxTokens.map { .number(String($0)) }
                }
            }
            result["models"] = .array(entries)
        }
        if primary != before.primary { result["primary"] = .string(primary) }
        var review = original["review"] ?? .object([])
        if verifier != before.verifier { review["verify_with"] = verifier.isEmpty ? nil : .string(verifier) }
        if minSeverity != before.minSeverity { review["min_severity"] = minSeverity.isEmpty ? nil : .string(minSeverity) }
        if maxComments != before.maxComments { review["max_comments"] = maxComments.map { .number(String($0)) } }
        if review != original["review"] ?? .object([]) { result["review"] = review }
        return result
    }
}
