import Foundation

/// Sample connectors (contract 0.9): two June suggests, one that is connected, and more to connect.
/// The names and reasons are invented.
extension MockState {
    static func seedConnectors() -> [Source] {
        [
            Source(id: "con_notebook", name: "Notebook", where: .server, status: .off, kind: "connector",
                   suggested: true, why: "You get Notebook invites by mail", does: "Read and add pages"),
            Source(id: "con_tasklist", name: "Tasklist", where: .server, status: .off, kind: "connector",
                   suggested: true, why: "You asked about your task list twice", does: "See and add tasks"),
            Source(id: "con_drive", name: "Cloud Drive", where: .server, status: .on, kind: "connector",
                   does: "Find and read your files"),
            Source(id: "con_chat", name: "Team Chat", where: .server, status: .off, kind: "connector",
                   does: "Read channels and draft replies"),
            Source(id: "con_expenses", name: "Expense Tracker", where: .server, status: .off, kind: "connector",
                   does: "See your receipts and spending"),
            Source(id: "con_reading", name: "Reading List", where: .server, status: .off, kind: "connector",
                   does: "Save and find articles")
        ]
    }

    /// The Today card that offers a suggested connector, with a link that opens its sign-in.
    static func connectCard(created: Date) -> Card {
        Card(id: "card_connect_con_notebook", kind: .other, tag: "Connect", pebble: .ochre,
             title: "Connect Notebook?",
             body: "You get Notebook invites by mail. June could read and add pages for you.",
             actions: [Action(id: "act_connect_con_notebook", label: "Connect", kind: .link, target: "june://connect/con_notebook"),
                       Action(id: "act_connect_notnow", label: "Not now", kind: .server, target: "")],
             sources: [], createdAt: created)
    }
}

extension MockJuneAPI {
    func connectors() async throws -> [Source] {
        try? await Task.sleep(nanoseconds: 120 * 1_000_000)
        return MockState.shared.allConnectors()
    }

    /// A sign-in that came back to the app link (0.11): an unknown `state` is `404`, one that was used is `409`.
    func oauthCallback(_ callback: OAuthCallback) async throws {
        try? await Task.sleep(nanoseconds: 150 * 1_000_000)
        switch MockState.shared.finishSignIn(state: callback.state) {
        case .unknown:
            throw JuneAPIError.server(status: 404, code: "not_found", message: "Not found")
        case .used:
            throw JuneAPIError.server(status: 409, code: "conflict", message: "That sign-in was used already.")
        case .taken(let id):
            let failed = callback.error != nil
            let waits = waitsForApproval && !failed
            if let source = MockState.shared.updateSource(id, {
                $0.status = failed ? .error : (waits ? .connecting : .on)
                if waits { $0.detail = Source.waitingForApproval }
                if !failed { $0.suggested = nil }
            }), !failed, !waits {
                MockState.shared.settleConnectCard(for: source)
            }
        }
    }
}
