import Foundation
import Testing
import UIKit
@testable import June

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
}

struct ThreadDecodingTests {
    @Test func readsAThreadAndItsOrigin() throws {
        let thread = try decode(ChatThread.self, """
        { "id": "thr_1", "title": "About: Order a latte", "from": { "kind": "card", "id": "card_9", "title": "Order a latte" },
          "created_at": "2026-12-03T09:00:00Z", "updated_at": "2026-12-03T09:05:00Z", "count": 4, "archived": true }
        """)
        #expect(thread.id == "thr_1" && thread.from.kind == .card && thread.count == 4 && thread.archived == true)
        #expect(thread.shownTitle == "About: Order a latte")
        #expect(ThreadText.fromCaption(thread) == "From a card")
        #expect(ThreadText.fromText(thread) == "Order a latte")
    }

    @Test func aThreadWithNoTitleUsesWhatItStartedFrom() throws {
        let thread = try decode(ChatThread.self, #"{ "id": "thr_2", "title": "", "from": { "kind": "message", "id": "msg_1", "title": "Last Tuesday" } }"#)
        #expect(thread.shownTitle == "Last Tuesday" && thread.from.kind == .message)
        #expect(ChatThread(id: "t", title: "", from: .init(kind: .message, id: "m", title: nil)).shownTitle == "Thread")
    }

    @Test func aMessageKnowsItsThreadsAndSteer() throws {
        let message = try decode(Message.self, """
        { "id": "msg_1", "role": "june", "text": "Hi", "created_at": "2026-12-03T09:00:00Z", "thread": "main",
          "threads": [ { "id": "thr_1", "title": "About: Hi", "count": 3 }, { "id": "thr_2", "count": 1 } ], "steer": true }
        """)
        #expect(message.thread == "main" && message.steer == true)
        #expect(message.threads?.map(\.messagesText) == ["3 messages", "1 message"])
        #expect(ThreadLink(id: "x", title: nil, count: nil).messagesText == "Thread")
        let plain = try decode(Message.self, #"{ "id": "m", "role": "you", "text": "x", "created_at": "2026-12-03T09:00:00Z" }"#)
        #expect(plain.thread == nil && plain.threads == nil && plain.steer == nil)
    }

    @Test func aCardKnowsItsThread() throws {
        let card = try decode(Card.self, """
        { "id": "card_1", "kind": "other", "tag": "T", "pebble": "sage", "title": "A", "actions": [], "sources": [],
          "created_at": "2026-12-03T09:00:00Z", "thread_id": "thr_7" }
        """)
        #expect(card.threadId == "thr_7")
    }

    @Test func readsTheQueueAndSteer() throws {
        let queue = try decode(ChatQueue.self, """
        { "thread": "main", "working": true, "reply_to": "msg_5",
          "items": [ { "id": "msg_6", "text": "and then?", "created_at": "2026-12-03T09:00:00Z", "position": 1 } ] }
        """)
        #expect(queue.working && queue.replyTo == "msg_5" && queue.items.first?.position == 1)
        #expect(try decode(ChatQueue.self, "{}").working == false)
        let steer = try decode(Steer.self, #"{ "id": "stn_1", "text": "skip the slides", "status": "read", "at": "2026-12-03T09:00:00Z" }"#)
        #expect(steer.status == .read && steer.statusText == "June read it")
        #expect(try decode(Steer.self, #"{ "id": "s", "text": "x", "status": "weird" }"#).status == .waiting)
        #expect(Steer.Status.sent.rawValue == "sent")
    }

    @Test func theTextForWaitingAndRows() {
        #expect(QueueText.line(position: 1) == "Queued · next")
        #expect(QueueText.line(position: 2) == "Queued · 2nd in line")
        #expect(QueueText.line(position: 3) == "Queued · 3rd in line")
        #expect(QueueText.line(position: 11) == "Queued · 11th in line")
        #expect(QueueText.speech(text: "And the shelf?", position: 1) == "Queued message: And the shelf?. Next in line.")
        #expect(QueueText.speech(text: "Hi", position: 2) == "Queued message: Hi. 2nd in line.")
        #expect(QueueText.answering == "June is still answering.")
        let thread = ChatThread(id: "t", title: "A", from: .init(kind: .message, id: "m", title: nil), count: 1)
        #expect(ThreadText.rowDetail(thread) == "1 message")
        let fromCard = ChatThread(id: "t", title: "A", from: .init(kind: .card, id: "c", title: nil), count: 2)
        #expect(ThreadText.rowDetail(fromCard) == "2 messages · from a card")
    }
}

struct PinnedTests {
    @Test func readsTheTwoTexts() throws {
        let pinned = try decode(Pinned.self, """
        { "profile": { "text": "I live in Lyon", "max": 2000, "origin": "yours", "updated_at": "2026-12-01T10:00:00Z" },
          "instructions": { "text": "", "max": 1500, "origin": "yours" }, "proposals": [] }
        """)
        #expect(pinned.profile.text == "I live in Lyon" && pinned.profile.max == 2000 && pinned.instructions.max == 1500)
        #expect(pinned.proposals?.isEmpty == true)
        // A text with no max keeps the profile's limit.
        #expect(try decode(PinnedText.self, #"{ "text": "x" }"#).max == 2000)
    }

    @Test func counterSaysHowFarOver() {
        #expect(PinnedStore.counter("abc", max: 2000) == "3 of 2000")
        #expect(PinnedStore.counter(String(repeating: "a", count: 1503), max: 1500) == "3 over")
        #expect(PinnedStore.isOver(String(repeating: "a", count: 1501), max: 1500) && !PinnedStore.isOver("a", max: 1500))
    }

    @Test func aPatchSendsOnlyWhatChanged() throws {
        let data = try JuneCoding.makeEncoder().encode(PinnedPatch(instructions: "Answer in French"))
        #expect(String(data: data, encoding: .utf8) == #"{"instructions":"Answer in French"}"#)
    }
}

/// The sample server stands in for a 0.11 server.
@Suite(.serialized) @MainActor
struct PinnedStoreTests {
    private func makeStore() -> PinnedStore {
        MockPinnedState.shared.reset()
        return PinnedStore(api: MockJuneAPI())
    }

    @Test func loadsAndSavesOneTextAtATime() async {
        let store = makeStore()
        await store.load()
        #expect(store.available == true && store.pinned?.instructions.max == 1500)
        let saved = await store.save(.instructions, text: "Answer in French.")
        #expect(saved && store.saved(.instructions)?.text == "Answer in French.")
        #expect(store.saved(.profile)?.text.hasPrefix("I live in Lyon") == true)      // the other is untouched
        #expect(store.errorMessage == nil)
    }

    @Test func emptyTextClearsIt() async {
        let store = makeStore()
        await store.load()
        #expect(await store.save(.profile, text: ""))
        #expect(store.saved(.profile)?.text == "")
    }

    @Test func overTheLimitIsRefusedAndNothingChanges() async {
        let store = makeStore()
        await store.load()
        let before = store.saved(.instructions)?.text
        let saved = await store.save(.instructions, text: String(repeating: "a", count: 1501))
        #expect(!saved && store.errorMessage == "The instructions are over 1500 characters")
        #expect(store.saved(.instructions)?.text == before)
    }

    @Test func aSecretIsRefused() async {
        let store = makeStore()
        await store.load()
        #expect(!(await store.save(.profile, text: "My card is 4111 1111 1111 1111")))
        #expect(store.errorMessage == "That looks like a secret. Leave it out")
        #expect(!(await store.save(.profile, text: "my password is hunter2")))
    }
}

/// The suites below share the sample server's threads, which each test resets, so they run one after another: as
/// separate suites they would run side by side and reset each other's state.
@Suite(.serialized)
enum SharedThreadsState {
    /// Side threads against the sample server.
    @Suite(.serialized) @MainActor
    struct ThreadsStoreTests {
        private func makeStore() -> (store: ThreadsStore, app: AppStore) {
            MockThreadsState.shared.reset()
            let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
            return (ThreadsStore(app: app), app)
        }

        @Test func loadingTurnsOnTheQueueInChat() async {
            let (store, app) = makeStore()
            #expect(!app.chatQueueing)
            await store.load()
            #expect(store.available == true && app.chatQueueing)
            #expect(store.threads.map(\.id) == ["thr_sample"])
            #expect(store.existing(.message, "msg_3") == "thr_sample")
            store.reset()
            #expect(!app.chatQueueing && store.available == nil)
        }

        @Test func startingFromAMessageOpensItOnceAndAgainFindsTheSame() async {
            let (store, _) = makeStore()
            await store.load()
            await store.start(.message, id: "msg_2", title: "Where did I leave the model server setup?")
            let first = store.open
            #expect(first?.from.kind == .message && first?.shownTitle.hasPrefix("About: Where did I leave") == true)
            store.open = nil
            await store.start(.message, id: "msg_2", title: "Where did I leave the model server setup?")
            #expect(store.open?.id == first?.id)
            #expect(store.threads.filter { $0.from.id == "msg_2" }.count == 1)
        }

        @Test func startingFromACardUsesItsTitle() async throws {
            let (store, _) = makeStore()
            await store.load()
            let card = try #require(MockState.shared.allCards().first)
            await store.start(.card, id: card.id, title: card.title)
            #expect(store.open?.from.kind == .card && store.open?.from.id == card.id)
            #expect(store.existing(.card, card.id) == store.open?.id)
        }

        @Test func theArchivedListHoldsOnlyArchivedThreadsEvenIfTheServerSendsBoth() async throws {
            let (store, _) = makeStore()
            await store.load()
            await store.start(.message, id: "msg_2", title: "Where did I leave the model server setup?")
            let second = try #require(store.open)
            store.open = nil
            let first = try #require(store.threads.first { $0.id == "thr_sample" })
            await store.archive(first, true)
            // The sample server, like the real one, answers `archived=true` with active threads too.
            let all = try await MockJuneAPI().threads(archived: true)
            #expect(all.map(\.id).contains(second.id) && all.map(\.id).contains(first.id))
            await store.loadArchived()
            #expect(store.archived.map(\.id) == [first.id])
            await store.archive(first, false)
            #expect(store.threads.filter { $0.id == first.id }.count == 1)       // restored once, not twice
        }

        @Test func aThreadKeepsItsChatWhileTheConnectionStays() async {
            let (store, _) = makeStore()
            await store.load()
            let one = store.chat(for: "thr_sample")
            #expect(store.chat(for: "thr_sample") === one)
            #expect(store.chat(for: "thr_other") !== one)
            store.reset()
            #expect(store.chat(for: "thr_sample") !== one)
        }

        @Test func aPhotoWithNoWordsStillStartsAThread() async throws {
            let (store, _) = makeStore()
            await store.load()
            await store.start(.message, id: "img_msg_1", title: "Photo")
            #expect(store.open?.from.id == "img_msg_1" && store.open?.shownTitle == "About: Photo")
        }

        @Test func withNoConnectionThereIsNothingToAsk() async {
            let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
            app.useSampleData = false           // no server set: no api
            let store = ThreadsStore(app: app)
            await store.load()
            #expect(store.available == nil && store.errorMessage == nil)
        }

        @Test func renameAndArchive() async throws {
            let (store, _) = makeStore()
            await store.load()
            let thread = try #require(store.threads.first)
            await store.rename(thread, to: "  Model server address  ")
            #expect(store.threads.first?.title == "Model server address")
            await store.rename(thread, to: "   ")                            // a blank name is not a name
            #expect(store.threads.first?.title == "Model server address")
            await store.archive(thread, true)
            #expect(store.threads.isEmpty)
            await store.loadArchived()
            #expect(store.archived.map(\.id) == [thread.id])
            await store.archive(thread, false)
            #expect(store.threads.map(\.id) == [thread.id] && store.archived.isEmpty)
        }
    }

    /// One thread on screen: sending, waiting its turn, and steer.
    @Suite(.serialized) @MainActor
    struct ThreadChatStoreTests {
        private func makeStore() -> ThreadChatStore {
            MockThreadsState.shared.reset()
            return ThreadChatStore(threadID: "thr_sample", api: MockJuneAPI())
        }

        private func settle(_ chat: ThreadChatStore) async {
            for _ in 0..<400 where chat.working { try? await Task.sleep(nanoseconds: 25_000_000) }
        }

        @Test func loadsItsOwnMessages() async {
            let chat = makeStore()
            await chat.load()
            #expect(chat.messages.map(\.id) == ["msg_t1", "msg_t2"])
        }

        @Test func aMessageGetsAReplyInTheThread() async {
            let chat = makeStore()
            await chat.load()
            chat.send("What about the shelf?")
            #expect(chat.working && chat.messages.last?.role == .you)
            await settle(chat)
            #expect(!chat.working && chat.waiting.isEmpty)
            #expect(chat.messages.suffix(2).map(\.role) == [.you, .june])
            #expect(chat.messages.last?.text.isEmpty == false)
            // It is kept in the thread, and main doesn't see it.
            let kept = try? await MockJuneAPI().chatMessages(before: nil, limit: 50, thread: "thr_sample")
            #expect(kept?.count == 4)
        }

        @Test func twoQuickSendsAreAnsweredInTheOrderTheyWereSent() async {
            let chat = makeStore()
            await chat.load()
            chat.send("First question")
            chat.send("Second question")
            chat.send("Third question")
            await settle(chat)
            let yours = chat.messages.filter { $0.role == .you }.map(\.text)
            #expect(Array(yours.suffix(3)) == ["First question", "Second question", "Third question"])
            let kept = (try? await MockJuneAPI().chatMessages(before: nil, limit: 50, thread: "thr_sample")) ?? []
            #expect(Array(kept.filter { $0.role == .you }.map(\.text).suffix(3)) == ["First question", "Second question", "Third question"])
        }

        @Test func aSecondMessageWaitsItsTurnThenAnswers() async {
            let chat = makeStore()
            await chat.load()
            let hold = LaneHold("thr_sample")
            chat.send("Second question")
            for _ in 0..<400 where !chat.waiting.contains(where: { $0.text == "Second question" }) { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(chat.waiting.first { $0.text == "Second question" }?.position == 1)   // June is busy, so it waits
            hold.release()
            await settle(chat)
            #expect(chat.waiting.isEmpty)
            #expect(chat.messages.filter { $0.role == .june }.count == 2)         // the seed's and the answer
            #expect(chat.messages.suffix(2).map(\.role) == [.you, .june])
        }

        @Test func aWaitingMessageCanBeTakenBack() async throws {
            let chat = makeStore()
            await chat.load()
            let hold = LaneHold("thr_sample")
            chat.send("Never mind this one")
            for _ in 0..<400 where !chat.waiting.contains(where: { $0.text == "Never mind this one" }) { try? await Task.sleep(nanoseconds: 25_000_000) }
            let item = try #require(chat.waiting.first { $0.text == "Never mind this one" })
            await chat.cancel(item)
            #expect(!chat.waiting.contains { $0.id == item.id } && !chat.messages.contains { $0.text == "Never mind this one" })
            hold.release()
            await settle(chat)
            #expect(chat.messages.filter { $0.role == .june }.count == 1)         // only the seed's: the taken-back one has no answer
        }

        @Test func aMessageJuneStartedOnCannotBeTakenBack() async {
            let chat = makeStore()
            await chat.load()
            chat.send("First question")
            for _ in 0..<20 { try? await Task.sleep(nanoseconds: 25_000_000) }
            let state = MockThreadsState.shared.queue(lane: "thr_sample")
            let started = state.replyTo ?? ""
            let api = MockJuneAPI()
            await #expect(throws: JuneAPIError.self) { try await api.cancelQueued(id: started) }
            await settle(chat)
        }

        @Test func aNoteSteersTheReplyInProgress() async {
            let chat = makeStore()
            await chat.load()
            chat.send("Tell me about the box")
            for _ in 0..<40 where !chat.working { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(chat.canSteer)
            let sent = await chat.steer("keep it to one line")
            #expect(sent && chat.steerNotes.first?.text == "keep it to one line")
            await settle(chat)
            #expect(chat.steerNotes.first?.status == .read)
            #expect(chat.messages.last?.text.contains("keep it to one line") == true)
        }

        @Test func aNoteWithNoReplyInProgressSaysToSendAMessage() async {
            let chat = makeStore()
            #expect(!chat.canSteer)
            let sent = await chat.steer("too late")
            #expect(!sent && chat.errorMessage == "June is not writing a reply right now. Send a message instead.")
            #expect(chat.steerNotes.isEmpty)
        }

        @Test func aTooLongNoteNeverGoesOut() async {
            let chat = makeStore()
            let sent = await chat.steer(String(repeating: "a", count: SteerLimits.longest + 1))
            #expect(!sent && chat.errorMessage == "That note is too long.")
        }

        @Test func olderMessagesCanBeReadPageByPage() async throws {
            let chat = makeStore()
            let base = Date.now.addingTimeInterval(-10_000)
            for n in 0..<120 {
                MockThreadsState.shared.keep(Message(id: "msg_old_\(String(format: "%03d", n))", role: n.isMultiple(of: 2) ? .you : .june, text: "Message \(n)",
                                                     createdAt: base.addingTimeInterval(Double(n)), memory: [], tools: [], skills: [], model: nil, thread: "thr_sample"),
                                             in: "thr_sample")
            }
            await chat.load()
            #expect(chat.messages.count == 50 && chat.hasEarlier)
            #expect(chat.messages.last?.text == "Message 119")
            await chat.loadEarlier()
            #expect(chat.messages.count == 100 && chat.hasEarlier)
            await chat.loadEarlier()
            #expect(chat.messages.count == 122 && !chat.hasEarlier)               // the 120, and the two the thread started with
            #expect(chat.messages.first?.id == "msg_t1")
            await chat.loadEarlier()                                               // the history ended: nothing more to read
            #expect(chat.messages.count == 122)
            // Opening it again brings in only what is new, and the older pages stay.
            await chat.load()
            #expect(chat.messages.count == 122 && chat.messages.map(\.id) == Array(Set(chat.messages.map(\.id))).sorted { a, b in
                chat.messages.firstIndex { $0.id == a }! < chat.messages.firstIndex { $0.id == b }! })
        }

        @Test func aSentMessageIsShownOnceWhenTheThreadIsReopened() async {
            let chat = makeStore()
            await chat.load()
            chat.send("Where is it?")
            await settle(chat)
            await chat.load()                                                      // close the sheet, open it again
            #expect(chat.messages.filter { $0.text == "Where is it?" }.count == 1)
            #expect(chat.messages.count == 4 && chat.messages.suffix(2).map(\.role) == [.you, .june])
        }

        @Test func twoSendsWithTheSameWordsEachShowOnceAfterAReload() async {
            let chat = makeStore()
            await chat.load()
            chat.send("Same words")
            chat.send("Same words")
            await settle(chat)
            await chat.load()
            #expect(chat.messages.filter { $0.role == .you && $0.text == "Same words" }.count == 2)
            #expect(Set(chat.messages.map(\.id)).count == chat.messages.count)
        }

        @Test func notesThatWentInOneMessageAreAllShown() async throws {
            let chat = makeStore()
            chat.followSent(Steer(id: "stn_1", text: "Use the other address", status: .sent, at: .now, messageId: "msg_t1"))
            chat.followSent(Steer(id: "stn_2", text: "Skip the slides", status: .sent, at: .now, messageId: "msg_t1"))
            chat.followSent(Steer(id: "stn_2", text: "Skip the slides", status: .sent, at: .now, messageId: "msg_t1"))
            #expect(chat.messages.first { $0.id == "msg_t1" }?.text == "Use the other address\nSkip the slides")
            for _ in 0..<60 where chat.working { try? await Task.sleep(nanoseconds: 25_000_000) }
        }

        @Test func aWaitingMessageKnowsItsBubbleAndItsPlace() async {
            let chat = makeStore()
            await chat.load()
            let hold = LaneHold("thr_sample")
            chat.send("What did it say?")
            for _ in 0..<400 where chat.waiting.isEmpty { try? await Task.sleep(nanoseconds: 25_000_000) }
            chat.send("And the shelf?")
            for _ in 0..<400 where chat.waiting.count < 2 { try? await Task.sleep(nanoseconds: 25_000_000) }
            let first = try? #require(chat.waiting.first { $0.text == "What did it say?" })
            let second = try? #require(chat.waiting.first { $0.text == "And the shelf?" })
            #expect(first?.position == 1 && second?.position == 2)
            // Each knows the bubble that shows it, so the screen can draw the wait on the message itself.
            #expect(chat.messages.first { $0.id == first?.local }?.text == "What did it say?")
            #expect(chat.messages.first { $0.id == second?.local }?.text == "And the shelf?")
            hold.release()
            await settle(chat)
            // Out of the line: the bubbles stay, as normal messages, each once, and each is answered.
            #expect(chat.waiting.isEmpty)
            #expect(chat.messages.filter { $0.role == .you && ($0.text == "What did it say?" || $0.text == "And the shelf?") }.count == 2)
            #expect(chat.messages.filter { $0.role == .june }.count == 3)         // the seed's and one for each
        }

        @Test func takingBackOneOfTwoIdenticalMessagesLeavesTheOther() async {
            let chat = makeStore()
            await chat.load()
            let hold = LaneHold("thr_sample")
            chat.send("Any updates?")
            for _ in 0..<400 where chat.waiting.isEmpty { try? await Task.sleep(nanoseconds: 25_000_000) }
            chat.send("Any updates?")
            for _ in 0..<400 where chat.waiting.count < 2 { try? await Task.sleep(nanoseconds: 25_000_000) }
            let older = try? #require(chat.waiting.first { $0.position == 1 })
            let newer = try? #require(chat.waiting.first { $0.position == 2 })
            #expect(older?.local != nil && newer?.local != nil && older?.local != newer?.local)
            await chat.cancel(older!)
            // The older one is gone, found by its own bubble: the newer one still waits and still has its bubble (and its Take back).
            #expect(!chat.messages.contains { $0.id == older?.local })
            #expect(chat.messages.contains { $0.id == newer?.local })
            #expect(chat.waiting.contains { $0.id == newer?.id && $0.local == newer?.local })
            hold.release()
            await settle(chat)
            #expect(chat.messages.filter { $0.role == .you && $0.text == "Any updates?" }.count == 1)
        }

        @Test func aWithdrawnMessageStaysGoneAfterAReload() async {
            let chat = makeStore()
            await chat.load()
            let hold = LaneHold("thr_sample")
            chat.send("Never mind this")
            for _ in 0..<400 where !chat.waiting.contains(where: { $0.text == "Never mind this" }) { try? await Task.sleep(nanoseconds: 25_000_000) }
            if let item = chat.waiting.first(where: { $0.text == "Never mind this" }) { await chat.cancel(item) }
            hold.release()
            await settle(chat)
            await chat.load()
            #expect(!chat.messages.contains { $0.text == "Never mind this" })
        }

        @Test func anOlderQuestionWithTheSameWordsSurvivesAReload() async {
            let chat = makeStore()
            await chat.load()
            chat.send("Any updates?")
            await settle(chat)
            // Many exchanges later, the same words again: only the newer one is on the newest page.
            let base = Date.now.addingTimeInterval(3_600)
            for n in 0..<60 {
                MockThreadsState.shared.keep(Message(id: "msg_later_\(String(format: "%03d", n))", role: n == 59 ? .you : .june,
                                                     text: n == 59 ? "Any updates?" : "Filler \(n)", createdAt: base.addingTimeInterval(Double(n)),
                                                     memory: [], tools: [], skills: [], model: nil, thread: "thr_sample"),
                                             in: "thr_sample")
            }
            await chat.load()
            #expect(chat.messages.filter { $0.role == .you && $0.text == "Any updates?" }.count == 2)
        }

        @Test func aNoteThatBecameAMessageShowsItsReplyOnce() async throws {
            let chat = makeStore()
            let note = Steer(id: "stn_9", text: "Which address did it have?", status: .sent, at: .now, messageId: "msg_t1")
            chat.followSent(note)
            for _ in 0..<60 where chat.messages.count < 2 || chat.working { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(chat.messages.map(\.id) == ["msg_t1", "msg_t2"] && chat.messages.first?.role == .you)
            chat.followSent(note)                                                   // several notes can become one turn
            try? await Task.sleep(nanoseconds: 100_000_000)
            #expect(chat.messages.count == 2 && !chat.working)
            chat.followSent(Steer(id: "stn_10", text: "x", status: .read, at: .now, messageId: "msg_zzz"))   // not sent: nothing to follow
            #expect(chat.messages.count == 2)
        }

        @Test func theErrorWordsForSteer() {
            let busy = JuneAPIError.server(status: 409, code: "conflict", message: "Too many notes are waiting")
            #expect(ThreadChatStore.steerMessage(busy) == "Too many notes are waiting. Give June a moment.")
            let none = JuneAPIError.server(status: 409, code: "conflict", message: "No reply in progress")
            #expect(ThreadChatStore.steerMessage(none) == "June is not writing a reply right now. Send a message instead.")
        }
    }

    /// The main chat: a message sent while June works waits its turn, and a note can steer her.
    @Suite(.serialized) @MainActor
    struct MainChatQueueTests {
        private func makeApp() -> AppStore {
            MockThreadsState.shared.reset()
            let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
            app.showWelcome = false
            return app
        }

        private func settle(_ app: AppStore) async {
            for _ in 0..<400 where app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
        }

        @Test func aSecondMessageIsRefusedOnAServerWithoutTheQueue() async {
            let app = makeApp()
            #expect(app.submit("First"))
            #expect(!app.submit("Second"))                 // as before: one at a time
            await settle(app)
        }

        @Test func onAServerWithTheQueueItWaitsAndSaysSo() async {
            let app = makeApp()
            app.chatQueueing = true
            let hold = LaneHold("main")          // June is busy, so both wait
            #expect(app.submit("First"))
            #expect(app.submit("Second"))
            #expect(app.isSending && app.sendingCount == 2)
            for _ in 0..<400 where app.queuedPositions.count < 2 { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(Set(app.queuedPositions.values) == [1, 2])
            hold.release()
            await settle(app)
            #expect(app.queuedPositions.isEmpty && app.sendingCount == 0)
            #expect(app.messages.filter { $0.role == .june && $0.text.hasPrefix("Got it") }.count == 2)
        }

        @Test func aWaitingMessageInMainCanBeTakenBack() async throws {
            let app = makeApp()
            app.chatQueueing = true
            let hold = LaneHold("main")
            #expect(app.submit("Never mind this one"))
            for _ in 0..<400 where app.queuedIDs.isEmpty { try? await Task.sleep(nanoseconds: 25_000_000) }
            let pending = try #require(app.queuedIDs.keys.first)
            await app.takeBack(pending: pending)
            #expect(app.queuedIDs.isEmpty && app.queuedPositions.isEmpty)
            #expect(!app.messages.contains { $0.text == "Never mind this one" } && !app.messages.contains { $0.id == pending })
            hold.release()
            await settle(app)
            #expect(app.failedMessageIDs.isEmpty)                                    // taking it back isn't a failed send
            #expect(app.messages.filter { $0.role == .june && !$0.text.isEmpty }.isEmpty)   // and June never answered it
        }

        @Test func aWaitingMessageInMainShowsItsPlaceOnTheMessageItself() async throws {
            let app = makeApp()
            app.chatQueueing = true
            let hold = LaneHold("main")
            #expect(app.submit("Can you check the model server?"))
            for _ in 0..<400 where app.queuedPositions.isEmpty { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(app.submit("And the shelf?"))
            for _ in 0..<400 where app.queuedPositions.count < 2 { try? await Task.sleep(nanoseconds: 25_000_000) }
            let first = try #require(app.messages.first { $0.role == .you && $0.text == "Can you check the model server?" })
            let second = try #require(app.messages.first { $0.role == .you && $0.text == "And the shelf?" })
            #expect(app.queuedInfo(for: first)?.position == 1 && app.queuedInfo(for: first)?.isFirst == true)
            #expect(app.queuedInfo(for: second)?.position == 2 && app.queuedInfo(for: second)?.isFirst == false)
            // The empty replies they made aren't drawn while they wait.
            let placeholders = app.messages.filter { $0.role == .june && $0.text.isEmpty && app.queuedPositions[$0.id] != nil }
            #expect(placeholders.count == 2 && placeholders.allSatisfy { app.hidesQueuedPlaceholder($0) })
            // A reply of June's own is never hidden, and a message of June's has no place in line.
            #expect(app.queuedInfo(for: Message(id: "msg_x", role: .june, text: "Hi", createdAt: .now, memory: [], tools: [], skills: [], model: nil)) == nil)
            hold.release()
            await settle(app)
            // Out of the line they are normal messages in the same place, and the replies show.
            #expect(app.queuedPositions.isEmpty && app.queuedInfo(for: first) == nil && app.queuedInfo(for: second) == nil)
            #expect(app.messages.filter { $0.role == .june && !$0.text.isEmpty }.count == 2)
        }

        @Test func aWaitingPhotoShowsItsPlaceAndTakeBackWithOrWithoutWords() async throws {
            let app = makeApp()
            app.chatQueueing = true
            let hold = LaneHold("main")
            let photo = try #require(UIImage(systemName: "photo")?.jpegData(compressionQuality: 0.5) ?? UIImage(systemName: "photo")?.pngData())
            #expect(app.submit("", photos: [photo]))                       // a photo and no words
            for _ in 0..<400 where app.queuedPositions.isEmpty { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(app.submit("Here is the other one", photos: [photo]))   // a photo with a caption
            for _ in 0..<400 where app.queuedPositions.count < 2 { try? await Task.sleep(nanoseconds: 25_000_000) }
            let photoOnly = try #require(app.messages.first { $0.role == .you && $0.text.isEmpty && $0.images?.isEmpty == false })
            let captioned = try #require(app.messages.first { $0.role == .you && $0.text == "Here is the other one" })
            // Both carry the wait (so the screen can draw the photos with it), and both have a Take back.
            #expect(app.queuedInfo(for: photoOnly)?.position == 1)
            #expect(app.queuedInfo(for: captioned)?.position == 2)
            #expect(QueueText.speech(text: "", position: 1) == "Queued photo. Next in line.")
            // The empty replies they made are hidden, so Take back is on the messages and nowhere else.
            let placeholders = app.messages.filter { $0.role == .june && $0.text.isEmpty && app.queuedPositions[$0.id] != nil }
            #expect(placeholders.count == 2 && placeholders.allSatisfy { app.hidesQueuedPlaceholder($0) })
            hold.release()
            await settle(app)
            #expect(app.queuedPositions.isEmpty)
        }

        @Test func aTakeBackAfterJuneStartedSaysSo() async throws {
            let app = makeApp()
            app.chatQueueing = true
            #expect(app.submit("First question"))
            for _ in 0..<80 where !MockThreadsState.shared.queue(lane: "main").working { try? await Task.sleep(nanoseconds: 25_000_000) }
            let started = MockThreadsState.shared.queue(lane: "main").replyTo ?? ""
            await #expect(throws: JuneAPIError.self) { try await MockJuneAPI().cancelQueued(id: started) }
            await settle(app)
        }

        @Test func aNoteThatBecameAMessageIsShownAndAnswered() async throws {
            let app = makeApp()
            app.followSentSteer(Steer(id: "stn_9", text: "Which address did it have?", status: .sent, at: .now, messageId: "msg_t1"))
            for _ in 0..<80 where app.messages.count < 2 || app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(app.messages.first { $0.role == .you }?.text == "Which address did it have?")
            #expect(app.messages.contains { $0.role == .june && !$0.text.isEmpty })
            #expect(!app.isSending)
            let count = app.messages.count
            app.followSentSteer(Steer(id: "stn_9", text: "Which address did it have?", status: .sent, at: .now, messageId: "msg_t1"))
            try? await Task.sleep(nanoseconds: 100_000_000)
            #expect(app.messages.count == count)                                     // once per message
        }

        @Test func aSentMessageGetsTheServersIdOnlyWhenItCanBeTold() {
            let mine = Message(id: "msg_srv_1", role: .you, text: "Compare the two quotes", createdAt: .now, memory: [], tools: [], skills: [], model: nil)
            let twin = Message(id: "msg_srv_0", role: .you, text: "Compare the two quotes", createdAt: .now.addingTimeInterval(-60), memory: [], tools: [], skills: [], model: nil)
            let june = Message(id: "msg_srv_2", role: .june, text: "Compare the two quotes", createdAt: .now, memory: [], tools: [], skills: [], model: nil)
            #expect(AppStore.matchSent(text: "Compare the two quotes", in: [mine, june], knownIDs: []) == mine)
            // The same words sent twice: nothing tells which is which, so none is picked.
            #expect(AppStore.matchSent(text: "Compare the two quotes", in: [twin, mine, june], knownIDs: []) == nil)
            // With one of them already shown, the other is it.
            #expect(AppStore.matchSent(text: "Compare the two quotes", in: [twin, mine, june], knownIDs: ["msg_srv_0"]) == mine)
            #expect(AppStore.matchSent(text: "Compare the two quotes", in: [mine], knownIDs: ["msg_srv_1"]) == nil)
            #expect(AppStore.matchSent(text: "Something else", in: [twin, mine, june], knownIDs: []) == nil)
        }

        @Test func twoMessagesWithTheSameWordsKeepTheirOwnBubbles() async throws {
            let app = makeApp()
            app.chatQueueing = true
            #expect(app.submit("What changed?"))
            #expect(app.submit("What changed?"))
            await settle(app)
            let mine = app.messages.filter { $0.role == .you && $0.text == "What changed?" }
            #expect(mine.count == 2 && Set(mine.map(\.id)).count == 2)               // two bubbles, two ids
            #expect(mine.contains { !$0.id.hasPrefix("local_") })                     // the one that waited has the server's id
        }

        @Test func aMessageGoesToTheServerAfterTheOneBeforeIt() async {
            let first = Handoff()
            let log = OrderLog()
            let waiter = Task { await first.wait(); log.add("second") }
            try? await Task.sleep(nanoseconds: 50_000_000)
            log.add("first")
            first.finish()
            first.finish()                                                           // finishing twice is fine
            await waiter.value
            #expect(log.all == ["first", "second"])
            await first.wait()                                                       // waiting after it finished doesn't block
        }

        @Test func aNoteSteersMainWhileJuneWorks() async {
            let app = makeApp()
            app.chatQueueing = true
            app.submit("Tell me about the box")
            for _ in 0..<40 where !app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(await app.steer("one line please"))
            #expect(app.steerNotes.first?.text == "one line please")
            await settle(app)
            #expect(app.steerNotes.first?.status == .read)
        }

        @Test func aNoteWithNothingInProgressIsTurnedDownAndSaysWhy() async {
            let app = makeApp()
            #expect(!(await app.steer("hello?")))
            #expect(app.steerError == "June is not writing a reply right now. Send a message instead.")
            #expect(!(await app.steer(String(repeating: "a", count: SteerLimits.longest + 1))))
            #expect(app.steerError == "That note is too long.")
        }

        @Test func aNoteThatGoesClearsTheReason() async {
            let app = makeApp()
            app.chatQueueing = true
            _ = await app.steer("too early")
            #expect(app.steerError != nil)
            app.submit("Tell me about the box")
            for _ in 0..<40 where !app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
            #expect(await app.steer("one line please"))
            #expect(app.steerError == nil)
            for _ in 0..<400 where app.isSending { try? await Task.sleep(nanoseconds: 25_000_000) }
        }
    }
}

/// Keeps June busy in one lane until `release()`, so a message sent meanwhile waits for certain (a reply that only takes a
/// moment can't finish before the test looks).
private struct LaneHold {
    let lane: String
    let id = "msg_hold_\(UUID().uuidString)"
    init(_ lane: String) { self.lane = lane; _ = MockThreadsState.shared.enter(lane: lane, id: id, text: "hold") }
    func release() { MockThreadsState.shared.finish(lane: lane, id: id) }
}

private final class OrderLog: @unchecked Sendable {
    private let lock = NSLock()
    private var items: [String] = []
    func add(_ s: String) { lock.withLock { items.append(s) } }
    var all: [String] { lock.withLock { items } }
}

/// What goes over the wire.
@Suite(.serialized)
struct ThreadsWireTests {
    private func api(_ host: String) throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [ThreadsStubProtocol.self]
        return try HTTPJuneAPI(serverAddress: "https://\(host)", token: "sample", session: URLSession(configuration: config))
    }

    @Test func theRoutesAndBodies() async throws {
        let host = "threads-routes.example.com"
        let client = try api(host)
        func body() -> String { String(data: ThreadsStubProtocol.seen(host: host)?.body ?? Data(), encoding: .utf8) ?? "" }

        ThreadsStubProtocol.answer(host: host, status: 200, body: #"[{"id":"thr_1","title":"A","from":{"kind":"card","id":"c1"}},{"nope":1}]"#)
        let list = try await client.threads(archived: true)
        #expect(list.map(\.id) == ["thr_1"])
        var seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.method == "GET" && seen.path == "/v1/chat/threads" && seen.query == "archived=true")

        ThreadsStubProtocol.answer(host: host, status: 200, body: #"{"id":"thr_2","title":"B","from":{"kind":"message","id":"m1"}}"#)
        _ = try await client.createThread(from: .init(kind: .message, id: "m1", title: nil))
        seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.method == "POST" && seen.path == "/v1/chat/threads")
        #expect(body() == #"{"from":{"kind":"message","id":"m1"}}"# || body() == #"{"from":{"id":"m1","kind":"message"}}"#)
        // The title is only a hint for the sample server: the contract's body has kind and id, nothing else.
        _ = try await client.createThread(from: .init(kind: .card, id: "c9", title: "Order a latte"))
        #expect(!body().contains("title") && !body().contains("Order a latte"))

        _ = try await client.patchThread(id: "thr_2", title: "New name", archived: nil)
        seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.method == "PATCH" && seen.path == "/v1/chat/threads/thr_2" && body() == #"{"title":"New name"}"#)

        ThreadsStubProtocol.answer(host: host, status: 200, body: #"{"thread":"thr_2","working":true,"items":[]}"#)
        let queue = try await client.chatQueue(thread: "thr_2")
        #expect(queue.working)
        seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.path == "/v1/chat/queue" && seen.query == "thread=thr_2")
        _ = try await client.chatQueue(thread: nil)
        #expect(try #require(ThreadsStubProtocol.seen(host: host)).query == nil)

        ThreadsStubProtocol.answer(host: host, status: 204)
        try await client.cancelQueued(id: "msg_abc")
        seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.method == "DELETE" && seen.path == "/v1/chat/queue/msg_abc")

        ThreadsStubProtocol.answer(host: host, status: 200, body: #"{"id":"stn_1","text":"hi","status":"waiting"}"#)
        let note = try await client.steer(text: "hi", thread: "thr_2")
        #expect(note.status == .waiting)
        seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.method == "POST" && seen.path == "/v1/chat/steer")
        #expect(body() == #"{"text":"hi","thread":"thr_2"}"# || body() == #"{"thread":"thr_2","text":"hi"}"#)
        _ = try await client.steerTask(id: "task_9", text: "skip")
        #expect(try #require(ThreadsStubProtocol.seen(host: host)).path == "/v1/tasks/task_9/steer")

        ThreadsStubProtocol.answer(host: host, status: 200, body: #"{"profile":{"text":"x","max":2000},"instructions":{"text":"","max":1500}}"#)
        _ = try await client.patchPinned(PinnedPatch(profile: "x"))
        seen = try #require(ThreadsStubProtocol.seen(host: host))
        #expect(seen.method == "PATCH" && seen.path == "/v1/settings/pinned" && body() == #"{"profile":"x"}"#)
    }

    @Test func aSideThreadMessageCarriesTheThreadAndMainDoesNot() async throws {
        let host = "threads-send.example.com"
        let client = try api(host)
        ThreadsStubProtocol.answer(host: host, status: 200, contentType: "text/event-stream", body: "event: done\ndata: {\"id\":\"m\",\"role\":\"june\",\"text\":\"ok\",\"created_at\":\"2026-12-03T09:00:00Z\"}\n\n")
        for try await _ in client.sendMessage(text: "hi", agent: nil, images: [], thread: "thr_5") {}
        var sent = String(data: try #require(ThreadsStubProtocol.seen(host: host)?.body), encoding: .utf8) ?? ""
        #expect(sent.contains("\"thread\":\"thr_5\""))
        for try await _ in client.sendMessage(text: "hi", agent: nil, images: []) {}
        sent = String(data: try #require(ThreadsStubProtocol.seen(host: host)?.body), encoding: .utf8) ?? ""
        #expect(!sent.contains("thread"))
        ThreadsStubProtocol.answer(host: host, status: 200, body: "[]")
        _ = try await client.chatMessages(before: nil, limit: 20, thread: "thr_5")
        #expect(try #require(ThreadsStubProtocol.seen(host: host)).query?.contains("thread=thr_5") == true)
    }

    @Test func theStreamReadsQueuedAndSteerEvents() async throws {
        let host = "threads-stream.example.com"
        let client = try api(host)
        ThreadsStubProtocol.answer(host: host, status: 200, contentType: "text/event-stream", body: """
        event: queued
        data: {"id":"msg_2","position":2}

        event: steer
        data: {"id":"stn_1","text":"one line","status":"read"}

        event: delta
        data: {"text":"Hello"}

        event: done
        data: {"id":"msg_3","role":"june","text":"Hello","created_at":"2026-12-03T09:00:00Z"}


        """)
        var seen: [String] = []
        for try await event in client.replyStream(messageID: "msg_2") {
            switch event {
            case .queued(let id, let position): seen.append("queued \(id) \(position)")
            case .steer(let note): seen.append("steer \(note.status.rawValue)")
            case .delta(let text): seen.append("delta \(text)")
            case .done(let message): seen.append("done \(message.id)")
            default: break
            }
        }
        #expect(seen == ["queued msg_2 2", "steer read", "delta Hello", "done msg_3"])
        #expect(try #require(ThreadsStubProtocol.seen(host: host)).path == "/v1/chat/messages/msg_2/reply")
    }

    @Test func anIdThatIsNotAnIdNeverGoesIntoAPath() async throws {
        let client = try api("threads-ids.example.com")
        await #expect(throws: JuneAPIError.self) { try await client.cancelQueued(id: "../x") }
        await #expect(throws: JuneAPIError.self) { _ = try await client.patchThread(id: "a/b", title: "x", archived: nil) }
        await #expect(throws: JuneAPIError.self) { _ = try await client.steerTask(id: "", text: "x") }
        var failed = false
        do { for try await _ in client.replyStream(messageID: "x/y") {} } catch { failed = true }
        #expect(failed)
    }

    @MainActor @Test func anOlderServerHasNoThreadsAndNothingShows() async throws {
        let host = "threads-older.example.com"
        let client = try api(host)
        ThreadsStubProtocol.answer(host: host, status: 404, body: #"{"error":{"code":"not_found","message":"Not found"}}"#)
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let threads = ThreadsStore(api: client)
        await threads.load()
        #expect(threads.available == false && threads.errorMessage == nil && !app.chatQueueing)
        let pinned = PinnedStore(api: client)
        await pinned.load()
        #expect(pinned.available == false && pinned.errorMessage == nil)
    }
}

private final class ThreadsStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var method: String; var path: String; var query: String?; var body: Data? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, String, Data)] = [:]
    nonisolated(unsafe) private static var requests: [String: Seen] = [:]

    static func answer(host: String, status: Int, contentType: String = "application/json", body: String = "") {
        lock.withLock { answers[host] = (status, contentType, Data(body.utf8)) }
    }
    static func seen(host: String) -> Seen? { lock.withLock { requests[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        var body = request.httpBody
        if body == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            body = data
        }
        let seen = Seen(method: request.httpMethod ?? "", path: url.path, query: url.query, body: body)
        let (status, type, data) = Self.lock.withLock { () -> (Int, String, Data) in
            Self.requests[host] = seen
            return Self.answers[host] ?? (500, "application/json", Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": type])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

// MARK: The next message goes as soon as the server has this one

/// A server that takes a message (a success status) and then says nothing: the reply is slow to start, as when a local
/// model is still loading.
private final class SilentStreamProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var posts: [String: Int] = [:]
    nonisolated(unsafe) private static var held: [SilentStreamProtocol] = []

    static func postCount(host: String) -> Int { lock.withLock { posts[host] ?? 0 } }
    /// Ends every held stream, with no event in it.
    static func release() {
        let all = lock.withLock { () -> [SilentStreamProtocol] in defer { held = [] }; return held }
        for p in all { p.client?.urlProtocolDidFinishLoading(p) }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "text/event-stream"])!
        Self.lock.withLock {
            Self.posts[host, default: 0] += 1
            Self.held.append(self)
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)   // headers only: no event follows
    }

    override func stopLoading() { Self.lock.withLock { Self.held.removeAll { $0 === self } } }
}

@Suite(.serialized) @MainActor
struct SendHandoffTests {
    private func api() throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [SilentStreamProtocol.self]
        return try HTTPJuneAPI(serverAddress: "https://handoff.example.com", token: "sample", session: URLSession(configuration: config))
    }

    @Test func theClientSaysWhenTheServerHasTheMessage() async throws {
        let client = try api()
        var first: ChatEvent?
        for try await event in client.sendMessage(text: "Hello", agent: nil, images: [], thread: nil) { first = event; break }
        guard case .accepted? = first else { Issue.record("the first event wasn't `accepted`: \(String(describing: first))"); return }
        SilentStreamProtocol.release()
    }

    @Test func aSecondSendGoesOutWhileTheFirstReplyIsStillSilent() async throws {
        let before = SilentStreamProtocol.postCount(host: "handoff.example.com")
        let chat = ThreadChatStore(threadID: "thr_handoff", api: try api())
        chat.send("Find the invoice")
        chat.send("Check last month too")
        // Both messages are on the server, though the first one's reply hasn't said a word.
        for _ in 0..<300 where SilentStreamProtocol.postCount(host: "handoff.example.com") - before < 2 {
            try? await Task.sleep(nanoseconds: 25_000_000)
        }
        #expect(SilentStreamProtocol.postCount(host: "handoff.example.com") - before == 2)
        SilentStreamProtocol.release()
        for _ in 0..<200 where chat.working { try? await Task.sleep(nanoseconds: 25_000_000) }
        #expect(!chat.working)
    }
}
