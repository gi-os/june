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

/// The app only says data stays at home when the server it is paired with says it has no cloud model at all: not as its
/// brain, and not as an agent that is ready.
struct PrivacyTextTests {
    private static let home = "Stays on your machines at home."
    private static let claude = "Stays at home, except what June sends to Claude to answer you."

    /// A store as it is once the server has answered `/status` and `/agents`.
    @MainActor private func store(brain: ServerStatus.Brain? = .init(where: .local, model: "local-model"),
                                  models: [ServerStatus.Model] = [], agents: [Agent] = [],
                                  statusLoaded: Bool = true, agentsLoaded: Bool = true) -> AppStore {
        let s = AppStore()
        s.brain = brain; s.statusLoaded = statusLoaded; s.statusModels = models
        s.agents = agents; s.agentsLoaded = agentsLoaded
        return s
    }

    private static let home1 = Agent(id: "a1", name: "June", model: "local-model", where: .local, ready: true)
    private static func claudeAgent(ready: Bool) -> Agent { Agent(id: "a2", name: "Claude", model: "Claude", where: .cloud, ready: ready) }

    @MainActor @Test func beforeTheServerHasAnsweredTheLineIsTheCarefulOne() {
        let s = AppStore()
        #expect(!s.staysAtHome)
        #expect(s.staysHomeLine == Self.claude)
    }

    @MainActor @Test func aServerWithOnlyAHomeModelStaysHome() {
        let s = store(agents: [Self.home1])
        #expect(s.staysAtHome)
        #expect(s.staysHomeLine == Self.home)
    }

    @MainActor @Test func aHomeModelWithClaudeReadyAsAnAgentGetsTheCarefulLine() {
        let s = store(agents: [Self.home1, Self.claudeAgent(ready: true)])
        #expect(s.brainAtHome)                      // its own model is at home
        #expect(!s.staysAtHome && s.staysHomeLine == Self.claude)
    }

    @MainActor @Test func aHomeModelWithClaudeReadyInTheStatusListGetsTheCarefulLine() {
        let s = store(models: [.init(id: "Claude", where: .cloud, ready: true)], agents: [Self.home1])
        #expect(!s.staysAtHome && s.staysHomeLine == Self.claude)
    }

    @MainActor @Test func aClaudeThatIsNotReadyDoesNotCount() {
        let s = store(models: [.init(id: "Claude", where: .cloud, ready: false)], agents: [Self.home1, Self.claudeAgent(ready: false)])
        #expect(s.staysAtHome && s.staysHomeLine == Self.home)
    }

    @MainActor @Test func aServerOnClaudeSaysWhatGoesToClaude() {
        let s = store(brain: .init(where: .cloud, model: "claude-opus-5-5"), agents: [Self.home1])
        #expect(!s.staysAtHome && !s.brainAtHome && s.staysHomeLine == Self.claude)
    }

    @MainActor @Test func notKnowingTheAgentsYetIsTheCarefulLine() {
        let s = store(agentsLoaded: false)
        #expect(!s.staysAtHome && s.staysHomeLine == Self.claude)
    }

    @MainActor @Test func anOlderServerWithNoBrainRunsAtHomeOnceItsStatusAndAgentsAreIn() {
        let s = store(brain: nil, agents: [Self.home1])
        #expect(s.brain == nil && s.staysAtHome && s.staysHomeLine == Self.home)
    }

    @Test func settingsAndTheCallScreenFollowTheModelThatAnswers() {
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

    @MainActor @Test func theSampleServerHasAHomeModelAndClaudeReadyUnlessAskedOtherwise() async throws {
        var api = MockJuneAPI()
        api.homeOnly = false
        let mixedStatus = try await api.status()
        let mixedAgents = try await api.agents()
        #expect(mixedStatus.models.contains { $0.where == .cloud && $0.ready })
        #expect(mixedAgents.contains { $0.where == .cloud && $0.ready })
        #expect(MockJuneAPI.cloudBrainDemo || mixedStatus.brain?.where == .local)
        api.homeOnly = true
        let homeStatus = try await api.status()
        let homeAgents = try await api.agents()
        #expect(!homeStatus.models.contains { $0.where == .cloud })
        #expect(!homeAgents.contains { $0.where == .cloud })
    }

    /// The whole path: a sample server with a home brain and a ready Claude agent shows the careful line, one with no
    /// cloud model at all shows the plain one.
    @MainActor @Test func theLineFollowsWhatTheServerAnswersAfterALoad() async {
        for (homeOnly, line) in [(false, Self.claude), (true, Self.home)] {
            var api = MockJuneAPI()
            api.homeOnly = homeOnly
            let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!, sampleAPI: api)
            app.showWelcome = false
            app.useSampleData = true
            for _ in 0..<200 where !app.agentsLoaded { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(app.agentsLoaded && app.statusLoaded)
            #expect(app.staysHomeLine == line, "homeOnly \(homeOnly)")
        }
    }
}
