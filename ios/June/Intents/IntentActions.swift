import Foundation

/// What Siri and Shortcuts do, away from the intent types so it can be tested (contract 0.11): chat in main, Today, and
/// approving a proposal. Approving follows the notification rules.
struct IntentActions: Sendable {
    /// What an approval from Siri came to, in words to say.
    struct Approval: Equatable, Sendable {
        enum Result: Equatable, Sendable { case approved, nothingWaiting, several, needsApp, changed, failed }
        var result: Result
        var words: String
    }

    enum Failure: Error, Equatable, LocalizedError {
        case notConnected
        case noAnswer
        var errorDescription: String? {
            switch self {
            case .notConnected: "June isn't connected. Open June to pair this phone."
            case .noAnswer: "June didn't answer. Try again in the app."
            }
        }
    }

    var ask: @Sendable (_ question: String) async throws -> String
    var today: @Sendable () async throws -> Glance
    var approve: @Sendable (_ title: String?) async -> Approval

    /// The real thing, on the server this phone is paired with.
    static func live(connection: SharedConnection?) -> IntentActions {
        let make: @Sendable () throws -> any JuneAPI = {
            guard let connection, let api = try? HTTPJuneAPI(serverAddress: connection.server, token: connection.token) else { throw Failure.notConnected }
            return api
        }
        // The signing keys are the ones for this server, kept in the Keychain by the app.
        return with(api: make, keys: {
            guard let connection else { return nil }
            return await MainActor.run { PhoneKeyStore.record(for: .server(address: connection.server)).flatMap { $0.sent ? $0.keys : nil } }
        })
    }

    /// Over any API, for the tests. `keys` are this phone's signing keys, or nil.
    static func with(api: @escaping @Sendable () throws -> any JuneAPI, keys: @escaping @Sendable () async -> PhoneKeys?) -> IntentActions {
        IntentActions(
            ask: { question in
                let text = question.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { throw Failure.noAnswer }
                // `local`: the question stays on the home server. A cloud question would need an answer to a consent
                // question, which a voice shortcut can't give.
                var reply = ""
                for try await event in try api().sendMessage(text: text, agent: .local, images: []) {
                    switch event {
                    case .delta(let piece): reply += piece
                    case .done(let message): if !message.text.isEmpty { reply = message.text }
                    case .error(_, let message): throw JuneAPIError.server(status: 500, code: "chat", message: message)
                    default: break
                    }
                }
                guard !reply.isEmpty else { throw Failure.noAnswer }
                return reply
            },
            today: { try await api().glance() },
            approve: { title in
                guard let client = try? api() else { return Approval(result: .failed, words: Failure.notConnected.errorDescription ?? "") }
                let signingKeys = await keys()
                return await approve(title: title, waiting: { try await client.proposals(status: .waiting) },
                                     runner: PushActionRunner(api: client, keys: signingKeys))
            })
    }

    /// Picks the one waiting request that matches and approves it the way a notification's button does. Over closures so
    /// the rules can be tested without a server.
    static func approve(title: String?, waiting list: () async throws -> [Proposal], runner: PushActionRunner) async -> Approval {
        guard let waiting = try? await list() else { return Approval(result: .failed, words: "Could not reach June.") }
        let wanted = title?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let matches = waiting.filter { wanted.isEmpty || $0.title.localizedCaseInsensitiveContains(wanted) }
        guard let proposal = matches.first else {
            return Approval(result: .nothingWaiting, words: wanted.isEmpty ? "Nothing is waiting for your OK." : "Nothing waiting matches \(wanted).")
        }
        // More than one: Siri doesn't guess which.
        guard matches.count == 1 else {
            return Approval(result: .several, words: "\(matches.count) requests are waiting. Open June to choose.")
        }
        let outcome = await runner.run(.approve, payload: PushPayload(proposalId: proposal.id, revision: proposal.revision))
        switch outcome {
        case .done: return Approval(result: .approved, words: "Approved: \(proposal.title).")
        case .needsApp: return Approval(result: .needsApp, words: "Open June to approve \(proposal.title).")
        case .changed: return Approval(result: .changed, words: "\(proposal.title) changed. Check it in June.")
        case .failed: return Approval(result: .failed, words: "Could not send that. Try again in June.")
        }
    }
}
