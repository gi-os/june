import Foundation

/// Sample glance and Live Activity registrations (contract 0.11).
final class MockLiveState: @unchecked Sendable {
    static let shared = MockLiveState()
    private let lock = NSLock()
    private var registered: [String: (token: String, cardId: String?, taskId: String?)] = [:]

    func put(_ id: String, token: String, cardId: String?, taskId: String?) { lock.withLock { registered[id] = (token, cardId, taskId) } }
    func end(_ id: String) { lock.withLock { registered[id] = nil } }
    func isRegistered(_ id: String) -> Bool { lock.withLock { registered[id] != nil } }
    func token(_ id: String) -> String? { lock.withLock { registered[id]?.token } }
    func reset() { lock.withLock { registered = [:] } }
}

extension MockJuneAPI {
    func glance() async throws -> Glance {
        try? await Task.sleep(nanoseconds: 60_000_000)
        let proposals = MockState.shared.allProposals().filter { $0.status == .waiting }
        let cards = MockState.shared.allCards().prefix(3).map { card in
            Glance.Card(id: card.id, kind: card.kind.rawValue, tag: card.tag, pebble: card.pebble.rawValue, title: card.title,
                        proposalId: card.proposalId)
        }
        return Glance(date: Self.todayKey, cards: Array(cards), waiting: proposals.count, working: 0, updatedAt: .now)
    }

    func registerLiveActivity(id: String, token: String, cardId: String?, taskId: String?) async throws {
        MockLiveState.shared.put(id, token: token, cardId: cardId, taskId: taskId)
    }

    func endLiveActivity(id: String) async throws { MockLiveState.shared.end(id) }
}
