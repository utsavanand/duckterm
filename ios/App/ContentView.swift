import DuckyCore
import SwiftUI
import UIKit

extension Color {
    /// Follows the phone's Light or Dark setting.
    init(light: Color, dark: Color) {
        self.init(UIColor { $0.userInterfaceStyle == .dark ? UIColor(dark) : UIColor(light) })
    }

    /// White on dark, black on light: the base for alpha text tiers and hairlines.
    static let ink = Color(light: .black, dark: .white)
}

enum Palette {
    static let background = Color(light: Color(white: 0.980), dark: Color(red: 0.047, green: 0.059, blue: 0.075))
    static let panel = Color(light: Color(white: 0.949), dark: Color(red: 0.078, green: 0.090, blue: 0.114))
    static let border = Color(light: Color(white: 0.85), dark: Color(red: 0.15, green: 0.17, blue: 0.20))
    static let text = Color(light: Color(white: 0.055), dark: Color(red: 0.90, green: 0.91, blue: 0.93))
    static let muted = Color(light: Color(white: 0.40), dark: Color(red: 0.62, green: 0.65, blue: 0.69))
    static let green = Color(light: Color(red: 0.106, green: 0.430, blue: 0.248), dark: Color(red: 0.16, green: 0.78, blue: 0.54))
    static let amber = Color(light: Color(red: 0.539, green: 0.366, blue: 0), dark: Color(red: 1, green: 0.75, blue: 0.16))
    static let blue = Color(light: Color(red: 0.24, green: 0.31, blue: 0.84), dark: Color(red: 0.42, green: 0.46, blue: 1))
}

extension View {
    func panel() -> some View {
        padding(14).frame(maxWidth: .infinity, alignment: .leading)
            .background(Palette.panel)
            .overlay(Rectangle().stroke(Palette.border, lineWidth: 1))
    }
}

@MainActor
struct ContentView: View {
    @ObservedObject var model: SessionModel
    @ObservedObject var account: AccountModel
    @StateObject private var analysis: AnalysisModel
    @Environment(\.scenePhase) private var scenePhase
    @State private var analysisPositions: [AnalysisScope: ConversationReadingPosition] = [:]
    @State private var gitHub = GitHubSignIn()
    init(model: SessionModel, account: AccountModel) {
        self.model = model
        self.account = account
        _analysis = StateObject(wrappedValue: model.makeAnalysisModel())
    }
    @State private var tab: HomeTab = Self.initialTab
    @State private var asking = false
    private var settings: Bool { tab == .settings }
    @State private var showMap = false
    @State private var composing = false
    @State private var pairing = false
    @State private var confirmForget = false
    @State private var pasteError: String?
    @State private var search = ""
    @State private var filter: SessionFilter = .all
    @State private var expanded: Set<String> = []
    @State private var readingPositions: [String: ConversationReadingPosition] = [:]
    private let expansionStore = FolderExpansionStore()

    private var live: Bool { model.phase == .live }
    private var hostLabel: String { model.host?.url.host ?? "your Mac" }
    private var connectionLabel: String {
        switch model.phase {
        case .unpaired: return "Not paired yet"
        case .awaitingApproval: return "Waiting for approval"
        case .live: return "\(hostLabel) · Live"
        case .stale: return model.reconnecting ? "\(hostLabel) · Reconnecting…" : "\(hostLabel) · Last known status"
        case .denied: return "Access unavailable"
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            if showMap && !settings {
                // Keep this view mounted across rotation and agent selection so the map
                // retains its navigation. The map owns portrait hints and list fallback.
                ConstellationView(model: model, onExit: closeMap,
                    folderQuestionsAvailable: model.snapshot?.allowsAnalysis(.ungrouped) == true, oracleAvailable: true,
                    oracleQuestionsAvailable: model.snapshot?.allowsAnalysis(.oracle) == true, composing: $composing,
                    agentConversation: { conversation(embedded: true, voiceFirst: true) },
                    assistantConversation: { path, close in
                        let scope: AnalysisScope = path.map { $0.isEmpty ? .ungrouped : .folder($0) } ?? .oracle
                        AnalysisConversationView(model: analysis, scope: scope, composing: $composing,
                            position: Binding(get: { analysisPositions[scope] ?? ConversationReadingPosition() },
                                              set: { analysisPositions[scope] = $0 }), onClose: close)
                            .id(scope)
                    })
                    .id(model.host?.hostID ?? "")
            } else if model.selectedSessionID != nil && !settings {
                conversation()
            } else if asking && !settings {
                AskView(model: model, analysis: analysis) { asking = false }
            } else if !settings && monoReady && tab == .home {
                HomeView(model: model, ask: { asking = true }, teams: { tab = .teams }, map: openMap,
                         settings: { tab = .settings }, open: open)
            } else if !settings && monoReady {
                TeamsView(model: model, search: $search, filter: $filter, expanded: $expanded,
                          back: { tab = .home }, map: openMap, saveExpansion: saveExpansion)
            } else {
                header.accessibilityElement(children: .contain).accessibilityIdentifier("global-header")
                Rectangle().fill(Palette.border).frame(height: 1)
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 20) {
                        if settings { settingsView }
                        else { agentView }
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .refreshable { await model.refresh() }
                .background(Palette.background)
            }
            if (!showMap && model.selectedSessionID == nil && !asking) || settings {
                MonoTabBar(selected: tab) { next in tab = next; asking = false; model.selectSession(nil) }
            }
        }
        .background(Palette.background.ignoresSafeArea())
        .foregroundStyle(Palette.text)
        .onAppear { loadExpansion(); analysis.synchronize(); analysis.setForeground(scenePhase == .active) }
        #if DEBUG
        // Connecting clears Ask, so a fixture asking for it opens it once the Mac is connected.
        .onChange(of: model.snapshot != nil) { ready in if ready && Self.initialAsk { asking = true } }
        #endif
        .onChange(of: scenePhase) { analysis.setForeground($0 == .active) }
        .onChange(of: model.phase) { phase in
            // Revoked access uses the existing recovery screen, not an empty map.
            if phase == .denied || phase == .unpaired { closeMap() }
        }
        // A notification can open an agent from Settings; show its conversation, not Settings.
        .onChange(of: model.selectedSessionID) { id in if id != nil && settings { tab = .home } }
        .onChange(of: model.host?.hostID) { _ in
            model.selectSession(nil)
            composing = false; showMap = false; asking = false
            loadExpansion(); search = ""; filter = .all; readingPositions = [:]; analysisPositions = [:]
        }
    }

    @ViewBuilder private func conversation(embedded: Bool = false, voiceFirst: Bool = false) -> some View {
        if let id = model.selectedSessionID {
            let positionKey = (model.host?.hostID ?? "") + ":" + id
            ConversationView(model: model, position: Binding(
                get: { readingPositions[positionKey] ?? ConversationReadingPosition() },
                set: { readingPositions[positionKey] = $0 }
            ), embedded: embedded, voiceFirst: voiceFirst,
               // Full chat leaves the map for the whole conversation, keyboard and all.
               onFullChat: voiceFirst ? { composing = false; showMap = false } : nil,
               composing: $composing)
                .id(positionKey)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    /// Home, Ask and Teams need a status from the Mac; pairing and recovery keep their own screens.
    private var monoReady: Bool { model.snapshot != nil && (model.phase == .live || model.phase == .stale) }

    #if DEBUG
    private static var initialTab: HomeTab { ProcessInfo.processInfo.arguments.contains("--ducky-home-screen=teams") ? .teams : .home }
    private static var initialAsk: Bool { ProcessInfo.processInfo.arguments.contains("--ducky-home-screen=ask") }
    #else
    private static let initialTab = HomeTab.home
    private static let initialAsk = false
    #endif

    private func openMap() {
        composing = false
        model.selectSession(nil)
        showMap = true
    }

    /// Reply opens the agent with its message box ready; Open just shows it.
    private func open(_ id: String, reply: Bool) {
        model.selectSession(id)
        if reply { DispatchQueue.main.async { composing = true } }
    }

    private func closeMap() {
        composing = false
        model.selectSession(nil)
        showMap = false
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                Image("Duckmark").resizable().scaledToFit().frame(width: 34, height: 34)
                Text("Ducky").font(.largeTitle.bold())
                Spacer(minLength: 8)
            }
            HStack(alignment: .top) {
                Rectangle().fill(live ? Palette.green : Palette.muted).frame(width: 8, height: 8).padding(.top, 5)
                Text(connectionLabel).font(.subheadline).foregroundStyle(Palette.muted)
                Spacer(minLength: 8)
            }
        }.padding(20)
    }

    @ViewBuilder private var agentView: some View {
        if model.phase == .unpaired {
            switch account.phase {
            case .unavailable: inviteView
            case .signedOut, .signingIn: AccountSignInView(account: account, signIn: gitHub) { pasteButton }
            case .signedIn: AccountMacsView(account: account) { pasteButton }
            }
        } else if model.phase == .awaitingApproval, let host = model.host, host.accountLogin != nil {
            AccountWaitingView(model: model, host: host)
        } else if model.phase == .denied, let host = model.host, host.accountLogin != nil {
            AccountDeniedView(model: model, account: account, host: host)
        } else if model.phase == .awaitingApproval {
            pairingView
        } else if model.phase == .denied {
            Text("Check access on your Mac").font(.title2.bold())
            Text(model.error ?? "This iPhone is no longer approved.").foregroundStyle(Palette.muted)
            Text("Create a new Ducky invitation on your Mac to pair again.").foregroundStyle(Palette.muted)
            pasteButton
        } else {
            staleBanner
            Text("No status received yet").font(.title2.bold())
            Text("Keep your Mac awake and connect this iPhone to the same private network.")
                .foregroundStyle(Palette.muted)
            refreshButton
        }
        if let message = pasteError { Text(message).font(.footnote).foregroundStyle(Palette.amber) }
        if (model.phase == .unpaired || model.phase == .live), let error = model.error {
            Text(error).font(.footnote).foregroundStyle(Palette.amber)
        }
    }

    private var inviteView: some View {
        VStack(alignment: .leading, spacing: 20) {
            Text("Your agents, at a glance").font(.title2.bold())
            Text("Open your Ducky invitation link on this iPhone, or paste it here.")
                .foregroundStyle(Palette.muted)
            pasteButton
            Text("Your iPhone and Mac need a private network connection.")
                .font(.footnote).foregroundStyle(Palette.muted)
        }.padding(.top, 32)
    }

    private var pairingView: some View {
        VStack(alignment: .leading, spacing: 20) {
            Text("Approve this iPhone on your Mac").font(.title2.bold())
            Text("Check that this device ID matches, then run this command in a terminal on your Mac.")
                .foregroundStyle(Palette.muted)
            if let id = model.deviceID {
                VStack(alignment: .leading, spacing: 12) {
                    Text("duckterm ducky approve \(id)").font(.system(.callout, design: .monospaced))
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    Button("Copy approval command") { UIPasteboard.general.string = "duckterm ducky approve \(id)" }
                        .foregroundStyle(Palette.green)
                }.panel()
            }
            Text("Approval requests expire after ten minutes. If it expires, create a new invitation on your Mac.")
                .font(.footnote).foregroundStyle(Palette.muted)
            refreshButton
            if let error = model.error { Text(error).font(.footnote).foregroundStyle(Palette.amber) }
        }.padding(.top, 24)
    }

    private var pasteButton: some View {
        Button {
            guard let text = UIPasteboard.general.string, !text.isEmpty else {
                pasteError = "Copy your invitation link, then tap Paste invitation link."; return
            }
            pasteError = nil; pairing = true
            Task {
                await model.pair(link: text.trimmingCharacters(in: .whitespacesAndNewlines), name: UIDevice.current.name)
                pairing = false
            }
        } label: {
            HStack { Text(pairing ? "Connecting…" : "Paste invitation link").bold(); Spacer(); Image(systemName: "link") }
                .padding(14).background(Palette.green).foregroundStyle(Palette.background)
        }.buttonStyle(.plain).disabled(pairing)
    }

    private var refreshButton: some View {
        Button { Task { await model.refresh() } } label: {
            Label("Refresh status", systemImage: "arrow.clockwise").frame(maxWidth: .infinity).panel()
        }.buttonStyle(.plain).foregroundStyle(Palette.green)
    }

    private var staleBanner: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(model.reconnecting ? "Reconnecting to your Mac…" : model.snapshotAt == nil ? "Mac unavailable" : "Showing last known status").bold()
            if let date = model.snapshotAt {
                Text("Last update \(date.formatted(date: .abbreviated, time: .shortened)). These statuses may have changed.")
            } else { Text("Pull to retry. No live status is available yet.") }
            if let error = model.error { Text(error).font(.footnote) }
        }.foregroundStyle(Palette.amber).panel()
    }

    private func loadExpansion() {
        expanded = model.host.map { expansionStore.load(hostID: $0.hostID) } ?? []
    }
    private func saveExpansion() {
        if let hostID = model.host?.hostID { expansionStore.save(expanded, hostID: hostID) }
    }
    @ViewBuilder private var settingsView: some View {
        Text("PAIRED MAC").font(.caption.bold()).tracking(1).foregroundStyle(Palette.muted)
        VStack(alignment: .leading, spacing: 12) {
            Text(model.host == nil ? "No Mac paired" : hostLabel).font(.headline)
            if let id = model.deviceID { Text("This iPhone: \(id)").font(.system(.footnote, design: .monospaced)).textSelection(.enabled) }
            Text(connectionLabel).font(.subheadline).foregroundStyle(Palette.muted)
        }.panel()
        AccountSettingsSection(account: account)
        Text("NOTIFICATIONS").font(.caption.bold()).tracking(1).foregroundStyle(Palette.muted)
        if account.session == nil {
            Text("Ducky checks when you open or refresh the app. Sign in to get a notification when an agent needs you.")
                .foregroundStyle(Palette.muted).panel()
        } else {
            NotificationSettingsSection { model.sendPushSettings() }
        }
        if model.host != nil {
            Text("PAIRING").font(.caption.bold()).tracking(1).foregroundStyle(Palette.muted)
            VStack(alignment: .leading, spacing: 14) {
                Text("Forget this Mac").font(.headline)
                Text("Removes this iPhone’s credential. To revoke its approval on your Mac, run:").font(.subheadline).foregroundStyle(Palette.muted)
                Text("duckterm ducky revoke \(model.deviceID ?? "DEVICE_ID")")
                    .font(.system(.footnote, design: .monospaced)).textSelection(.enabled)
                if confirmForget {
                    Text("You’ll need a new invitation to pair again.").font(.footnote)
                    HStack {
                        Button("Cancel") { confirmForget = false }.foregroundStyle(Palette.muted)
                        Spacer()
                        Button("Forget now") { model.forget(); confirmForget = false }.foregroundStyle(.red)
                    }
                } else {
                    Button("Forget this Mac") { confirmForget = true }
                        .foregroundStyle(.red).padding(12).frame(maxWidth: .infinity)
                        .overlay(Rectangle().stroke(Color.red.opacity(0.5), lineWidth: 1))
                }
                if let error = model.error { Text(error).font(.footnote).foregroundStyle(Palette.amber) }
            }.panel()
        }
    }
}

/// On, Quiet or Off for each kind of notification. Saved on this iPhone and sent to the Mac,
/// which decides what to send.
struct NotificationSettingsSection: View {
    let changed: () -> Void
    @State private var settings = NotificationSettingsStore().load()

    private struct Row {
        let kind: NotificationSettings.Kind
        let name: String
        let when: String
        let mark: Color
        let arrives: [NotificationSettings.Level: String]
    }

    private let rows = [
        Row(kind: .gating, name: "Gating",
            when: "An agent is stopped until you act: a command or edit to approve, or a question it can’t go on without.",
            mark: Palette.amber,
            arrives: [.on: "Sound · approvals are Time Sensitive and get through Focus", .quiet: "No sound · waits in Notification Center"]),
        Row(kind: .actionable, name: "Actionable",
            when: "Something for you to do, nothing stuck: an agent ended its turn with a question, or says it needs you.",
            mark: Palette.text,
            arrives: [.on: "Sound · answer buttons when it offers choices", .quiet: "No sound · waits in Notification Center",
                      .off: "Not sent · see it in Ducky"]),
        Row(kind: .informational, name: "Informational",
            when: "For your information: agents that finished their turn.",
            mark: Palette.muted,
            arrives: [.on: "Sound · one card per 30 s", .quiet: "No sound · one card per 30 s", .off: "Not sent · see it in Ducky"]),
    ]

    var body: some View {
        ForEach(rows, id: \.kind) { row in
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Rectangle().fill(row.mark).frame(width: 8, height: 8)
                    Text(row.name).font(.headline)
                }
                Text(row.when).font(.subheadline).foregroundStyle(Palette.muted)
                HStack(spacing: 0) {
                    ForEach(NotificationSettings.Level.allCases, id: \.self) { level in
                        segment(level, row: row)
                    }
                }.overlay(Rectangle().stroke(Palette.border, lineWidth: 1))
                Text(row.arrives[settings[row.kind]] ?? "")
                    .font(.system(.caption, design: .monospaced)).foregroundStyle(Palette.muted)
            }.panel()
        }
        Text("For this iPhone. Your Mac only sends what you leave on, and the contents stay sealed so the relay can’t read them.")
            .font(.footnote).foregroundStyle(Palette.muted)
    }

    private func segment(_ level: NotificationSettings.Level, row: Row) -> some View {
        let allowed = NotificationSettings.allows(level, for: row.kind)
        let selected = settings[row.kind] == level
        let label = level.rawValue.capitalized
        return Button {
            settings.set(level, for: row.kind)
            NotificationSettingsStore().save(settings)
            changed()
        } label: {
            Text(label).font(.subheadline.weight(selected ? .semibold : .regular)).strikethrough(!allowed)
                .frame(maxWidth: .infinity).padding(.vertical, 9)
                .foregroundStyle(selected ? Palette.background : allowed ? Palette.text : Palette.muted.opacity(0.6))
                .background(selected ? Palette.text : Color.clear)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain).disabled(!allowed)
        .overlay(alignment: .leading) {
            if level != .on { Rectangle().fill(Palette.border).frame(width: 1) }
        }
        .accessibilityLabel("\(row.name) \(label)")
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("notify-\(row.kind.rawValue)-\(level.rawValue)")
    }
}
