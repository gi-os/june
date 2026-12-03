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
    @State private var liveActivities: LiveActivityStore
    @State private var notifications: NotificationsStore
    @State private var activity: ActivityStore
    @UIApplicationDelegateAdaptor(PushAppDelegate.self) private var pushDelegate
    @Environment(\.scenePhase) private var scenePhase

    init() {
        let app = AppStore()
        _store = State(initialValue: app)
        _setupStore = State(initialValue: SetupStore(app: app))
        let actionsStore = ActionsStore(app: app)
        _actions = State(initialValue: actionsStore)
        let cards = LiveCardsStore(app: app)
        let liveActivities = LiveActivityStore(host: LiveActivityHosts.system(), resolveAPI: { [weak app] in app?.api })
        _liveActivities = State(initialValue: liveActivities)
        cards.onProposal = { [weak actionsStore] proposal in actionsStore?.apply(proposal) }
        _liveCards = State(initialValue: cards)
        _privacy = State(initialValue: PrivacyStore(app: app))
        _meetings = State(initialValue: MeetingsStore(app: app))
        _money = State(initialValue: MoneyStore(app: app))
        let appsStore = AppsStore(app: app)
        appsStore.onProposal = { [weak actionsStore, weak app] proposal in
            actionsStore?.apply(proposal)
            app?.perform(Action(id: "act_app_proposal", label: "Approve", kind: .approve, target: proposal.id))
        }
        _apps = State(initialValue: appsStore)
        let deskStore = DeskStore(app: app)
        _desk = State(initialValue: deskStore)
        // Live Activities follow the order cards on Today and the Desk tasks that are working (contract 0.11).
        cards.onCardsChanged = { [weak liveActivities, weak deskStore] cards in
            Task { await liveActivities?.sync(cards: cards, tasks: deskStore?.tasks ?? []) }
        }
        deskStore.onTasksChanged = { [weak liveActivities, weak cards] tasks in
            Task { await liveActivities?.sync(cards: cards?.cards ?? [], tasks: tasks) }
        }
        let push = NotificationsStore(app: app)
        _notifications = State(initialValue: push)
        _activity = State(initialValue: ActivityStore(app: app))
        PushRouter.shared.attach(app: app, notifications: push)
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
                .environment(notifications)
                .environment(activity)
                .task { store.reload() }
                // june://pair links from the server.
                .onOpenURL { store.open($0) }
                // A new connection (sample data on or off, another server): forget what the stores hold.
                .onChange(of: store.apiVersion) {
                    setupStore.reset(); actions.reset(); liveCards.reset()
                    privacy.reset(); meetings.reset(); money.reset(); apps.reset(); desk.reset(); Task { await liveActivities.endAll() }
                    notifications.reset(); activity.reset()
                    Task { await notifications.refresh() }
                }
                // Each time June comes to the front, send what's new on the phone (at most hourly), and bring in
                // what June said by herself meanwhile, whichever tab is open.
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        Task { await setupStore.keepUp() }
                        Task { await notifications.refresh() }
                        Task { await store.refreshChat() }
                    }
                }
        }
    }
}
