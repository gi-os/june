import Foundation
import Testing
@testable import June

/// When the model cannot answer after the server took the message, Chat says so under June's turn and the message is not
/// "Not sent". A stream that drops before it opens is still "Not sent". The sample server fails a message that starts with
/// `[boom]` after taking it, and drops one that starts with `[drop]` before it opens.
@Suite(.serialized) @MainActor
struct CouldNotAnswerTests {
    private func makeApp() -> AppStore {
        MockThreadsState.shared.reset()
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.showWelcome = false
        return app
    }

    private func settle(_ app: AppStore) async {
        for _ in 0..<400 where app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
    }

    @Test func aMessageTheServerHasSaysCouldNotAnswerNotNotSent() async throws {
        let app = makeApp()
        #expect(app.submit("[boom] the model fails"))
        await settle(app)
        #expect(app.failedMessageIDs.isEmpty)                                        // it was sent
        let turn = try #require(app.messages.last { $0.role == .june })
        #expect(app.answerFailures[turn.id] == "Could not reach the model on the GPU box.")
        #expect(app.messages.filter { $0.role == .you && $0.text.hasPrefix("[boom]") }.count == 1)
        #expect(app.cutOffAnswers.isEmpty)                                           // and it is not a cut-off answer either
    }

    @Test func aStreamThatNeverOpenedIsStillNotSentWithTryAgain() async throws {
        let app = makeApp()
        #expect(app.submit("[drop] the connection fails"))
        await settle(app)
        let mine = try #require(app.messages.first { $0.role == .you && $0.text.hasPrefix("[drop]") })
        #expect(app.failedMessageIDs.contains(mine.id))                              // "Not sent", with Try again
        #expect(app.answerFailures.isEmpty)
        #expect(!app.messages.contains { $0.role == .june && $0.text.isEmpty })
    }

    @Test func theMessageIsInTheChatOnceInBothCases() async throws {
        let app = makeApp()
        #expect(app.submit("[boom] one"))
        await settle(app)
        #expect(app.messages.filter { $0.role == .you }.count == 1)
        #expect(app.submit("[drop] two"))
        await settle(app)
        #expect(app.messages.filter { $0.role == .you }.count == 2)
        // Try again exists only for "Not sent": retry on the first message does nothing to answer it again.
        let first = try #require(app.messages.first { $0.role == .you && $0.text.hasPrefix("[boom]") })
        #expect(!app.failedMessageIDs.contains(first.id))
        let second = try #require(app.messages.first { $0.role == .you && $0.text.hasPrefix("[drop]") })
        #expect(app.failedMessageIDs.contains(second.id))
    }

    @Test func aFinishedAnswerHasNoFailureNote() async {
        let app = makeApp()
        #expect(app.submit("Hello"))
        await settle(app)
        #expect(app.answerFailures.isEmpty && app.failedMessageIDs.isEmpty)
    }
}
