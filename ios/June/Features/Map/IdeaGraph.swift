import Foundation
import CoreGraphics

/// The idea map as a graph: a page is a node, a link is a line, and a board is a group of pages.
/// It is built from what `GET /map` sends, so it works on every server.
struct IdeaGraph: Equatable, Sendable {
    struct Node: Equatable, Sendable, Identifiable {
        /// The page's id.
        var id: String
        var title: String
        var summary: String
        /// Index into `groups`.
        var group: Int
        /// How many links the page has. A page with more links is drawn larger and gets its label sooner.
        var weight: Int
        var warn: Bool
    }

    struct Link: Hashable, Sendable {
        var a: Int
        var b: Int
    }

    struct Group: Equatable, Sendable, Identifiable {
        var id: String
        var title: String
        var pebble: Pebble
        /// Its nodes, the ones with the most links first.
        var nodes: [Int]
    }

    private(set) var nodes: [Node] = []
    private(set) var links: [Link] = []
    private(set) var groups: [Group] = []
    /// For each node, the nodes it is linked to.
    private(set) var neighbors: [[Int]] = []

    var isEmpty: Bool { nodes.isEmpty }

    init() {}

    /// A page listed on two boards is drawn once, in the first. A link counts when both its pages are on the map,
    /// whichever board lists it; a link from a page to itself and a repeated link are left out.
    init(boards: [Board]) {
        var index: [String: Int] = [:]
        for board in boards {
            var members: [Int] = []
            for item in board.items where index[item.pageId] == nil {
                index[item.pageId] = nodes.count
                members.append(nodes.count)
                nodes.append(Node(id: item.pageId, title: item.title, summary: item.subtitle, group: groups.count,
                                  weight: 0, warn: item.status == .warn))
            }
            if !members.isEmpty {
                groups.append(Group(id: board.id, title: board.title, pebble: board.pebble, nodes: members))
            }
        }
        var seen = Set<Link>()
        neighbors = Array(repeating: [], count: nodes.count)
        for board in boards {
            for link in board.links {
                guard let from = index[link.from], let to = index[link.to], from != to else { continue }
                let key = Link(a: min(from, to), b: max(from, to))
                guard seen.insert(key).inserted else { continue }
                links.append(key)
                neighbors[key.a].append(key.b)
                neighbors[key.b].append(key.a)
            }
        }
        for i in nodes.indices { nodes[i].weight = neighbors[i].count }
        for g in groups.indices {
            groups[g].nodes.sort { nodes[$0].weight != nodes[$1].weight ? nodes[$0].weight > nodes[$1].weight : $0 < $1 }
        }
    }

    func index(of pageID: String) -> Int? { nodes.firstIndex { $0.id == pageID } }

    /// Every node, the ones with the most links first. Labels are given out in this order.
    var byWeight: [Int] {
        nodes.indices.sorted { nodes[$0].weight != nodes[$1].weight ? nodes[$0].weight > nodes[$1].weight : $0 < $1 }
    }
}

enum GraphSearch {
    /// The node a search goes to: a title that is the query, then one that starts with it, then one with a word that
    /// starts with it, then one that holds it, then a summary that holds it. Among equals, the one with the most links.
    static func best(_ query: String, in graph: IdeaGraph) -> Int? {
        let q = fold(query)
        guard !q.isEmpty else { return nil }
        var found: (rank: Int, index: Int)?
        for (i, node) in graph.nodes.enumerated() {
            let title = fold(node.title)
            let rank: Int
            if title == q { rank = 0 }
            else if title.hasPrefix(q) { rank = 1 }
            else if title.split(separator: " ").contains(where: { $0.hasPrefix(q) }) { rank = 2 }
            else if title.contains(q) { rank = 3 }
            else if fold(node.summary).contains(q) { rank = 4 }
            else { continue }
            if let best = found {
                let other = graph.nodes[best.index]
                if rank > best.rank || (rank == best.rank && node.weight <= other.weight) { continue }
            }
            found = (rank, i)
        }
        return found?.index
    }

    /// The nodes whose title or summary holds the query. Nil when there is nothing to look for.
    static func matches(_ query: String, in graph: IdeaGraph) -> Set<Int>? {
        let q = fold(query)
        guard !q.isEmpty else { return nil }
        return Set(graph.nodes.indices.filter { fold(graph.nodes[$0].title).contains(q) || fold(graph.nodes[$0].summary).contains(q) })
    }

    private static func fold(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
            .folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
    }
}
