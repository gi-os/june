import Foundation
import CoreGraphics
import Testing
@testable import June

/// The idea map as a graph: what is read from the boards, where the layout puts it, and what the camera, a tap, the
/// labels and a search do with it.
struct IdeaGraphTests {
    private func item(_ id: String, warn: Bool = false) -> Board.Item {
        Board.Item(pageId: id, title: "Page \(id)", subtitle: "About \(id)", status: warn ? .warn : .ok, x: 0, y: 0)
    }

    private func board(_ id: String, _ items: [Board.Item], _ links: [(String, String)] = []) -> Board {
        Board(id: id, title: id, pebble: .sage, count: items.count, items: items,
              links: links.map { Board.Link(from: $0.0, to: $0.1) }, notes: [])
    }

    @Test func aPageIsANodeAndABoardIsAGroup() {
        let graph = IdeaGraph(boards: [board("one", [item("a"), item("b", warn: true)], [("a", "b")]), board("two", [item("c")])])
        #expect(graph.nodes.map(\.id) == ["a", "b", "c"] && graph.nodes.map(\.group) == [0, 0, 1])
        #expect(graph.nodes[1].warn && graph.nodes[0].summary == "About a")
        #expect(graph.groups.map(\.id) == ["one", "two"] && graph.links == [.init(a: 0, b: 1)])
        #expect(graph.nodes.map(\.weight) == [1, 1, 0] && graph.neighbors == [[1], [0], []])
    }

    @Test func aLinkBetweenTwoBoardsCountsAndABrokenOneDoesNot() {
        let graph = IdeaGraph(boards: [board("one", [item("a"), item("b")], [("a", "c"), ("a", "a"), ("a", "gone"), ("b", "a"), ("a", "b")]),
                                       board("two", [item("c"), item("a")], [("c", "a")]),
                                       board("empty", [])])
        #expect(graph.nodes.count == 3, "A page on two boards is drawn once")
        #expect(graph.groups.count == 2, "A board with no pages is no group")
        #expect(Set(graph.links) == [.init(a: 0, b: 2), .init(a: 0, b: 1)], "No link to itself, to a missing page, or twice")
        #expect(graph.groups[0].nodes == [0, 1], "The page with the most links comes first")
        #expect(graph.byWeight.first == 0)
    }

    @Test func theSampleMapHasAboutSixtyPagesInGroupsWithLinks() {
        let boards = SampleIdeaMap.boards()
        let graph = IdeaGraph(boards: boards)
        #expect((55...65).contains(graph.nodes.count) && graph.groups.count == 6)
        #expect(Set(graph.nodes.map(\.id)).count == graph.nodes.count)
        #expect(graph.links.count == SampleIdeaMap.links.count, "Every sample link joins two pages of the map, once")
        #expect(graph.links.contains { graph.nodes[$0.a].group != graph.nodes[$0.b].group }, "Some links join two groups")
        #expect(graph.nodes.allSatisfy { $0.weight > 0 }, "No sample page stands alone")
    }

    @Test func everySamplePageOpens() async throws {
        let api = MockJuneAPI()
        let nodes = IdeaGraph(boards: SampleIdeaMap.boards()).nodes
        let titles = try await withThrowingTaskGroup(of: (String, String).self) { group in
            for node in nodes { group.addTask { (node.id, try await api.wikiPage(id: node.id).title) } }
            return try await group.reduce(into: [String: String]()) { $0[$1.0] = $1.1 }
        }
        for node in nodes { #expect(titles[node.id] == node.title) }
        #expect(try await api.wikiPage(id: "pg_gen_7").title == SampleIdeaMap.generatedTitle(7))
    }

    @Test func theGeneratedMapIsTheSameEveryTime() {
        let boards = SampleIdeaMap.generated(count: 500)
        let graph = IdeaGraph(boards: boards)
        #expect(graph.nodes.count == 500 && graph.groups.count > 5 && graph.links.count > 500)
        #expect(Set(graph.nodes.map(\.title)).count == 500)
        #expect(SampleIdeaMap.generated(count: 500) == boards)
        #expect(IdeaGraph(boards: SampleIdeaMap.generated(count: 0)).isEmpty)
    }
}

struct GraphLayoutTests {
    private func leastRoom(_ graph: IdeaGraph, _ points: [CGPoint]) -> Double {
        var least = Double.infinity
        for i in graph.nodes.indices {
            for j in graph.nodes.indices where j > i {
                let apart = hypot(points[i].x - points[j].x, points[i].y - points[j].y)
                least = min(least, apart - GraphLayout.radius(weight: graph.nodes[i].weight) - GraphLayout.radius(weight: graph.nodes[j].weight))
            }
        }
        return least
    }

    @Test(arguments: [0, 500])
    func itSettlesWithRoomBetweenTheNodes(count: Int) {
        let graph = IdeaGraph(boards: count == 0 ? SampleIdeaMap.boards() : SampleIdeaMap.generated(count: count))
        let layout = GraphLayout.settle(graph)
        #expect(layout.ticks <= 300 && layout.lastMove < 0.1, "Still moving at the end: \(layout.lastMove)")
        #expect(layout.end.allSatisfy { $0.x.isFinite && $0.y.isFinite })
        #expect(leastRoom(graph, layout.end) >= GraphLayout.gap - 0.5, "Two nodes touch or overlap")
    }

    @Test func theSameGraphGivesTheSameLayout() {
        let graph = IdeaGraph(boards: SampleIdeaMap.generated(count: 200))
        #expect(GraphLayout.settle(graph) == GraphLayout.settle(graph))
    }

    @Test(arguments: [0, 500])
    func theGroupsStayApart(count: Int) {
        let graph = IdeaGraph(boards: count == 0 ? SampleIdeaMap.boards() : SampleIdeaMap.generated(count: count))
        let layout = GraphLayout.settle(graph)
        let discs = GraphLayout.discs(graph, at: layout.end)
        // Nearly every page is nearest to the middle of its own group.
        let home = graph.nodes.indices.filter { i in
            let nearest = discs.indices.min { hypot(discs[$0].center.x - layout.end[i].x, discs[$0].center.y - layout.end[i].y)
                < hypot(discs[$1].center.x - layout.end[i].x, discs[$1].center.y - layout.end[i].y) }
            return nearest == graph.nodes[i].group
        }
        #expect(Double(home.count) >= Double(graph.nodes.count) * 0.9, "\(home.count) of \(graph.nodes.count) are at home")
        for (g, group) in graph.groups.enumerated() {
            for node in group.nodes {
                #expect(hypot(layout.end[node].x - discs[g].center.x, layout.end[node].y - discs[g].center.y) <= discs[g].radius)
            }
        }
    }

    @Test func linkedPagesEndUpCloserThanTheRest() {
        let graph = IdeaGraph(boards: SampleIdeaMap.boards())
        let end = GraphLayout.settle(graph).end
        func apart(_ a: Int, _ b: Int) -> Double { hypot(end[a].x - end[b].x, end[a].y - end[b].y) }
        let inside = graph.links.filter { graph.nodes[$0.a].group == graph.nodes[$0.b].group }
        let linked = inside.map { apart($0.a, $0.b) }.reduce(0, +) / Double(inside.count)
        var all = 0.0, pairs = 0.0
        for i in graph.nodes.indices { for j in graph.nodes.indices where j > i { all += apart(i, j); pairs += 1 } }
        #expect(linked < all / pairs * 0.5)
    }

    @Test func oneNodeAndNoNodesAreFine() {
        #expect(GraphLayout.settle(IdeaGraph()).end.isEmpty)
        let one = IdeaGraph(boards: [Board(id: "b", title: "b", pebble: .clay, count: 1,
                                           items: [.init(pageId: "p", title: "P", subtitle: "", status: nil, x: 0, y: 0)], links: [], notes: [])])
        let alone = GraphLayout.settle(one)
        #expect(alone.end.count == 1 && alone.end == alone.start && alone.ticks == 0)
    }

    @Test func aPageWithMoreLinksIsLarger() {
        #expect(GraphLayout.radius(weight: 0) < GraphLayout.radius(weight: 3))
        #expect(GraphLayout.radius(weight: 30) == GraphLayout.radius(weight: 300), "A very busy page doesn't fill the screen")
    }
}

struct GraphCameraTests {
    private let size = CGSize(width: 360, height: 480)

    private func close(_ a: CGPoint, _ b: CGPoint) -> Bool { abs(a.x - b.x) < 0.001 && abs(a.y - b.y) < 0.001 }

    @Test func screenAndWorldAreEachOthersInverse() {
        let camera = GraphCamera(scale: 1.7, center: CGPoint(x: 40, y: -25))
        let point = CGPoint(x: 12, y: 99)
        #expect(close(camera.world(camera.screen(point, in: size), in: size), point))
        #expect(close(camera.screen(camera.center, in: size), CGPoint(x: 180, y: 240)))
    }

    @Test func aPinchKeepsThePointUnderTheFingers() {
        let camera = GraphCamera(scale: 0.8, center: CGPoint(x: 10, y: 20))
        let anchor = CGPoint(x: 300, y: 100)
        let held = camera.world(anchor, in: size)
        let zoomed = camera.zoomed(to: 2.4, around: anchor, in: size)
        #expect(zoomed.scale == 2.4 && close(zoomed.screen(held, in: size), anchor))
    }

    @Test func aDragMovesTheMapWithTheFinger() {
        let camera = GraphCamera(scale: 2, center: .zero)
        let moved = camera.panned(by: CGSize(width: 30, height: -10))
        #expect(close(moved.screen(.zero, in: size), CGPoint(x: 210, y: 230)))
    }

    @Test func fitShowsEverything() {
        let graph = IdeaGraph(boards: SampleIdeaMap.generated(count: 500))
        let end = GraphLayout.settle(graph).end
        let radii = graph.nodes.map { CGFloat(GraphLayout.radius(weight: $0.weight)) }
        let camera = GraphCamera.fit(GraphCamera.bounds(end, radii: radii), in: size)
        let view = CGRect(origin: .zero, size: size)
        #expect(end.allSatisfy { view.contains(camera.screen($0, in: size)) })
        #expect(GraphZoom.level(camera.scale) == .groups, "500 pages open on their groups")
        let few = GraphCamera.fit(CGRect(x: 0, y: 0, width: 10, height: 10), in: size)
        #expect(few.scale == GraphZoom.fitMost, "A few pages are not blown up to fill the screen")
    }

    @Test func showingPutsAPageWhereItIsAsked() {
        let camera = GraphCamera(scale: 1.2, center: .zero).showing(CGPoint(x: 70, y: 70), at: CGPoint(x: 180, y: 150), in: size)
        #expect(close(camera.screen(CGPoint(x: 70, y: 70), in: size), CGPoint(x: 180, y: 150)))
    }
}

struct GraphZoomTests {
    @Test func threeLevels() {
        #expect(GraphZoom.level(0.2) == .groups && GraphZoom.level(0.8) == .pages && GraphZoom.level(2) == .close)
    }

    @Test func labelsComeByLinksAsYouZoomIn() {
        #expect(GraphZoom.labelWeight(scale: 0.3, top: 10) == nil, "Far out only the groups are named")
        #expect(GraphZoom.labelWeight(scale: 2, top: 10) == 0, "Close up every page is named")
        let far = GraphZoom.labelWeight(scale: 0.55, top: 10) ?? -1, near = GraphZoom.labelWeight(scale: 1.2, top: 10) ?? -1
        #expect(far > near && near >= 0 && far <= 10)
    }

    @Test func theDotsStopGrowingCloseUp() {
        #expect(GraphZoom.dot(0.5) == 0.5 && GraphZoom.dot(GraphZoom.most) == GraphZoom.dot(2) && GraphZoom.dot(2) < 2)
    }

    @Test func zoomStaysInItsRange() {
        #expect(GraphZoom.clamp(100, fit: 0.3) == GraphZoom.most)
        #expect(GraphZoom.clamp(0.0001, fit: 0.3) == GraphZoom.floor(fit: 0.3))
        #expect(GraphZoom.floor(fit: 0.3) < 0.3 && GraphZoom.floor(fit: 1.6) < GraphZoom.pagesFrom, "You can always zoom out to the groups")
    }
}

struct GraphHitTests {
    private let size = CGSize(width: 400, height: 400)
    private let camera = GraphCamera(scale: 1, center: .zero)

    @Test func aTapFindsTheNearestNode() {
        let points = [CGPoint(x: 0, y: 0), CGPoint(x: 30, y: 0), CGPoint(x: 150, y: 150)]
        let radii: [CGFloat] = [6, 6, 6]
        #expect(GraphHit.node(at: CGPoint(x: 203, y: 200), points: points, radii: radii, camera: camera, in: size) == 0)
        #expect(GraphHit.node(at: CGPoint(x: 222, y: 200), points: points, radii: radii, camera: camera, in: size) == 1)
        #expect(GraphHit.node(at: CGPoint(x: 100, y: 330), points: points, radii: radii, camera: camera, in: size) == nil)
        #expect(GraphHit.node(at: CGPoint(x: 215, y: 200), points: points, radii: radii, camera: camera, in: size, finger: 22) != nil,
                "A small dot can be hit with a finger")
    }

    @Test func aTapFindsTheGroupItIsIn() {
        let discs = [GraphLayout.Disc(center: CGPoint(x: -100, y: 0), radius: 80), GraphLayout.Disc(center: CGPoint(x: 100, y: 0), radius: 80)]
        #expect(GraphHit.group(at: CGPoint(x: 120, y: 200), discs: discs, camera: camera, in: size) == 0)
        #expect(GraphHit.group(at: CGPoint(x: 330, y: 220), discs: discs, camera: camera, in: size) == 1)
        #expect(GraphHit.group(at: CGPoint(x: 200, y: 20), discs: discs, camera: camera, in: size) == nil)
    }
}

struct GraphLabelsTests {
    @Test func labelsNeverCoverEachOtherAndTheFirstWins() {
        let wanted: [(index: Int, frame: CGRect)] = [
            (0, CGRect(x: 0, y: 0, width: 80, height: 16)), (1, CGRect(x: 40, y: 4, width: 80, height: 16)),
            (2, CGRect(x: 0, y: 40, width: 80, height: 16)), (3, CGRect(x: 200, y: 0, width: 80, height: 16))
        ]
        let chosen = GraphLabels.choose(wanted, taken: [CGRect(x: 190, y: 0, width: 50, height: 10)])
        #expect(chosen.map(\.index) == [0, 2])
        #expect(GraphLabels.choose(wanted, limit: 1).map(\.index) == [0])
    }

    @Test func aLongTitleIsCut() {
        #expect(IdeaMapText.label("Mac mini") == "Mac mini")
        let cut = IdeaMapText.label("Water the plants next door while they are away")
        #expect(cut.count <= 26 && cut.hasSuffix("…"))
    }
}

struct GraphSearchTests {
    private let graph = IdeaGraph(boards: SampleIdeaMap.boards())

    private func found(_ query: String) -> String? { GraphSearch.best(query, in: graph).map { graph.nodes[$0].title } }

    @Test func aSearchGoesToTheBestPage() {
        #expect(found("mac mini") == "Mac mini")
        #expect(found("Model server") == "Model server", "The whole title wins over a title that starts with it")
        #expect(found("rob") == "Robin")
        #expect(found("plumber") == "Plumber", "A title that starts with it wins over one that holds it")
        #expect(found("Sunday evening") == "Weekly review", "Found in the summary")
        #expect(found("  ") == nil && found("zeppelin") == nil)
    }

    @Test func whatASearchFindsStaysBright() {
        let matches = GraphSearch.matches("trip", in: graph) ?? []
        #expect(matches.contains(graph.index(of: "pg_trip_budget") ?? -1) && matches.contains(graph.index(of: "pg_renew_passport") ?? -1))
        #expect(!matches.contains(graph.index(of: "pg_mac_mini") ?? -1))
        #expect(GraphSearch.matches("", in: graph) == nil)
    }
}

struct IdeaMapTextTests {
    @Test func theLines() {
        let graph = IdeaGraph(boards: SampleIdeaMap.boards())
        #expect(IdeaMapText.summary(graph) == "60 pages · 6 groups · \(graph.links.count) links")
        #expect(IdeaMapText.value(pages: 1, groups: 1, scale: 0.754) == "1 page, 1 group. Pages, zoom 75%")
        #expect(IdeaMapText.detail(group: "home lab", links: 1) == "home lab · 1 link")
        #expect(MapID.ideas != MapID.map && MapID.ideaCard != MapID.card)
    }
}

@MainActor
struct IdeaMapModelTests {
    @Test func theModelLaysTheBoardsOut() async {
        let model = IdeaMapModel()
        await model.load(SampleIdeaMap.boards())
        #expect(model.version == 1 && model.graph.nodes.count == 60 && model.layout?.end.count == 60)
        #expect(model.discs.count == 6 && model.radii.count == 60 && model.topWeight >= 5)
        #expect(model.bounds.contains(model.bounds(ofGroup: 0)))
        await model.load(SampleIdeaMap.boards())
        #expect(model.version == 1, "The same boards are not laid out again")
    }
}
