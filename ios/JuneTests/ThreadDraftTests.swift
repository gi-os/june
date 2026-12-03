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
}
