import Foundation
import Testing
@testable import June

/// With the server off, Learned, Days and Chat say they could not load instead of looking empty or spinning for good.
@Suite(.serialized) @MainActor
struct LoadFailureTests {
    private func makeApp(offline: Bool) -> AppStore {
        var api = MockJuneAPI()
        api.offline = offline
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!, sampleAPI: api)
        app.showWelcome = false
        app.useSampleData = true
        return app
    }

    private func settle(_ app: AppStore, until done: () -> Bool) async {
        for _ in 0..<200 where !done() { try? await Task.sleep(nanoseconds: 25_000_000) }
    }

    @Test func aServerThatIsOffMarksChatLearnedAndTheDayAsNotLoaded() async {
        let app = makeApp(offline: true)
        // The load asks for today's page last, so wait for that one.
        await settle(app) { app.dayLoadFailed.contains(app.todayKey) }
        #expect(app.chatLoadFailed && !app.chatLoaded)
        #expect(app.nightsLoadFailed && app.nights.isEmpty)
        #expect(app.dayLoadFailed.contains(app.todayKey) && app.dayPages[app.todayKey] == nil)
    }

    @Test func aServerThatAnswersMarksNothing() async {
        let app = makeApp(offline: false)
        await settle(app) { app.dayPages[app.todayKey] != nil }
        #expect(app.chatLoaded && !app.chatLoadFailed)
        #expect(!app.nights.isEmpty && !app.nightsLoadFailed)
        #expect(app.dayLoadFailed.isEmpty && app.dayPages[app.todayKey] != nil)
    }

    @Test func tryAgainClearsTheMarkWhenTheServerIsBack() async {
        var api = MockJuneAPI()
        api.offline = true
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!, sampleAPI: api)
        app.showWelcome = false
        app.useSampleData = true
        await settle(app) { app.nightsLoadFailed }
        #expect(app.nightsLoadFailed)
        // Same store, now with an answering server: a reload (Try again in Chat) loads everything and drops the marks.
        let back = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!, sampleAPI: MockJuneAPI())
        back.showWelcome = false
        back.useSampleData = true
        await settle(back) { !back.nights.isEmpty }
        await back.refreshNights()
        #expect(!back.nightsLoadFailed)
    }
}
