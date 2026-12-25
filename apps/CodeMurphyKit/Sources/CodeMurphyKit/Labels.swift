import Foundation

/// Portuguese texts for the values of the API, the same the web panel shows.
public enum Labels {
    public static let locale = Locale(identifier: "pt_BR")

    private static let publications = [
        "APPROVE": "Aprovado", "REQUEST_CHANGES": "Alterações solicitadas", "posted": "Publicada",
        "already-posted": "Já publicada", "withheld": "Suspensa", "skipped": "Ignorada", "failed": "Falhou",
        "none": "Sem publicação",
    ]
    private static let severities = ["low": "Baixa", "medium": "Média", "high": "Alta", "critical": "Crítica"]
    private static let verdicts = ["correct": "Correto", "partial": "Parcial", "wrong": "Errado", "unverifiable": "Não verificável"]
    private static let providers = ["openai-compatible": "OpenAI", "anthropic": "Anthropic", "openrouter": "OpenRouter",
                                    "cline": "Cline", "opencode-go": "OpenCode Go"]

    public static func severity(_ value: String?) -> String? { value.map { severities[$0] ?? $0 } }
    public static func verdict(_ value: String?) -> String { value.flatMap { verdicts[$0] } ?? "Sem avaliação" }
    public static func provider(_ value: String) -> String { providers[value] ?? value }

    public static func severityFit(_ value: String?) -> String? {
        ["too_high": "severidade alta demais", "too_low": "severidade baixa demais"][value ?? ""]
    }

    public static func origin(_ value: String) -> String {
        ["report": "relatório da execução", "comments": "comentários do PR", "text": "texto colado"][value] ?? value
    }

    public static func duration(_ seconds: Double?) -> String {
        guard let seconds, seconds.isFinite else { return "—" }
        let total = Int(seconds.rounded())
        return total < 60 ? "\(total) s" : total % 60 == 0 ? "\(total / 60) min" : "\(total / 60) min \(total % 60) s"
    }

    public static func usd(_ value: Double?) -> String {
        guard let value else { return "—" }
        return "US$ " + value.formatted(.number.locale(locale).precision(.fractionLength(2...(value < 0.01 && value > 0 ? 4 : 2))))
    }

    public static func number(_ value: Double?) -> String {
        guard let value else { return "—" }
        return value.formatted(.number.locale(locale).precision(.fractionLength(0)))
    }

    public static func count(_ value: Int, _ one: String, _ many: String) -> String { "\(value) \(value == 1 ? one : many)" }

    /// `22/12, 16:05`, or `22/12 às 16:05` inside a sentence.
    public static func when(_ date: Date?, separator: String = ", ", timeZone: TimeZone = .current) -> String {
        guard let date else { return "—" }
        return day(date, timeZone: timeZone) + separator + format(date, "HH:mm", timeZone)
    }

    public static func day(_ date: Date?, timeZone: TimeZone = .current) -> String {
        guard let date else { return "—" }
        return format(date, "dd/MM", timeZone)
    }

    private static func format(_ date: Date, _ pattern: String, _ timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = timeZone
        formatter.dateFormat = pattern
        return formatter.string(from: date)
    }

    static func publication(_ value: String) -> String { publications[value] ?? value }
}

extension Run {
    /// `#119 Paginar o extrato`, or the branch when the run has no pull request.
    public var name: String {
        let text = title ?? branch ?? "Execução"
        return pr.map { "#\($0) \(text)" } ?? text
    }

    /// What the review decided, or how the run ended when it published nothing.
    public var result: String {
        switch state {
        case .failed: return "Falhou"
        case .running: return "Em andamento"
        case .skipped: return "Pulada"
        case .cancelled: return "Cancelada"
        case .ok:
            guard let publication = review?.publication, publication != "none" else { return "Concluída" }
            return Labels.publication(publication)
        }
    }

    public var findingsText: String? {
        review?.findings.map { Labels.count(Int($0), "achado", "achados") }
    }

    public func matches(_ search: String) -> Bool {
        let words = search.trimmingCharacters(in: .whitespaces)
        guard !words.isEmpty else { return true }
        return "\(name) \(branch ?? "") \(repo) \(review?.model ?? "")"
            .range(of: words, options: [.caseInsensitive, .diacriticInsensitive]) != nil
    }
}

extension AffectedRun {
    public var name: String { pr.map { "PR #\($0)" } ?? id.map { "Execução \($0)" } ?? "Execução" }
}

extension Finding {
    public var location: String? { Labels.location(path, line) }
}

extension Labels {
    public static func location(_ path: String?, _ line: Int?) -> String? {
        guard let path, !path.isEmpty else { return nil }
        return line.map { "\(path):\($0)" } ?? path
    }
}
