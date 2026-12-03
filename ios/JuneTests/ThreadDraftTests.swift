import Foundation
import Testing
@testable import June

/// What is typed in a side thread is kept when its sheet closes: something more urgent may cover it, as the browser does.
@MainActor
struct ThreadDraftTests {
    @Test func aDraftIsKeptWhenTheSheetClosesAndGoneWithTheConnection() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let threads = ThreadsStore(app: app)
        threads.chat(for: "thr_1").draft = "Half a thought about the plan"
        // The sheet closes, and the thread is opened again later.
        threads.open = nil
        #expect(threads.chat(for: "thr_1").draft == "Half a thought about the plan")
        #expect(threads.chat(for: "thr_2").draft == "")
        // A new connection forgets it with the rest.
        threads.reset()
        #expect(threads.chat(for: "thr_1").draft == "")
        withExtendedLifetime(app) {}
    }

    @Test func aSendThatFinishesLateKeepsWhatWasTypedMeanwhile() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let chat = ThreadsStore(app: app).chat(for: "thr_1")
        chat.draft = "Use the other address"
        // The note was sent, and finished: nothing was typed since, so the field is emptied.
        chat.clearDraft(ifSent: "Use the other address")
        #expect(chat.draft == "")
        // The thread was closed, opened again and something new typed before the first send finished: it stays.
        chat.draft = "Skip the slides"
        chat.clearDraft(ifSent: "Use the other address")
        #expect(chat.draft == "Skip the slides")
        withExtendedLifetime(app) {}
    }
}
