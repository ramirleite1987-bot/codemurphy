import CodeMurphyKit
import SwiftUI

/// The one filled button of a screen.
struct MainButtonStyle: ViewModifier {
    @Environment(\.isEnabled) private var isEnabled
    #if os(macOS)
    /// The Mac draws the button without its fill while the window is inactive.
    @Environment(\.appearsActive) private var isFilled
    #else
    private let isFilled = true
    #endif

    func body(content: Content) -> some View {
        Group {
            if isEnabled {
                content
                    .buttonStyle(.borderedProminent)
                    .tint(Theme.accent)
                    .foregroundStyle(isFilled ? AnyShapeStyle(Theme.onAccent) : AnyShapeStyle(.primary))
            } else {
                // A disabled filled button keeps part of the accent, on which no text colour reads well in both modes.
                content.buttonStyle(.bordered)
            }
        }
        .buttonBorderShape(.capsule)
        .fontWeight(.semibold)
        #if os(iOS)
        .controlSize(.large)
        #endif
    }
}

extension View {
    func mainButton() -> some View { modifier(MainButtonStyle()) }
}

struct RunResult: View {
    let run: Run

    var body: some View {
        if run.state == .failed {
            Label(run.result, systemImage: "exclamationmark.circle")
                .labelStyle(TightLabel())
                .foregroundStyle(Theme.failure)
        } else {
            Text(run.result).foregroundStyle(.secondary)
        }
    }
}

struct TightLabel: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 4) {
            configuration.icon
            configuration.title
        }
    }
}

struct RunRow: View {
    let run: Run

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(run.name).fontWeight(.medium).lineLimit(1)
            HStack {
                Text(run.repo).lineLimit(1)
                Spacer()
                Text(Labels.when(run.at)).monospacedDigit()
            }
            .foregroundStyle(.secondary)
            HStack {
                RunResult(run: run)
                Spacer()
                if let findings = run.findingsText { Text(findings).foregroundStyle(.secondary) }
            }
        }
        .font(.rowDetail)
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
    }
}

extension Font {
    #if os(macOS)
    static let rowDetail = Font.body
    #else
    static let rowDetail = Font.subheadline
    #endif
}

struct FindingRow: View {
    let title: String
    var trailing: String?
    var location: String?
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Text(title).fontWeight(.semibold)
                Spacer(minLength: 12)
                if let trailing { Text(trailing).foregroundStyle(.secondary) }
            }
            if let location {
                Text(location).font(.caption.monospaced()).foregroundStyle(.secondary)
            }
            if !text.isEmpty { Text(text).font(.callout).padding(.top, 2) }
        }
        .textSelection(.enabled)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct CodeBox: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.footnote.monospaced())
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .background(Theme.fill, in: .rect(cornerRadius: 12))
    }
}

/// Period and repository, the filter of every list.
struct FilterMenu: View {
    @Environment(PanelStore.self) private var store

    var body: some View {
        Menu {
            Picker("Período", selection: Binding(get: { store.days }, set: { days in Task { await store.select(days: days) } })) {
                ForEach(PanelStore.periods, id: \.self) { Text("\($0) dias").tag($0) }
            }
            .pickerStyle(.inline)
            #if os(iOS)
            Picker("Repositório", selection: Binding(get: { store.repo }, set: { store.select(repo: $0) })) {
                Text("Todos os repositórios").tag(String?.none)
                ForEach(store.repos, id: \.self) { Text($0).tag(Optional($0)) }
            }
            .pickerStyle(.inline)
            #endif
        } label: {
            Text("\(store.days) dias")
        }
        .accessibilityLabel("Filtro: \(store.days) dias\(store.repo.map { ", \($0)" } ?? "")")
    }
}

/// What to show while a list is empty: loading, the reason of a failure, or that there is nothing.
struct EmptyState: View {
    @Environment(PanelStore.self) private var store
    let title: String
    let symbol: String
    var problem: String?
    var loading = false

    var body: some View {
        if let problem {
            ContentUnavailableView {
                Label(store.needsSignIn ? "O login venceu" : "Sem resposta do painel",
                      systemImage: store.needsSignIn ? "person.badge.key" : "wifi.slash")
            } description: {
                Text(problem)
            } actions: {
                if store.needsSignIn {
                    SignInButton()
                } else {
                    Button("Tentar de novo") { Task { await store.refresh() } }
                }
            }
        } else if loading {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ContentUnavailableView(title, systemImage: symbol)
        }
    }
}

/// Says that what is on screen is old when the last refresh failed.
struct StaleNotice: View {
    @Environment(PanelStore.self) private var store

    var body: some View {
        if let problem = store.problem, store.history != nil {
            Label("\(problem) Mostrando os dados de \(Labels.when(store.updatedAt)).",
                  systemImage: store.needsSignIn ? "person.badge.key" : "wifi.slash")
                .font(.footnote)
                .foregroundStyle(.secondary)
            if store.needsSignIn { SignInButton() }
        }
    }
}

extension View {
    /// The refresh changes the view that owns the gesture, which would cancel a plain task halfway.
    func refreshesPanel(_ store: PanelStore) -> some View {
        refreshable { await Task { await store.refresh() }.value }
    }
}

func copyToPasteboard(_ text: String) {
    #if os(macOS)
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(text, forType: .string)
    #else
    UIPasteboard.general.string = text
    #endif
}
