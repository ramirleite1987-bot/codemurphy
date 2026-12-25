import Foundation

/// Coding tools that can receive the fix prompt. Same links and limits as codemurphy/panel_web/assistants.js.
public enum Assistant: String, CaseIterable, Sendable, Identifiable {
    case claudeCode = "claude-code", claudeDesktop = "claude-desktop", codex, cursor, gemini, antigravity, opencode

    public enum Handoff: Equatable, Sendable {
        case link(URL, cut: Bool)
        /// The tool has no link that carries a prompt: a command to paste in the terminal.
        case command(String)
    }

    public var id: String { rawValue }

    public var name: String {
        switch self {
        case .claudeCode: "Claude Code"
        case .claudeDesktop: "Claude Desktop"
        case .codex: "Codex"
        case .cursor: "Cursor"
        case .gemini: "Gemini CLI"
        case .antigravity: "Antigravity CLI"
        case .opencode: "OpenCode"
        }
    }

    public var usesTerminal: Bool { [.gemini, .antigravity, .opencode].contains(self) }

    /// `base` is the folder that holds the clones, for the tools that need a path.
    public func open(_ prompt: String, repo: String, base: String = "") -> Handoff {
        let folder = Self.projectFolder(base, repo)
        let command: String
        switch self {
        case .claudeCode:
            return link("claude-cli://open", limit: 5000, prompt) { [("repo", repo), ("q", $0)] }
        case .claudeDesktop:
            return link("claude://code/new", limit: 14000, prompt) { [("q", $0)] + (folder.map { [("folder", $0)] } ?? []) }
        case .codex:
            return link("codex://new", limit: 8000, prompt) { [("prompt", $0), ("originUrl", "https://github.com/\(repo).git")] }
        case .cursor:
            return link("cursor://anysphere.cursor-deeplink/prompt", limit: 8000, urlLimit: 10000, prompt) { [("text", $0)] }
        case .gemini: command = "gemini -i "
        case .antigravity: command = "agy -i "
        case .opencode: command = "opencode --prompt "
        }
        return .command((folder.map { "cd \(Self.shellQuote($0)) && " } ?? "") + command + Self.shellQuote(prompt))
    }

    private func link(_ target: String, limit: Int, urlLimit: Int = .max, _ prompt: String,
                      _ items: (String) -> [(String, String)]) -> Handoff {
        var text = Self.prefix(prompt, units: limit)
        while true {
            let query = items(text).map { "\($0.0)=\(Self.encode($0.1))" }.joined(separator: "&")
            let href = "\(target)?\(query)"
            if href.utf8.count <= urlLimit || text.isEmpty {
                return .link(URL(string: href)!, cut: text != prompt)
            }
            text = String(text.prefix(text.count * 9 / 10))
        }
    }

    /// The limits count UTF-16 units, as JavaScript does.
    private static func prefix(_ text: String, units: Int) -> String {
        guard text.utf16.count > units else { return text }
        var result = "", used = 0
        for character in text {
            used += character.utf16.count
            if used > units { break }
            result.append(character)
        }
        return result
    }

    private static let unreserved = CharacterSet(charactersIn:
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.!~*'()")

    private static func encode(_ text: String) -> String { text.addingPercentEncoding(withAllowedCharacters: unreserved) ?? "" }

    /// Control characters could end the quoting or run a line when pasted; line breaks are safe inside quotes.
    static func shellQuote(_ text: String) -> String {
        var clean = ""
        for scalar in text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n").unicodeScalars {
            let control = scalar != "\n" && (scalar.value < 0x20 || (0x7F...0x9F).contains(scalar.value))
            clean.unicodeScalars.append(control ? " " : scalar)
        }
        return "'" + clean.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    static func projectFolder(_ base: String, _ repo: String) -> String? {
        var base = base.trimmingCharacters(in: .whitespacesAndNewlines)
        while base.hasSuffix("/") { base.removeLast() }
        guard base.hasPrefix("/"), let name = repo.split(separator: "/").last else { return nil }
        return "\(base)/\(name)"
    }
}
