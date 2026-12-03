import Foundation
import Observation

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

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [weak app] in app?.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() { places = []; available = nil; loading = false; errorMessage = nil; generation += 1 }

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
