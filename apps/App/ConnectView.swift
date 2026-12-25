import AuthenticationServices
import CodeMurphyKit
import SwiftUI

struct ConnectView: View {
    @Environment(PanelStore.self) private var store

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Conecte o seu painel").font(.title.bold())
                Text("O app lê as revisões do painel do CodeMurphy. Este aparelho precisa alcançar o endereço, em geral pelo Tailscale. Se ele pedir login, a sua passkey abre no navegador.")
                    .foregroundStyle(.secondary)
            }
            AddressForm()
            Button("Ver com dados de exemplo") { Task { await store.startDemo() } }.buttonStyle(.borderless)
        }
        .padding(24)
        .frame(maxWidth: 440, maxHeight: .infinity, alignment: .center)
        .frame(maxWidth: .infinity)
    }
}

struct AddressForm: View {
    @Environment(PanelStore.self) private var store
    @Environment(\.webAuthenticationSession) private var browser
    @State private var address = ""
    @State private var problem: String?
    @State private var connecting = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            TextField("Endereço do painel", text: $address, prompt: Text(verbatim: "https://vps01.sua-tailnet.ts.net:6811"))
                .textFieldStyle(.roundedBorder)
                .autocorrectionDisabled()
                .onSubmit(connect)
            #if os(iOS)
                .textInputAutocapitalization(.never)
                .keyboardType(.URL)
            #endif
            if let problem { Text(problem).font(.callout).foregroundStyle(Theme.failure) }
            Button(action: connect) {
                Text(connecting ? "Conectando…" : "Conectar")
                #if os(iOS)
                    .frame(maxWidth: .infinity)
                #endif
            }
            .mainButton()
            .disabled(connecting || address.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .onAppear { if address.isEmpty { address = store.server?.absoluteString ?? "" } }
    }

    private func connect() {
        guard !connecting else { return }
        (connecting, problem) = (true, nil)
        Task {
            defer { connecting = false }
            do { try await store.connect(to: address, browser: browser.panelBrowser) } catch { problem = signInProblem(error) }
        }
    }
}

/// Opens a new session after the last one ended.
struct SignInButton: View {
    @Environment(PanelStore.self) private var store
    @Environment(\.webAuthenticationSession) private var browser
    @State private var problem: String?
    @State private var signingIn = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button(signingIn ? "Entrando…" : "Entrar com passkey") {
                (signingIn, problem) = (true, nil)
                Task {
                    defer { signingIn = false }
                    do { try await store.signIn(with: browser.panelBrowser) } catch { problem = signInProblem(error) }
                }
            }
            .disabled(signingIn)
            if let problem { Text(problem).font(.callout).foregroundStyle(Theme.failure) }
        }
    }
}

extension WebAuthenticationSession {
    /// Nothing stays in the browser: the gate gives the session to the app.
    var panelBrowser: PanelBrowser {
        { start, scheme in try await authenticate(using: start, callbackURLScheme: scheme, preferredBrowserSession: .ephemeral) }
    }
}

/// Closing the browser is a choice, not a problem to report.
private func signInProblem(_ error: any Error) -> String? {
    if error is CancellationError || (error as? ASWebAuthenticationSessionError)?.code == .canceledLogin { return nil }
    return error.localizedDescription
}
