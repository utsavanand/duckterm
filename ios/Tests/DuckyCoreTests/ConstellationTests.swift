import CoreGraphics
import XCTest
@testable import DuckyCore

private func session(_ id: String, _ folder: String, _ state: String = "idle", name: String? = nil) -> AgentStatus {
    try! JSONDecoder().decode(AgentStatus.self, from: JSONSerialization.data(withJSONObject: [
        "id": id, "name": name ?? id, "folder": folder, "state": state, "runtime": "codex",
        "observed_at": 1, "approval_visibility": "terminal_only"]))
}

/// The design-review sample: 23 live sessions, 7 top-level folders, 3 of them empty.
private func sampleSessions() -> [AgentStatus] {
    let core = ["main-dev", "ui-dev", "perf-dev", "security", "main-qa", "evals-dev"]
    let features = ["duckterm-lite", "connectors-dev", "duckterm-byok", "agent-auth", "checkpoints",
                    "session-memory", "workstreams", "artifacts", "pr-review"]
    let states = ["ui-dev": "busy", "main-qa": "terminated", "connectors-dev": "waiting", "duckterm-byok": "waiting", "checkpoints": "busy"]
    return core.map { session("core-" + $0, "DuckTerm/Core", states[$0] ?? "idle", name: $0) }
        + features.map { session($0, "DuckTerm/Features", states[$0] ?? "idle") }
        + [session("release-dev", "DuckTerm", "waiting"), session("product", "DuckTerm"), session("architect", "DuckTerm"),
           session("job-search", "Bodhbytes", "waiting"), session("bb-ui-dev", "Bodhbytes", name: "ui-dev"), session("main", "Bodhbytes"),
           session("kickoff", "ARK"), session("utsava", "")]
}
private let sampleFolders = ["DuckTerm", "DuckTerm/Core", "DuckTerm/Features", "Bodhbytes", "ARK", "Agent Olympics", "Desktop productivity", "Bodhbit"]
private func f(_ path: String) -> String { ConstellationTree.folderID(path) }
private func a(_ id: String) -> String { ConstellationTree.agentID(id) }

/// Landscape stages after safe areas and the 44pt top bar.
private let stages: [(String, CGSize)] = [
    ("667x375", CGSize(width: 635, height: 323)), ("812x375", CGSize(width: 724, height: 310)),
    ("852x393", CGSize(width: 734, height: 328)), ("932x430", CGSize(width: 814, height: 365)),
]

final class ConstellationTreeTests: XCTestCase {
    func testCountsComeFromDescendantsWithoutDoubleCounting() {
        let tree = ConstellationTree(sessions: sampleSessions(), folders: sampleFolders)
        XCTAssertEqual(tree.roots.map { tree.nodes[$0]!.name },
                       ["Ungrouped", "Agent Olympics", "ARK", "Bodhbit", "Bodhbytes", "Desktop productivity", "DuckTerm"])
        let duckterm = tree.nodes[f("DuckTerm")]!
        XCTAssertEqual([duckterm.total, duckterm.waiting, duckterm.busy, duckterm.ended], [18, 3, 2, 1])
        XCTAssertEqual(duckterm.children, [f("DuckTerm/Core"), f("DuckTerm/Features"), a("architect"), a("product"), a("release-dev")])
        XCTAssertEqual(tree.roots.reduce(0) { $0 + tree.nodes[$1]!.total }, 23)
        XCTAssertEqual(tree.nodes[f("Agent Olympics")]!.total, 0)
        XCTAssertEqual(tree.ancestors(of: a("duckterm-lite")), [f("DuckTerm"), f("DuckTerm/Features")])
    }

    func testOverviewCountsRealFoldersAtEveryDepthAndNotUngrouped() {
        let tree = ConstellationTree(sessions: sampleSessions() + [session("deep", "DuckTerm/Core/Perf")],
                                     folders: sampleFolders + ["DuckTerm/Archive", "DuckTerm/Archive/2025"])
        // DuckTerm, Core, Perf, Features, Archive, 2025, Bodhbytes, ARK, Agent Olympics, Desktop productivity, Bodhbit.
        XCTAssertEqual(tree.folderCount, 11)
        XCTAssertNotNil(tree.nodes[f("")], "Ungrouped exists but is not counted as a folder")
        XCTAssertEqual(tree.emptyFolderCount, 5, "Archive, 2025 and the three empty top-level folders")
        XCTAssertEqual(tree.roots.reduce(0) { $0 + tree.nodes[$1]!.total }, 24, "sessions still summed once, from the roots")
    }

    func testArchivedDroppedEndedCountedAndUngroupedOnlyWithSessions() {
        let tree = ConstellationTree(sessions: [session("x", "Work", "archived"), session("y", "Work", "stopped"), session("z", "Deep/A/B")],
                                     folders: ["Empty"])
        XCTAssertNil(tree.nodes[a("x")])
        XCTAssertEqual(tree.nodes[f("Work")]!.ended, 1)
        XCTAssertNil(tree.nodes[f("")], "no Ungrouped without ungrouped sessions")
        XCTAssertEqual(tree.nodes[f("Deep/A")]!.children, [f("Deep/A/B")], "missing intermediate folders are synthesised")
        XCTAssertEqual(tree.nodes[f("Deep")]!.total, 1)
        XCTAssertEqual(tree.roots, [f("Deep"), f("Empty"), f("Work")])
    }
}

final class ConstellationNavTests: XCTestCase {
    func testReconcileNeverSwapsInAnotherSession() {
        let tree = ConstellationTree(sessions: sampleSessions(), folders: sampleFolders)
        var nav = ConstellationNav(); nav.focus(f("DuckTerm/Features"), in: tree)
        let gone = ConstellationTree(sessions: sampleSessions().filter { $0.id != "duckterm-lite" }, folders: sampleFolders)
        XCTAssertNil(nav.reconcile(with: gone, selectedSession: "duckterm-lite"))
        XCTAssertEqual(nav.path, [f("DuckTerm"), f("DuckTerm/Features")], "folder focus survives the deleted agent")

        let moved = ConstellationTree(sessions: sampleSessions().map { $0.id == "duckterm-lite" ? session("duckterm-lite", "Bodhbytes") : $0 }, folders: sampleFolders)
        XCTAssertEqual(nav.reconcile(with: moved, selectedSession: "duckterm-lite"), "duckterm-lite")
        XCTAssertEqual(nav.path, [f("Bodhbytes")], "the map follows a moved agent")
    }

    func testReconcileTrimsRemovedOrReparentedFolders() {
        let tree = ConstellationTree(sessions: sampleSessions(), folders: sampleFolders)
        var nav = ConstellationNav(); nav.focus(f("DuckTerm/Features"), in: tree); nav.asking = true
        let noFeatures = ConstellationTree(sessions: sampleSessions().filter { !$0.folder.hasSuffix("Features") },
                                           folders: sampleFolders.filter { !$0.hasSuffix("Features") })
        XCTAssertNil(nav.reconcile(with: noFeatures, selectedSession: nil))
        XCTAssertEqual(nav.path, [f("DuckTerm")])
        XCTAssertTrue(nav.asking, "asking stays on the surviving folder")
        let empty = ConstellationTree(sessions: [], folders: [])
        _ = nav.reconcile(with: empty, selectedSession: nil)
        XCTAssertEqual(nav.path, [])
        XCTAssertFalse(nav.asking)
    }
}

final class ConstellationFrameTests: XCTestCase {
    func testReadOnlyOverviewKeepsFactsAndDropsTheChatColumn() {
        for (size, stage) in stages {
            let frame = ConstellationFrame(stage: stage, panelsOpen: true, composing: false, chat: false)
            XCTAssertEqual(frame.right, 0, size)
            XCTAssertGreaterThanOrEqual(frame.left, 136, "\(size): the overview facts stay even on small phones")
            XCTAssertGreaterThan(frame.map.width, ConstellationFrame(stage: stage, panelsOpen: true, composing: false).map.width, size)
        }
    }

    func testKeyboardGivesTheChatPriority() {
        let typing = ConstellationFrame(stage: CGSize(width: 734, height: 328), panelsOpen: true, composing: true)
        XCTAssertEqual(typing.left, 0)
        XCTAssertTrue(typing.showsMap)
        // Landscape keyboards leave 150–240pt depending on the phone and the suggestion bar.
        for height in [150.0, 200, 240] {
            let short = ConstellationFrame(stage: CGSize(width: 734, height: height), panelsOpen: true, composing: true)
            XCTAssertEqual(short.right, 734, "\(height)")
            XCTAssertFalse(short.showsMap, "\(height)")
        }
        let closed = ConstellationFrame(stage: CGSize(width: 734, height: 200), panelsOpen: true, composing: false)
        XCTAssertTrue(closed.showsMap, "the map returns when the keyboard closes")
    }
}

final class ConstellationBoundsTests: XCTestCase {
    func testDepthBoundaryKeepsNormalHierarchyAndFlattensBeforeExpansion() {
        let path = Array(repeating: "a", count: 32).joined(separator: "/")
        let normal = ConstellationTree(sessions: [session("normal", path)], folders: [])
        XCTAssertFalse(normal.requiresListFallback)
        XCTAssertEqual(normal.folderCount, 32)
        XCTAssertEqual(normal.ancestors(of: a("normal")).count, 32)

        let deep = Array(repeating: "a", count: 3000).joined(separator: "/")
        let value = session("same-agent", deep, "waiting")
        let bounded = ConstellationTree(sessions: [value], folders: ["Explicit empty", deep])
        XCTAssertTrue(bounded.requiresListFallback)
        XCTAssertEqual(bounded.nodes.count, 3, "Only actual folders plus the original agent survive")
        XCTAssertEqual(bounded.nodes[f(deep)]?.folderPath, deep)
        XCTAssertEqual(bounded.nodes[a("same-agent")]?.agent, value)
        XCTAssertEqual(bounded.ancestors(of: a("same-agent")), [f(deep)])
        XCTAssertEqual(bounded.nodes[f(deep)]?.waiting, 1)
        XCTAssertNil(bounded.nodes[f("a")], "Do not synthesize thousands of prefixes")
    }

    func testExpandedNodeBudgetFallsBackWithoutLosingActualFolders() {
        func path(_ i: Int) -> String { (["root-\(i)"] + Array(repeating: "a", count: 31)).joined(separator: "/") }
        let paths = (0..<129).map(path)
        let boundary = ConstellationTree(sessions: [], folders: Array(paths.prefix(128)))
        XCTAssertFalse(boundary.requiresListFallback)
        XCTAssertEqual(boundary.nodes.count, 4096)
        let bounded = ConstellationTree(sessions: [], folders: paths)
        XCTAssertTrue(bounded.requiresListFallback)
        XCTAssertEqual(Set(bounded.roots), Set(paths.map(f)))
        XCTAssertEqual(bounded.nodes.count, paths.count)
        XCTAssertEqual(bounded.folderCount, paths.count)
    }

    func testFlatFallbackPreservesProtocolMaximumActualSessionsAndFolders() {
        let long = String(repeating: "a/", count: 40)
        let sessions = (0..<1000).map { session("agent-\($0)", long + "session-\($0)", $0 % 2 == 0 ? "busy" : "terminated") }
        let folders = (0..<1000).map { "Empty-\($0)" }
        let tree = ConstellationTree(sessions: sessions, folders: folders)
        XCTAssertTrue(tree.requiresListFallback)
        XCTAssertEqual(tree.nodes.count, 3000)
        XCTAssertEqual(tree.roots.count, 2000)
        XCTAssertEqual(tree.order.count, 3000)
        XCTAssertEqual(tree.roots.reduce(0) { $0 + tree.nodes[$1]!.total }, 1000)
        XCTAssertEqual(tree.roots.reduce(0) { $0 + tree.nodes[$1]!.busy }, 500)
        XCTAssertEqual(tree.roots.reduce(0) { $0 + tree.nodes[$1]!.ended }, 500)
        XCTAssertEqual(Set(tree.nodes.values.compactMap { $0.agent?.id }), Set(sessions.map(\.id)))
        XCTAssertTrue(folders.allSatisfy { tree.nodes[f($0)] != nil })
    }

    func testOversizeHierarchyFallsBackToTheListAndKeepsOracleFacts() {
        let deep = Array(repeating: "a", count: 3000).joined(separator: "/")
        let tree = ConstellationTree(sessions: [session("agent", deep)], folders: ["Empty", deep])
        XCTAssertTrue(tree.requiresListFallback)
        XCTAssertEqual(tree.folderCount, 2)
        XCTAssertEqual(tree.emptyFolderCount, 1)
    }

    func testUTF8LabelAndPathBoundsNeverAlterRoutingIdentity() {
        let path = String(repeating: "p", count: 1024)
        XCTAssertFalse(ConstellationTree(sessions: [], folders: [path]).requiresListFallback)
        XCTAssertTrue(ConstellationTree(sessions: [], folders: [path + "p"]).requiresListFallback)
        let name = "a" + String(repeating: "🦆", count: 10000)
        let original = session("id-" + name, path + "p", name: name)
        let tree = ConstellationTree(sessions: [original], folders: [])
        let projected = tree.nodes[a(original.id)]!
        XCTAssertLessThanOrEqual(projected.name.utf8.count, 256)
        XCTAssertFalse(projected.name.contains("�"))
        XCTAssertEqual(projected.agent, original)
        XCTAssertEqual(tree.nodes[f(original.folder)]?.folderPath, original.folder)
        XCTAssertEqual(ConstellationTree.displayLabel("Regular name"), "Regular name")
    }

    func testProjectionReusesUnchangedContentAndDropsOldHostState() {
        var projection = ConstellationProjection()
        let old = session("same-id", "Old folder", "waiting")
        XCTAssertTrue(projection.update(sessions: [old], folders: ["Empty"]))
        let initial = projection.tree
        for _ in 0..<120 {
            XCTAssertFalse(projection.update(sessions: [old], folders: ["Empty"]))
            XCTAssertEqual(projection.tree, initial)
        }
        let changed = session("same-id", "New folder", "busy")
        XCTAssertTrue(projection.update(sessions: [changed], folders: []))
        XCTAssertNil(projection.tree.nodes[f("Old folder")])
        XCTAssertEqual(projection.tree.nodes[a("same-id")]?.agent, changed)
        XCTAssertTrue(projection.update(sessions: [], folders: []))
        XCTAssertTrue(projection.tree.nodes.isEmpty)
    }

    func testFallbackNavigationKeepsOriginalAgentAndFolderIdentity() {
        let deep = Array(repeating: "a", count: 3000).joined(separator: "/")
        let tree = ConstellationTree(sessions: [session("first", deep), session("second", "Other")], folders: [])
        var nav = ConstellationNav(); nav.focus(f(deep), in: tree)
        XCTAssertEqual(nav.path, [f(deep)])
        XCTAssertEqual(nav.reconcile(with: tree, selectedSession: "first"), "first")
        XCTAssertEqual(nav.path, [f(deep)])
        let gone = ConstellationTree(sessions: [session("second", "Other")], folders: [deep])
        XCTAssertNil(nav.reconcile(with: gone, selectedSession: "first"))
        XCTAssertEqual(nav.path, [f(deep)], "Never replace a deleted selection with another agent")
    }
}
