import Testing
@testable import June

/// The Map's place card is found by its own identifier, and so is the map (issue 603).
struct MapIdentifierTests {
    @Test func theMapAndItsCardEachHaveTheirOwnIdentifier() {
        #expect(MapID.map == "places-map")
        #expect(MapID.card == "place-card")
        #expect(MapID.map != MapID.card)
    }
}
