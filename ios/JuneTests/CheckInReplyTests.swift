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
        try await waitFor { app.chatFocusID == latest.id }
    }

    @Test func replyFocusesACheckInThatIsAlreadyLoaded() async throws {
        let app = AppStore()
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        let latest = try #require(app.messages.last)
        let loaded = app.messages

        app.perform(Action(id: "act_checkin_reply_\(latest.id)", label: "Reply", kind: .link, target: "june://chat"))

        try await waitFor { app.chatFocusID == latest.id }
        #expect(app.messages == loaded)
        #expect(app.submit("Thanks"))
        #expect(app.chatFocusID == nil)
    }

    @Test func replyFindsACheckInBehindTheNewestPage() async throws {
        let first = MockJuneAPI.at(MockJuneAPI.todayKey, 8)
        let history = (0..<52).map { index in
            Message(id: "msg_\(index)", role: .june, text: "Reply \(index)",
                    createdAt: first.addingTimeInterval(Double(index * 60)),
                    memory: [], tools: [], skills: [], model: nil)
        }
        let app = AppStore(sampleAPI: MockJuneAPI(history: history))
        app.useSampleData = true
        app.reload()
        try await waitFor { app.messages.count == 50 }

        app.perform(Action(id: "act_checkin_reply_msg_0", label: "Reply", kind: .link, target: "june://chat"))

        try await waitFor { app.messages.first == history[0] }
        #expect(app.messages == [history[0]] + Array(history.suffix(50)))
        try await waitFor { app.chatFocusID == history[0].id }
    }

    @Test func openingChatAddsNewCheckInsWithoutDuplicatingLocalSends() async throws {
        let now = MockJuneAPI.at(MockJuneAPI.todayKey, 9)
        let checkIn = Message(id: "msg_checkin_recent", role: .june, text: "Dentist at ten",
                              createdAt: now, memory: [], tools: [], skills: [], model: nil)
        let saved = Message(id: "msg_saved", role: .you, text: "Where is it?",
                            createdAt: now.addingTimeInterval(60), memory: [], tools: [], skills: [], model: nil)
        let app = AppStore(sampleAPI: MockJuneAPI(history: [checkIn, saved]))
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        var local = saved
        local.id = "local_send"
        let pending = Message(id: "pending_reply", role: .june, text: "",
                              createdAt: now.addingTimeInterval(61), memory: [], tools: [], skills: [], model: nil)
        app.messages = [local, pending]

        await app.refreshChatCheckIns()
        await app.refreshChatCheckIns()

        #expect(app.messages == [checkIn, local, pending])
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
