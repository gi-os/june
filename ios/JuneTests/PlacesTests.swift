import Foundation
import Testing
import MapKit
@testable import June

/// Places on the map: the answer from the server, the store, the first region and the words. Every place here is invented.
private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
}

private func place(_ id: String, _ lat: Double, _ lon: Double, count: Int = 3) -> MapPlace {
    MapPlace(id: id, name: "Place \(id)", latitude: lat, longitude: lon, count: count, lastSeen: nil, pageId: "pg_\(id)")
}

struct PlacesCodingTests {
    @Test func readsOnePlace() throws {
        let response = try decode(PlacesResponse.self, """
        { "places": [ { "id": "plc_1", "name": "Harbor cafe", "lat": 0.02, "lon": 0.03, "count": 18,
                        "last_seen": "2026-12-01T10:00:00-05:00", "page_id": "pg_cafe" } ] }
        """)
        let first = try #require(response.places.first)
        #expect(first.name == "Harbor cafe" && first.count == 18 && first.pageId == "pg_cafe")
        #expect(first.latitude == 0.02 && first.longitude == 0.03 && first.lastSeen != nil)
    }

    @Test func readsAPlaceWithNoLastSeen() throws {
        let response = try decode(PlacesResponse.self, #"{ "places": [ { "id": "p", "name": "A", "lat": 1, "lon": 2, "count": 0, "page_id": "pg" } ] }"#)
        #expect(response.places.first?.lastSeen == nil)
    }

    @Test func readsAnEmptyList() throws {
        #expect(try decode(PlacesResponse.self, #"{ "places": [] }"#).places.isEmpty)
    }
}

struct BoardFilterTests {
    private func item(_ id: String, onMap: Bool? = nil) -> Board.Item {
        Board.Item(pageId: id, title: id, subtitle: "", status: nil, x: 0, y: 0, image: nil, onMap: onMap)
    }

    private func board(_ id: String, count: Int, _ items: [Board.Item], links: [Board.Link] = []) -> Board {
        Board(id: id, title: id, pebble: .sage, count: count, items: items, links: links, notes: [])
    }

    @Test func readsOnMapOnAnItem() throws {
        let board = try decode(Board.self, """
        { "id": "b", "title": "trip", "pebble": "sage", "count": 2, "links": [], "notes": [],
          "items": [ { "page_id": "pg_a", "title": "A", "subtitle": "x", "on_map": true, "x": 0, "y": 0 },
                     { "page_id": "pg_b", "title": "B", "subtitle": "y", "x": 1, "y": 1 } ] }
        """)
        #expect(board.items[0].onMap == true && board.items[1].onMap == nil)
    }

    @Test func leavesOutItemsThatAreOnTheMap() {
        let boards = [board("trip", count: 5, [item("a", onMap: true), item("b"), item("c", onMap: true)],
                            links: [.init(from: "a", to: "b"), .init(from: "b", to: "c")])]
        let shown = BoardFilter.withoutPlaces(boards)
        #expect(shown.count == 1 && shown[0].items.map(\.pageId) == ["b"] && shown[0].count == 3)
        #expect(shown[0].links.isEmpty)
    }

    @Test func aBoardWithNothingLeftIsNotShown() {
        let shown = BoardFilter.withoutPlaces([board("places", count: 2, [item("a", onMap: true), item("b", onMap: true)]),
                                               board("home", count: 1, [item("c")])])
        #expect(shown.map(\.id) == ["home"])
    }

    @Test func aBoardThatCameEmptyStays() {
        let shown = BoardFilter.withoutPlaces([board("ideas", count: 9, [])])
        #expect(shown.count == 1 && shown[0].count == 9)
    }

    @Test func boardsWithNoPlacesAreUntouched() {
        let boards = [board("home", count: 2, [item("a"), item("b", onMap: false)])]
        #expect(BoardFilter.withoutPlaces(boards) == boards)
    }
}

struct PlacesTextTests {
    @Test func countsItems() {
        #expect(PlacesText.count(1) == "1 item" && PlacesText.count(12) == "12 items" && PlacesText.count(0) == "0 items")
        #expect(PlacesText.summary(1) == "1 place" && PlacesText.summary(3) == "3 places")
    }

    @Test func detailMentionsWhenLastSeen() {
        #expect(PlacesText.detail(place("a", 0, 0, count: 4)) == "4 items")
        var seen = place("b", 0, 0, count: 1)
        seen.lastSeen = Date.now.addingTimeInterval(-3 * 86_400)
        #expect(PlacesText.detail(seen).hasPrefix("1 item · seen "))
    }
}

struct PlacesRegionTests {
    @Test func noPlacesNoRegion() {
        #expect(PlacesRegion.fit([]) == nil)
    }

    @Test func onePlaceGetsACloseView() throws {
        let region = try #require(PlacesRegion.fit([place("a", 0.5, 0.25)]))
        #expect(region.center.latitude == 0.5 && region.center.longitude == 0.25)
        #expect(region.span.latitudeDelta == 0.02 && region.span.longitudeDelta == 0.02)
    }

    @Test func manyPlacesAreAllInside() throws {
        let list = [place("a", 0.1, 0.1), place("b", -0.3, 0.4), place("c", 0.2, -0.2)]
        let region = try #require(PlacesRegion.fit(list))
        for p in list {
            #expect(abs(p.latitude - region.center.latitude) < region.span.latitudeDelta / 2)
            #expect(abs(p.longitude - region.center.longitude) < region.span.longitudeDelta / 2)
        }
    }

    @Test func ignoresPointsThatCannotBeOnAMap() throws {
        let region = try #require(PlacesRegion.fit([place("a", 0.1, 0.1), place("bad", 123, 0.2)]))
        #expect(region.center.latitude == 0.1)
        #expect(PlacesRegion.fit([place("bad", 123, 0.2)]) == nil)
    }
}

/// Answers by host, so each test has its own server.
private final class PlacesStubProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]
    nonisolated(unsafe) private static var paths: [String: String] = [:]

    static func answer(host: String, status: Int, body: String = "") {
        lock.withLock { answers[host] = (status, Data(body.utf8)) }
    }
    static func path(host: String) -> String? { lock.withLock { paths[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            Self.paths[host] = url.path
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

@Suite(.serialized) @MainActor
struct PlacesStoreTests {
    private func store(host: String, status: Int, body: String = "") throws -> PlacesStore {
        PlacesStubProtocol.answer(host: host, status: status, body: body)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [PlacesStubProtocol.self]
        let api = try HTTPJuneAPI(serverAddress: "https://\(host)", token: "sample", session: URLSession(configuration: config))
        return PlacesStore(api: api)
    }

    private func body(_ count: Int) -> String {
        let list = (0..<count).map { i in
            #"{ "id": "plc_\#(i)", "name": "Place \#(i)", "lat": \#(Double(i) / 100), "lon": \#(Double(i) / 50), "count": \#(i + 1), "page_id": "pg_\#(i)" }"#
        }
        return #"{ "places": [\#(list.joined(separator: ","))] }"#
    }

    @Test func anEmptyListIsAServerWithPlacesAndNoMap() async throws {
        let places = try store(host: "empty.example.com", status: 200, body: body(0))
        #expect(places.available == nil && !places.hasMap)
        await places.load()
        #expect(places.available == true && places.places.isEmpty && !places.hasMap && places.errorMessage == nil)
        #expect(PlacesStubProtocol.path(host: "empty.example.com") == "/v1/map/places")
    }

    @Test func onePlaceMakesAMap() async throws {
        let places = try store(host: "one.example.com", status: 200, body: body(1))
        await places.load()
        #expect(places.hasMap && places.places.count == 1 && places.places.first?.pageId == "pg_0")
    }

    @Test func manyPlacesAllLoad() async throws {
        let places = try store(host: "many.example.com", status: 200, body: body(60))
        await places.load()
        #expect(places.hasMap && places.places.count == 60)
    }

    @Test func aPointThatCannotBeOnAMapIsLeftOut() async throws {
        let json = #"{ "places": [ { "id": "a", "name": "A", "lat": 0.1, "lon": 0.1, "count": 1, "page_id": "p" }, { "id": "b", "name": "B", "lat": 200, "lon": 0.1, "count": 1, "page_id": "q" } ] }"#
        let places = try store(host: "bad.example.com", status: 200, body: json)
        await places.load()
        #expect(places.places.map(\.id) == ["a"])
    }

    @Test func anOlderServerHidesTheMapWithoutAnError() async throws {
        let places = try store(host: "old.example.com", status: 404, body: #"{ "error": { "code": "not_found", "message": "Not found" } }"#)
        await places.load()
        #expect(places.available == false && !places.hasMap && places.places.isEmpty && places.errorMessage == nil)
    }

    @Test func aServerErrorShowsAMessageAndKeepsTheBoard() async throws {
        let places = try store(host: "down.example.com", status: 500)
        await places.load()
        #expect(places.available == nil && !places.hasMap && places.errorMessage == "Could not load places")
        // The next try works, and the message goes.
        PlacesStubProtocol.answer(host: "down.example.com", status: 200, body: body(2))
        await places.load()
        #expect(places.hasMap && places.errorMessage == nil)
    }

    @Test func theMapIsShownFirstAndTheSwitchWins() async throws {
        let places = try store(host: "mode.example.com", status: 200, body: body(2))
        #expect(places.shown == .board)   // nothing loaded yet
        await places.load()
        #expect(places.shown == .map)
        places.choose(.board)
        #expect(places.shown == .board)
        places.choose(.map)
        #expect(places.shown == .map)
    }

    @Test func followingABoardLinkShowsTheBoardWhicheverModeWasOn() async throws {
        let places = try store(host: "link.example.com", status: 200, body: body(2))
        await places.load()
        places.boardLinked(0)   // the first look, no link yet
        #expect(places.shown == .map)
        places.boardLinked(1)
        #expect(places.shown == .board)
        // Back on the map by hand: the same link count (the tab came back) leaves it there; another link shows the board.
        places.choose(.map)
        places.boardLinked(1)
        #expect(places.shown == .map)
        places.boardLinked(2)
        #expect(places.shown == .board)
    }

    @Test func anotherServerShowsItsMapAfterABoardLink() async throws {
        let places = try store(host: "switch.example.com", status: 200, body: body(2))
        await places.load()
        places.boardLinked(1)
        #expect(places.shown == .board)
        places.reset()   // a new connection
        await places.load()
        #expect(places.shown == .map)
        places.boardLinked(1)   // the old link, seen again when the tab is made anew
        #expect(places.shown == .map)
    }

    @Test func aBoardLinkCountsOnTheAppStore() {
        let app = AppStore()
        let before = app.boardLinkCount
        app.open(URL(string: "june://map/board_home")!)
        #expect(app.tab == .map && app.openBoardID == "board_home" && app.boardLinkCount == before + 1)
        app.open(URL(string: "june://map")!)   // the tab alone is not a board
        #expect(app.boardLinkCount == before + 1)
    }

    @Test func aServerWithoutPlacesStaysOnTheBoard() async throws {
        let places = try store(host: "none.example.com", status: 404)
        await places.load()
        places.boardLinked(1)
        #expect(places.shown == .board)
    }

    @Test func resetForgetsEverything() async throws {
        let places = try store(host: "reset.example.com", status: 200, body: body(3))
        await places.load()
        places.reset()
        #expect(places.places.isEmpty && places.available == nil && !places.hasMap)
    }

    @Test func theSampleServerHasPlacesForTheMap() async throws {
        let places = PlacesStore(api: MockJuneAPI())
        await places.load()
        #expect(places.hasMap && places.places.allSatisfy(\.isValid))
    }
}
