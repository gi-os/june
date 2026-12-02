import Foundation
import Testing
@testable import June

/// `/status` says where June's default model runs (contract 0.7); older servers leave `brain` out.
struct ServerStatusTests {

    private func status(_ json: String) throws -> ServerStatus {
        try JuneCoding.makeDecoder().decode(ServerStatus.self, from: Data(json.utf8))
    }

    @Test func aClaudeServerSaysSo() throws {
        let s = try status("""
        { "version": "0.7.0", "brain": { "where": "cloud", "model": "claude-opus-5-5" },
          "machines": [], "models": [ { "id": "claude-opus-5-5", "where": "cloud", "ready": true } ] }
        """)
        #expect(s.brain?.where == .cloud)
        #expect(s.brain?.model == "claude-opus-5-5")
    }

    @Test func anOlderServerHasNoBrainAndRunsAtHome() throws {
        let s = try status("""
        { "version": "0.5.0", "machines": [ { "role": "gpu", "online": true, "detail": "ready" } ], "models": [] }
        """)
        #expect(s.brain == nil)
    }

    @MainActor @Test func theAppKnowsWhenJuneRunsInTheCloud() {
        let store = AppStore()
        #expect(!store.runsInTheCloud)
        store.brain = .init(where: .local, model: "local-model")
        #expect(!store.runsInTheCloud)
        store.brain = .init(where: .cloud, model: "claude-opus-5-5")
        #expect(store.runsInTheCloud)
    }
}
