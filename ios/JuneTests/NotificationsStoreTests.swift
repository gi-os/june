import Foundation
import Testing
@testable import June

/// A phone for the store to talk to: what iOS says, and what the store asked of it.
@MainActor
private final class FakePush: PushSystem {
    var status: PushPermission
    var answer: Bool
    private(set) var registered = 0
    private(set) var asked = 0

    init(status: PushPermission = .notDetermined, answer: Bool = true) { self.status = status; self.answer = answer }

    func permission() async -> PushPermission { status }
    func requestPermission() async -> Bool {
        asked += 1
        if answer { status = .allowed } else { status = .denied }
        return answer
    }
    func registerForRemoteNotifications() { registered += 1 }
    func openSystemSettings() {}
}

@MainActor
struct NotificationsStoreTests {
    private func make(_ system: FakePush, state: MockPushState = MockPushState(),
                      environment: PushEnvironment = .development) -> (NotificationsStore, MockPushState) {
        (NotificationsStore(api: MockJuneAPI(pushState: state), system: system, environment: environment), state)
    }

    // MARK: Permission and token

    @Test func doesNotAskForPermissionOnItsOwn() async {
        let system = FakePush()
        let (store, _) = make(system)
        await store.refresh()
        #expect(store.permission == .notDetermined)
        #expect(system.asked == 0)
        #expect(system.registered == 0)
    }

    @Test func askingAndAllowingRegistersForPush() async {
        let system = FakePush()
        let (store, _) = make(system)
        #expect(await store.requestPermission())
        #expect(system.asked == 1)
        #expect(store.permission == .allowed)
        #expect(system.registered == 1)
    }

    @Test func sayingNoKeepsItAsDeniedAndRegistersNothing() async {
        let system = FakePush(answer: false)
        let (store, _) = make(system)
        #expect(await store.requestPermission() == false)
        #expect(store.permission == .denied)
        #expect(system.registered == 0)
    }

    @Test func eachLaunchAsksIosForAFreshTokenOnceAllowed() async {
        let system = FakePush(status: .allowed)
        let (store, _) = make(system)
        await store.refresh()
        await store.refresh()
        #expect(system.registered == 2)
    }

    @Test func theTokenGoesToTheServerAsHexWithTheEnvironment() async throws {
        let (store, state) = make(FakePush(status: .allowed), environment: .production)
        await store.deviceToken(Data([0xde, 0xad, 0xbe, 0xef]))
        let sent = try #require(state.registration)
        #expect(sent == PushRegistration(token: "deadbeef", environment: .production))
    }

    @Test func aTokenThatChangedReplacesTheOldOne() async throws {
        let (store, state) = make(FakePush(status: .allowed))
        await store.deviceToken(Data([0x01]))
        await store.deviceToken(Data([0x02]))
        #expect(state.registration?.token == "02")
    }

    @Test func aNewConnectionSendsTheTokenAgain() async throws {
        let state = MockPushState()
        let (store, _) = make(FakePush(status: .allowed), state: state)
        await store.deviceToken(Data([0x01]))
        state.register(nil)
        await store.deviceToken(Data([0x01]))   // same token, same connection: nothing to send
        #expect(state.registration == nil)
        store.reset()
        await store.deviceToken(Data([0x01]))
        #expect(state.registration?.token == "01")
    }

    @Test func turningNotificationsOffInIosTellsTheServer() async {
        let system = FakePush(status: .allowed)
        let (store, state) = make(system)
        await store.refresh()
        await store.deviceToken(Data([0x0a]))
        #expect(state.registration != nil)
        system.status = .denied
        await store.refresh()
        #expect(state.registration == nil)
    }

    @Test func aPhoneThatNeverRegisteredSendsNoDelete() async {
        let state = MockPushState()
        state.register(PushRegistration(token: "other-phone", environment: .development))
        let (store, _) = make(FakePush(status: .denied), state: state)
        await store.refresh()
        #expect(state.registration != nil)
    }

    // MARK: Settings

    @Test func loadsTheServersSettings() async {
        let (store, _) = make(FakePush())
        await store.load()
        #expect(store.settings?.on == true)
        #expect(store.settings?.quiet == .standard)
    }

    @Test func theMasterSwitchIsSaved() async {
        let (store, state) = make(FakePush())
        await store.load()
        await store.setOn(false)
        #expect(store.settings?.on == false)
        #expect(state.currentSettings().on == false)
    }

    @Test func eachKindIsSavedAndTheOthersStay() async {
        let (store, state) = make(FakePush())
        await store.load()
        await store.setKind(\.suggestions, false)
        await store.setKind(\.recap, false)
        let kinds = state.currentSettings().kinds
        #expect(kinds == .init(needsYou: true, reminders: true, done: true, suggestions: false, recap: false))
        #expect(store.settings?.kinds == kinds)
    }

    @Test func twoPhonesChangingDifferentKindsBothStick() async {
        // Both phones opened the screen before either changed anything, so each holds the old picture of the other's kind.
        let state = MockPushState()
        let phone = NotificationsStore(api: MockJuneAPI(pushState: state), system: FakePush())
        let tablet = NotificationsStore(api: MockJuneAPI(pushState: state), system: FakePush())
        await phone.load()
        await tablet.load()
        await phone.setKind(\.suggestions, false)
        await tablet.setKind(\.recap, false)   // its own list still shows Suggestions on
        let kinds = state.currentSettings().kinds
        #expect(kinds.suggestions == false)
        #expect(kinds.recap == false)
    }

    @Test func quietHoursTurnOnWithTheUsualHoursAndOffAgain() async {
        let state = MockPushState()
        _ = state.update(NotificationSettingsPatch(quiet: .clear))
        let (store, _) = make(FakePush(), state: state)
        await store.load()
        #expect(store.settings?.quiet == nil)
        await store.setQuietHours(true)
        #expect(state.currentSettings().quiet == .standard)
        await store.setQuietHours(false)
        #expect(state.currentSettings().quiet == nil)
        #expect(store.settings?.quiet == nil)
    }

    @Test func aMovedPickerShowsAtOnceAndIsSavedOnceItStopsMoving() async throws {
        let (store, state) = make(FakePush())
        await store.load()
        store.setQuiet(from: "21:00", delay: .milliseconds(50))
        store.setQuiet(from: "21:30", delay: .milliseconds(50))   // the first is dropped
        store.setQuiet(to: "06:15", delay: .milliseconds(50))
        #expect(store.settings?.quiet == .init(from: "21:30", to: "06:15"))   // already on screen
        for _ in 0..<100 where state.currentSettings().quiet != .init(from: "21:30", to: "06:15") {
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(state.currentSettings().quiet == .init(from: "21:30", to: "06:15"))
    }

    // MARK: A connection that changes

    /// Two servers and a switch between them: what the store talks to follows `current`.
    @MainActor
    private final class Switch {
        let a = MockPushState(), b = MockPushState()
        var current: MockPushState
        init() { current = a }
        func api() -> MockJuneAPI { MockJuneAPI(pushState: current) }
    }

    @Test func aChangeQueuedBeforeAServerSwitchNeverReachesTheNewServer() async throws {
        let servers = Switch()
        let store = NotificationsStore(resolveAPI: { servers.api() }, system: FakePush())
        await store.load()
        let first = Task { await store.setKind(\.suggestions, false) }
        let second = Task { await store.setKind(\.recap, false) }
        try await Task.sleep(for: .milliseconds(25))   // the first is on its way, the second waits behind it
        servers.current = servers.b
        store.reset()
        await first.value
        await second.value
        #expect(servers.b.currentSettings().kinds == .init())   // untouched
        #expect(servers.a.currentSettings().kinds.recap)         // the queued change was dropped
        // And the new server takes its own edits.
        await store.load()
        await store.setKind(\.done, false)
        #expect(servers.b.currentSettings().kinds.done == false)
        #expect(servers.b.currentSettings().kinds.suggestions)
    }

    @Test func anOldUploadFinishingLateDoesNotStopTheNewServerGettingTheToken() async throws {
        let servers = Switch()
        servers.a.registerDelay = .milliseconds(150)
        let store = NotificationsStore(resolveAPI: { servers.api() }, system: FakePush(status: .allowed))
        let old = Task { await store.deviceToken(Data([0x01])) }
        try await Task.sleep(for: .milliseconds(30))   // still on its way to the old server
        servers.current = servers.b
        store.reset()
        await old.value                                  // finishes for the old server
        #expect(servers.a.registration?.token == "01")
        await store.deviceToken(Data([0x01]))            // iOS answers again with the same token
        #expect(servers.b.registration?.token == "01")
    }

    @Test func settingsLoadedFromTheOldServerAreNotShown() async throws {
        let servers = Switch()
        let store = NotificationsStore(resolveAPI: { servers.api() }, system: FakePush())
        let loading = Task { await store.load() }
        try await Task.sleep(for: .milliseconds(20))
        store.reset()
        await loading.value
        #expect(store.settings == nil)
    }

    @Test func aPickerDoesNothingWhileQuietHoursAreOff() async {
        let state = MockPushState()
        _ = state.update(NotificationSettingsPatch(quiet: .clear))
        let (store, _) = make(FakePush(), state: state)
        await store.load()
        store.setQuiet(from: "21:00", delay: .zero)
        #expect(store.settings?.quiet == nil)
    }
}

/// Where a link or a tap on a notification leads.
@MainActor
struct PushLinkTests {
    private func app() -> AppStore {
        let suite = "PushLinkTests-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.set(true, forKey: "JuneWelcomed")
        return AppStore(defaults: defaults)
    }

    @Test func activityLinkOpensWhatJuneDid() {
        let app = app()
        app.open(URL(string: "june://activity")!)
        #expect(app.activityRoute)
        #expect(app.pairingLinkMessage == nil)   // not mistaken for a pairing link
        #expect(!app.showSettings)
    }

    @Test func notificationSettingsLinkOpensTheirScreen() {
        let app = app()
        app.open(URL(string: "june://settings/notifications")!)
        #expect(app.notificationSettingsRoute)
        #expect(!app.activityRoute)
        #expect(!app.showSettings)
        #expect(app.pairingLinkMessage == nil)
    }

    @Test func onlyTheNotificationSettingsAreALink() {
        let app = app()
        app.openLink("june://settings")                      // not a link: dropped
        app.openLink("june://settings/privacy")
        app.openLink("june://settings/notifications?x=1")
        #expect(!app.showSettings && !app.notificationSettingsRoute)
        #expect(DeepLink.parse(URL(string: "june://settings/notifications")!) == .notificationSettings)
        #expect(DeepLink.parse(URL(string: "june://activity")!) == .activity)
        #expect(DeepLink.parse(URL(string: "june://activity/x")!) == nil)
    }

    @Test func linksFromCardsGoThroughTheSameHandling() {
        let app = app()
        app.perform(Action(id: "act_recap", label: "See what I did", kind: .link, target: "june://activity"))
        #expect(app.activityRoute)
    }

    @Test func linksCloseSettingsFirst() {
        let app = app()
        app.showSettings = true
        app.openLink("june://activity")
        #expect(app.activityRoute)
        #expect(!app.showSettings)
        app.showSettings = true
        app.openLink("june://settings/notifications")
        #expect(app.notificationSettingsRoute)
        #expect(!app.activityRoute)
        #expect(!app.showSettings)
    }

    @Test func aTapOnAProposalOpensItWhereYouApproveIt() {
        let app = app()
        app.open(notification: PushPayload(proposalId: "prop_latte", revision: 1, link: "june://today"))
        #expect(app.proposalRoute == "prop_latte")
    }

    @Test func aTapOpensItsLink() {
        let app = app()
        app.open(notification: PushPayload(link: "june://learned"))
        #expect(app.tab == .learned)
        app.open(notification: PushPayload(link: "june://activity"))
        #expect(app.activityRoute)
    }

    @Test func aTapWithNothingInItJustOpensTheApp() {
        let app = app()
        app.open(notification: nil)
        #expect(app.proposalRoute == nil && !app.activityRoute && !app.notificationSettingsRoute)
    }

    @Test func aTapOnALinkClosesWhateverCoversIt() {
        let app = app()
        app.showSettings = true
        app.open(notification: PushPayload(link: "june://days/2026-12-02"))
        #expect(!app.showSettings)
        #expect(app.tab == .days)
        #expect(app.selectedDay == "2026-12-02")

        app.activityRoute = true
        app.open(notification: PushPayload(link: "june://map"))
        #expect(!app.activityRoute)
        #expect(app.tab == .map)

        app.notificationSettingsRoute = true
        app.open(notification: PushPayload(link: "june://meetings/mtg_1"))
        #expect(!app.notificationSettingsRoute)
        #expect(app.meetingRoute == "mtg_1")
    }

    @Test func aFinishedProposalOpensWhatJuneDidNotTheProposal() {
        // What the server sends for "done": a proposal id and a link to the activity page, in the info category.
        let app = app()
        app.open(notification: PushPayload(cardId: "card_1", proposalId: "prop_latte", link: "june://activity", category: "june.info"))
        #expect(app.activityRoute)
        #expect(app.proposalRoute == nil)
    }

    @Test func approvalsOpenTheProposalWhateverTheirLink() {
        for category in ["june.needs_you", "june.needs_you.cost"] {
            let app = app()
            app.open(notification: PushPayload(proposalId: "prop_email", link: "june://today", category: category))
            #expect(app.proposalRoute == "prop_email")
        }
    }

    @Test func browserHelpClosesAnOpenProposal() {
        let app = app()
        app.proposalRoute = "prop_latte"
        app.open(notification: PushPayload(link: "june://browser", category: "june.needs_you"))
        #expect(app.proposalRoute == nil)
        #expect(app.browserRoute)
    }

    @Test func aTapWaitsForAWikiPageOrDraftThatMayHoldUnsavedText() {
        let app = app()
        app.wikiRoute = WikiRoute(id: "pg_mac_mini")
        app.open(notification: PushPayload(link: "june://learned"))
        #expect(app.wikiRoute != nil)          // not thrown away
        #expect(app.tab != .learned)
        #expect(app.pendingNotification != nil)
        app.wikiRoute = nil
        app.openPendingNotification(dismissed: .wiki)
        #expect(app.tab == .learned)
        #expect(app.pendingNotification == nil)

        app.draftRoute = DraftRoute(id: "draft_1", text: "")
        app.open(notification: PushPayload(proposalId: "prop_email", category: "june.needs_you"))
        #expect(app.draftRoute != nil && app.proposalRoute == nil)
        app.openPendingNotification(dismissed: .draft)           // still open: it keeps waiting
        #expect(app.pendingNotification != nil)
        app.draftRoute = nil
        app.openPendingNotification(dismissed: .draft)
        #expect(app.proposalRoute == "prop_email")
    }

    @Test func aWaitingTapOpensOnlyWhenThePersonClosesTheDetail() {
        let app = app()
        app.wikiRoute = WikiRoute(id: "pg_mac_mini")
        app.open(notification: PushPayload(link: "june://learned"))
        // Something else clears the page (a draft's Send, another selection): the tap keeps waiting.
        app.wikiRoute = nil
        #expect(app.pendingNotification != nil && app.tab != .learned)
        // The person closes the detail: now it opens.
        app.wikiRoute = WikiRoute(id: "pg_mac_mini")
        app.pendingNotification = PushPayload(link: "june://learned"); app.pendingWaitsFor = [.wiki]
        app.closeDetail()
        #expect(app.pendingNotification == nil)
        #expect(app.tab == .learned)
    }

    @Test func aDraftsSendDoesNotReplayAWaitingTapOverTheApproval() {
        // The tap waited for the draft. Send turns the draft into an approval; closing that approval is not closing the draft.
        let app = app()
        app.draftRoute = DraftRoute(id: "draft_1", text: "")
        app.open(notification: PushPayload(link: "june://learned"))
        app.draftRoute = nil                      // Send clears the draft...
        app.proposalRoute = "prop_new"            // ...and shows its approval
        app.closeDetail()                         // the person closes the approval
        #expect(app.proposalRoute == nil)
        #expect(app.tab != .learned)              // nothing was replayed
        #expect(app.pendingNotification == nil)   // and it is not kept for later
    }

    @Test func closingTheDraftItWaitedForOpensTheTap() {
        let app = app()
        app.draftRoute = DraftRoute(id: "draft_1", text: "")
        app.open(notification: PushPayload(link: "june://learned"))
        app.closeDetail()                         // the person closes the draft
        #expect(app.tab == .learned)
        #expect(app.pendingNotification == nil)
    }

    @Test func aTapOnATabClosesTheRemindersAndAppsSheets() {
        let app = app()
        app.remindersRoute = true
        app.appsRoute = AppsRoute(app: nil)
        app.open(notification: PushPayload(link: "june://today", category: "june.info"))
        #expect(!app.remindersRoute)
        #expect(app.appsRoute == nil)
        #expect(app.tab == .today)
    }

    @Test func aTapOnAProposalClosesSettingsToo() {
        let app = app()
        app.showSettings = true
        app.open(notification: PushPayload(proposalId: "prop_latte", revision: 1, link: "june://today"))
        #expect(!app.showSettings)
        #expect(app.proposalRoute == "prop_latte")
    }

    @Test func pairingLinksStillWork() {
        let app = app()
        app.open(URL(string: "june://pair?code=123456")!)
        #expect(app.pairingLinkMessage == "Could not read this pairing link.")
        #expect(app.showSettings)
    }
}

/// A notification belongs to the connection that sent it.
struct PushConnectionTests {
    private func defaults() -> UserDefaults {
        let suite = "PushConnectionTests-\(UUID().uuidString)"
        let d = UserDefaults(suiteName: suite)!
        d.removePersistentDomain(forName: suite)
        return d
    }

    @Test func theIdentityNamesTheServerAndThePairingWithoutTheToken() {
        let one = PushConnection.identity(server: "https://june.example.com", token: "secret-token-1", sample: false)
        let again = PushConnection.identity(server: "https://june.example.com", token: "secret-token-1", sample: false)
        let repaired = PushConnection.identity(server: "https://june.example.com", token: "secret-token-2", sample: false)
        let other = PushConnection.identity(server: "https://home.example.com", token: "secret-token-1", sample: false)
        #expect(one == again)
        #expect(one != repaired && one != other)
        #expect(!one.contains("secret-token-1"))
        #expect(PushConnection.identity(server: "https://june.example.com", token: "x", sample: true) == "sample")
    }

    @Test func switchingConnectionsMovesTheStartAndLaunchingAgainDoesNot() {
        let d = defaults()
        let t0 = Date(timeIntervalSince1970: 1_000)
        #expect(PushConnection.mark(identity: "a", defaults: d, now: t0) == false)   // the first one is not a switch
        #expect(PushConnection.since(d) == t0)
        #expect(PushConnection.mark(identity: "a", defaults: d, now: t0 + 500) == false)   // same one, next launch
        #expect(PushConnection.since(d) == t0)
        #expect(PushConnection.mark(identity: "b", defaults: d, now: t0 + 900) == true)
        #expect(PushConnection.since(d) == t0 + 900)
    }

    @Test func onlyNotificationsFromTheCurrentConnectionMayDecide() {
        let since = Date(timeIntervalSince1970: 1_000)
        #expect(PushConnection.isCurrent(sent: since + 1, since: since))
        #expect(PushConnection.isCurrent(sent: since, since: since))
        #expect(!PushConnection.isCurrent(sent: since - 1, since: since))   // from before the switch
        #expect(!PushConnection.isCurrent(sent: nil, since: since))
        #expect(!PushConnection.isCurrent(sent: since + 1, since: nil))
    }

    @MainActor
    @Test func theAppMarksItsConnectionWhenItSwitches() {
        let suite = "PushConnectionApp-\(UUID().uuidString)"
        let d = UserDefaults(suiteName: suite)!
        d.set(true, forKey: "JuneWelcomed")
        let app = AppStore(defaults: d)
        let first = app.pushConnectionSince
        #expect(first != nil)
        #expect(d.string(forKey: PushConnection.identityKey) == "sample")
        app.useSampleData = false   // a different connection: the real one, unpaired
        #expect(d.string(forKey: PushConnection.identityKey) != "sample")
        #expect((app.pushConnectionSince ?? .distantPast) >= (first ?? .distantFuture))
        d.removePersistentDomain(forName: suite)
    }
}
