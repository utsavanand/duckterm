import CoreGraphics
import XCTest
@testable import DuckyCore

final class TileLayoutTests: XCTestCase {
    // The owner's top-level folders on 2026-12-15, largest first.
    private let owner: [Double] = [36, 7, 5, 4, 3, 3, 2, 2, 1, 1, 1, 1, 1]

    func testTilesFillTheMapWithoutOverlapAndInProportion() {
        for rect in [CGRect(x: 0, y: 0, width: 390, height: 600), CGRect(x: 8, y: 2, width: 520, height: 300)] {
            let tiles = TileLayout.squarify(owner, in: rect, gap: 0)
            XCTAssertEqual(tiles.count, owner.count)
            for (i, tile) in tiles.enumerated() {
                XCTAssertTrue(rect.insetBy(dx: -0.01, dy: -0.01).contains(tile), "\(tile) leaves \(rect)")
                let share = Double(tile.width * tile.height) / Double(rect.width * rect.height)
                XCTAssertEqual(share, owner[i] / owner.reduce(0, +), accuracy: 0.001)
                for other in tiles[(i + 1)...] {
                    XCTAssertLessThan(tile.intersection(other).width * tile.intersection(other).height, 0.01)
                }
            }
        }
    }

    func testTilesStayCloseToSquareSoNamesFitInEitherOrientation() {
        // The map's room on the smallest supported phone (iPhone SE), upright and sideways.
        for size in [CGSize(width: 375, height: 510), CGSize(width: 635, height: 290)] {
            let tiles = TileLayout.tiles(owner, in: CGRect(origin: .zero, size: size))
            let worst = tiles.map { max($0.width, $0.height) / min($0.width, $0.height) }.max() ?? 0
            XCTAssertLessThan(worst, 4, "a sliver tile at \(size)")
            XCTAssertTrue(TileLayout.fits(tiles))
        }
    }

    func testAGapSeparatesNeighboursButNotTheOuterEdge() {
        let rect = CGRect(x: 0, y: 0, width: 300, height: 300)
        let tiles = TileLayout.squarify([1, 1, 1, 1], in: rect, gap: 2)
        XCTAssertEqual(tiles.map(\.minX).min(), 0)
        XCTAssertEqual(tiles.map(\.maxY).max() ?? 0, 300, accuracy: 0.01)
        for (i, tile) in tiles.enumerated() {
            for other in tiles[(i + 1)...] { XCTAssertTrue(tile.intersection(other).isNull) }
        }
    }

    func testTilesKeepTheCallersOrderWhateverTheirSize() {
        let rect = CGRect(x: 0, y: 0, width: 375, height: 510)
        let tiles = TileLayout.tiles([1, 36, 3], in: rect)
        XCTAssertGreaterThan(tiles[1].width * tiles[1].height, tiles[2].width * tiles[2].height)
        XCTAssertGreaterThan(tiles[2].width * tiles[2].height, tiles[0].width * tiles[0].height)
    }

    func testSmallFoldersKeepATappableTileBesideABigOne() {
        let rect = CGRect(x: 0, y: 0, width: 375, height: 510)
        let plain = TileLayout.squarify([120, 1, 1, 1, 1, 1, 1], in: rect)
        let floored = TileLayout.tiles([120, 1, 1, 1, 1, 1, 1], in: rect)
        XCTAssertFalse(TileLayout.fits(plain), "the case the floor exists for")
        XCTAssertTrue(TileLayout.fits(floored))
        XCTAssertGreaterThan(floored[0].width * floored[0].height, floored[1].width * floored[1].height * 5,
                             "the big folder still reads as the big one")
    }

    func testAThinLastStripGetsMoreRoomUntilItCanBeTapped() {
        // The UI fixture's top level on an iPhone 16 Pro, where the plain floor left a 44pt sliver.
        let tiles = TileLayout.tiles([24, 9, 6, 3, 3, 3, 1], in: CGRect(x: 0, y: 0, width: 402, height: 700))
        XCTAssertTrue(TileLayout.fits(tiles), "\(tiles.map { min($0.width, $0.height) })")
    }

    func testACrowdedFolderIsNotTappableAsTiles() {
        let tiles = TileLayout.tiles(Array(repeating: 1, count: 200), in: CGRect(x: 0, y: 0, width: 390, height: 600))
        XCTAssertFalse(TileLayout.fits(tiles))
    }

    func testNothingToLayOutOrNoRoomGivesEmptyTiles() {
        XCTAssertEqual(TileLayout.squarify([], in: CGRect(x: 0, y: 0, width: 100, height: 100)), [])
        XCTAssertEqual(TileLayout.squarify([1, 2], in: .zero), [.zero, .zero])
    }

    func testFoldersWeighByTheirSessionsAndEmptyOnesStillShow() {
        func session(_ id: String) -> AgentStatus {
            try! JSONDecoder().decode(AgentStatus.self, from: JSONSerialization.data(withJSONObject: [
                "id": id, "name": id, "folder": "Work", "state": "idle", "runtime": "codex",
                "observed_at": 1, "approval_visibility": "terminal_only"]))
        }
        let tree = ConstellationTree(sessions: [session("a"), session("b")], folders: ["Work", "Empty"])
        XCTAssertEqual(TileLayout.weight(tree.nodes[ConstellationTree.folderID("Work")]!), 2)
        XCTAssertEqual(TileLayout.weight(tree.nodes[ConstellationTree.folderID("Empty")]!), 1)
        XCTAssertEqual(TileLayout.weight(tree.nodes[ConstellationTree.agentID("a")]!), 1)
    }
}
