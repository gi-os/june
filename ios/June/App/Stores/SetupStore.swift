import Foundation
import Observation

/// First run and connecting more sources: sources, reading progress, questions and what June learned.
@MainActor
@Observable
final class SetupStore {
    private(set) var setup: Setup?
    private(set) var questions: [Question] = []
    private(set) var profile: [ProfileItem] = []
    private(set) var isLoading = false
    /// Source ids with a connect or disconnect in flight.
    private(set) var busy: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() { setup = nil; questions = []; profile = []; busy = []; errorMessage = nil }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error is CancellationError { return }
        errorMessage = error.localizedDescription
    }

    /// Setup state, questions and profile together.
    func load() async {
        isLoading = true
        defer { isLoading = false }
        await loadSetup()
        await loadQuestions()
        await loadProfile()
    }

    /// Call again every few seconds while the stage is `reading` to keep progress fresh.
    func loadSetup() async {
        do { let value = try await client().setup(); setup = value; app.setup = value } catch { fail(error) }
    }

    func loadQuestions() async {
        do { questions = try await client().setupQuestions() } catch { fail(error) }
    }

    func loadProfile() async {
        do { profile = try await client().profile() } catch { fail(error) }
    }

    /// Starts connecting a source. The result says what to do next (open a URL, ask for the phone
    /// permission and send items with `ingest`, or have the Mac read it).
    func connect(_ source: Source) async -> ConnectResponse? {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        do {
            let response = try await client().connectSource(id: source.id)
            await loadSetup()
            return response
        } catch { fail(error); return nil }
    }

    func disconnect(_ source: Source, forget: Bool = false) async {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        do { try await client().disconnectSource(id: source.id, forget: forget); await loadSetup() } catch { fail(error) }
    }

    /// Sends a batch of phone items (up to 500). Returns how many the server took.
    func ingest(_ source: IngestSource, items: [IngestItem]) async -> Int? {
        do { return try await client().ingest(source: source, items: items) } catch { fail(error); return nil }
    }

    func answer(_ question: Question, with text: String) async {
        do {
            try await client().answerQuestion(id: question.id, answer: text)
            questions.removeAll { $0.id == question.id }
        } catch { fail(error) }
    }

    func decide(_ item: ProfileItem, _ decision: ProfileDecisionRequest.Decision, text: String? = nil) async {
        do {
            let updated = try await client().decideProfile(id: item.id, decision: decision, text: text)
            if let i = profile.firstIndex(where: { $0.id == item.id }) { profile[i] = updated }
        } catch { fail(error) }
    }
}
