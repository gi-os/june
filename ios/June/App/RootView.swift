import SwiftUI

struct RootView: View {
    @Environment(AppStore.self) private var store
    @Environment(SetupStore.self) private var setupStore
    @Environment(NotificationsStore.self) private var notifications
    @Environment(ThreadsStore.self) private var threads
    // The rest of the stores, only to hand them to a sheet (see `withStores`).
    @Environment(ActionsStore.self) private var actionsStore
    @Environment(LiveCardsStore.self) private var liveCardsStore
    @Environment(PrivacyStore.self) private var privacyStore
    @Environment(MeetingsStore.self) private var meetingsStore
    @Environment(MoneyStore.self) private var moneyStore
    @Environment(AppsStore.self) private var appsStore
    @Environment(DeskStore.self) private var deskStore
    @Environment(ActivityStore.self) private var activityStore
    @Environment(JobsStore.self) private var jobsStore
    @Environment(PinnedStore.self) private var pinnedStore
    @Environment(PlacesStore.self) private var placesStore
    @Environment(GateStore.self) private var gateStore
    @Environment(RemindersStore.self) private var remindersStore

    /// Presents setup when the server wants it (or `-JuneSetup YES`) and the person hasn't closed it.
    private var setupBinding: Binding<Bool> {
        Binding(get: { (store.needsSetup || setupStore.forceShow) && !store.setupDismissed },
                set: { if !$0 { store.setupDismissed = true } })
    }

    /// One sheet at a time. Welcome, Setup, Settings and meetings can present on any layout.
    /// Other details are sheets on the phone and show on the spread in the same order as `AppStore.detail`.
    private enum RootSheet: Identifiable, Equatable {
        case welcome, firstRun, setup, settings, activity, notificationSettings, gate(GateRoute)
        case proposal(String), draft(DraftRoute), money, browser, reminders, apps(AppsRoute), wiki(WikiRoute), meeting(String)

        var id: String {
            switch self {
            case .welcome: "welcome"
            case .firstRun: "firstRun"
            case .setup: "setup"
            case .settings: "settings"
            case .activity: "activity"
            case .notificationSettings: "notificationSettings"
            case .gate(let route): "gate:\(route)"
            case .proposal(let id): "proposal:\(id)"
            case .draft(let route): "draft:\(route.id)"
            case .money: "money"
            case .browser: "browser"
            case .reminders: "reminders"
            case .apps: "apps"   // one sheet while you move between apps, so folding keeps your place
            case .wiki(let route): "wiki:\(route.id)"
            case .meeting(let id): "meeting:\(id)"
            }
        }
    }

    private func activeSheet(wide: Bool) -> RootSheet? {
        if store.showWelcome { return .welcome }
        if store.showFirstRun { return .firstRun }
        if setupBinding.wrappedValue { return .setup }
        if store.showSettings { return .settings }
        if store.activityRoute { return .activity }
        if store.notificationSettingsRoute { return .notificationSettings }
        if let route = store.gateRoute { return .gate(route) }
        if let id = store.meetingRoute { return .meeting(id) }
        if wide { return nil }
        if let id = store.proposalRoute { return .proposal(id) }
        if let draft = store.draftRoute { return .draft(draft) }
        if store.moneyRoute { return .money }
        if store.browserRoute { return .browser }
        if store.remindersRoute { return .reminders }
        if let route = store.appsRoute { return .apps(route) }
        if let page = store.wikiRoute { return .wiki(page) }
        return nil
    }

    /// The sheet on screen, as far as it has appeared. A sheet that closes itself (`dismiss()` after it cleared its own
    /// flag, as Setup does) asks to close after the next sheet has already taken its place in `activeSheet`; this keeps
    /// that request from closing the new one.
    @State private var shown: RootSheet?

    private func dismissSheet(wide: Bool) {
        // A notification tapped over a wiki page or draft waits until the person closes that sheet (not when something else
        // clears it, such as a draft's Send).
        let current = shown ?? activeSheet(wide: wide)
        shown = nil
        let closing: PendingWait? = switch current {
        case .draft: .draft
        case .wiki: .wiki
        default: nil
        }
        defer { store.openPendingNotification(dismissed: closing) }
        guard let current else { return }
        switch current {
        case .welcome: store.showWelcome = false
        case .firstRun: store.showFirstRun = false
        case .setup: store.setupDismissed = true
        case .settings: store.showSettings = false
        case .activity: store.activityRoute = false
        case .notificationSettings: store.notificationSettingsRoute = false
        case .gate: store.gateRoute = nil
        case .proposal: store.proposalRoute = nil
        case .draft: store.draftRoute = nil
        case .money: store.moneyRoute = false
        case .browser: store.browserRoute = false
        case .reminders: store.remindersRoute = false
        case .apps: store.appsRoute = nil
        case .wiki: store.wikiRoute = nil
        case .meeting: store.meetingRoute = nil
        }
    }

    @ViewBuilder
    private func sheetContent(_ sheet: RootSheet) -> some View {
        switch sheet {
        case .welcome: WelcomeView()
        case .firstRun: FirstRunView()
        case .setup: SetupView()
        case .settings: SettingsView()
        case .activity: ActivitySheet()
        case .notificationSettings: NotificationSettingsSheet()
        case .gate(let route): GateRouteSheet(route: route)
        case .proposal(let id): ProposalSheet(proposalID: id)
        case .draft(let route): DraftSheet(draftID: route.id, fallbackText: route.text)
        case .money: MoneyView()
        case .browser: BrowserView()
        case .reminders: RemindersView()
        case .apps(let route): AppsView(opening: route.app)
        case .wiki(let route): WikiPageView(pageID: route.id)
        case .meeting(let id): MeetingView(id: id)
        }
    }

    /// Hands a sheet its stores itself. A sheet is built while the window is still laying out, and what it carries over from this
    /// view can then be missing them: the Mac build quit with "No Observable object of type AppStore found" as Settings and
    /// What June Did opened. A view inside the sheet looks them up in the sheet's own tree, where they are always set.
    private func withStores<Content: View>(_ content: Content) -> some View {
        content
            .environment(store).environment(setupStore).environment(actionsStore).environment(liveCardsStore)
            .environment(privacyStore).environment(meetingsStore).environment(moneyStore).environment(appsStore)
            .environment(deskStore).environment(notifications).environment(activityStore)
            .environment(jobsStore).environment(pinnedStore).environment(placesStore).environment(threads)
            .environment(gateStore).environment(remindersStore)
    }

    var body: some View {
        GeometryReader { geo in
            let wide = SpreadLayout.isWide(width: geo.size.width)
            let sheetsWide = geo.size.width >= SpreadLayout.mediumWidth
            layout(wide: wide)
                .onAppear { store.isWide = wide }
                .onChange(of: wide) { _, now in store.isWide = now }
                .sheet(item: Binding(get: { activeSheet(wide: wide) },
                                     set: { if $0 == nil { dismissSheet(wide: wide) } })) { sheet in
                    withStores(sheetContent(sheet).consentSheet(wide: sheetsWide).sized(sheetsWide))
                        .onAppear { shown = sheet }
                }
                // Only while no other sheet is up; every sheet above carries its own, so a cloud question
                // is always reachable.
                .consentSheet(wide: sheetsWide, enabled: activeSheet(wide: wide) == nil && threads.open == nil)
                // A side thread, from Chat or from a card.
                .sheet(item: Bindable(threads).open) { withStores(ThreadView(thread: $0)) }
                // June is waiting for you in the browser: a side thread, which is its own sheet, would keep it from showing.
                .onChange(of: store.browserRoute) { _, open in
                    if open { threads.open = nil }
                }
                .environment(\.juneWide, wide)
                // For sheets that open at half height: they need to know when the window is too short for that.
                .environment(\.windowHeight, geo.size.height + geo.safeAreaInsets.top + geo.safeAreaInsets.bottom)
        }
        .background(Color.paper.ignoresSafeArea())
        .alert("Open this on iPad or Mac", isPresented: Bindable(store).showDeskNotice) {
            Button("OK", role: .cancel) {}
        } message: {
            Text("Tasks open in the Desk, which is on iPad and Mac.")
        }
        // A Today card's Connect that did not end connected.
        .alert("Could not connect", isPresented: Binding(get: { setupStore.linkFailure != nil },
                                                         set: { if !$0 { setupStore.linkFailure = nil } }),
               presenting: setupStore.linkFailure) { failure in
            Button("Try again") { Task { await setupStore.connectLink(failure.id) } }
            Button("Cancel", role: .cancel) {}
        } message: { failure in
            Text(failure.message)
        }
        // A Today card's Connect for a connector that is signed in and waits for the owner's OK.
        .alert("Waiting for your OK", isPresented: Binding(get: { setupStore.waitingLink != nil },
                                                           set: { if !$0 { setupStore.waitingLink = nil } }),
               presenting: setupStore.waitingLink) { waiting in
            Button("OK", role: .cancel) {}
            Button("Sign in again") { Task { await setupStore.connectLink(waiting.id, signInAgain: true) } }
        } message: { waiting in
            Text("\(waiting.name) is signed in. Answer its OK on Today, or sign in again to replace it.")
        }
        // After pairing, once the person is back on the main screen: one line on why, then the system's question.
        .alert("Turn on notifications?", isPresented: notificationOffer) {
            Button("Turn on") { Task { await notifications.requestPermission() } }
            Button("Not now", role: .cancel) {}
        } message: {
            Text("June can tell you when something needs you.")
        }
        .task {
            #if DEBUG
            // `-JuneServer <address> -JunePairCode <code>`: switch to a test server and pair at launch.
            let d = UserDefaults.standard
            if let server = d.string(forKey: "JuneServer"), let code = d.string(forKey: "JunePairCode") {
                await store.debugPair(server: server, code: code)
            }
            // `-JunePairLink <june://pair?…>`: open a pairing link without the system's "Open in June?" prompt.
            if let link = d.string(forKey: "JunePairLink"), let url = URL(string: link) {
                store.open(url)
            }
            #endif
            // `-JuneWiki <id>`: wait for the window before presenting, or the sheet opens collapsed.
            if let id = store.launchWikiID {
                try? await Task.sleep(for: .milliseconds(800))
                store.openPage(id)
            }
            // `-JuneApp <id>` (or `-JuneApp list`): the same wait, then the app (or the list) opens.
            if let id = store.launchAppID {
                try? await Task.sleep(for: .milliseconds(800))
                store.openApps(id == "list" ? nil : id)
            }
        }
        .preferredColorScheme(.light)
    }

    /// Asks once after pairing, while iOS hasn't been asked yet and no sheet is up (Setup may follow pairing).
    private var notificationOffer: Binding<Bool> {
        let wide = store.isWide
        return Binding(get: { store.notificationOfferPending && notifications.permission == .notDetermined && activeSheet(wide: wide) == nil },
                       set: { if !$0 { store.notificationOfferPending = false } })
    }

    private func layout(wide: Bool) -> some View {
        let selection = Binding<JuneTab>(get: { wide ? store.tab : store.visibleTab },
                                         set: { store.tab = $0 })
        return TabView(selection: selection) {
            ForEach(JuneTab.allCases) { tab in
                Tab(tab.title, systemImage: tab.symbol, value: tab) {
                    TabPage(tab: tab, wide: wide)
                }
                .hidden(tab == .desk && !wide)
            }
        }
    }
}

extension View {
    /// Presents the cloud question on top of whatever this view is part of.
    func consentSheet(wide: Bool = false, enabled: Bool = true) -> some View {
        modifier(ConsentPresenter(wide: wide, enabled: enabled))
    }
}

private struct ConsentPresenter: ViewModifier {
    @Environment(AppStore.self) private var store
    let wide: Bool
    let enabled: Bool

    func body(content: Content) -> some View {
        content.sheet(isPresented: Binding(get: { enabled && store.pendingConsent != nil },
                                           set: { if !$0, store.pendingConsent != nil { store.answerConsent(allow: false, remember: false) } })) {
            if let consent = store.pendingConsent { ConsentSheet(consent: consent).sized(wide) }
        }
    }
}

/// The page-size sheet from medium widths up, the plain phone sheet below that. It is one modifier whose value
/// changes, not a branch in a view builder: a branch makes the sheet's content new when the phone turns, and new
/// content has lost what it held (the browser its connection, a draft its text).
private struct SheetSizing: PresentationSizing {
    var wide: Bool

    func proposedSize(for root: PresentationSizingRoot, context: PresentationSizingContext) -> ProposedViewSize {
        let sizing: any PresentationSizing = wide ? PagePresentationSizing.page : AutomaticPresentationSizing.automatic
        return sizing.proposedSize(for: root, context: context)
    }
}

private extension View {
    func sized(_ wide: Bool) -> some View {
        presentationSizing(SheetSizing(wide: wide))
    }
}
