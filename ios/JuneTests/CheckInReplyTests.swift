import Foundation
import Testing
@testable import June

@MainActor
struct CheckInReplyTests {
    @Test func replyRefreshesChatAndKeepsFailedMessages() async throws {
        let app = AppStore()
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        let lastMessage = app.messages.popLast()
        let latest = try #require(lastMessage)
        let failed = Message(id: "local_failed", role: .you, text: "Try again", createdAt: .now,
                             memory: [], tools: [], skills: [], model: nil)
        app.messages.append(failed)
        app.failedMessageIDs.insert(failed.id)
        app.tab = .today

        app.perform(Action(id: "act_reply", label: "Reply", kind: .link, target: "june://chat"))

        #expect(app.tab == .chat)
        try await waitFor { app.messages.contains(latest) }
        #expect(app.messages.contains(failed))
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
