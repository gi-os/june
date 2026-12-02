import Foundation
import Observation

/// Where June may send things: cloud setting and what never leaves home.
@MainActor
@Observable
final class PrivacyStore {
    private(set) var privacy: Privacy?
    private(set) var isLoading = false
    var errorMessage: String?

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var queue: Task<Void, Never>?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [unowned app] in app.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() { privacy = nil; errorMessage = nil; queue = nil; generation += 1 }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.userMessage
    }

    func load() async {
        isLoading = true
        defer { isLoading = false }
        do { privacy = try await client().privacy() } catch { fail(error) }
    }

    func setCloud(_ cloud: Privacy.Cloud) async {
        privacy?.cloud = cloud
        await patch(PrivacyPatch(cloud: cloud, neverSend: nil))
    }

    func setSpace(_ change: PrivacyPatch.SpacePatch) async {
        guard let index = privacy?.spaces?.firstIndex(where: { $0.id == change.id }) else { return }
        if let cloud = change.cloud { privacy?.spaces?[index].cloud = cloud }
        if let keep = change.keepActionItems { privacy?.spaces?[index].keepActionItems = keep }
        errorMessage = nil
        await patch(PrivacyPatch(spaces: [change]))
    }

    /// Turns one category ("messages", "health", "money", "location") on or off the never-send list.
    /// The list is built from the latest local intent, so quick toggles add up instead of overwriting each other.
    func setNeverSend(_ category: String, _ on: Bool) async {
        var list = privacy?.neverSend ?? []
        list.removeAll { $0 == category }
        if on { list.append(category) }
        privacy?.neverSend = list
        await patch(PrivacyPatch(cloud: nil, neverSend: list))
    }

    /// Takes back a remembered consent; June asks again next time.
    func forget(_ consent: RememberedConsent) async {
        do {
            try await client().deleteConsent(id: consent.id)
            privacy?.remembered.removeAll { $0.id == consent.id }
            await load()
        } catch { fail(error) }
    }

    /// Sends changes one after another, so two PATCHes are never in flight together. Only the last answer
    /// replaces the screen's state; if one fails, the server's state is loaded again.
    private func patch(_ change: PrivacyPatch) async {
        generation += 1
        let mine = generation
        let previous = queue
        let task = Task { [weak self] in
            await previous?.value
            guard let self else { return }
            do {
                let result = try await self.client().patchPrivacy(change)
                if self.generation == mine { self.privacy = result }
            } catch {
                self.fail(error)
                if self.generation == mine, let fresh = try? await self.client().privacy() { self.privacy = fresh }
            }
        }
        queue = task
        await task.value
    }

    /// Answers a cloud question outside the chat screen. In chat, `AppStore.answerConsent` does the same.
    func answer(_ consent: Consent, allow: Bool, remember: Bool = false) async {
        do { try await client().answerConsent(id: consent.id, allow: allow, remember: remember) } catch { fail(error) }
    }
}
