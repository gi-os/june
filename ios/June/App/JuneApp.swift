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
    @State private var notifications: NotificationsStore
    @State private var activity: ActivityStore
    @UIApplicationDelegateAdaptor(PushAppDelegate.self) private var pushDelegate
    @State private var reminders: RemindersStore
    @Environment(\.scenePhase) private var scenePhase

    init() {
        let app = AppStore()
        _store = State(initialValue: app)
        _setupStore = State(initialValue: SetupStore(app: app))
        let actionsStore = ActionsStore(app: app)
        _actions = State(initialValue: actionsStore)
        let cards = LiveCardsStore(app: app)
        cards.onProposal = { [weak actionsStore] proposal in actionsStore?.apply(proposal) }
        // A server action (Done on a reminder) may have queued something for the phone: do it right away.
        cards.afterServerAction = { await PhoneTasks.run() }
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
        _desk = State(initialValue: DeskStore(app: app))
        let push = NotificationsStore(app: app)
        _notifications = State(initialValue: push)
        _activity = State(initialValue: ActivityStore(app: app))
        PushRouter.shared.attach(app: app, notifications: push)
        _reminders = State(initialValue: RemindersStore(app: app))
        PhoneTasks.attach(app)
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
                .environment(reminders)
                .task {
                    store.reload()
                    await PhoneTasks.run()
                }
                // june://pair links from the server.
                .onOpenURL { store.open($0) }
                // A new connection (sample data on or off, another server): forget what the stores hold.
                .onChange(of: store.apiVersion) {
                    setupStore.reset(); actions.reset(); liveCards.reset()
                    privacy.reset(); meetings.reset(); money.reset(); apps.reset(); desk.reset(); reminders.reset()
                    notifications.reset(); activity.reset()
                    Task { await notifications.refresh() }
                    Task { await PhoneTasks.run() }
                }
                // Each time June comes to the front, send what's new on the phone (at most hourly), do what the server
                // asked of it, and bring in what June said by herself meanwhile, whichever tab is open. When it goes
                // away, ask iOS for a background refresh to do the tasks.
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        Task { await setupStore.keepUp() }
                        Task { await notifications.refresh() }
                        Task { await store.refreshChat() }
                        Task { await PhoneTasks.run() }
                    } else if phase == .background {
                        PhoneTasks.scheduleRefresh()
                    }
                }
        }
        // The background refresh (registered in project.yml): do the tasks, and ask for the next refresh.
        .backgroundTask(.appRefresh(PhoneTasks.refreshIdentifier)) {
            await MainActor.run { PhoneTasks.scheduleRefresh() }
            await PhoneTasks.run()
        }
    }
}
