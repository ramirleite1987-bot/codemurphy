import Foundation

/// Where the panel is. Plain HTTP is accepted only where the traffic stays in a private network: the panel itself
/// has no login and its answers hold repository names, findings and error messages.
public enum PanelAddress {
    public enum Problem: LocalizedError, Equatable {
        case invalid, publicHTTP

        public var errorDescription: String? {
            switch self {
            case .invalid: "Endereço inválido. Use algo como https://vps01.sua-tailnet.ts.net:6811."
            case .publicHTTP: "Esse endereço é público. Use https, ou o nome da máquina na sua tailnet."
            }
        }
    }

    public static func parse(_ text: String) throws -> URL {
        var text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        // Tailscale serves full machine names with a certificate; a short name or an IP can only be plain HTTP.
        if !text.contains("://") {
            let host = URLComponents(string: "http://" + text)?.host?.lowercased() ?? ""
            text = (host.hasSuffix(".ts.net") ? "https://" : "http://") + text
        }
        guard let parts = URLComponents(string: text), let scheme = parts.scheme?.lowercased(),
              ["http", "https"].contains(scheme), let host = parts.host?.lowercased(), !host.isEmpty,
              parts.user == nil, parts.password == nil else { throw Problem.invalid }
        guard scheme == "https" || isPrivate(host) else { throw Problem.publicHTTP }
        var origin = URLComponents()
        (origin.scheme, origin.host, origin.port) = (scheme, host, parts.port)
        guard let url = origin.url else { throw Problem.invalid }
        return url
    }

    static func isPrivate(_ host: String) -> Bool {
        if host.contains(":") {
            let address = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
            return address == "::1" || address.hasPrefix("fd") || address.hasPrefix("fe80:")
        }
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        if labels.count == 1 || host.hasSuffix(".ts.net") || host.hasSuffix(".local") { return Int(host) == nil }
        let numbers = labels.compactMap { UInt8($0) }
        guard labels.count == 4, numbers.count == 4 else { return false }
        switch (numbers[0], numbers[1]) {
        case (10, _), (127, _), (192, 168), (172, 16...31), (100, 64...127): return true
        default: return false
        }
    }
}
