import Foundation
import Observation

/// The apps June made, and what each one shows (contract 0.9). Each app is drawn from the last view the server sent.
@MainActor
@Observable
final class AppsStore {
    private(set) var summaries: [AppSummary] = []
    private(set) var isLoadingList = false
    private(set) var listError: String?
    /// The last view of each app, kept so a page that fails to refresh still shows something.
    private(set) var views: [String: AppView] = [:]
    private(set) var loading: Set<String> = []
    /// Why the last load or refresh of an app failed. Cleared by the next one that works.
    private(set) var loadErrors: [String: String] = [:]
    /// Apps with an action in flight.
    private(set) var running: Set<String> = []

    /// What happened to an action.
    enum Outcome: Equatable {
        case done(message: String?)
        /// A bad form value (`422`): the message belongs on that field.
        case invalid(field: String, message: String)
        case failed(String)
    }

    /// An action that reaches outside the app comes back as a proposal; the app shows it to approve.
    @ObservationIgnored var onProposal: (@MainActor (Proposal) -> Void)?

    @ObservationIgnored private unowned let app: AppStore
    /// Goes up whenever an app's data changes under a person's hands, so a slower, older answer doesn't overwrite it.
    @ObservationIgnored private var stamps: [String: Int] = [:]
    init(app: AppStore) { self.app = app }

    func reset() {
        summaries = []; views = [:]; loading = []; loadErrors = [:]; running = []; stamps = [:]
        listError = nil; isLoadingList = false
    }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func stamp(_ id: String) -> Int { stamps[id] ?? 0 }
    private func bump(_ id: String) { stamps[id] = stamp(id) + 1 }

    // MARK: The list

    func loadList() async {
        let version = app.apiVersion
        isLoadingList = true
        defer { if version == app.apiVersion { isLoadingList = false } }
        do {
            let loaded = try await client().apps()
            guard version == app.apiVersion else { return }
            summaries = loaded
            listError = nil
        } catch {
            guard version == app.apiVersion, !error.isCancellation else { return }
            listError = error.userMessage
        }
    }

    // MARK: One app

    /// Opens an app: what's kept shows at once, and the page is replaced when the server answers.
    func load(_ id: String) async { await fetch(id) { try await $0.app(id: id) } }

    /// Pull to refresh: the server runs the app again. Waits for an action that is still running.
    func refresh(_ id: String) async {
        guard !running.contains(id) else { return }
        await fetch(id) { try await $0.refreshApp(id: id) }
    }

    private func fetch(_ id: String, _ request: (any JuneAPI) async throws -> AppView) async {
        let version = app.apiVersion
        let started = stamp(id)
        loading.insert(id)
        defer { if version == app.apiVersion { loading.remove(id) } }
        do {
            let view = try await request(try client())
            guard version == app.apiVersion, started == stamp(id) else { return }
            views[id] = view
            loadErrors[id] = nil
            remember(view)
        } catch {
            guard version == app.apiVersion, !error.isCancellation else { return }
            loadErrors[id] = error.userMessage
        }
    }

    /// Runs a list row, a button, or a form's submit. `values` are the form's fields as strings.
    func run(_ id: String, action: String, values: [String: String]? = nil) async -> Outcome {
        guard !running.contains(id) else { return .failed("Wait for the last change to finish.") }
        let version = app.apiVersion
        running.insert(id)
        bump(id)
        defer { if version == app.apiVersion { running.remove(id); bump(id) } }
        do {
            let result = try await client().runAppAction(appId: id, actionId: action, values: values)
            guard version == app.apiVersion else { return .done(message: nil) }
            views[id] = result.view
            loadErrors[id] = nil
            remember(result.view)
            if let proposal = result.proposal { onProposal?(proposal) }
            return .done(message: result.message)
        } catch JuneAPIError.invalid(let field, let message) {
            return .invalid(field: field, message: message)
        } catch {
            return .failed(error.userMessage)
        }
    }

    /// Keeps a suggested app (approves its proposal) or turns it down (denies it, and the app goes away).
    /// Returns true when the server took the answer.
    func decide(_ id: String, keep: Bool) async -> Bool {
        let version = app.apiVersion
        guard let proposalID = views[id]?.proposalId ?? summaries.first(where: { $0.id == id })?.proposalId else { return false }
        do {
            let api = try client()
            let proposal = try await api.proposal(id: proposalID)
            _ = try await api.decideProposal(id: proposalID, decision: keep ? .approve : .deny, revision: proposal.revision)
            guard version == app.apiVersion else { return true }
            if keep {
                // The server may take a moment to mark it kept.
                for attempt in 0..<3 {
                    await load(id)
                    if views[id]?.status != .suggested { break }
                    if attempt < 2 { try? await Task.sleep(for: .seconds(1)) }
                }
                await loadList()
            } else {
                summaries.removeAll { $0.id == id }
                views[id] = nil; loadErrors[id] = nil; stamps[id] = nil
            }
            return true
        } catch {
            guard version == app.apiVersion, !error.isCancellation else { return false }
            loadErrors[id] = error.userMessage
            return false
        }
    }

    /// Returns true when the server removed the app.
    func delete(_ id: String) async -> Bool {
        let version = app.apiVersion
        do {
            try await client().deleteApp(id: id)
            guard version == app.apiVersion else { return true }
            summaries.removeAll { $0.id == id }
            views[id] = nil; loadErrors[id] = nil; stamps[id] = nil
            return true
        } catch {
            guard version == app.apiVersion, !error.isCancellation else { return false }
            loadErrors[id] = error.userMessage
            return false
        }
    }

    /// Keeps the list's line for an app in step with its newest view.
    private func remember(_ view: AppView) {
        guard let i = summaries.firstIndex(where: { $0.id == view.id }) else { return }
        summaries[i].title = view.title
        summaries[i].pebble = view.pebble
        summaries[i].updatedAt = view.updatedAt
    }
}
