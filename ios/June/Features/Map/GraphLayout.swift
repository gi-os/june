import Foundation
import CoreGraphics

/// Where the nodes of the idea map go. A force layout: links pull their two pages together, every page pushes the
/// others away, and the pages of one group lean toward the middle of their group, so groups form on their own.
/// No randomness: the same graph always gives the same picture. It is plain math on arrays, safe to run off the main thread.
enum GraphLayout {
    struct Result: Equatable, Sendable {
        /// Where the nodes start (each group in a spiral), for the settle animation.
        var start: [CGPoint]
        /// Where they come to rest.
        var end: [CGPoint]
        var ticks: Int
        /// How far the fastest node moved in the last tick. Small when the layout has settled.
        var lastMove: Double
    }

    /// A disc that holds a whole group.
    struct Disc: Equatable, Sendable {
        var center: CGPoint
        var radius: CGFloat
    }

    /// The least room between the edges of two nodes.
    static let gap = 6.0
    private static let spacing = 34.0
    private static let linkLength = 30.0
    private static let charge = 90.0
    private static let cohesion = 0.14
    /// Past this distance two nodes no longer push each other.
    private static let reach = 240.0

    /// A node's radius: a page with more links is larger.
    static func radius(weight: Int) -> Double { 5 + 2.2 * Double(min(max(weight, 0), 30)).squareRoot() }

    static func start(_ graph: IdeaGraph) -> [CGPoint] {
        var points = Array(repeating: CGPoint.zero, count: graph.nodes.count)
        let discs = graph.groups.map { spacing * 0.62 * Double($0.nodes.count).squareRoot() + spacing * 0.5 }
        // The groups sit on a ring wide enough for all of them, one after another.
        let around = discs.reduce(0) { $0 + 2 * $1 + spacing }
        let ring = graph.groups.count > 1 ? max(around / (2 * .pi), (discs.max() ?? 0) * 1.2) : 0
        var angle = -Double.pi / 2
        for (g, group) in graph.groups.enumerated() {
            let share = around > 0 ? (2 * discs[g] + spacing) / around * 2 * .pi : 0
            angle += share / 2
            let cx = cos(angle) * ring, cy = sin(angle) * ring
            angle += share / 2
            // A sunflower spiral, the page with the most links in the middle.
            for (k, node) in group.nodes.enumerated() {
                let r = spacing * 0.62 * (Double(k) + 0.5).squareRoot()
                let turn = Double(k) * 2.399963229728653
                points[node] = CGPoint(x: cx + cos(turn) * r, y: cy + sin(turn) * r)
            }
        }
        return points
    }

    static func settle(_ graph: IdeaGraph, maxTicks: Int = 300) -> Result {
        let n = graph.nodes.count
        let first = start(graph)
        guard n > 1 else { return Result(start: first, end: first, ticks: 0, lastMove: 0) }
        var x = first.map { Double($0.x) }, y = first.map { Double($0.y) }
        var vx = Array(repeating: 0.0, count: n), vy = Array(repeating: 0.0, count: n)
        let r = graph.nodes.map { radius(weight: $0.weight) }
        let group = graph.nodes.map(\.group)
        let degree = graph.neighbors.map { Double(max($0.count, 1)) }
        let groupCount = graph.groups.count
        let linkA = graph.links.map(\.a), linkB = graph.links.map(\.b)
        let reach2 = reach * reach

        var alpha = 1.0
        let alphaMin = 0.002
        let keep = pow(alphaMin, 1 / Double(max(maxTicks, 1)))
        var ticks = 0
        var lastMove = 0.0

        x.withUnsafeMutableBufferPointer { x in
        y.withUnsafeMutableBufferPointer { y in
        vx.withUnsafeMutableBufferPointer { vx in
        vy.withUnsafeMutableBufferPointer { vy in
        r.withUnsafeBufferPointer { r in
            var gx = Array(repeating: 0.0, count: groupCount), gy = gx, gn = gx, sx = gx, sy = gx
            // The room a group asks for: enough for its pages at their usual spacing.
            let area = graph.groups.map { spacing * 0.6 * Double($0.nodes.count).squareRoot() + spacing }
            var cell = Array(repeating: 0, count: n), order = cell
            var cellStart = Array(repeating: 0, count: 64 * 64 + 1), cellFill = cellStart
            while alpha > alphaMin, ticks < maxTicks {
                alpha *= keep
                ticks += 1

                // Nodes near each other push apart, and harder when they would touch. A grid finds the near ones, so a
                // large map doesn't compare every pair.
                var minX = Double.infinity, minY = Double.infinity, maxX = -Double.infinity, maxY = -Double.infinity
                for i in 0..<n { minX = min(minX, x[i]); maxX = max(maxX, x[i]); minY = min(minY, y[i]); maxY = max(maxY, y[i]) }
                let columns = min(64, Int((maxX - minX) / reach) + 1), rows = min(64, Int((maxY - minY) / reach) + 1)
                let cellW = max((maxX - minX) / Double(columns), reach) , cellH = max((maxY - minY) / Double(rows), reach)
                for c in 0...(columns * rows) { cellStart[c] = 0 }
                for i in 0..<n {
                    let c = min(columns - 1, Int((x[i] - minX) / cellW)) + min(rows - 1, Int((y[i] - minY) / cellH)) * columns
                    cell[i] = c
                    cellStart[c + 1] += 1
                }
                for c in 0..<(columns * rows) { cellStart[c + 1] += cellStart[c] }
                for c in 0..<(columns * rows) { cellFill[c] = cellStart[c] }
                for i in 0..<n { order[cellFill[cell[i]]] = i; cellFill[cell[i]] += 1 }
                for cy in 0..<rows {
                    for cx in 0..<columns {
                        let here = cx + cy * columns
                        for p in cellStart[here]..<cellStart[here + 1] {
                            let i = order[p]
                            // This cell, then the cells to the right and below: each pair is met once.
                            for (ox, oy) in [(0, 0), (1, 0), (-1, 1), (0, 1), (1, 1)] {
                                let nx = cx + ox, ny = cy + oy
                                if nx < 0 || nx >= columns || ny >= rows { continue }
                                let there = nx + ny * columns
                                let from = there == here ? p + 1 : cellStart[there]
                                if from >= cellStart[there + 1] { continue }
                                for q in from..<cellStart[there + 1] {
                                    let j = order[q]
                                    var dx = x[i] - x[j], dy = y[i] - y[j]
                                    var d2 = dx * dx + dy * dy
                                    if d2 > reach2 { continue }
                                    if d2 < 1e-6 {
                                        // Two nodes on the same spot: move them apart the same way every time.
                                        let lo = min(i, j), hi = max(i, j), sign = i < j ? 1.0 : -1.0
                                        dx = sign * 0.01 * Double(1 + (lo * 31 + hi * 17) % 7)
                                        dy = sign * 0.01 * Double(1 + (lo * 13 + hi * 7) % 5)
                                        d2 = dx * dx + dy * dy
                                    }
                                    var f = charge * alpha / d2
                                    let room = r[i] + r[j] + gap
                                    if d2 < room * room {
                                        let d = d2.squareRoot()
                                        f += (room - d) / d * 0.35
                                    }
                                    vx[i] += dx * f; vy[i] += dy * f
                                    vx[j] -= dx * f; vy[j] -= dy * f
                                }
                            }
                        }
                    }
                }

                // Links pull toward their length. A page with many links is moved less by each of them.
                for k in 0..<linkA.count {
                    let a = linkA[k], b = linkB[k]
                    let dx = x[b] + vx[b] - x[a] - vx[a], dy = y[b] + vy[b] - y[a] - vy[a]
                    let d = max((dx * dx + dy * dy).squareRoot(), 0.01)
                    // A link between two groups is longer and weaker, so it doesn't pull the groups into each other.
                    let same = group[a] == group[b]
                    let rest = (same ? linkLength : linkLength * 3) + r[a] + r[b]
                    let pull = (d - rest) / d * alpha * (same ? 0.7 : 0.06) / min(degree[a], degree[b]).squareRoot()
                    let share = degree[a] / (degree[a] + degree[b])
                    vx[b] -= dx * pull * share; vy[b] -= dy * pull * share
                    vx[a] += dx * pull * (1 - share); vy[a] += dy * pull * (1 - share)
                }

                // The pages of a group lean toward its middle, and everything leans a little toward the center.
                // Two groups whose areas overlap move apart as wholes.
                for g in 0..<groupCount { gx[g] = 0; gy[g] = 0; gn[g] = 0; sx[g] = 0; sy[g] = 0 }
                for i in 0..<n { gx[group[i]] += x[i]; gy[group[i]] += y[i]; gn[group[i]] += 1 }
                for g in 0..<groupCount { gx[g] /= gn[g]; gy[g] /= gn[g] }
                for g in 0..<groupCount {
                    for h in (g + 1)..<groupCount {
                        var dx = gx[g] - gx[h], dy = gy[g] - gy[h]
                        if abs(dx) + abs(dy) < 1e-3 { dx = 0.01 * Double(1 + g); dy = 0.01 * Double(1 + h) }
                        let d = (dx * dx + dy * dy).squareRoot()
                        let room = area[g] + area[h]
                        if d >= room { continue }
                        let push = (room - d) / d * 0.5 * alpha
                        let share = gn[h] / (gn[g] + gn[h])
                        sx[g] += dx * push * share; sy[g] += dy * push * share
                        sx[h] -= dx * push * (1 - share); sy[h] -= dy * push * (1 - share)
                    }
                }
                var move = 0.0
                for i in 0..<n {
                    let g = group[i]
                    vx[i] += (gx[g] - x[i]) * cohesion * alpha - x[i] * 0.012 * alpha + sx[g]
                    vy[i] += (gy[g] - y[i]) * cohesion * alpha - y[i] * 0.012 * alpha + sy[g]
                    vx[i] *= 0.6; vy[i] *= 0.6
                    x[i] += vx[i]; y[i] += vy[i]
                    move = max(move, abs(vx[i]), abs(vy[i]))
                }
                lastMove = move
            }

            // Last, move apart any two that still touch.
            for _ in 0..<40 {
                var touched = false
                for i in 0..<n {
                    for j in (i + 1)..<n {
                        let dx = x[i] - x[j], dy = y[i] - y[j]
                        let room = r[i] + r[j] + gap
                        let d2 = dx * dx + dy * dy
                        if d2 >= room * room { continue }
                        let d = max(d2.squareRoot(), 0.01)
                        let push = (room - d) / d * 0.5 + 0.001
                        x[i] += dx * push; y[i] += dy * push
                        x[j] -= dx * push; y[j] -= dy * push
                        touched = true
                    }
                }
                if !touched { break }
            }
        }}}}}

        let end = (0..<n).map { CGPoint(x: x[$0], y: y[$0]) }
        return Result(start: first, end: end, ticks: ticks, lastMove: lastMove)
    }

    /// One disc for each group, around its nodes.
    static func discs(_ graph: IdeaGraph, at points: [CGPoint]) -> [Disc] {
        graph.groups.map { group in
            let count = CGFloat(max(group.nodes.count, 1))
            let cx = group.nodes.reduce(0) { $0 + points[$1].x } / count
            let cy = group.nodes.reduce(0) { $0 + points[$1].y } / count
            let far = group.nodes.map { node -> CGFloat in
                hypot(points[node].x - cx, points[node].y - cy) + CGFloat(radius(weight: graph.nodes[node].weight))
            }.max() ?? 0
            return Disc(center: CGPoint(x: cx, y: cy), radius: far + 10)
        }
    }
}
