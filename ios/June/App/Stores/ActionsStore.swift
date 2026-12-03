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
        if error.isCancellation { return }
        errorMessage = error.userMessage
    }

    private func store(_ proposal: Proposal) {
        let before = self.proposal(proposal.id)?.status
        if let i = proposals.firstIndex(where: { $0.id == proposal.id }) { proposals[i] = proposal } else { proposals.append(proposal) }
        if before != proposal.status, [.done, .failed, .denied].contains(proposal.status) {
            app.cardAnswered(proposal.id)   // June says how it went in chat, a little later
        }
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

    /// A proposal that arrived on `/today/stream` (an outcome: done, failed, expired). One for the phone that was approved
    /// has its task queued by now, so the phone looks for it.
    func apply(_ incoming: Proposal) {
        store(incoming)
        if Self.isForThePhone(incoming), incoming.status == .approved || incoming.status == .done { Task { await PhoneTasks.run() } }
    }

    /// A calendar or reminder proposal ends in a phone task (contract 0.9 and 0.11).
    nonisolated static func isForThePhone(_ proposal: Proposal) -> Bool { proposal.kind == .calendar || proposal.kind == .reminder }

    /// Copy for the errors a proposal can answer with.
    private func message(for error: Error) -> String {
        if case JuneAPIError.server(_, let code, let text) = error,
           let known = ProposalCheck.message(code: code, serverText: text, hasKeys: app.signingKeys() != nil) {
            return known
        }
        return error.userMessage
    }

    // MARK: Signed approvals

    /// `GET /proposals/{id}/content`, checked against the intent's digest.
    func content(for proposal: Proposal, intent: Intent) async -> ProposalCheck.ContentCheck? {
        do {
            let data = try await client().proposalContent(id: proposal.id)
            return ProposalCheck.check(content: data, for: intent)
        } catch {
            fail(error)
            return nil
        }
    }

    /// The keys to sign with on this connection. Sends them first if this server doesn't have them yet.
    func signingKeys() async -> PhoneKeys? {
        if app.signingKeys() == nil { await app.sendKeysIfNeeded() }
        return app.signingKeys()?.keys
    }

    /// Whether the server said this phone must be let in by a device that signs before it can approve.
    var waitingToBeLetIn: Bool { app.signingKeys()?.waiting == true }

    /// Whether this phone signs on this connection (keys made, and taken by the server).
    var hasSigningKeys: Bool { app.signingKeys() != nil }

    /// The proposal changed or ran out since it was shown: load it again to show where it stands.
    private func isConflict(_ error: Error) -> Bool {
        if case JuneAPIError.server(_, let code, _) = error { return code == "conflict" || code == "expired" }
        return false
    }

    /// Changes details before approving (`PATCH`). The proposal stays waiting, with its new cost and revision.
    @discardableResult
    func edit(_ proposal: Proposal, _ edits: [ProposalEdit]) async -> Proposal? {
        guard !edits.isEmpty else { return proposal }
        do {
            let updated = try await client().editProposal(id: proposal.id, edits: edits)
            store(updated)
            errorMessage = nil
            return updated
        } catch {
            if isConflict(error) { await load(proposal: proposal.id) }
            errorMessage = message(for: error)
            return nil
        }
    }

    /// Approve or deny, for the revision on the `proposal` passed in (the one the person saw and confirmed;
    /// if it changed since, the server answers 409). The screen confirms the cost and asks
    /// for Face ID before it calls this with `.approve`. The server answers once the decision is
    /// recorded; the outcome arrives on the Today stream, so the store also checks for a short while.
    /// `signed` is the whole body for a proposal with an intent: the signature and the grant (contract 0.10).
    @discardableResult
    func decide(_ proposal: Proposal, _ decision: ProposalDecisionRequest.Decision,
                signed: ProposalDecisionRequest? = nil) async -> Proposal? {
        guard !deciding.contains(proposal.id) else { return nil }
        deciding.insert(proposal.id)
        defer { deciding.remove(proposal.id) }
        let recorded: Proposal
        do {
            if let signed {
                recorded = try await client().decideProposal(id: proposal.id, request: signed)
            } else {
                recorded = try await client().decideProposal(id: proposal.id, decision: decision, revision: proposal.revision)
            }
        } catch {
            if isConflict(error) { await load(proposal: proposal.id) }
            if case JuneAPIError.server(_, "signature_required", _) = error { app.noteCanApprove(false) }
            fail(message: message(for: error), error)
            return nil
        }
        store(recorded)
        errorMessage = nil
        if decision == .approve, signed != nil { app.noteCanApprove(true) }
        var current = recorded
        if decision == .approve {
            // A proposal for the phone (a calendar event, a reminder) becomes a phone task once the decision is recorded,
            // and the server may call the proposal done as soon as it is queued. Look now, whatever the stream says next.
            if Self.isForThePhone(proposal) { await PhoneTasks.run() }
            // The decision is recorded. Whatever happens while waiting for the outcome, report that.
            for _ in 0..<10 where current.status == .approved {
                do { try await Task.sleep(for: .seconds(1)) } catch { break }
                // The stream may have delivered the outcome already.
                if let seen = self.proposal(proposal.id), seen.status != .approved { return seen }
                // A proposal for the phone (a calendar event, a reminder) becomes a phone task once the decision is
                // recorded. Look for it now instead of waiting for the next launch or refresh.
                if Self.isForThePhone(proposal) { await PhoneTasks.run() }
                guard let next = try? await client().proposal(id: proposal.id) else { break }
                current = next
                store(current)
            }
        }
        return self.proposal(proposal.id) ?? current
    }

    private func fail(message: String, _ error: Error) {
        if error.isCancellation { return }
        errorMessage = message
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
