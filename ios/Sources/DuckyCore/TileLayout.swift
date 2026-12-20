import CoreGraphics

/// The map's folders and agents as tiles sized by how many sessions each holds.
public enum TileLayout {
    /// The smallest side a tile may have and still be tapped reliably.
    public static let minimumSide: CGFloat = 44

    /// A squarified treemap: one rectangle per weight, in order, filling `rect` with
    /// `gap` between neighbours. Rows are chosen to keep tiles as close to square as
    /// they can be, so names have room in either orientation.
    public static func squarify(_ weights: [Double], in rect: CGRect, gap: CGFloat = 1) -> [CGRect] {
        guard !weights.isEmpty, rect.width > 0, rect.height > 0 else { return weights.map { _ in .zero } }
        let values = weights.map { max($0, 0.0001) }
        let scale = Double(rect.width * rect.height) / values.reduce(0, +)
        var out = [CGRect](repeating: .zero, count: values.count)
        var free = rect, start = 0
        while start < values.count {
            let side = Double(min(free.width, free.height))
            var end = start + 1
            while end < values.count,
                  worst(values[start...end], scale: scale, side: side) <= worst(values[start..<end], scale: scale, side: side) {
                end += 1
            }
            let row = values[start..<end]
            let thickness = CGFloat(row.reduce(0, +) * scale / side)
            var offset: CGFloat = 0
            for (index, value) in zip(start..<end, row) {
                let length = CGFloat(value * scale) / thickness
                out[index] = free.width >= free.height
                    ? CGRect(x: free.minX, y: free.minY + offset, width: thickness, height: length)
                    : CGRect(x: free.minX + offset, y: free.minY, width: length, height: thickness)
                offset += length
            }
            if free.width >= free.height {
                free = CGRect(x: free.minX + thickness, y: free.minY, width: max(0, free.width - thickness), height: free.height)
            } else {
                free = CGRect(x: free.minX, y: free.minY + thickness, width: free.width, height: max(0, free.height - thickness))
            }
            start = end
        }
        // Half the gap comes off each shared edge; outer edges keep the full rectangle.
        return out.map { tile in
            let left = tile.minX > rect.minX + 0.5 ? gap / 2 : 0, top = tile.minY > rect.minY + 0.5 ? gap / 2 : 0
            let right = tile.maxX < rect.maxX - 0.5 ? gap / 2 : 0, bottom = tile.maxY < rect.maxY - 0.5 ? gap / 2 : 0
            return CGRect(x: tile.minX + left, y: tile.minY + top,
                          width: max(0, tile.width - left - right), height: max(0, tile.height - top - bottom))
        }
    }

    /// Tiles for the map: like `squarify`, but small folders get a floor of area so one
    /// busy folder can't push the rest into a list. Squarifying can still leave a thin last
    /// strip, so the floor rises until every tile can be tapped or the floor runs out.
    public static func tiles(_ weights: [Double], in rect: CGRect, gap: CGFloat = 1) -> [CGRect] {
        var placed: [CGRect] = []
        for side in comfortableSides {
            placed = tiles(weights, in: rect, gap: gap, floorSide: side)
            if fits(placed) { break }
        }
        return placed
    }

    static let comfortableSides: [CGFloat] = [80, 96, 112, 128, 144]

    private static func tiles(_ weights: [Double], in rect: CGRect, gap: CGFloat, floorSide: CGFloat) -> [CGRect] {
        let floor = Double(floorSide * floorSide) / Double(max(1, rect.width * rect.height))
        var shares = weights.map { max($0, 0.0001) }
        // Raising small tiles shrinks the large ones, so settle in a few passes.
        for _ in 0..<4 {
            let total = shares.reduce(0, +)
            shares = weights.map { max(max($0, 0.0001), floor * total) }
        }
        // Squarifying assumes largest first; the caller's order (by name) is restored after.
        let order = shares.indices.sorted { shares[$0] > shares[$1] || (shares[$0] == shares[$1] && $0 < $1) }
        let placed = squarify(order.map { shares[$0] }, in: rect, gap: gap)
        var out = [CGRect](repeating: .zero, count: shares.count)
        for (slot, index) in order.enumerated() { out[index] = placed[slot] }
        return out
    }

    /// Whether every tile can still be tapped; a crowded folder is shown as a list instead.
    public static func fits(_ tiles: [CGRect]) -> Bool {
        tiles.allSatisfy { min($0.width, $0.height) >= minimumSide - 0.5 }
    }

    /// A folder counts its sessions, and an empty folder or an agent counts as one.
    public static func weight(_ node: ConstellationNode) -> Double { Double(max(1, node.agent == nil ? node.total : 1)) }

    private static func worst(_ row: ArraySlice<Double>, scale: Double, side: Double) -> Double {
        let areas = row.map { $0 * scale }, sum = areas.reduce(0, +)
        guard let big = areas.max(), let small = areas.min(), sum > 0, small > 0 else { return .infinity }
        return max(side * side * big / (sum * sum), sum * sum / (side * side * small))
    }
}
