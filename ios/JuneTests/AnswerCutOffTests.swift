import Foundation
import Testing
@testable import June

/// An answer whose stream ends with no `done` and no error (the server was stopped in the middle of it) is marked as cut
/// off, instead of looking like any finished answer. The sample server stops a reply after a few words for a message that
/// starts with `[cutoff]`.
@Suite(.serialized) @MainActor
struct AnswerCutOffTests {
    private func makeApp() -> AppStore {
        MockThreadsState.shared.reset()
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.showWelcome = false
        return app
    }

    private func settle(_ app: AppStore) async {
        for _ in 0..<400 where app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
    }

    @Test func aHalfAnswerIsMarkedAsCutOffAndKeepsItsWords() async throws {
        let app = makeApp()
        #expect(app.submit("[cutoff] the server will stop"))
        await settle(app)
        let answer = try #require(app.messages.last { $0.role == .june })
        #expect(answer.text == "Taking my time with this one. First I look at")
        #expect(app.cutOffAnswers[answer.id]?.question == "[cutoff] the server will stop")
        #expect(app.failedMessageIDs.isEmpty)       // the question was sent, so it is not "Not sent"
    }

    @Test func aFinishedAnswerIsNotMarked() async {
        let app = makeApp()
        #expect(app.submit("Hello"))
        await settle(app)
        #expect(app.messages.contains { $0.role == .june && !$0.text.isEmpty })
        #expect(app.cutOffAnswers.isEmpty)
    }

    @Test func tryAgainAsksTheQuestionAgainInPlaceOfTheHalfAnswer() async throws {
        let app = makeApp()
        #expect(app.submit("[cutoff] the server will stop"))
        await settle(app)
        let first = try #require(app.messages.last { $0.role == .june })
        app.retryCutOff(first.id)
        await settle(app)
        #expect(!app.messages.contains { $0.id == first.id })                       // the old half answer is gone
        #expect(app.messages.filter { $0.role == .you }.count == 1)                 // and the question is not shown twice
        let again = try #require(app.messages.last { $0.role == .june })
        #expect(again.id != first.id && app.cutOffAnswers[first.id] == nil)
        #expect(app.cutOffAnswers[again.id] != nil)                                 // the sample server stops this one too
    }
}
