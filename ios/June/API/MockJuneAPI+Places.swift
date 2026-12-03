import Foundation

/// Sample places. The names and the points are invented: the points sit in open sea, not at any real address.
extension MockJuneAPI {
    static let samplePlaces: [MapPlace] = {
        func place(_ id: String, _ name: String, _ lat: Double, _ lon: Double, _ count: Int, days: Double?) -> MapPlace {
            MapPlace(id: id, name: name, latitude: lat, longitude: lon, count: count,
                  lastSeen: days.map { Date.now.addingTimeInterval(-$0 * 86_400) }, pageId: "pg_\(id)")
        }
        return [
            place("plc_harbor", "Harbor cafe", 0.021, 0.034, 18, days: 2),
            place("plc_harbor_pier", "Old pier", 0.023, 0.036, 4, days: 9),
            place("plc_market", "Market hall", 0.05, -0.02, 11, days: 1),
            place("plc_park", "Hill park", -0.04, 0.06, 7, days: 30),
            place("plc_cabin", "Lake cabin", -0.09, -0.11, 1, days: nil)
        ]
    }()

    func places() async throws -> [MapPlace] {
        try? await Task.sleep(nanoseconds: 120_000_000)
        return Self.samplePlaces
    }
}
