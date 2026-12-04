import Foundation
import CoreLocation
import MapKit

// Places on the map. Coordinates stay between the paired server and this phone (location is a never-send category).
// Keys are snake_case on the wire; the decoder converts them.

/// One place June knows, with where it is and how much is filed under it.
struct MapPlace: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var name: String
    var latitude: Double
    var longitude: Double
    /// How many pages or photos belong to this place.
    var count: Int
    /// When something here was last seen.
    var lastSeen: Date?
    /// The place's own page.
    var pageId: String

    enum CodingKeys: String, CodingKey {
        case id, name, count, lastSeen, pageId
        case latitude = "lat", longitude = "lon"
    }

    var coordinate: CLLocationCoordinate2D { CLLocationCoordinate2D(latitude: latitude, longitude: longitude) }

    /// A usable point: a server that sends nonsense must not crash the map.
    var isValid: Bool { CLLocationCoordinate2DIsValid(coordinate) }
}

struct PlacesResponse: Codable, Sendable {
    var places: [MapPlace]
}

enum BoardFilter {
    /// The boards without the items that are drawn on the map as places (`on_map`, contract 0.12). The count goes down by
    /// the items left out. A board that had items and has none left isn't shown; one that came empty stays.
    static func withoutPlaces(_ boards: [Board]) -> [Board] {
        boards.compactMap { board in
            let kept = board.items.filter { $0.onMap != true }
            let removed = board.items.count - kept.count
            guard removed > 0 else { return board }
            if kept.isEmpty { return nil }
            var shown = board
            shown.items = kept
            shown.count = max(kept.count, board.count - removed)
            let keptIDs = Set(kept.map(\.pageId))
            shown.links = board.links.filter { keptIDs.contains($0.from) && keptIDs.contains($0.to) }
            return shown
        }
    }
}

enum PlacesText {
    /// "1 item", "12 items".
    static func count(_ n: Int) -> String { n == 1 ? "1 item" : "\(n) items" }

    /// "3 places", and when the map cannot show all of them at once, "3 places · too far apart to show at once".
    static func summary(_ n: Int, tooFar: Bool = false) -> String {
        let places = n == 1 ? "1 place" : "\(n) places"
        return tooFar ? "\(places) · too far apart to show at once" : places
    }

    /// What "Show everything" says when it cannot show everything.
    static let tooFar = "These places are too far apart to show at once."

    /// The line under a place's name: "12 items · seen 3 days ago".
    static func detail(_ place: MapPlace) -> String {
        guard let seen = place.lastSeen else { return count(place.count) }
        return "\(count(place.count)) · seen \(seen.formatted(.relative(presentation: .named)))"
    }
}

enum PlacesRegion {
    /// A region that holds every place, with room around it (`margin` times what they span). One place, or a few very
    /// close ones, gets a close view.
    static func fit(_ places: [MapPlace], margin: Double = 1.4) -> MKCoordinateRegion? {
        let points = places.filter(\.isValid)
        guard let first = points.first else { return nil }
        var minLat = first.latitude, maxLat = first.latitude, minLon = first.longitude, maxLon = first.longitude
        for p in points {
            minLat = min(minLat, p.latitude); maxLat = max(maxLat, p.latitude)
            minLon = min(minLon, p.longitude); maxLon = max(maxLon, p.longitude)
        }
        let latSpan = min(max((maxLat - minLat) * margin, 0.02), 170)
        let lonSpan = min(max((maxLon - minLon) * margin, 0.02), 350)
        return MKCoordinateRegion(center: CLLocationCoordinate2D(latitude: (minLat + maxLat) / 2, longitude: (minLon + maxLon) / 2),
                                  span: MKCoordinateSpan(latitudeDelta: latSpan, longitudeDelta: lonSpan))
    }

    /// The places that are not inside `visible`, the area a map shows (it can reach past the 180th meridian).
    static func outside(_ visible: MKMapRect, of places: [MapPlace]) -> [MapPlace] {
        let world = MKMapSize.world.width
        return places.filter(\.isValid).filter { place in
            let point = MKMapPoint(place.coordinate)
            return ![0, -world, world].contains { visible.contains(MKMapPoint(x: point.x + $0, y: point.y)) }
        }
    }
}
