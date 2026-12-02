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

    @Test func settingsLinkOpensSettings() {
        let app = app()
        app.openLink("june://settings")
        #expect(app.showSettings)
        #expect(!app.notificationSettingsRoute)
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

    @Test func pairingLinksStillWork() {
        let app = app()
        app.open(URL(string: "june://pair?code=123456")!)
        #expect(app.pairingLinkMessage == "Could not read this pairing link.")
        #expect(app.showSettings)
    }
}
