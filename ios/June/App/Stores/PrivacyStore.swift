import Foundation
import Observation

/// Where June may send things: cloud setting and what never leaves home.
@MainActor
@Observable
final class PrivacyStore {
    private(set) var privacy: Privacy?
    private(set) var isLoading = false
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() { privacy = nil; errorMessage = nil }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error is CancellationError { return }
        errorMessage = error.localizedDescription
    }

    func load() async {
        isLoading = true
        defer { isLoading = false }
        do { privacy = try await client().privacy() } catch { fail(error) }
    }

    func setCloud(_ cloud: Privacy.Cloud) async {
        await patch(PrivacyPatch(cloud: cloud, neverSend: nil))
    }

    /// Turns one category ("messages", "health", "money", "location") on or off the never-send list.
    func setNeverSend(_ category: String, _ on: Bool) async {
        var list = privacy?.neverSend ?? []
        list.removeAll { $0 == category }
        if on { list.append(category) }
        await patch(PrivacyPatch(cloud: nil, neverSend: list))
    }

    private func patch(_ change: PrivacyPatch) async {
        do { privacy = try await client().patchPrivacy(change) } catch { fail(error) }
    }

    /// Answers a cloud question outside the chat screen. In chat, `AppStore.answerConsent` does the same.
    func answer(_ consent: Consent, allow: Bool, remember: Bool = false) async {
        do { try await client().answerConsent(id: consent.id, allow: allow, remember: remember) } catch { fail(error) }
    }
}
