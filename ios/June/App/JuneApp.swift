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
    @State private var apps: AppsStore
    @State private var desk: DeskStore
    @Environment(\.scenePhase) private var scenePhase

    init() {
        let app = AppStore()
        _store = State(initialValue: app)
        let setup = SetupStore(app: app)
        _setupStore = State(initialValue: setup)
        // A Today card's "Connect" (`june://connect/<id>`) starts that sign-in from wherever the person is.
        app.onConnect = { [weak setup] id in Task { await setup?.connectLink(id) } }
        let actionsStore = ActionsStore(app: app)
        _actions = State(initialValue: actionsStore)
        let cards = LiveCardsStore(app: app)
        cards.onProposal = { [weak actionsStore] proposal in actionsStore?.apply(proposal) }
        _liveCards = State(initialValue: cards)
        // A connector that comes on changes its Today card, and a server without a stream would not say so.
        setup.onConnected = { [weak cards] in Task { await cards?.load() } }
        _privacy = State(initialValue: PrivacyStore(app: app))
        _meetings = State(initialValue: MeetingsStore(app: app))
        _money = State(initialValue: MoneyStore(app: app))
        let appsStore = AppsStore(app: app)
        appsStore.onProposal = { [weak actionsStore, weak app] proposal in
            actionsStore?.apply(proposal)
            app?.perform(Action(id: "act_app_proposal", label: "Approve", kind: .approve, target: proposal.id))
        }
        _apps = State(initialValue: appsStore)
        _desk = State(initialValue: DeskStore(app: app))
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
                .environment(apps)
                .environment(desk)
                .task { store.reload() }
                // june://pair links from the server.
                .onOpenURL { store.open($0) }
                // A new connection (sample data on or off, another server): forget what the stores hold.
                .onChange(of: store.apiVersion) {
                    setupStore.reset(); actions.reset(); liveCards.reset()
                    privacy.reset(); meetings.reset(); money.reset(); apps.reset(); desk.reset()
                }
                // Each time June comes to the front, send what's new on the phone (at most hourly), and bring in
                // what June said by herself meanwhile, whichever tab is open.
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active { Task { await setupStore.keepUp() }; Task { await store.refreshChat() } }
                }
        }
    }
}
