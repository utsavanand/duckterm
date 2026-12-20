import CoreGraphics
import Foundation

/// Status colour bucket. Ended covers every finished state; unknown states never borrow a live colour.
public enum ConstellationStatus: Equatable {
    case busy, waiting, idle, ended, unknown
    public init(state: String) {
        switch state {
        case "busy": self = .busy
        case "waiting": self = .waiting
        case "idle": self = .idle
        case "terminated", "stopped", "interrupted": self = .ended
        default: self = .unknown
        }
    }
}

public struct ConstellationNode: Identifiable, Equatable {
    public enum Kind: Equatable { case folder(path: String), agent(AgentStatus) }
    public let id: String
    public let name: String
    public let kind: Kind
    public let parentID: String?
    public let depth: Int
    public internal(set) var children: [String] = []
    public internal(set) var total = 0
    public internal(set) var waiting = 0
    public internal(set) var busy = 0
    public internal(set) var ended = 0
    public var isFolder: Bool { if case .folder = kind { return true } else { return false } }
    public var agent: AgentStatus? { if case .agent(let a) = kind { return a } else { return nil } }
    public var folderPath: String? { if case .folder(let p) = kind { return p } else { return nil } }
}

/// Folder hierarchy for the map. Follows SessionTree's policy: archived and merged
/// sessions are dropped, ended ones count, explicit empty folders stay, and
/// Ungrouped exists only while it holds sessions.
public struct ConstellationTree: Equatable {
    public static let maximumHierarchyDepth = 32
    public static let maximumExpandedNodes = 4096
    public static let maximumPathBytes = 1024
    public static let maximumLabelBytes = 256
    public static func folderID(_ path: String) -> String { "folder:" + path }
    public static func agentID(_ id: String) -> String { "session:" + id }
    /// Only the presentation is shortened. IDs, folder paths and agents remain unchanged.
    public static func displayLabel(_ value: String) -> String {
        var bytes = Array(value.utf8.prefix(maximumLabelBytes))
        while !bytes.isEmpty {
            if let text = String(bytes: bytes, encoding: .utf8) { return text }
            bytes.removeLast() // At most three incomplete trailing UTF-8 bytes.
        }
        return ""
    }
    public let nodes: [String: ConstellationNode]
    public let roots: [String]
    /// Parents before children, siblings in display order.
    public let order: [String]
    /// Oversize hierarchies retain actual folders/sessions in the existing list,
    /// without synthesizing ancestors or running the map's packing search.
    public let requiresListFallback: Bool

    public init(sessions: [AgentStatus], folders: [String]) {
        let kept = sessions.filter { !["archived", "merged"].contains($0.state) }
        var paths = Set(folders.filter { !$0.isEmpty })
        for s in kept where !s.folder.isEmpty { paths.insert(s.folder) }
        let actualPaths = paths
        let hasUngrouped = kept.contains { $0.folder.isEmpty }
        let remaining = Self.maximumExpandedNodes - kept.count - (hasUngrouped ? 1 : 0)
        var flat = paths.count > remaining || paths.contains { path in
            // Check before split/prefix expansion: even a small response can
            // contain thousands of slash-separated components.
            path.utf8.count > Self.maximumPathBytes ||
                path.utf8.lazy.filter { $0 == 47 }.prefix(Self.maximumHierarchyDepth).count >= Self.maximumHierarchyDepth
        }
        if !flat {
            expansion: for path in actualPaths {
                let pieces = path.split(separator: "/", omittingEmptySubsequences: false)
                if pieces.count > 1 {
                    for i in 1..<pieces.count {
                        paths.insert(pieces.prefix(i).joined(separator: "/"))
                        if paths.count > remaining { flat = true; break expansion }
                    }
                }
            }
        }
        if flat { paths = actualPaths }
        requiresListFallback = flat
        func parentPath(_ path: String) -> String? { path.lastIndex(of: "/").map { String(path[..<$0]) } }
        func byName(_ a: String, _ b: String) -> Bool {
            let c = a.localizedCaseInsensitiveCompare(b)
            return c == .orderedSame ? a < b : c == .orderedAscending
        }
        var nodes: [String: ConstellationNode] = [:]
        let allPaths = paths.union(hasUngrouped ? [""] : [])
        for path in allPaths {
            let depth = flat || path.isEmpty ? 1 : path.split(separator: "/", omittingEmptySubsequences: false).count
            let name = path.isEmpty ? "Ungrouped" : flat ? path : String(path.split(separator: "/", omittingEmptySubsequences: false).last ?? "")
            nodes[Self.folderID(path)] = .init(id: Self.folderID(path), name: Self.displayLabel(name), kind: .folder(path: path),
                                               parentID: flat ? nil : parentPath(path).map(Self.folderID), depth: depth)
        }
        for s in kept {
            let folder = Self.folderID(s.folder)
            nodes[Self.agentID(s.id)] = .init(id: Self.agentID(s.id), name: Self.displayLabel(s.name), kind: .agent(s),
                                              parentID: folder, depth: (nodes[folder]?.depth ?? 0) + 1)
            var cursor: String? = folder
            let status = ConstellationStatus(state: s.state)
            while let id = cursor, var node = nodes[id] {
                node.total += 1
                if status == .waiting { node.waiting += 1 }
                if status == .busy { node.busy += 1 }
                if status == .ended { node.ended += 1 }
                nodes[id] = node
                cursor = node.parentID
            }
        }
        var childFolders: [String: [String]] = [:], childAgents: [String: [AgentStatus]] = [:]
        for path in allPaths where !flat && !path.isEmpty {
            if let parent = parentPath(path) { childFolders[parent, default: []].append(path) }
        }
        for s in kept { childAgents[s.folder, default: []].append(s) }
        for path in allPaths {
            let folders = (childFolders[path] ?? []).sorted(by: byName).map(Self.folderID)
            let agents = (childAgents[path] ?? []).sorted {
                let c = $0.name.localizedCaseInsensitiveCompare($1.name)
                return c == .orderedSame ? $0.id < $1.id : c == .orderedAscending
            }.map { Self.agentID($0.id) }
            nodes[Self.folderID(path)]?.children = folders + agents
        }
        let tops = allPaths.filter { !$0.isEmpty && (flat || !$0.contains("/")) }.sorted(by: byName)
        roots = (hasUngrouped ? [Self.folderID("")] : []) + tops.map(Self.folderID)
        var order: [String] = [], queue = roots
        while !queue.isEmpty {
            let id = queue.removeFirst()
            order.append(id)
            queue += nodes[id]?.children ?? []
        }
        self.nodes = nodes
        self.order = order
    }

    /// Real folders at every depth; Ungrouped is a bucket, not a folder.
    public var folderCount: Int { nodes.values.filter { ($0.folderPath ?? "").isEmpty == false }.count }
    public var emptyFolderCount: Int { nodes.values.filter { ($0.folderPath ?? "").isEmpty == false && $0.total == 0 }.count }

    /// Folder ids from the top level down to the node's parent.
    public func ancestors(of id: String) -> [String] {
        var out: [String] = [], cursor = nodes[id]?.parentID
        while let c = cursor, let node = nodes[c] { out.insert(c, at: 0); cursor = node.parentID }
        return out
    }
}

/// Rebuild only when snapshot content changes, never from an animation frame.
public struct ConstellationProjection {
    private var sessions: [AgentStatus] = []
    private var folders: [String] = []
    public private(set) var tree = ConstellationTree(sessions: [], folders: [])
    public init() {}
    @discardableResult public mutating func update(sessions: [AgentStatus], folders: [String]) -> Bool {
        guard sessions != self.sessions || folders != self.folders else { return false }
        self.sessions = sessions; self.folders = folders
        tree = ConstellationTree(sessions: sessions, folders: folders)
        return true
    }
}

/// Map navigation that survives refreshes. Agent selection itself lives in SessionModel.
public struct ConstellationNav: Equatable {
    public enum Mode: Equatable { case map, oracle }
    public var mode: Mode = .map
    /// Folder ids, outermost first. The last one is the current focus.
    public var path: [String] = []
    public var asking = false
    public init() {}

    public mutating func focus(_ folderID: String, in tree: ConstellationTree) {
        mode = .map; asking = false
        path = tree.ancestors(of: folderID) + [folderID]
    }

    /// Repairs state after a refresh. Returns the agent id still safe to keep selected:
    /// a deleted agent is dropped (never swapped for another), a moved one pulls the path along.
    public mutating func reconcile(with tree: ConstellationTree, selectedSession: String?) -> String? {
        // Keep the longest prefix that is still a real parent chain from the top level.
        var kept: [String] = []
        for id in path {
            guard let node = tree.nodes[id], node.isFolder, node.parentID == kept.last else { break }
            kept.append(id)
        }
        path = kept
        if asking && path.isEmpty { asking = false }
        guard let session = selectedSession else { return nil }
        let id = ConstellationTree.agentID(session)
        guard tree.nodes[id] != nil else { return nil }
        let wanted = tree.ancestors(of: id)
        if path != wanted && mode == .map { path = wanted }
        return session
    }
}

/// Splits the stage between the side panels and the map.
public struct ConstellationFrame: Equatable {
    public let left: CGFloat
    public let right: CGFloat
    public let map: CGRect
    public var showsMap: Bool { map.width >= 120 && map.height >= 120 }

    /// `chat` false is a read-only overview: the facts panel stays, no conversation column.
    public init(stage: CGSize, panelsOpen: Bool, composing: Bool, chat: Bool = true) {
        let w = stage.width, h = stage.height
        // Below 700pt the details fold into a strip above the chat so the map keeps a usable width.
        var l: CGFloat = w < 700 ? 0 : w < 860 ? 162 : 170
        var r: CGFloat = w < 700 ? 280 : w < 860 ? 292 : 320
        if composing { l = 0; r = (w * (w < 700 ? 0.6 : 0.55)).rounded() }
        // A phone keyboard in landscape leaves a strip too short for both; a narrow chat column
        // there wraps every line, so the chat takes the width until the keyboard closes.
        if composing && h < 260 { r = w }
        if !chat { l = max(l, 136); r = 0 }
        if !panelsOpen { l = 0; r = 0 }
        left = l; right = r
        map = CGRect(x: l + 8, y: 2, width: max(0, w - l - r - 16), height: max(0, h - 6))
    }
}
