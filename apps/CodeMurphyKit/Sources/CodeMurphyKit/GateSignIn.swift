import Foundation
#if canImport(CryptoKit)
import CryptoKit
#endif

/// Opens a page in the system browser and returns the address with the given scheme that ends it.
public typealias PanelBrowser = @MainActor (_ start: URL, _ scheme: String) async throws -> URL

/// Sign-in through the passkey gate in front of the panel (role passkey_gate of vps-infra). A passkey belongs to the
/// address of the server, so the browser asks for it and hands the app a one-time code. Only who started the sign-in
/// can exchange that code for a session, because the exchange needs the verifier behind the challenge (PKCE).
struct GateSignIn {
    static let scheme = "codemurphy"

    let verifier: String
    let challenge: String

    init(verifier: String, challenge: String) { (self.verifier, self.challenge) = (verifier, challenge) }

    #if canImport(CryptoKit)
    init() {
        var random = SystemRandomNumberGenerator()
        let verifier = Self.base64URL(Data((0..<32).map { _ in UInt8.random(in: .min ... .max, using: &random) }))
        self.init(verifier: verifier, challenge: Self.base64URL(Data(SHA256.hash(data: Data(verifier.utf8)))))
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
    #else
    /// Linux only builds the tests, which bring their own pair.
    init() { fatalError("CryptoKit is not available") }
    #endif

    func page(at base: URL) -> URL {
        var parts = URLComponents(url: base, resolvingAgainstBaseURL: false)!
        parts.path = "/_gate/app"
        parts.queryItems = [URLQueryItem(name: "challenge", value: challenge)]
        return parts.url!
    }

    static func code(in callback: URL) throws -> String {
        let parts = URLComponents(url: callback, resolvingAgainstBaseURL: false)
        guard parts?.scheme?.lowercased() == scheme,
              let code = parts?.queryItems?.first(where: { $0.name == "code" })?.value, !code.isEmpty
        else { throw PanelFailure.unexpected }
        return code
    }
}
