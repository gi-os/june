import Foundation

/// Sample profile and instructions (contract 0.11). A write from the app applies at once; text over its limit, or that
/// looks like a secret, is a 422 and nothing changes.
final class MockPinnedState: @unchecked Sendable {
    static let shared = MockPinnedState()
    private let lock = NSLock()
    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    private var pinned = MockPinnedState.seed()

    static func seed() -> Pinned {
        Pinned(profile: PinnedText(text: "I live in Lyon with Sam. I work from home on Tuesdays and Thursdays.", max: 2000,
                                   updatedAt: Date.now.addingTimeInterval(-3 * 86_400)),
               instructions: PinnedText(text: "Keep answers short. Never book anything before 9.", max: 1500,
                                        updatedAt: Date.now.addingTimeInterval(-2 * 86_400)))
    }

    func reset() { locked { pinned = Self.seed() } }
    func current() -> Pinned { locked { pinned } }

    /// What the real server refuses: a password, a card number or a key.
    static func looksLikeSecret(_ text: String) -> Bool {
        let lower = text.lowercased()
        if lower.contains("password is") || lower.contains("api key") || lower.contains("sk-") || lower.contains("-----begin") { return true }
        var run = 0
        for ch in text {
            if ch.isNumber { run += 1; if run >= 13 { return true } } else if ch != " " && ch != "-" { run = 0 }
        }
        return false
    }

    func write(_ patch: PinnedPatch) throws -> Pinned {
        func refuse(_ message: String) -> JuneAPIError { .server(status: 422, code: "invalid_request", message: message) }
        return try locked {
            if let text = patch.profile {
                guard text.count <= pinned.profile.max else { throw refuse("The profile is over \(pinned.profile.max) characters") }
                guard !Self.looksLikeSecret(text) else { throw refuse("That looks like a secret. Leave it out") }
            }
            if let text = patch.instructions {
                guard text.count <= pinned.instructions.max else { throw refuse("The instructions are over \(pinned.instructions.max) characters") }
                guard !Self.looksLikeSecret(text) else { throw refuse("That looks like a secret. Leave it out") }
            }
            if let text = patch.profile { pinned.profile.text = text; pinned.profile.updatedAt = .now }
            if let text = patch.instructions { pinned.instructions.text = text; pinned.instructions.updatedAt = .now }
            return pinned
        }
    }
}

extension MockJuneAPI {
    func pinned() async throws -> Pinned {
        try? await Task.sleep(nanoseconds: 80_000_000)
        return MockPinnedState.shared.current()
    }

    func patchPinned(_ patch: PinnedPatch) async throws -> Pinned {
        try? await Task.sleep(nanoseconds: 120_000_000)
        return try MockPinnedState.shared.write(patch)
    }
}
