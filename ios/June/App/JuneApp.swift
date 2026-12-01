import SwiftUI

@main
struct JuneApp: App {
    @State private var store: AppStore
    @State private var setupStore: SetupStore
    @State private var actions: ActionsStore
    @State private var liveCards: LiveCardsStore
    @State private var privacy: PrivacyStore
    @State private var meetings: MeetingsStore
    @State private var money: MoneyStore

    init() {
        let app = AppStore()
        _store = State(initialValue: app)
        _setupStore = State(initialValue: SetupStore(app: app))
        _actions = State(initialValue: ActionsStore(app: app))
        _liveCards = State(initialValue: LiveCardsStore(app: app))
        _privacy = State(initialValue: PrivacyStore(app: app))
        _meetings = State(initialValue: MeetingsStore(app: app))
        _money = State(initialValue: MoneyStore(app: app))
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(store)
                .environment(setupStore)
                .environment(actions)
                .environment(liveCards)
                .environment(privacy)
                .environment(meetings)
                .environment(money)
                .task { await store.loadAll() }
                // A new connection (sample data on or off, another server): forget what the stores hold.
                .onChange(of: store.apiVersion) {
                    setupStore.reset(); actions.reset(); liveCards.reset()
                    privacy.reset(); meetings.reset(); money.reset()
                }
        }
    }
}
