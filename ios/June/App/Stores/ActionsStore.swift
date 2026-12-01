import Foundation
import Observation

/// Proposals you approve or deny, and the drafts behind them.
@MainActor
@Observable
final class ActionsStore {
    private(set) var proposals: [Proposal] = []
    private(set) var drafts: [String: Draft] = [:]
    private(set) var isLoading = false
    /// Proposal ids with a decision in flight.
    private(set) var deciding: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() { proposals = []; drafts = [:]; deciding = []; errorMessage = nil }

    var waiting: [Proposal] { proposals.filter { $0.status == .waiting } }

    func proposal(_ id: String) -> Proposal? { proposals.first { $0.id == id } }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error is CancellationError { return }
        errorMessage = error.localizedDescription
    }

    private func store(_ proposal: Proposal) {
        if let i = proposals.firstIndex(where: { $0.id == proposal.id }) { proposals[i] = proposal } else { proposals.append(proposal) }
    }

    // MARK: Proposals

    func loadProposals(status: Proposal.Status? = nil) async {
        isLoading = true
        defer { isLoading = false }
        do { proposals = try await client().proposals(status: status) } catch { fail(error) }
    }

    /// Fetches one proposal (a card or chat message may point at one this store hasn't seen).
    @discardableResult
    func load(proposal id: String) async -> Proposal? {
        do { let p = try await client().proposal(id: id); store(p); return p } catch { fail(error); return nil }
    }

    /// Adds proposals that arrived inside a chat message, so one place holds the latest state.
    func adopt(_ incoming: [Proposal]) { incoming.forEach(store) }

    /// Approve or deny. The screen confirms the cost and asks for Face ID before it calls this with `.approve`.
    /// After an approval the store keeps checking until the server finishes or gives up.
    @discardableResult
    func decide(_ proposal: Proposal, _ decision: ProposalDecisionRequest.Decision,
                edits: [Proposal.Detail]? = nil) async -> Proposal? {
        guard !deciding.contains(proposal.id) else { return nil }
        deciding.insert(proposal.id)
        defer { deciding.remove(proposal.id) }
        do {
            var current = try await client().decideProposal(id: proposal.id, decision: decision, edits: edits)
            store(current)
            if decision == .approve {
                for _ in 0..<10 where current.status == .approved {
                    try await Task.sleep(for: .seconds(1))
                    current = try await client().proposal(id: proposal.id)
                    store(current)
                }
            }
            return current
        } catch { fail(error); return nil }
    }

    // MARK: Drafts

    @discardableResult
    func loadDraft(_ id: String) async -> Draft? {
        do { let d = try await client().draft(id: id); drafts[id] = d; return d } catch { fail(error); return nil }
    }

    @discardableResult
    func updateDraft(_ id: String, text: String? = nil, subject: String? = nil, to: [String]? = nil) async -> Draft? {
        do {
            let d = try await client().patchDraft(id: id, patch: DraftPatch(text: text, subject: subject, to: to))
            drafts[id] = d
            return d
        } catch { fail(error); return nil }
    }

    /// Sending as you needs approval, so this returns the proposal to show.
    func sendDraft(_ id: String) async -> Proposal? {
        do { let p = try await client().sendDraft(id: id); store(p); return p } catch { fail(error); return nil }
    }
}
