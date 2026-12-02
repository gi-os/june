import Foundation
import Testing
@testable import June

@MainActor
struct CheckInReplyTests {
    @Test func replyAddsOnlyTheLinkedCheckInWithoutReplacingHistory() async throws {
        let app = AppStore()
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        let lastMessage = app.messages.popLast()
        let latest = try #require(lastMessage)
        let otherIndex = try #require(app.messages.lastIndex { $0.role == .june })
        let otherReply = app.messages.remove(at: otherIndex)
        let ownIndex = try #require(app.messages.lastIndex { $0.role == .you })
        let saved = app.messages[ownIndex]
        var failed = saved
        failed.id = "local_failed"
        app.messages[ownIndex] = failed
        app.failedMessageIDs.insert(failed.id)
        let older = Message(id: "msg_older", role: .june, text: "Earlier reply", createdAt: .distantPast,
                            memory: [], tools: [], skills: [], model: nil)
        app.messages.insert(older, at: 0)
        app.tab = .today

        app.perform(Action(id: "act_checkin_reply_\(latest.id)", label: "Reply", kind: .link, target: "june://chat"))

        #expect(app.tab == .chat)
        try await waitFor { app.messages.contains(latest) }
        #expect(app.messages.first == older)
        #expect(app.messages.contains(failed))
        #expect(!app.messages.contains(saved))
        #expect(!app.messages.contains(otherReply))
        #expect(app.failedMessageIDs.contains(failed.id))
    }

    private func waitFor(_ condition: () -> Bool) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(5)
        while !condition(), clock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(condition())
    }
}
