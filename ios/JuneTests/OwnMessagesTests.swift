import Foundation
import Testing
@testable import June

/// What June says by herself (after a card is answered, a check-in, a reminder) reaches Chat without a relaunch.
@MainActor
struct OwnMessagesTests {
    private func message(_ id: String, _ role: Message.Role, at seconds: Double, proposals: [Proposal]? = nil) -> Message {
        var message = Message(id: id, role: role, text: id, createdAt: MockJuneAPI.at(MockJuneAPI.todayKey, 9).addingTimeInterval(seconds),
                              memory: [], tools: [], skills: [], model: nil)
        message.proposals = proposals
        return message
    }

    @Test func refreshBringsInEverythingJuneSaidByHerselfOnceAndInTimeOrder() async throws {
        let asked = message("msg_you", .you, at: 0), reply = message("msg_reply", .june, at: 1)
        let checkIn = message("msg_checkin_1", .june, at: -60), reminder = message("msg_sched_2", .june, at: 20)
        let afterCard = message("msg_say_3", .june, at: 30)
        let app = AppStore(sampleAPI: MockJuneAPI(history: [checkIn, asked, reply, reminder, afterCard]))
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        // The turn sent from this phone keeps its local ids: it isn't brought in a second time.
        var localAsk = asked, localReply = reply
        localAsk.id = "local_ask"
        localReply.id = "local_reply"
        app.messages = [localAsk, localReply]

        #expect(await app.refreshChat())
        #expect(await app.refreshChat() == false)
        #expect(app.messages.map(\.id) == ["msg_checkin_1", "local_ask", "local_reply", "msg_sched_2", "msg_say_3"])
    }

    @Test func refreshReadsBackPastALongTalkHeldElsewhere() async throws {
        let seen = message("msg_seen", .june, at: 0), reminder = message("msg_sched_late", .june, at: 10)
        let talk = (1...60).map { message("msg_talk_\($0)", $0.isMultiple(of: 2) ? .june : .you, at: 10 + Double($0)) }
        let app = AppStore(sampleAPI: MockJuneAPI(history: [seen, reminder] + talk))
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        // As the phone had it before the reminder came, and 60 messages more were said on another device.
        app.messages = [seen]
        app.chatSeenUpTo = seen.createdAt

        #expect(await app.refreshChat())
        #expect(app.messages.map(\.id) == ["msg_seen", "msg_sched_late"])
        #expect(app.chatSeenUpTo == talk.last?.createdAt)
    }

    @Test func aChatCardThatIsAnsweredBringsJunesReplyWhileChatIsClosed() async throws {
        let steps = AppStore.listenSteps
        AppStore.listenSteps = [.milliseconds(20), .milliseconds(20), .milliseconds(20)]
        defer { AppStore.listenSteps = steps }
        let card = try #require(MockState.shared.proposal("prop_table"))
        let afterCard = message("msg_say_card", .june, at: 60)
        let app = AppStore(sampleAPI: MockJuneAPI(history: [afterCard]))
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        app.messages = [message("local_reply", .june, at: 0, proposals: [card])]
        app.tab = .today
        let actions = ActionsStore(app: app)
        actions.adopt([card])

        var denied = card
        denied.status = .denied
        actions.apply(denied)

        try await waitFor { app.messages.contains { $0.id == "msg_say_card" } }
        #expect(app.tab == .today)
    }

    @Test func aCardChatNeverShowedBringsNothing() async throws {
        let steps = AppStore.listenSteps
        AppStore.listenSteps = [.milliseconds(20)]
        defer { AppStore.listenSteps = steps }
        let card = try #require(MockState.shared.proposal("prop_table"))
        let app = AppStore(sampleAPI: MockJuneAPI(history: [message("msg_say_other", .june, at: 60)]))
        app.useSampleData = true
        try await waitFor { app.dayPages[app.todayKey] != nil }
        app.messages = []
        let actions = ActionsStore(app: app)
        actions.adopt([card])
        var done = card
        done.status = .done
        actions.apply(done)
        try await Task.sleep(for: .milliseconds(200))
        #expect(app.messages.isEmpty)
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
