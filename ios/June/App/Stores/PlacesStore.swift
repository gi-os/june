import Foundation
import Observation

/// What the Map tab shows: the places, or the boards.
enum MapMode: String, CaseIterable, Identifiable, Sendable {
    case map = "Map", board = "Board"
    var id: String { rawValue }
}

/// The places shown on the Map tab's map. A server older than the places route answers 404: then there is no map
/// and the Map tab shows its board as before, with no error.
@MainActor
@Observable
final class PlacesStore {
    private(set) var places: [MapPlace] = []
    /// Nil until the first answer. False on a server without places: the map hides.
    private(set) var available: Bool?
    private(set) var loading = false
    /// Set when the places could not be loaded (not for a 404).
    var errorMessage: String?
    /// What the switch was last set to; nil until it is used.
    private(set) var chosen: MapMode?
    @ObservationIgnored private var handledBoardLinks = 0

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [weak app] in app?.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    /// A new connection: forget the places and the switch. `handledBoardLinks` stays, so a link already followed doesn't
    /// show the board again when the Map tab is made anew.
    func reset() { places = []; available = nil; loading = false; errorMessage = nil; chosen = nil; generation += 1 }

    /// The map when the server has places, else the board. What the switch was set to wins.
    var shown: MapMode { hasMap ? (chosen ?? .map) : .board }

    func choose(_ mode: MapMode) { chosen = mode }

    /// A link to a board was followed (`count` is how many have been, in all). A new one shows the board, whichever mode
    /// was on; the same count again (the tab came back) leaves the switch alone. True when the link is a new one.
    @discardableResult
    func boardLinked(_ count: Int) -> Bool {
        guard count != handledBoardLinks else { return false }
        handledBoardLinks = count
        chosen = .board
        return true
    }

    /// True when there is something to draw: a server with places, and at least one with a usable point.
    var hasMap: Bool { available == true && !places.isEmpty }

    func load() async {
        guard let api = resolveAPI() else { return }
        let mine = generation
        loading = true
        defer { if mine == generation { loading = false } }
        do {
            let list = try await api.places()
            guard mine == generation else { return }
            places = list.filter(\.isValid)
            available = true
            errorMessage = nil
        } catch {
            guard mine == generation, !error.isCancellation else { return }
            if case JuneAPIError.server(let status, _, _) = error, status == 404 {
                places = []; available = false; errorMessage = nil
                return
            }
            errorMessage = "Could not load places"
        }
    }
}
