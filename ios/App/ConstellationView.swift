import DuckyCore
import SwiftUI
import UIKit

/// Mono lab, as in DuckTeams and DuckWorks (docs/design/design-system.md): flat, square,
/// untinted greys; colour only for status.
private enum Sky {
    static let background = Mono.background
    static let panel = Mono.raised
    static let raise = Mono.bubble
    static let line = Mono.hairline
    static let text = Mono.text
    static let body = Mono.body
    static let muted = Mono.muted
    static let faint = Mono.faint
    static let amber = Mono.amber
    static let waiting = Color(light: Color(red: 0.761, green: 0.510, blue: 0.043), dark: Color(red: 0.984, green: 0.749, blue: 0.141))
    static let busy = Color(light: Color(red: 0.294, green: 0.361, blue: 1), dark: Color(red: 0.420, green: 0.486, blue: 1))
    static let idle = Color(light: Color(red: 0.082, green: 0.451, blue: 0.278), dark: Color(red: 0.133, green: 0.627, blue: 0.420))
    static let ended = Color(light: Color(red: 0.604, green: 0.627, blue: 0.667), dark: Color(red: 0.420, green: 0.447, blue: 0.502))

    static func status(_ s: ConstellationStatus) -> Color {
        switch s { case .busy: return busy; case .waiting: return waiting; case .idle: return idle; case .ended, .unknown: return ended }
    }
}

/// Map of folders and agents as tiles, upright or sideways. Selection lives in SessionModel;
/// the map only remembers which folder is in focus.
@MainActor
struct ConstellationView<AgentConversation: View, AssistantConversation: View>: View {
    @ObservedObject var model: SessionModel
    var onExit: () -> Void
    var folderQuestionsAvailable: Bool
    /// Shows the Oracle overview (all editions).
    var oracleAvailable: Bool
    /// Allows asking Oracle (Full). Without it Oracle is a read-only overview with no chat column.
    var oracleQuestionsAvailable: Bool
    @Binding var composing: Bool
    private let agentConversation: () -> AgentConversation
    private let assistantConversation: (_ folder: String?, _ close: @escaping () -> Void) -> AssistantConversation

    init(model: SessionModel, onExit: @escaping () -> Void, folderQuestionsAvailable: Bool, oracleAvailable: Bool,
         oracleQuestionsAvailable: Bool = false, composing: Binding<Bool>,
         @ViewBuilder agentConversation: @escaping () -> AgentConversation,
         @ViewBuilder assistantConversation: @escaping (_ folder: String?, _ close: @escaping () -> Void) -> AssistantConversation) {
        self.model = model
        self.onExit = onExit
        self.folderQuestionsAvailable = folderQuestionsAvailable
        self.oracleAvailable = oracleAvailable
        self.oracleQuestionsAvailable = oracleQuestionsAvailable
        _composing = composing
        self.agentConversation = agentConversation
        self.assistantConversation = assistantConversation
    }

    @State private var nav = ConstellationNav()
    @State private var projection = ConstellationProjection()
    @State private var showList = false
    /// The current folder has more members than tiles can hold at a tappable size.
    @State private var crowded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var tree: ConstellationTree { projection.tree }
    private var selectedAgent: String? { nav.mode == .map ? model.selectedSessionID : nil }
    private var panelsOpen: Bool { nav.mode == .oracle || nav.asking || selectedAgent != nil }
    private var chatOpen: Bool { nav.mode == .oracle ? oracleQuestionsAvailable : nav.asking || selectedAgent != nil }
    private var focusedFolder: ConstellationNode? { nav.path.last.flatMap { tree.nodes[$0] } }
    private var stale: Bool { model.phase == .stale }
    private var listing: Bool { showList || crowded || tree.requiresListFallback }

    var body: some View {
        GeometryReader { geo in
            let portrait = geo.size.width < geo.size.height
            VStack(spacing: 0) {
                // Behind a landscape keyboard every row counts; the bar returns with the map.
                if !(composing && geo.size.height < 300) { bar(portrait: portrait) }
                if portrait {
                    portraitStage
                } else {
                    GeometryReader { stage in
                        stageView(ConstellationFrame(stage: stage.size, panelsOpen: panelsOpen, composing: composing, chat: chatOpen))
                    }
                }
            }
        }
        .background(Sky.background.ignoresSafeArea())
        .foregroundStyle(Sky.text)
        .tint(Sky.text)
        .onAppear { updateProjection() }
        .onChange(of: SnapshotContent(model.snapshot)) { _ in updateProjection() }
        .onChange(of: model.selectedSessionID) { _ in reconcile() }
    }

    // MARK: Top bar

    private func bar(portrait: Bool) -> some View {
        HStack(spacing: 2) {
            Button(action: back) {
                Image(systemName: "chevron.left").font(.system(size: 17)).frame(width: 44, height: 44).contentShape(Rectangle())
            }
            .keyboardShortcut(.escape, modifiers: [])
            .accessibilityLabel(backLabel)
            .accessibilityIdentifier("constellation-back")
            .foregroundStyle(Sky.muted)
            if portrait { heading } else { crumbs }
            Spacer(minLength: 6)
            if stale {
                Text(model.reconnecting ? "Reconnecting…" : "Last known").font(.caption2).foregroundStyle(Sky.amber).padding(.trailing, 6)
            }
            if let folder = focusedFolder, folderQuestionsAvailable, nav.mode == .map, !nav.asking, selectedAgent == nil {
                Button(portrait ? "Ask" : "Ask \(folder.name)") { ask() }
                    .accessibilityLabel("Ask \(folder.name)")
                    .accessibilityIdentifier("constellation-ask")
                    .font(.footnote).lineLimit(1).frame(minHeight: 44).padding(.horizontal, 8)
                    .foregroundStyle(Sky.text)
            }
            if oracleAvailable { modeSwitch }
            Button { showList.toggle() } label: {
                Image(systemName: listing ? "square.grid.2x2" : "list.bullet").font(.system(size: 16))
                    .frame(width: 44, height: 44).contentShape(Rectangle())
            }
            .foregroundStyle(Sky.muted)
            .disabled(nav.mode == .oracle || crowded || tree.requiresListFallback)
            .accessibilityLabel(listing ? "Show as map" : "Show as list")
            .accessibilityIdentifier("constellation-list-toggle")
        }
        .frame(height: 44)
        .padding(.horizontal, 4)
        .overlay(alignment: .bottom) { Rectangle().fill(Sky.line).frame(height: 1) }
    }

    private var backLabel: String {
        if selectedAgent != nil { return "Close agent" }
        if nav.asking { return "Close folder question" }
        if nav.mode == .oracle { return "Back to map" }
        if nav.path.count > 1, let parent = tree.nodes[nav.path[nav.path.count - 2]] { return "Back to \(parent.name)" }
        if !nav.path.isEmpty { return "Back to all folders" }
        return "Close map"
    }

    /// Upright there is room for one name: the folder in focus, or All folders.
    private var heading: some View {
        Text(nav.mode == .oracle ? "Oracle" : focusedFolder?.name ?? "All folders")
            .font(.system(size: 16, weight: .medium)).lineLimit(1).truncationMode(.middle)
            .padding(.horizontal, 4)
            .accessibilityAddTraits(.isHeader)
    }

    private var crumbs: some View {
        let path = nav.mode == .oracle ? [] : nav.path
        // Long paths keep the root, the parent and the current folder.
        let shown: [String?] = path.count > 3 ? [nil] + path.suffix(2).map(Optional.some) : path.map(Optional.some)
        return HStack(spacing: 2) {
            if path.isEmpty && nav.mode == .map {
                Text("All folders").font(.footnote).padding(.horizontal, 5)
            } else {
                Button("All folders") { goTo(depth: 0) }.font(.footnote).foregroundStyle(Sky.muted)
                    .frame(minHeight: 44).padding(.horizontal, 5)
                    .accessibilityIdentifier("constellation-crumb:root")
            }
            ForEach(Array(shown.enumerated()), id: \.offset) { _, id in
                Text("/").font(.caption).foregroundStyle(Sky.faint)
                if let id, let node = tree.nodes[id] {
                    if id == path.last && selectedAgent == nil {
                        Text(node.name).font(.footnote).lineLimit(1).padding(.horizontal, 5)
                            .accessibilityAddTraits(.isHeader)
                            .accessibilityIdentifier("constellation-crumb:" + id)
                    } else {
                        Button(node.name) { goTo(depth: (path.firstIndex(of: id) ?? 0) + 1) }
                            .font(.footnote).lineLimit(1).foregroundStyle(Sky.muted)
                            .frame(minHeight: 44).padding(.horizontal, 5)
                            .accessibilityIdentifier("constellation-crumb:" + id)
                    }
                } else {
                    Text("…").font(.footnote).foregroundStyle(Sky.faint)
                }
            }
        }
    }

    private var modeSwitch: some View {
        HStack(spacing: 14) {
            segment("Map", on: nav.mode == .map) { nav.mode = .map; nav.asking = false }
                .accessibilityIdentifier("constellation-mode-map")
            segment("Oracle", on: nav.mode == .oracle) { openOracle() }
                .accessibilityIdentifier("constellation-mode-oracle")
        }
        .padding(.horizontal, 6)
    }

    /// Selection is a 1px underline, as on the Mac's tabs.
    private func segment(_ title: String, on: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.footnote)
                .padding(.vertical, 3)
                .overlay(alignment: .bottom) { Rectangle().fill(on ? Sky.text : .clear).frame(height: 1) }
                .frame(height: 44).contentShape(Rectangle())
        }
        .foregroundStyle(on ? Sky.text : Sky.muted)
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    // MARK: Stages

    /// Upright: the tiles fill the screen and an agent opens in a sheet over the lower part,
    /// with the map still in view above it.
    private var portraitStage: some View {
        GeometryReader { geo in
            let sheet = composing ? geo.size.height : max(320, (geo.size.height * 0.62).rounded())
            ZStack(alignment: .bottom) {
                VStack(spacing: 0) {
                    if nav.mode == .oracle {
                        if oracleQuestionsAvailable {
                            if let text = compactMetadata { strip(text) }
                            assistantConversation(nil) { nav.mode = .map; nav.asking = false; composing = false }
                        } else {
                            ScrollView { metadata.padding(.horizontal, 16).padding(.vertical, 12) }
                                .accessibilityElement(children: .contain).accessibilityLabel("Oracle overview")
                        }
                    } else if nav.asking, let folder = focusedFolder?.folderPath {
                        if let text = compactMetadata { strip(text) }
                        assistantConversation(folder) { nav.asking = false; composing = false }
                    } else {
                        legend
                        // The team stays whole above the sheet rather than hidden under it.
                        mapContent().padding(.bottom, selectedAgent != nil && !composing ? sheet : 0)
                    }
                }
                if selectedAgent != nil {
                    // Typing takes the whole screen so the keyboard never squeezes the conversation.
                    agentConversation()
                        .frame(height: sheet)
                        .background(Sky.panel)
                        .overlay(alignment: .top) { Rectangle().fill(Sky.line).frame(height: 1) }
                        .transition(.move(edge: .bottom))
                        .accessibilityElement(children: .contain)
                        .accessibilityIdentifier("constellation-agent-sheet")
                }
            }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.25), value: selectedAgent)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.25), value: composing)
        }
    }

    private func stageView(_ frame: ConstellationFrame) -> some View {
        ZStack(alignment: .topLeading) {
            if frame.showsMap {
                VStack(spacing: 0) {
                    legend
                    mapContent()
                }
                .frame(width: frame.map.width + 16, height: frame.map.height + 6)
                .offset(x: frame.map.minX - 8)
            }
            if panelsOpen {
                if frame.left > 0 {
                    ScrollView { metadata.padding(.horizontal, 13).padding(.vertical, 10) }
                        .frame(width: frame.left).frame(maxHeight: .infinity)
                        .background(Sky.panel.ignoresSafeArea(edges: [.leading, .bottom]))
                        .overlay(alignment: .trailing) { Rectangle().fill(Sky.line).frame(width: 1) }
                        .transition(.move(edge: .leading).combined(with: .opacity))
                        .accessibilityElement(children: .contain)
                        .accessibilityLabel(nav.mode == .oracle ? "Oracle overview" : nav.asking ? "Folder facts" : "Agent details")
                }
                if frame.right > 0 {
                    rightPanel(frame)
                        .frame(width: frame.right).frame(maxHeight: .infinity)
                        .background(Sky.panel.ignoresSafeArea(edges: [.trailing, .bottom]))
                        .overlay(alignment: .leading) { Rectangle().fill(Sky.line).frame(width: 1) }
                        .frame(maxWidth: .infinity, alignment: .trailing)
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.3), value: panelsOpen)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.25), value: composing)
    }

    @ViewBuilder private func rightPanel(_ frame: ConstellationFrame) -> some View {
        VStack(spacing: 0) {
            if frame.left == 0 && !composing, let text = compactMetadata { strip(text) }
            if nav.mode == .oracle {
                assistantConversation(nil) { nav.mode = .map; nav.asking = false; composing = false }
            } else if nav.asking, let folder = focusedFolder?.folderPath {
                assistantConversation(folder) { nav.asking = false; composing = false }
            } else if selectedAgent != nil {
                agentConversation()
            }
        }
    }

    private func strip(_ text: String) -> some View {
        Text(text).font(.caption).foregroundStyle(Sky.muted).lineLimit(1)
            .frame(maxWidth: .infinity, minHeight: 28, alignment: .leading).padding(.horizontal, 13)
            .overlay(alignment: .bottom) { Rectangle().fill(Sky.line).frame(height: 1) }
    }

    private struct SnapshotContent: Equatable {
        let sessions: [AgentStatus]
        let folders: [String]
        init(_ snapshot: HostSnapshot?) {
            sessions = snapshot?.sessions ?? []
            folders = snapshot?.folders ?? []
        }
    }

    private func updateProjection() {
        let content = SnapshotContent(model.snapshot)
        projection.update(sessions: content.sessions, folders: content.folders)
        if tree.requiresListFallback { showList = true }
        reconcile()
    }

    // MARK: Tiles

    /// Counts for what is on screen, in the status colours the dots use.
    private var legend: some View {
        let scope = focusedFolder.map { [$0] } ?? tree.roots.compactMap { tree.nodes[$0] }
        let waiting = scope.reduce(0) { $0 + $1.waiting }, busy = scope.reduce(0) { $0 + $1.busy }
        let idle = scope.reduce(0) { $0 + $1.total - $1.waiting - $1.busy - $1.ended }
        return HStack(spacing: 12) {
            legendItem("Needs you", waiting, Sky.waiting)
            legendItem("Working", busy, Sky.busy)
            legendItem("Idle", idle, Sky.idle)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12).frame(height: 30)
        .accessibilityElement(children: .combine)
    }

    private func legendItem(_ label: String, _ count: Int, _ color: Color) -> some View {
        HStack(spacing: 5) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text("\(label) \(count)").font(Mono.mono(10.5, .medium)).tracking(0.8).textCase(.uppercase)
                .foregroundStyle(Sky.muted).monospacedDigit()
        }
    }

    private var currentIDs: [String] { focusedFolder?.children ?? tree.roots }

    private func mapContent() -> some View {
        GeometryReader { geo in
            let ids = currentIDs
            let rects = TileLayout.tiles(ids.compactMap { tree.nodes[$0] }.map(TileLayout.weight),
                                            in: CGRect(origin: .zero, size: geo.size), gap: 1)
            // Before the first measurement every tile is empty; that isn't crowding.
            let fits = geo.size.width < 1 || TileLayout.fits(rects)
            Group {
                if showList || tree.requiresListFallback || !fits {
                    memberList
                } else if ids.isEmpty {
                    Text("No sessions yet").font(.caption).foregroundStyle(Sky.muted)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ZStack(alignment: .topLeading) {
                        ForEach(Array(ids.enumerated()), id: \.element) { index, id in
                            if let node = tree.nodes[id] { tile(node, rects[index]) }
                        }
                    }
                    .frame(width: geo.size.width, height: geo.size.height, alignment: .topLeading)
                    // A shape, not a colour: a colour background spills into the safe areas.
                    .background(Rectangle().fill(Sky.line))
                }
            }
            .onAppear { crowded = !fits }
            .onChange(of: fits) { crowded = !$0 }
        }
        .overlay(alignment: .top) { Rectangle().fill(Sky.line).frame(height: 1) }
        .opacity(stale ? 0.7 : 1)
    }

    @ViewBuilder private func tile(_ node: ConstellationNode, _ rect: CGRect) -> some View {
        Group {
            if let agent = node.agent { agentTile(node, agent) } else { folderTile(node, size: rect.size) }
        }
        .frame(width: rect.width, height: rect.height)
        .position(x: rect.midX, y: rect.midY)
    }

    private func agentTile(_ node: ConstellationNode, _ agent: AgentStatus) -> some View {
        let selected = selectedAgent == agent.id
        let status = ConstellationStatus(state: agent.state)
        return Button { tap(node) } label: {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 7) {
                    Circle().fill(Sky.status(status)).frame(width: 7, height: 7)
                    Text(node.name).font(.system(size: 14, weight: .medium)).lineLimit(2)
                }
                Text(agent.stateLabel).font(Mono.mono(10)).tracking(0.6).textCase(.uppercase)
                    .foregroundStyle(status == .waiting ? Sky.amber : Sky.faint).lineLimit(1)
                    .padding(.leading, 14)
            }
            .padding(.horizontal, 12).padding(.vertical, 8)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
            .background(selected ? Sky.raise : Sky.background)
            .overlay(alignment: .leading) { Rectangle().fill(selected ? Sky.text : .clear).frame(width: 2) }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(accessibilityName(node))
        .accessibilityIdentifier("constellation-node:" + node.id)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    /// A folder names itself and counts what needs the owner; a large one shows its
    /// subfolders as tiles of their own, each opened with a tap.
    private func folderTile(_ node: ConstellationNode, size: CGSize) -> some View {
        let header: CGFloat = 50
        let subfolders = node.children.compactMap { tree.nodes[$0] }.filter(\.isFolder)
        let inner = CGRect(x: 10, y: header, width: max(0, size.width - 20), height: max(0, size.height - header - 10))
        let innerRects = size.width >= 170 && size.height >= 150 && !subfolders.isEmpty
            ? TileLayout.tiles(subfolders.map(TileLayout.weight), in: inner, gap: 1) : []
        let nested = !innerRects.isEmpty && TileLayout.fits(innerRects)
        let sub = folderSub(node)
        return ZStack(alignment: .topLeading) {
            Sky.background
            // With its teams shown, the folder's own button is its header: a tap on a team opens that team.
            Button { tap(node) } label: { Sky.background.contentShape(Rectangle()) }
                .buttonStyle(.plain)
                .frame(width: size.width, height: nested ? header : size.height)
                .accessibilityLabel(accessibilityName(node))
                .accessibilityIdentifier("constellation-node:" + node.id)
            VStack(alignment: .leading, spacing: 3) {
                Text(node.name).font(.system(size: 13, weight: .medium)).foregroundStyle(node.total == 0 ? Sky.muted : Sky.text)
                    .lineLimit(nested || size.width < 100 ? 1 : 2)
                Text(sub.0).font(Mono.mono(10, .medium)).tracking(0.6).textCase(.uppercase).foregroundStyle(sub.1).monospacedDigit()
                    .lineLimit(1)
                if !nested { Spacer(minLength: 4); dots(node) }
            }
            .padding(.horizontal, 10).padding(.vertical, 8)
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
            if nested {
                ZStack(alignment: .topLeading) {
                    ForEach(Array(subfolders.enumerated()), id: \.element.id) { index, child in
                        subTile(child, innerRects[index])
                    }
                }
                .frame(width: size.width, height: size.height, alignment: .topLeading)
                .background(alignment: .topLeading) {
                    Sky.line.frame(width: inner.width + 2, height: inner.height + 2).offset(x: inner.minX - 1, y: inner.minY - 1)
                }
            }
        }
        .frame(width: size.width, height: size.height)
        .clipped()
    }

    private func subTile(_ node: ConstellationNode, _ rect: CGRect) -> some View {
        let sub = folderSub(node)
        return Button { tap(node) } label: {
            VStack(alignment: .leading, spacing: 3) {
                Text(node.name).font(Mono.mono(10.5, .medium)).tracking(0.6).textCase(.uppercase)
                    .foregroundStyle(Sky.muted).lineLimit(1)
                Text(sub.0).font(Mono.mono(10)).tracking(0.5).textCase(.uppercase).foregroundStyle(sub.1).monospacedDigit()
                Spacer(minLength: 2)
                dots(node)
            }
            .padding(.horizontal, 8).padding(.vertical, 6)
            .frame(width: rect.width, height: rect.height, alignment: .topLeading)
            .background(Sky.panel)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .position(x: rect.midX, y: rect.midY)
        .accessibilityLabel(accessibilityName(node))
        .accessibilityIdentifier("constellation-node:" + node.id)
    }

    /// One dot per session, needing-you first; a crowded tile says how many more.
    private func dots(_ node: ConstellationNode) -> some View {
        let idle = max(0, node.total - node.waiting - node.busy - node.ended)
        let colors = Array(repeating: Sky.waiting, count: node.waiting) + Array(repeating: Sky.busy, count: node.busy)
            + Array(repeating: Sky.idle, count: idle) + Array(repeating: Sky.ended, count: node.ended)
        let shown = colors.prefix(36)
        return HStack(spacing: 0) {
            FlowDots(colors: Array(shown))
            if colors.count > shown.count {
                Text("+\(colors.count - shown.count)").font(Mono.mono(9.5)).foregroundStyle(Sky.faint).padding(.leading, 4)
            }
        }
        .accessibilityHidden(true)
    }

    private func folderSub(_ node: ConstellationNode) -> (String, Color) {
        if node.total == 0 { return ("Empty", Sky.faint) }
        if node.waiting > 0 { return ("\(node.waiting) need you", Sky.amber) }
        return ("\(node.total) session\(node.total == 1 ? "" : "s")", Sky.faint)
    }

    private func accessibilityName(_ node: ConstellationNode) -> String {
        if let agent = node.agent {
            let folder = agent.folder.isEmpty ? "Ungrouped" : ConstellationTree.displayLabel(agent.folder)
            return "\(node.name), \(agent.stateLabel), in \(folder)"
        }
        var parts = [node.name, node.total == 0 ? "empty" : "\(node.total) session\(node.total == 1 ? "" : "s")"]
        if node.waiting > 0 { parts.append("\(node.waiting) need you") }
        return parts.joined(separator: ", ")
    }

    // MARK: Panels

    @ViewBuilder private var metadata: some View {
        VStack(alignment: .leading, spacing: 0) {
            if nav.mode == .oracle {
                let roots = tree.roots.compactMap { tree.nodes[$0] }
                title("Oracle", sub: "All folders on this Mac", color: Sky.muted)
                fact("Folders", "\(tree.folderCount)")
                fact("Sessions", "\(roots.reduce(0) { $0 + $1.total })")
                fact("Needs you", "\(roots.reduce(0) { $0 + $1.waiting })", amber: true)
                fact("Working", "\(roots.reduce(0) { $0 + $1.busy })")
                fact("Ended", "\(roots.reduce(0) { $0 + $1.ended })")
                fact("Empty folders", "\(tree.emptyFolderCount)")
                if !oracleQuestionsAvailable, model.snapshot?.analysisNotGranted(.oracle) == true {
                    Text("Oracle questions are off for this iPhone. Turn them on from your Mac: DuckTerm → Pair iPhone… → Allow Oracle questions.")
                        .font(.caption).foregroundStyle(Sky.muted).fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 12)
                        .accessibilityIdentifier("constellation-oracle-permission")
                }
            } else if nav.asking, let folder = focusedFolder {
                let subs = tree.order.filter { tree.ancestors(of: $0).contains(folder.id) && tree.nodes[$0]?.isFolder == true }
                title(folder.name, sub: "Question scope", color: Sky.muted)
                fact("Sessions", "\(folder.total)")
                fact("Subfolders", "\(subs.count)")
                fact("Needs you", "\(folder.waiting)", amber: folder.waiting > 0)
                fact("Working", "\(folder.busy)")
                fact("Ended", "\(folder.ended)")
            } else if let agent = model.selectedSession {
                let status = ConstellationStatus(state: agent.state)
                title(ConstellationTree.displayLabel(agent.name), sub: agent.stateLabel, color: status == .waiting ? Sky.amber : Sky.muted, dot: Sky.status(status))
                detail("Harness", ConstellationTree.displayLabel(agent.runtimeLabel))
                detail("Folder", agent.folder.isEmpty ? "Ungrouped" : ConstellationTree.displayLabel(agent.folder).replacingOccurrences(of: "/", with: " / "))
                detail("Last seen", lastSeen(agent.observedAt) + (stale ? " · last known" : ""))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var compactMetadata: String? {
        if nav.mode == .oracle {
            let roots = tree.roots.compactMap { tree.nodes[$0] }
            return "\(tree.folderCount) folders · \(roots.reduce(0) { $0 + $1.total }) sessions · \(roots.reduce(0) { $0 + $1.waiting }) need you"
        }
        if nav.asking, let f = focusedFolder { return "\(f.total) sessions · \(f.waiting) need you · includes subfolders" }
        // The chat header already shows harness and status; the strip adds where and when.
        if let a = model.selectedSession { return "\(a.folder.isEmpty ? "Ungrouped" : ConstellationTree.displayLabel(a.folder).replacingOccurrences(of: "/", with: " / ")) · seen \(lastSeen(a.observedAt))" }
        return nil
    }

    private func title(_ text: String, sub: String, color: Color, dot: Color? = nil) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(text).font(.subheadline.weight(.medium)).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 6) {
                if let dot { Circle().fill(dot).frame(width: 6, height: 6) }
                Text(sub).font(.caption).foregroundStyle(color)
            }
        }
        .padding(.bottom, 8)
        .accessibilityElement(children: .combine)
    }

    private func detail(_ key: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(key).font(.caption2).foregroundStyle(Sky.faint)
            Text(value).font(.caption).fixedSize(horizontal: false, vertical: true)
        }
        .padding(.top, 7)
        .accessibilityElement(children: .combine)
    }

    private func fact(_ key: String, _ value: String, amber: Bool = false) -> some View {
        HStack {
            Text(key).font(.caption)
            Spacer(minLength: 6)
            Text(value).font(.caption.monospacedDigit()).foregroundStyle(amber ? Sky.amber : Sky.text)
        }
        .padding(.vertical, 4)
        .overlay(alignment: .bottom) { Rectangle().fill(Sky.line).frame(height: 1) }
        .accessibilityElement(children: .combine)
    }

    private func lastSeen(_ stamp: Int64) -> String {
        // The server reports milliseconds; tolerate seconds too.
        let seconds = stamp > 100_000_000_000 ? Double(stamp) / 1000 : Double(stamp)
        guard seconds > 0 else { return "Unknown" }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .short
        return formatter.localizedString(for: Date(timeIntervalSince1970: seconds), relativeTo: model.snapshotAt ?? Date())
    }

    private var memberList: some View {
        let ids = currentIDs
        return ScrollView {
            LazyVStack(spacing: 0) {
                if ids.isEmpty { Text("No sessions in this folder").font(.footnote).foregroundStyle(Sky.muted).padding(16) }
                ForEach(ids, id: \.self) { id in
                    if let node = tree.nodes[id] { row(node) }
                }
            }
        }
        .background(Sky.background)
    }

    private func row(_ node: ConstellationNode) -> some View {
        Button { tap(node) } label: {
            HStack(spacing: 11) {
                if let agent = node.agent {
                    Circle().fill(Sky.status(ConstellationStatus(state: agent.state))).frame(width: 7, height: 7).frame(width: 16)
                } else {
                    Image(systemName: "folder").font(.system(size: 13)).foregroundStyle(Sky.muted).frame(width: 16)
                }
                Text(node.name).font(.footnote).lineLimit(1)
                Spacer(minLength: 8)
                if let agent = node.agent {
                    Text(agent.stateLabel).font(.caption).foregroundStyle(agent.state == "waiting" ? Sky.amber : Sky.muted)
                } else {
                    let sub = folderSub(node)
                    Text(sub.0).font(.caption).foregroundStyle(sub.1)
                }
            }
            .padding(.horizontal, 12).frame(minHeight: 46).contentShape(Rectangle())
            .background(selectedAgent != nil && node.agent?.id == selectedAgent ? Sky.raise : .clear)
        }
        .buttonStyle(.plain)
        .overlay(alignment: .bottom) { Rectangle().fill(Sky.line).frame(height: 1) }
        .accessibilityLabel(accessibilityName(node))
        .accessibilityIdentifier("constellation-row:" + node.id)
    }

    // MARK: Navigation

    private func tap(_ node: ConstellationNode) {
        if let agent = node.agent {
            nav.mode = .map
            nav.asking = false
            nav.path = tree.ancestors(of: node.id)
            model.selectSession(selectedAgent == agent.id ? nil : agent.id)
        } else {
            nav.focus(node.id, in: tree)
            model.selectSession(nil)
        }
    }

    private func goTo(depth: Int) {
        nav.mode = .map
        nav.asking = false
        nav.path = Array(nav.path.prefix(depth))
        model.selectSession(nil)
    }

    private func ask() {
        guard folderQuestionsAvailable else { return }
        model.selectSession(nil)
        nav.asking = true
    }

    private func openOracle() {
        model.selectSession(nil)
        nav.asking = false
        nav.mode = .oracle
        showList = false
    }

    /// Undo one step: keyboard, then agent, folder question, Oracle, deepest folder, and finally leave the map.
    private func back() {
        if composing {
            UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
            composing = false
        } else if selectedAgent != nil { model.selectSession(nil) }
        else if nav.asking { nav.asking = false }
        else if nav.mode == .oracle { nav.mode = .map }
        else if !nav.path.isEmpty { nav.path.removeLast() }
        else { onExit() }
    }

    private func reconcile() {
        // Before the first snapshot every folder looks deleted; keep the path until there is data.
        guard model.snapshot != nil else { return }
        let t = tree
        let keep = nav.reconcile(with: t, selectedSession: model.selectedSessionID)
        if model.selectedSessionID != nil, keep == nil { model.selectSession(nil) }
    }
}

/// Status dots that wrap onto as many rows as the tile has room for.
private struct FlowDots: View {
    let colors: [Color]

    var body: some View {
        Canvas { context, size in
            let step: CGFloat = 11, side: CGFloat = 7
            let perRow = max(1, Int((size.width + step - side) / step))
            let rows = max(1, Int((size.height + step - side) / step))
            for (i, color) in colors.prefix(perRow * rows).enumerated() {
                let x = CGFloat(i % perRow) * step, y = CGFloat(i / perRow) * step
                context.fill(Path(ellipseIn: CGRect(x: x, y: y, width: side, height: side)), with: .color(color))
            }
        }
        .frame(minHeight: 7, maxHeight: 40)
    }
}
