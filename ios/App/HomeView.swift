import DuckyCore
import SwiftUI

/// Mono lab, DuckTerm's desktop style: near-black greys (near-white in Light), hairlines,
/// square corners, mono labels, and colour only where it means something.
enum Mono {
    static let background = Color(light: Color(white: 0.980), dark: Color(red: 0.055, green: 0.055, blue: 0.055))
    static let raised = Color(light: Color(white: 0.949), dark: Color(red: 0.078, green: 0.078, blue: 0.082))
    static let bubble = Color(light: Color(white: 0.918), dark: Color(red: 0.110, green: 0.110, blue: 0.118))
    static let hairline = Color.ink.opacity(0.12)
    static let edge = Color.ink.opacity(0.24)
    static let text = Color(light: Color(white: 0.055), dark: Color(red: 0.957, green: 0.957, blue: 0.957))
    static let body = Color(light: .black.opacity(0.78), dark: .white.opacity(0.74))
    static let muted = Color(light: .black.opacity(0.66), dark: .white.opacity(0.56))
    static let faint = Color(light: .black.opacity(0.58), dark: .white.opacity(0.34))
    static let amber = Color(light: Color(red: 0.539, green: 0.366, blue: 0), dark: Color(red: 0.878, green: 0.706, blue: 0.361))
    static let green = Color(light: Color(red: 0.106, green: 0.430, blue: 0.248), dark: Color(red: 0.424, green: 0.761, blue: 0.561))
    static let duck = Color(red: 0.961, green: 0.773, blue: 0.259)

    static func mono(_ size: CGFloat, _ weight: Font.Weight = .regular) -> Font { .system(size: size, weight: weight, design: .monospaced) }
    static func sans(_ size: CGFloat, _ weight: Font.Weight = .regular) -> Font { .system(size: size, weight: weight) }
}

extension View {
    /// The uppercase mono label above each section.
    func monoLabel(_ color: Color = Mono.muted) -> some View {
        font(Mono.mono(11, .medium)).tracking(0.88).textCase(.uppercase).foregroundStyle(color)
    }
    func hairline(_ edge: Edge = .bottom) -> some View {
        overlay(alignment: edge == .bottom ? .bottom : .top) { Rectangle().fill(Mono.hairline).frame(height: 1) }
    }
}

enum HomeTab { case home, teams, settings }

struct MonoTabBar: View {
    let selected: HomeTab
    let select: (HomeTab) -> Void
    var body: some View {
        HStack(spacing: 0) {
            item("Home", .home); item("Teams", .teams); item("Settings", .settings)
        }
        .padding(.top, 8).background(Mono.background).hairline(.top)
        .accessibilityIdentifier("global-tabs")
    }
    private func item(_ label: String, _ tab: HomeTab) -> some View {
        Button { select(tab) } label: {
            Text(label).font(Mono.mono(10)).tracking(0.8).textCase(.uppercase)
                .foregroundStyle(selected == tab ? Mono.text : Mono.muted)
                .frame(maxWidth: .infinity, minHeight: 44)
                .overlay(alignment: .top) { Rectangle().fill(selected == tab ? Mono.text : .clear).frame(height: 1) }
                .contentShape(Rectangle())
        }.buttonStyle(.plain).accessibilityAddTraits(selected == tab ? .isSelected : [])
    }
}

private struct OutlinedButton: View {
    let title: String
    var height: CGFloat = 36
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Text(title).font(Mono.sans(13)).foregroundStyle(Mono.text)
                .padding(.horizontal, 14).frame(minHeight: height)
                .overlay(Rectangle().stroke(Mono.edge, lineWidth: 1)).contentShape(Rectangle())
        }.buttonStyle(.plain).frame(minHeight: 44)
    }
}

private struct SolidButton: View {
    let title: String
    var height: CGFloat = 36
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Text(title).font(Mono.sans(13, .medium)).foregroundStyle(Mono.background)
                .padding(.horizontal, 14).frame(minHeight: height).background(Mono.text)
        }.buttonStyle(.plain).frame(minHeight: 44)
    }
}

/// Home and Teams both show statuses, so both say when those statuses aren't live.
private struct StaleNotice: View {
    @ObservedObject var model: SessionModel
    var body: some View {
        if model.phase != .live {
            let when = model.snapshotAt.map { " from \($0.formatted(date: .omitted, time: .shortened))" } ?? ""
            Text("Showing what your Mac last said\(when). " + (model.error ?? "Pull to retry."))
                .font(Mono.sans(13)).foregroundStyle(Mono.amber)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 16).padding(.vertical, 8).hairline()
                .accessibilityIdentifier("stale-notice")
        }
    }
}

private struct BackBar<Trailing: View>: View {
    let title: String?
    let back: () -> Void
    @ViewBuilder let trailing: Trailing
    var body: some View {
        ZStack {
            if let title { Text(title).monoLabel() }
            HStack {
                Button(action: back) {
                    HStack(spacing: 2) { Image(systemName: "chevron.left").font(.system(size: 15)); Text("Home").font(Mono.sans(15)) }
                        .foregroundStyle(Mono.body).frame(minHeight: 44).contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityIdentifier("back-home")
                Spacer()
                trailing
            }
        }.padding(.horizontal, 16).padding(.vertical, 4).hairline()
    }
}

// MARK: Home

@MainActor
struct HomeView: View {
    @ObservedObject var model: SessionModel
    let ask: () -> Void
    let teams: () -> Void
    let map: () -> Void
    let settings: () -> Void
    let open: (_ sessionID: String, _ reply: Bool) -> Void
    @State private var visibleCard: String?

    private var sessions: [AgentStatus] { model.snapshot?.sessions.filter { !["archived", "merged"].contains($0.state) } ?? [] }
    /// A Mac from before Home has no notes to send, so the waiting agents stand in without their reasons.
    private var needs: [NeedsYou] {
        if let home = model.home { return home.needs }
        return sessions.filter { $0.state == "waiting" }.map {
            NeedsYou(id: $0.id, sessionID: $0.id, name: $0.name, folder: $0.folder, kind: "waiting", text: nil, createdAt: $0.observedAt)
        }
    }
    private var merged: [MergedPullRequest] { model.home?.mergedToday() ?? [] }
    var body: some View {
        VStack(spacing: 0) {
            header
            StaleNotice(model: model)
            Text("Home").font(Mono.sans(28, .medium)).tracking(-0.56).foregroundStyle(Mono.text)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 16).padding(.top, 18).padding(.bottom, 14)
            tiles
            needsSection
            mergedSection
        }
        .background(Mono.background)
    }

    private var header: some View {
        HStack(spacing: 8) {
            Image("Duckmark").resizable().scaledToFit().frame(width: 22, height: 22)
            Text("Ducky").font(Mono.sans(17, .medium)).foregroundStyle(Mono.text)
            Rectangle().fill(model.phase == .live ? Mono.duck : Mono.faint).frame(width: 6, height: 6).padding(.leading, 6)
            Text(model.phase == .live ? "Live" : model.reconnecting ? "Reconnecting" : "Last known")
                .font(Mono.sans(13)).foregroundStyle(Mono.muted)
            Spacer(minLength: 8)
            Button(action: ask) {
                HStack(spacing: 6) {
                    Image(systemName: "bubble.left").font(.system(size: 12))
                    Text("Ask DuckTerm").font(Mono.sans(13))
                }.foregroundStyle(Mono.text).padding(.horizontal, 12).frame(height: 36)
                    .overlay(Rectangle().stroke(Mono.edge, lineWidth: 1)).contentShape(Rectangle())
            }.buttonStyle(.plain).frame(minHeight: 44).accessibilityIdentifier("ask-duckterm")
            Button(action: settings) {
                Image(systemName: "gearshape").font(.system(size: 18)).foregroundStyle(Mono.body).frame(width: 36, height: 44)
            }.buttonStyle(.plain).accessibilityLabel("Settings")
        }.padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 6).hairline()
    }

    private var tiles: some View {
        let waiting = sessions.filter { $0.state == "waiting" }.count
        let working = sessions.filter { $0.state == "busy" }.count
        let folders = Set(sessions.map(\.folder).filter { !$0.isEmpty }).count
        return HStack(spacing: 1) {
            tile("Teams", action: teams, id: "home-teams") {
                Text("\(folders) \(folders == 1 ? "folder" : "folders") · \(sessions.count) sessions").font(Mono.sans(13)).foregroundStyle(Mono.muted)
                Spacer(minLength: 6)
                (Text("\(waiting)").foregroundColor(waiting > 0 ? Mono.amber : Mono.muted) + Text(" need you · \(working) working"))
                    .font(Mono.mono(11)).monospacedDigit().foregroundStyle(Mono.muted)
            }
            tile("Map", action: map, id: "home-map") {
                Text("Agents by folder, at a glance").font(Mono.sans(13)).foregroundStyle(Mono.muted)
                Spacer(minLength: 0)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .background(Mono.hairline).hairline().hairline(.top)
        .opacity(model.snapshot == nil ? 0.55 : 1)
    }

    private func tile<Content: View>(_ title: String, action: @escaping () -> Void, id: String, @ViewBuilder content: () -> Content) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(title).font(Mono.sans(15, .medium)).foregroundStyle(Mono.text)
                    Spacer()
                    Image(systemName: "chevron.right").font(.system(size: 12, weight: .semibold)).foregroundStyle(Mono.muted)
                }
                content()
            }.padding(.horizontal, 16).padding(.vertical, 14).frame(maxWidth: .infinity, minHeight: 96, alignment: .topLeading)
                .background(Mono.background).contentShape(Rectangle())
        }.buttonStyle(.plain).disabled(model.snapshot == nil).accessibilityIdentifier(id)
    }

    // MARK: Needs you

    private var needsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text("Needs you · \(needs.count)").monoLabel()
                Spacer()
                if needs.count > 1 {
                    let position = (needs.firstIndex { $0.id == visibleCard } ?? 0) + 1
                    Text("\(position) / \(needs.count)").font(Mono.mono(11)).monospacedDigit().foregroundStyle(Mono.faint)
                }
            }.padding(.horizontal, 16)
            if needs.isEmpty {
                Text(model.snapshot == nil ? "Waiting for your Mac." : "No agent is waiting on you.")
                    .font(Mono.sans(14)).foregroundStyle(Mono.muted)
                    .frame(maxWidth: .infinity, minHeight: 64, alignment: .leading).padding(.horizontal, 14)
                    .overlay(Rectangle().stroke(Mono.hairline, lineWidth: 1)).padding(.horizontal, 16)
                    .accessibilityIdentifier("needs-empty")
            } else { carousel }
        }.padding(.top, 18)
    }

    @ViewBuilder private var carousel: some View {
        let cards = ScrollView(.horizontal, showsIndicators: false) {
            LazyHStack(spacing: 10) {
                ForEach(needs) { card($0).id($0.id) }
            }.padding(.horizontal, 16).padding(.vertical, 1)
        }
        if #available(iOS 17, *) {
            cards.scrollTargetLayout()
                .scrollTargetBehavior(.viewAligned)
                .scrollPosition(id: $visibleCard)
                .safeAreaPadding(.horizontal, 0)
                .accessibilityIdentifier("needs-carousel")
        } else {
            cards.accessibilityIdentifier("needs-carousel")
        }
    }

    private func card(_ item: NeedsYou) -> some View {
        let session = sessions.first { $0.id == item.sessionID }
        let canReply = item.kind == "question" && item.text != nil && session?.canSend == true && session?.sendContext != nil
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Rectangle().fill(Mono.amber).frame(width: 6, height: 6).alignmentGuide(.firstTextBaseline) { $0[.bottom] }
                Text(item.name).font(Mono.mono(13, .medium)).foregroundStyle(Mono.text).lineLimit(1)
                Spacer(minLength: 4)
                Text(item.age()).font(Mono.mono(11)).foregroundStyle(Mono.muted)
            }
            Text(item.folderLabel.isEmpty ? item.kindLabel : "\(item.kindLabel) · \(item.folderLabel)").monoLabel().lineLimit(1)
            if let text = item.text, !text.isEmpty {
                Text(text).font(item.isApproval ? Mono.mono(14) : Mono.sans(15)).lineSpacing(3)
                    .foregroundStyle(Mono.body).lineLimit(4)
            }
            Spacer(minLength: 0)
            HStack(spacing: 8) {
                if canReply { SolidButton(title: "Reply") { open(item.sessionID, true) } }
                OutlinedButton(title: "Open") { open(item.sessionID, false) }
                if item.isApproval { Text("Approve on your Mac").font(Mono.sans(12)).foregroundStyle(Mono.muted) }
            }
        }
        .padding(14).frame(width: 300, alignment: .topLeading).frame(minHeight: 188, alignment: .topLeading)
        .background(Mono.raised).overlay(Rectangle().stroke(Mono.hairline, lineWidth: 1))
        .accessibilityElement(children: .contain).accessibilityIdentifier("needs:" + item.sessionID)
    }

    // MARK: Merged today

    private var mergedSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Merged today · \(merged.count)").monoLabel().padding(.horizontal, 16)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if merged.isEmpty {
                        Text(model.home == nil && model.snapshot != nil ? "Merges show here when Home is on in DuckTerm on your Mac." : "Nothing merged today.")
                            .font(Mono.sans(14)).foregroundStyle(Mono.muted).padding(.vertical, 12)
                            .accessibilityIdentifier("merged-empty")
                    }
                    ForEach(merged) { row($0) }
                }.padding(.horizontal, 16)
            }
            .refreshable { await model.refresh() }
        }.padding(.top, 22).frame(maxHeight: .infinity, alignment: .top)
    }

    private func row(_ pr: MergedPullRequest) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text("MERGED").font(Mono.mono(11, .medium)).tracking(0.88).foregroundStyle(Mono.green)
            VStack(alignment: .leading, spacing: 2) {
                Text(pr.title).font(Mono.sans(14)).foregroundStyle(Mono.text).lineLimit(2)
                Text([pr.number.map { "#\($0)" }, pr.repo.isEmpty ? nil : pr.repo, pr.date.formatted(date: .omitted, time: .shortened)]
                    .compactMap { $0 }.joined(separator: " · "))
                    .font(Mono.mono(11)).foregroundStyle(Mono.muted)
            }
        }.padding(.vertical, 10).frame(maxWidth: .infinity, alignment: .leading).hairline()
    }
}

// MARK: Teams

@MainActor
struct TeamsView: View {
    @ObservedObject var model: SessionModel
    @Binding var search: String
    @Binding var filter: SessionFilter
    @Binding var expanded: Set<String>
    let back: () -> Void
    let map: () -> Void
    let saveExpansion: () -> Void

    private var tree: SessionTree { SessionTree(sessions: model.snapshot?.sessions ?? [], folders: model.snapshot?.folders ?? []) }

    var body: some View {
        let sessions = tree.sessions
        let folders = Set(sessions.map(\.folder).filter { !$0.isEmpty }).count
        let waiting = sessions.filter { $0.state == "waiting" }.count
        let working = sessions.filter { $0.state == "busy" }.count
        VStack(spacing: 0) {
            BackBar(title: nil, back: back) {
                Button(action: map) {
                    Text("Map").font(Mono.sans(15)).foregroundStyle(Mono.text)
                        .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityIdentifier("show-map")
            }
            StaleNotice(model: model)
            VStack(alignment: .leading, spacing: 2) {
                Text("Teams").font(Mono.sans(28, .medium)).tracking(-0.56).foregroundStyle(Mono.text)
                (Text("\(folders) folders · \(sessions.count) sessions · ")
                 + Text("\(waiting) need you").foregroundColor(waiting > 0 ? Mono.amber : Mono.muted)
                 + Text(" · \(working) working"))
                    .font(Mono.mono(11)).monospacedDigit().foregroundStyle(Mono.muted)
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 16).padding(.top, 18).padding(.bottom, 12)
            TextField("", text: $search, prompt: Text("Search sessions or folders").foregroundColor(Mono.faint))
                .font(Mono.sans(15)).foregroundStyle(Mono.text)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .padding(.horizontal, 12).frame(height: 44).background(Mono.raised)
                .overlay(Rectangle().stroke(Mono.hairline, lineWidth: 1))
                .padding(.horizontal, 16).padding(.bottom, 10)
                .accessibilityIdentifier("session-search")
            HStack(spacing: 0) {
                ForEach(SessionFilter.allCases, id: \.self) { item in
                    Button { filter = item } label: {
                        Text("\(item.label) \(sessions.filter { item.matches($0) }.count)")
                            .font(Mono.mono(11, .medium)).tracking(0.88).textCase(.uppercase).monospacedDigit()
                            .foregroundStyle(filter == item ? Mono.text : Mono.muted)
                            .padding(.trailing, 12).frame(height: 40)
                            .overlay(alignment: .bottom) { Rectangle().fill(filter == item ? Mono.text : .clear).frame(height: 1).padding(.trailing, 12) }
                            .contentShape(Rectangle())
                    }.buttonStyle(.plain).frame(minHeight: 44).accessibilityAddTraits(filter == item ? .isSelected : [])
                }
                Spacer()
            }.padding(.horizontal, 16).hairline()
            ScrollView {
                LazyVStack(spacing: 0) {
                    let rows = tree.rows(filter: filter, query: search, expanded: expanded)
                    ForEach(rows) { row in
                        if let session = row.session { sessionRow(session, depth: row.depth) } else { folderRow(row) }
                    }
                    if rows.isEmpty {
                        Text(sessions.isEmpty ? "No sessions on this Mac." : "No matching sessions.")
                            .font(Mono.sans(14)).foregroundStyle(Mono.muted).frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 16)
                    }
                }.padding(.horizontal, 16)
            }
            .refreshable { await model.refresh() }
        }.background(Mono.background)
    }

    private func folderRow(_ row: SessionTreeRow) -> some View {
        Button {
            if expanded.contains(row.path) { expanded.remove(row.path) } else { expanded.insert(row.path) }
            saveExpansion()
        } label: {
            HStack(spacing: 8) {
                Image(systemName: row.expanded ? "chevron.down" : "chevron.right").font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Mono.muted).frame(width: 12)
                Text(row.label).font(Mono.sans(15, .medium)).foregroundStyle(Mono.text).lineLimit(1)
                Spacer(minLength: 6)
                let waiting = tree.matching(filter: .waiting, query: "").filter { $0.folder == row.path || $0.folder.hasPrefix(row.path + "/") || row.path.isEmpty && $0.folder.isEmpty }.count
                (waiting > 0 ? Text("\(waiting)").foregroundColor(Mono.amber) + Text(" · \(row.count)") : Text("\(row.count)"))
                    .font(Mono.mono(11)).monospacedDigit().foregroundStyle(Mono.muted)
            }
            .padding(.leading, CGFloat(min(row.depth * 14, 42)))
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading).contentShape(Rectangle()).hairline()
        }.buttonStyle(.plain)
            .accessibilityLabel("\(row.expanded ? "Collapse" : "Expand") \(row.path.isEmpty ? "Ungrouped" : row.path), \(row.count) sessions")
            .accessibilityIdentifier("folder:" + row.path)
    }

    private func sessionRow(_ session: AgentStatus, depth: Int) -> some View {
        Button { model.selectSession(session.id) } label: {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(session.name).font(Mono.mono(13, .medium)).foregroundStyle(Mono.text).lineLimit(1)
                    Text(session.runtimeLabel).font(Mono.sans(12)).foregroundStyle(Mono.muted)
                }
                Spacer(minLength: 6)
                Text(session.stateLabel).font(Mono.mono(11)).tracking(0.88).textCase(.uppercase)
                    .foregroundStyle(session.state == "waiting" ? Mono.amber : Mono.muted).fixedSize()
            }
            .padding(.leading, CGFloat(min(depth * 14, 42)) + 20)
            .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading).contentShape(Rectangle()).hairline()
        }.buttonStyle(.plain).accessibilityIdentifier("session:" + session.id)
    }
}

// MARK: Ask DuckTerm

/// DuckTerm's fleet questions (the same Oracle questions as the map) beside the history the
/// dashboard's Ask Oracle keeps. A line starting "@agent" goes to that agent's inbox, as on
/// the desktop chat, and the agent's answer appears under it.
@MainActor
struct AskView: View {
    @ObservedObject var model: SessionModel
    @ObservedObject var analysis: AnalysisModel
    let back: () -> Void
    @FocusState private var focused: Bool
    @State private var routeError: String?
    @State private var sending = false
    /// The Mac's Clear empties the shared chat; this phone's own Oracle answers live in a
    /// separate store with no clear, so they are hidden up to this moment instead.
    /// "<host id> <seconds>": a clear on one Mac doesn't hide another Mac's answers.
    @AppStorage("ducky.ask.cleared") private var cleared = ""

    private enum Entry: Identifiable {
        case analysis(AnalysisReceipt), chat(OracleExchange)
        var id: String { switch self { case .analysis(let r): return "a:" + r.id; case .chat(let e): return "c:" + e.id } }
        var at: Int64 { switch self { case .analysis(let r): return r.createdAt; case .chat(let e): return e.at } }
    }

    private var current: Bool { analysis.scope == .oracle }
    private var denied: Bool { current && (!analysis.allowed || analysis.state == .denied) }
    private var entries: [Entry] {
        let parts = cleared.split(separator: " ")
        let since = parts.count == 2 && String(parts[0]) == model.host?.hostID ? Int64((Double(parts[1]) ?? 0) * 1000) : 0
        let asked = current ? analysis.history.filter { $0.createdAt > since }.map(Entry.analysis) : []
        return (asked + model.oracleChat.map(Entry.chat)).sorted { $0.at < $1.at }
    }
    private var target: AgentStatus? {
        let draft = analysis.draft.trimmingCharacters(in: .whitespaces)
        guard draft.hasPrefix("@"), let space = draft.firstIndex(of: " ") else { return nil }
        let name = draft[draft.index(after: draft.startIndex)..<space]
        return model.snapshot?.sessions.first { $0.name.caseInsensitiveCompare(name) == .orderedSame }
    }
    private var canSubmit: Bool {
        if analysis.draft.hasPrefix("@") { return analysis.live && !sending && target != nil && model.snapshot?.allows("session:send") == true }
        return current && analysis.canAsk
    }

    var body: some View {
        VStack(spacing: 0) {
            BackBar(title: "Ask DuckTerm", back: back) {
                Button("Clear") { Task { await clear() } }
                    .font(Mono.sans(13)).foregroundStyle(Mono.muted).frame(minWidth: 44, minHeight: 44).buttonStyle(.plain)
                    .disabled(denied || entries.isEmpty || !analysis.live).accessibilityIdentifier("ask-clear")
            }
            if denied {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Questions are off for this iPhone").font(Mono.sans(15, .medium)).foregroundStyle(Mono.text)
                    Text("To turn them on, pair again from DuckTerm on your Mac.").font(Mono.sans(14)).foregroundStyle(Mono.muted)
                }.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).padding(16)
                    .accessibilityIdentifier("analysis-denied")
            } else {
                feed
                suggestions
                composer
            }
        }
        .background(Mono.background)
        .task { await analysis.select(.oracle) }
        // An agent answers in its own time: check while something is waiting and Ask is open.
        .task {
            await model.refreshOracleChat()
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 5_000_000_000)
                if model.oracleChat.contains(where: \.awaitingReply) { await model.refreshOracleChat() }
            }
        }
        .accessibilityIdentifier("ask-panel")
    }

    private var feed: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if entries.isEmpty && analysis.receipt == nil && analysis.submission == nil {
                        Text(analysis.state == .loading ? "Loading…" : "Ask about every session on this Mac, or start with @ and an agent's name to message it.")
                            .font(Mono.sans(14)).foregroundStyle(Mono.muted)
                    }
                    ForEach(entries) { entry in
                        switch entry {
                        case .analysis(let receipt): exchange(receipt)
                        case .chat(let item): chat(item)
                        }
                    }
                    if current {
                        if let receipt = analysis.receipt { exchange(receipt) }
                        else if let submission = analysis.submission {
                            question(submission.question)
                            Text(analysis.state == .submitting ? "Sending to your Mac…" : "Receipt unconfirmed. Check your Mac before asking again.")
                                .font(Mono.sans(13)).foregroundStyle(Mono.muted)
                        }
                    }
                    if let error = routeError ?? (current ? analysis.error : nil) {
                        Text(error).font(Mono.sans(13)).foregroundStyle(Mono.amber)
                    }
                    Color.clear.frame(height: 1).id("ask-bottom")
                }.padding(16).frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollDismissesKeyboard(.interactively)
            .onAppear { proxy.scrollTo("ask-bottom", anchor: .bottom) }
            .onChange(of: analysis.revision) { _ in withAnimation { proxy.scrollTo("ask-bottom", anchor: .bottom) } }
            .onChange(of: model.oracleChat) { _ in withAnimation { proxy.scrollTo("ask-bottom", anchor: .bottom) } }
        }
    }

    private func question(_ text: String) -> some View {
        Text(text).font(Mono.sans(14)).foregroundStyle(Mono.text).textSelection(.enabled)
            .padding(.horizontal, 12).padding(.vertical, 8).background(Mono.bubble)
            .frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 56)
    }

    private func exchange(_ receipt: AnalysisReceipt) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            question(receipt.question)
            if let answer = receipt.answer {
                FormattedReply(text: answer, messageID: "ask-" + receipt.id).equatable()
                    .foregroundStyle(Mono.body).tint(Mono.text)
            } else if receipt.pending {
                Text(receipt.status == .queued ? "Waiting for your Mac…" : "Your Mac is answering…")
                    .font(Mono.sans(13)).foregroundStyle(Mono.muted)
            } else {
                Text("Your Mac couldn’t answer this question.").font(Mono.sans(13)).foregroundStyle(Mono.amber)
            }
        }.accessibilityElement(children: .contain).accessibilityIdentifier("analysis-exchange:" + receipt.id)
    }

    private func chat(_ item: OracleExchange) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            question(item.q)
            if let a = item.a {
                FormattedReply(text: a, messageID: "chat-" + item.id).equatable()
                    .foregroundStyle(Mono.body).tint(Mono.text)
            }
            if let to = item.to {
                if let reply = item.reply, reply.status == "answered" {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("\(to) answered").monoLabel()
                        Text(reply.answer ?? "Open \(to) to read the answer.").font(Mono.sans(14))
                            .foregroundStyle(reply.answer == nil ? Mono.muted : Mono.body).textSelection(.enabled)
                    }.padding(.horizontal, 12).padding(.vertical, 10).frame(maxWidth: .infinity, alignment: .leading)
                        .overlay(Rectangle().stroke(Mono.hairline, lineWidth: 1))
                        .accessibilityIdentifier("chat-reply:" + item.id)
                } else if let reply = item.reply, reply.settled {
                    Text("\(to)'s message was \(reply.status); it will not answer.").font(Mono.sans(13)).foregroundStyle(Mono.muted)
                } else {
                    Text("Waiting for \(to) to answer\(item.reply?.status == "accepted" ? " (it has started)" : "")…")
                        .font(Mono.sans(13)).foregroundStyle(Mono.muted)
                }
            }
        }.accessibilityElement(children: .contain).accessibilityIdentifier("chat-exchange:" + item.id)
    }

    private var suggestions: some View {
        HStack(spacing: 6) {
            ForEach(["What needs my attention?", "What changed today?"], id: \.self) { text in
                Button { analysis.setDraft(text); focused = true } label: {
                    Text(text).font(Mono.sans(13)).foregroundStyle(Mono.body).lineLimit(1)
                        .padding(.horizontal, 10).frame(height: 32).overlay(Rectangle().stroke(Mono.hairline, lineWidth: 1))
                }.buttonStyle(.plain).frame(minHeight: 44)
            }
            Spacer(minLength: 0)
        }.padding(.horizontal, 16).disabled(!analysis.live)
    }

    private var composer: some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("", text: Binding(get: { current ? analysis.draft : "" }, set: { analysis.setDraft($0); routeError = nil }),
                      prompt: Text("Ask about your teams, or @ a session…").foregroundColor(Mono.faint), axis: .vertical)
                .font(Mono.sans(15)).foregroundStyle(Mono.text).lineLimit(1...4)
                .padding(.horizontal, 12).padding(.vertical, 11).frame(minHeight: 44)
                .background(Mono.raised).overlay(Rectangle().stroke(Mono.edge, lineWidth: 1))
                .focused($focused).disabled(!analysis.live || !current)
                .accessibilityIdentifier("analysis-composer")
            Button { Task { await submit() } } label: {
                Text("Ask").font(Mono.sans(14, .medium)).foregroundStyle(Mono.background)
                    .padding(.horizontal, 16).frame(height: 44).background(canSubmit ? Mono.text : Mono.faint)
            }.buttonStyle(.plain).disabled(!canSubmit).accessibilityIdentifier("analysis-send")
        }.padding(.horizontal, 16).padding(.top, 10).padding(.bottom, 10).hairline(.top)
    }

    private func clear() async {
        do {
            try await model.clearOracleChat()
            if let host = model.host?.hostID { cleared = "\(host) \(Date().timeIntervalSince1970)" }
            routeError = nil
        } catch { routeError = "Couldn’t clear the chat. Try again." }
    }

    private func submit() async {
        guard analysis.draft.hasPrefix("@") else { await analysis.ask(); return }
        guard let session = target else { routeError = "No agent by that name on this Mac."; return }
        let draft = analysis.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        let text = String(draft[(draft.firstIndex(of: " ") ?? draft.endIndex)...]).trimmingCharacters(in: .whitespaces)
        sending = true
        defer { sending = false }
        do {
            try await model.askAgent(text, sessionID: session.id)
            analysis.setDraft("")
        } catch DuckyError.unavailable(409) {
            routeError = "\(session.name) has ended or has no inbox. Nothing was sent."
        } catch {
            routeError = "Not sent. Check the connection and try again."
        }
    }
}
