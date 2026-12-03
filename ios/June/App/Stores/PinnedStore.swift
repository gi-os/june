import Foundation
import Observation

/// The profile and instructions you write for June (contract 0.11, Profile and instructions).
@MainActor
@Observable
final class PinnedStore {
    enum Field: String, Sendable { case profile, instructions }

    private(set) var pinned: Pinned?
    /// Nil until the first answer. False on a server older than 0.11: the row hides.
    private(set) var available: Bool?
    private(set) var saving: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [unowned app] in app.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() { pinned = nil; available = nil; saving = []; errorMessage = nil; generation += 1 }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    func load() async {
        let mine = generation
        do {
            let value = try await client().pinned()
            guard mine == generation else { return }
            pinned = value
            available = true
        } catch {
            guard mine == generation, !error.isCancellation else { return }
            if case JuneAPIError.server(let status, _, _) = error, status == 404 { available = false; return }
            errorMessage = error.userMessage
        }
    }

    func saved(_ field: Field) -> PinnedText? { field == .profile ? pinned?.profile : pinned?.instructions }

    /// What a text field shows next to it: "412 of 2000", or how far over it is.
    nonisolated static func counter(_ text: String, max: Int) -> String {
        text.count > max ? "\(text.count - max) over" : "\(text.count) of \(max)"
    }

    nonisolated static func isOver(_ text: String, max: Int) -> Bool { text.count > max }

    /// Saves one text. An over-long or secret-looking text is refused by the server and nothing changes.
    @discardableResult
    func save(_ field: Field, text: String) async -> Bool {
        guard !saving.contains(field.rawValue) else { return false }
        saving.insert(field.rawValue)
        defer { saving.remove(field.rawValue) }
        let patch = field == .profile ? PinnedPatch(profile: text) : PinnedPatch(instructions: text)
        do {
            pinned = try await client().patchPinned(patch)
            errorMessage = nil
            return true
        } catch {
            if !error.isCancellation { errorMessage = error.userMessage }
            return false
        }
    }
}
