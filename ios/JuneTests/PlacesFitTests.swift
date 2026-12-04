import Foundation
import Testing
import MapKit
@testable import June

private func place(_ id: String, _ lat: Double, _ lon: Double) -> MapPlace {
    MapPlace(id: id, name: "Place \(id)", latitude: lat, longitude: lon, count: 1, lastSeen: nil, pageId: "pg_\(id)")
}

/// "Show everything" on the map shows every place, or says the places are too far apart for it (issue 562). Every place is made up.
@MainActor
struct PlacesFitTests {
    /// Three places in one harbor town, and three far from it, 110 degrees of longitude west, 91 and 160 east.
    private let farApart = [place("a", 0.02, 0.03), place("b", 0.025, 0.035), place("c", 0.03, 0.04),
                            place("d", 10, -110), place("e", -20, 91), place("f", 5, 160)]
    private let close = [place("a", 0.02, 0.03), place("b", 0.05, -0.02), place("c", -0.04, 0.06)]

    /// A map the size of the audit's (340 x 600 points), fitted to `places`: what it reported, and the map.
    private func fitted(_ places: [MapPlace]) -> (reported: Bool?, map: PlacesMapView.FitMapView) {
        let map = PlacesMapView.FitMapView(frame: CGRect(x: 0, y: 0, width: 340, height: 600))
        var reported: Bool?
        map.fitted = { reported = $0 }
        map.fit(places, animated: false)
        return (reported, map)
    }

    @Test func placesCloseTogetherAreAllInView() {
        let result = fitted(close)
        #expect(result.reported == true)
        #expect(PlacesRegion.outside(result.map.visibleMapRect, of: close).isEmpty)
    }

    @Test func placesTooFarApartForTheMapAreReportedAsNotAllInView() {
        let result = fitted(farApart)
        #expect(result.reported == false)
        #expect(!PlacesRegion.outside(result.map.visibleMapRect, of: farApart).isEmpty)
    }

    @Test func whatTheMapReportsIsWhatIsInView() {
        // Whatever this map's limits are, the answer is the same as looking at what it shows.
        for places in [close, farApart, [place("a", 40, -100), place("b", 45, 10)]] {
            let result = fitted(places)
            #expect(result.reported == PlacesRegion.outside(result.map.visibleMapRect, of: places).isEmpty)
        }
    }

    @Test func aTighterFitLeavesLessRoomAroundThePlaces() throws {
        let list = [place("a", 0, 0), place("b", 0, 100)]
        let loose = try #require(PlacesRegion.fit(list))
        let tight = try #require(PlacesRegion.fit(list, margin: 1.05))
        #expect(tight.span.longitudeDelta < loose.span.longitudeDelta)
        #expect(tight.span.longitudeDelta > 100)
    }

    // MARK: Which places are outside a visible area

    private func rect(_ lat1: Double, _ lon1: Double, _ lat2: Double, _ lon2: Double) -> MKMapRect {
        let a = MKMapPoint(CLLocationCoordinate2D(latitude: lat1, longitude: lon1))
        let b = MKMapPoint(CLLocationCoordinate2D(latitude: lat2, longitude: lon2))
        return MKMapRect(x: min(a.x, b.x), y: min(a.y, b.y), width: abs(a.x - b.x), height: abs(a.y - b.y))
    }

    @Test func outsideListsThePlacesNotInTheArea() {
        let area = rect(10, -10, -10, 10)
        let list = [place("in", 0, 0), place("edge", 5, 5), place("north", 40, 0), place("east", 0, 40)]
        #expect(PlacesRegion.outside(area, of: list).map(\.id) == ["north", "east"])
    }

    @Test func anAreaAcrossTheDateLineHoldsPlacesOnBothSides() {
        let world = MKMapSize.world.width
        let start = MKMapPoint(CLLocationCoordinate2D(latitude: 10, longitude: 170))
        let end = MKMapPoint(CLLocationCoordinate2D(latitude: -10, longitude: -170))
        let area = MKMapRect(x: start.x, y: start.y, width: world - start.x + end.x, height: end.y - start.y)
        let list = [place("west side", 0, 175), place("east side", 0, -175), place("far", 0, 0)]
        #expect(PlacesRegion.outside(area, of: list).map(\.id) == ["far"])
    }

    @Test func aPointThatCannotBeOnAMapIsNotCounted() {
        #expect(PlacesRegion.outside(rect(10, -10, -10, 10), of: [place("bad", 123, 0)]).isEmpty)
    }

    @Test func theSummarySaysWhenTheMapCannotShowAllPlaces() {
        #expect(PlacesText.summary(6, tooFar: true) == "6 places · too far apart to show at once")
        #expect(PlacesText.summary(6) == "6 places")
    }
}
