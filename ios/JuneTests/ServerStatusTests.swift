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

/// The app only says data stays at home when the server it is paired with says June runs a model at home.
struct PrivacyTextTests {
    private static let home = "Stays on your machines at home."
    private static let claude = "Stays at home, except what June sends to Claude to answer you."

    @MainActor @Test func beforeTheServerHasAnsweredTheLineIsTheCarefulOne() {
        let store = AppStore()
        #expect(!store.staysAtHome)
        #expect(store.staysHomeLine == Self.claude)
    }

    @MainActor @Test func aServerOnAHomeModelStaysHome() {
        let store = AppStore()
        store.brain = .init(where: .local, model: "local-model")
        #expect(store.staysAtHome)
        #expect(store.staysHomeLine == Self.home)
    }

    @MainActor @Test func aServerOnClaudeSaysWhatGoesToClaude() {
        let store = AppStore()
        store.brain = .init(where: .cloud, model: "claude-opus-5-5")
        store.statusLoaded = true
        #expect(!store.staysAtHome)
        #expect(store.staysHomeLine == Self.claude)
    }

    @MainActor @Test func anOlderServerWithNoBrainRunsAtHomeOnceItsStatusIsIn() {
        let store = AppStore()
        store.statusLoaded = true
        #expect(store.brain == nil)
        #expect(store.staysAtHome)
        #expect(store.staysHomeLine == Self.home)
    }

    @Test func settingsAndTheCallScreenFollowTheSameAnswer() {
        #expect(PrivacyText.settingsNote(atHome: true, inTheCloud: false).contains("models on your machines at home"))
        #expect(PrivacyText.settingsNote(atHome: false, inTheCloud: true).contains("runs on Claude"))
        // Not known yet: nothing about where June runs, only what is always true.
        let unknown = PrivacyText.settingsNote(atHome: false, inTheCloud: false)
        #expect(unknown == "What you turn off here never leaves home.")
        #expect(PrivacyText.callLabel(atHome: true, inTheCloud: false, claudeAgent: nil) == "Private · at home")
        #expect(PrivacyText.callLabel(atHome: false, inTheCloud: true, claudeAgent: nil) == "Cloud · Claude")
        #expect(PrivacyText.callLabel(atHome: true, inTheCloud: false, claudeAgent: "Claude Code") == "Cloud · Claude Code")
        #expect(PrivacyText.callLabel(atHome: false, inTheCloud: false, claudeAgent: nil) == "At home or Claude")
    }

    @MainActor @Test func theSampleServerReportsAHomeModelUnlessAskedOtherwise() async throws {
        let status = try await MockJuneAPI().status()
        #expect(status.brain?.where == (MockJuneAPI.cloudBrainDemo ? .cloud : .local))
    }
}
