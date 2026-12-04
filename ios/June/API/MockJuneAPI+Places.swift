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

    /// A page for each sample place, at the place's `pageId`, so Open on a place's card shows a page. They are part of the
    /// sample wiki (`MockWikiStore.seed()`).
    static let samplePlacePages: [WikiPage] = {
        func src(_ kind: SourceRef.Kind, _ title: String) -> SourceRef {
            SourceRef(kind: kind, id: "src_\(kind.rawValue)_\(title)", title: title, at: nil)
        }
        func fact(_ id: String, _ date: String, _ text: String, _ source: SourceRef?, by setBy: WikiPage.Fact.SetBy = .june) -> WikiPage.Fact {
            WikiPage.Fact(id: id, date: date, text: text, source: source, setBy: setBy)
        }
        func page(_ placeID: String, _ summary: String, facts: [WikiPage.Fact], links: [WikiPage.Link] = []) -> WikiPage {
            guard let place = MockJuneAPI.samplePlaces.first(where: { $0.id == placeID }) else { preconditionFailure("No sample place \(placeID)") }
            return WikiPage(id: place.pageId, title: place.name, summary: summary, facts: facts, history: [], links: links,
                            updatedAt: place.lastSeen ?? .now, images: [])
        }
        return [
            page("plc_harbor", "Where you stop for coffee on the way to the harbor. The window seat is the quiet one.",
                 facts: [fact("f_hc1", "2026-11-28", "Coffee with Robin. You went over the trip budget.", src(.chat, "Chats")),
                         fact("f_hc2", "2026-11-21", "Photo of the harbor from the window seat.", src(.photo, "Phone")),
                         fact("f_hc3", "2026-11-12", "Takes cards only.", nil, by: .you)],
                 links: [.init(id: "pg_plc_harbor_pier", title: "Old pier")]),
            page("plc_harbor_pier", "A short walk from the Harbor cafe. The boats come in around sunset.",
                 facts: [fact("f_op1", "2026-11-21", "Watched the boats come in.", src(.photo, "Phone")),
                         fact("f_op2", "2026-11-21", "Walked here after coffee.", src(.chat, "Chats"))],
                 links: [.init(id: "pg_plc_harbor", title: "Harbor cafe")]),
            page("plc_market", "The Saturday market. Stall 12 sells the olive bread.",
                 facts: [fact("f_mh1", "2026-11-29", "Bought bread and cheese.", src(.note, "Shopping list")),
                         fact("f_mh2", "2026-11-22", "Stall 12 has the olive bread.", src(.note, "Shopping list"), by: .you),
                         fact("f_mh3", "2026-11-15", "Open until 4 pm.", nil, by: .you)]),
            page("plc_park", "The park on the hill, good for a long walk.",
                 facts: [fact("f_hp1", "2026-11-01", "Walked the loop in about an hour.", src(.photo, "Phone")),
                         fact("f_hp2", "2026-10-26", "The leaves were turning. Took photos.", src(.photo, "Phone"))]),
            page("plc_cabin", "A cabin by the lake, on your list of places to visit.",
                 facts: [fact("f_lc1", "2026-10-15", "Added to the list of places to visit.", src(.note, "Places list"), by: .you)])
        ]
    }()

    func places() async throws -> [MapPlace] {
        try? await Task.sleep(nanoseconds: 120_000_000)
        return Self.samplePlaces
    }
}
