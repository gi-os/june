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
    @State private var jobs: JobsStore
    @State private var pinned: PinnedStore
    @State private var places: PlacesStore
    @State private var threads: ThreadsStore
    @State private var gate: GateStore
    @State private var reminders: RemindersStore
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
        // A server action (Done on a reminder) may have queued something for the phone: do it right away.
        cards.afterServerAction = { await PhoneTasks.run() }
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
        let push = NotificationsStore(app: app)
        _notifications = State(initialValue: push)
        let activityStore = ActivityStore(app: app)
        // An Undo that went through may have taken back a reminder change: do the phone's tasks now.
        activityStore.afterUndo = { await PhoneTasks.run() }
        _activity = State(initialValue: activityStore)
        PushRouter.shared.attach(app: app, notifications: push)
        PushRouter.shared.tapFromLaunchFlag()
        _jobs = State(initialValue: JobsStore(app: app))
        _pinned = State(initialValue: PinnedStore(app: app))
        _places = State(initialValue: PlacesStore(app: app))
        _threads = State(initialValue: ThreadsStore(app: app))
        let gateStore = GateStore(app: app)
        // Resuming and a looser setting wait on a signed approval: close Settings, then show its sheet.
        gateStore.onProposal = { [weak actionsStore, weak app] proposal in
            actionsStore?.apply(proposal)
            app?.showSettings = false
            app?.gateRoute = nil
            app?.perform(Action(id: "act_policy_proposal", label: "Approve", kind: .approve, target: proposal.id))
        }
        _gate = State(initialValue: gateStore)
        _reminders = State(initialValue: RemindersStore(app: app))
        PhoneTasks.attach(app)
        // A silent push that says the phone has tasks wakes the app: do them while iOS keeps it awake, and tell iOS how it went.
        PushWake.handler = { await PhoneTasks.wake($0) }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                // The one accent. Everything that takes the tint (selected tab, links, menu values, button rows, toggles,
                // progress bars) is clay; no other control sets its own, so nothing falls back to the system blue.
                .tint(.clay)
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
                .environment(jobs)
                .environment(pinned)
                .environment(places)
                .environment(threads)
                .environment(gate)
                .environment(reminders)
                .task {
                    store.reload()
                    MacWindow.configure()
                    await PhoneTasks.run()
                }
                // Does this server have threads? (Today shows "Ask about this card" only if it does.)
                .task { await threads.load() }
                // june://pair links from the server.
                .onOpenURL { store.open($0) }
                // Debug only: `-JuneOpenLink june://…` opens a link at launch, as if another app had sent it (UI tests).
                .task {
                    if let text = LaunchFlags.string("JuneOpenLink"), let url = URL(string: text) { store.open(url) }
                }
                // A new connection (sample data on or off, another server): forget what the stores hold.
                .onChange(of: store.apiVersion) {
                    setupStore.reset(); actions.reset(); liveCards.reset()
                    privacy.reset(); meetings.reset(); money.reset(); apps.reset(); desk.reset(); jobs.reset(); pinned.reset(); places.reset(); threads.reset(); gate.reset(); reminders.reset()
                    notifications.reset(); activity.reset()
                    Task { await notifications.refresh() }
                    Task { await PhoneTasks.run() }
                    Task { await threads.load() }
                    // Settings may be open (pairing from it): ask the new server about its gate and devices again.
                    Task { await gate.load() }
                }
                // A proposal sheet that closes may have resumed June or loosened a setting.
                .onChange(of: store.proposalRoute) { _, route in
                    if route == nil { Task { await gate.refreshAfterApproval() } }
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
        .commands { JuneCommands(store: store) }
        // The background refresh (registered in project.yml): do the tasks, and ask for the next refresh.
        .backgroundTask(.appRefresh(PhoneTasks.refreshIdentifier)) {
            await MainActor.run { PhoneTasks.scheduleRefresh() }
            await PhoneTasks.run()
        }
    }
}
