import Foundation
import CoreLocation
import MapKit

/// Names for places, looked up on the phone with MapKit and remembered, so a spot is looked up once.
///
/// Coordinates are rounded to three decimals (about 100 m), so the photos from one afternoon in a
/// park share one name. Apple's geocoder doesn't like bursts, so each sync looks up at most
/// `lookupsPerRun` new spots; the rest get their names on the next syncs. Only the name (and its
/// city) is sent to the server, next to the rounded coordinates the phone already sent.
@MainActor
final class PlaceNames {
    static let shared = PlaceNames()

    static let lookupsPerRun = 40
    /// A spot whose lookup fails this many times is given up on (no name), so it never holds up history.
    static let mostFailures = 3
    private static let key = "JunePlaceNames"
    private static let failuresKey = "JunePlaceFailures"

    /// "40.712,-74.006" → "Corner Cafe, Brooklyn". An empty string means looked up, no name.
    private var names: [String: String]
    private var failures: [String: Int]
    private var lookupsLeft = PlaceNames.lookupsPerRun
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        names = defaults.dictionary(forKey: Self.key) as? [String: String] ?? [:]
        failures = defaults.dictionary(forKey: Self.failuresKey) as? [String: Int] ?? [:]
    }

    static func cell(lat: Double, lon: Double) -> String {
        String(format: "%.3f,%.3f", lat, lon)
    }

    /// A new sync: a fresh lookup budget.
    func startRun() { lookupsLeft = Self.lookupsPerRun }

    /// The remembered name for a spot, without looking anything up.
    func known(lat: Double, lon: Double) -> String? {
        let name = names[Self.cell(lat: lat, lon: lon)]
        return name?.isEmpty == false ? name : nil
    }

    /// The name for a spot, looked up if it's new and the budget allows. Nil when there's none (yet).
    func name(lat: Double, lon: Double) async -> String? {
        let cell = Self.cell(lat: lat, lon: lon)
        if let name = names[cell] { return name.isEmpty ? nil : name }
        guard lookupsLeft > 0 else { return nil }
        lookupsLeft -= 1
        guard let request = MKReverseGeocodingRequest(location: CLLocation(latitude: lat, longitude: lon)) else {
            remember(cell, nil)
            return nil
        }
        do {
            let item = try await request.mapItems.first
            let name = item.flatMap { Self.compose(name: $0.name, city: $0.addressRepresentations?.cityName) }
            remember(cell, name)   // no result is an answer too: looked up, no name
            return name
        } catch {
            failed(cell)
            return nil
        }
    }

    private func remember(_ cell: String, _ name: String?) {
        names[cell] = name ?? ""
        failures[cell] = nil
        defaults.set(names, forKey: Self.key)
        defaults.set(failures, forKey: Self.failuresKey)
    }

    /// A lookup that errored (offline, throttled). Tried again on later syncs, then given up on.
    private func failed(_ cell: String) {
        let count = (failures[cell] ?? 0) + 1
        if count >= Self.mostFailures {
            remember(cell, nil)
        } else {
            failures[cell] = count
            defaults.set(failures, forKey: Self.failuresKey)
        }
    }

    /// Test hook: as if a lookup for this spot had failed.
    func recordFailureForTests(lat: Double, lon: Double) { failed(Self.cell(lat: lat, lon: lon)) }

    /// "Corner Cafe, Brooklyn", or just the city, or nil.
    nonisolated static func compose(name: String?, city: String?) -> String? {
        let name = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let city = city?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if name.isEmpty { return city.isEmpty ? nil : city }
        if city.isEmpty || name == city || name.hasSuffix(city) { return name }
        return "\(name), \(city)"
    }

    /// Names every distinct spot among these items (within the budget), and sets `place` on each item
    /// whose spot has a name. Items without coordinates are left as they are.
    func label(_ items: [IngestItem]) async -> [IngestItem] {
        var cells: [String: (Double, Double)] = [:]
        for item in items {
            if let (lat, lon) = Self.coordinates(item) { cells[Self.cell(lat: lat, lon: lon)] = (lat, lon) }
        }
        for (_, (lat, lon)) in cells.sorted(by: { $0.key < $1.key }) where names[Self.cell(lat: lat, lon: lon)] == nil {
            _ = await name(lat: lat, lon: lon)
        }
        return items.map { item in
            guard item.place == nil, let (lat, lon) = Self.coordinates(item), let name = known(lat: lat, lon: lon) else { return item }
            var named = item
            named.place = name
            return named
        }
    }

    /// True when every item with coordinates has had its spot looked up (with or without a name).
    func allLookedUp(_ items: [IngestItem]) -> Bool {
        items.allSatisfy { item in
            guard let (lat, lon) = Self.coordinates(item) else { return true }
            return names[Self.cell(lat: lat, lon: lon)] != nil
        }
    }

    nonisolated static func coordinates(_ item: IngestItem) -> (Double, Double)? {
        guard case .number(let lat)? = item.data?["lat"], case .number(let lon)? = item.data?["lon"] else { return nil }
        return (lat, lon)
    }
}
