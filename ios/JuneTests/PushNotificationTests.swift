import Foundation
import Testing
import UserNotifications
@testable import June

/// Contract 0.9: notifications. Settings, the payload, the buttons on each category, and what Approve does.
struct NotificationSettingsCodingTests {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
    }

    private func encoded(_ value: some Encodable) throws -> [String: Any] {
        let data = try JuneCoding.makeEncoder().encode(value)
        return try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    @Test func decodesSettingsWithQuietHours() throws {
        let json = #"{"on":true,"kinds":{"needs_you":true,"reminders":false,"done":true,"suggestions":false,"recap":true},"quiet":{"from":"22:00","to":"07:00"}}"#
        let settings = try decode(NotificationSettings.self, json)
        #expect(settings.on)
        #expect(settings.kinds == .init(needsYou: true, reminders: false, done: true, suggestions: false, recap: true))
        #expect(settings.quiet == .init(from: "22:00", to: "07:00"))
    }

    @Test func quietHoursAreLeftOutWhenThereAreNone() throws {
        let json = #"{"on":false,"kinds":{"needs_you":true,"reminders":true,"done":true,"suggestions":true,"recap":true}}"#
        let settings = try decode(NotificationSettings.self, json)
        #expect(!settings.on)
        #expect(settings.quiet == nil)
    }

    @Test func aKindTheServerLeavesOutCountsAsOn() throws {
        let settings = try decode(NotificationSettings.self, #"{"on":true,"kinds":{"needs_you":false}}"#)
        #expect(!settings.kinds.needsYou)
        #expect(settings.kinds.reminders && settings.kinds.done && settings.kinds.suggestions && settings.kinds.recap)
    }

    @Test func patchSendsOnlyWhatChanged() throws {
        let on = try encoded(NotificationSettingsPatch(on: false))
        #expect(on["on"] as? Bool == false)
        #expect(on["kinds"] == nil)
        #expect(on["quiet"] == nil)
    }

    @Test func patchSendsOnlyTheKindThatChangedByItsWireName() throws {
        let kinds = try #require(try encoded(NotificationSettingsPatch(kinds: ["needs_you": false]))["kinds"] as? [String: Bool])
        #expect(kinds == ["needs_you": false])
        #expect(NotificationSettings.Kinds.wireNames.values.sorted() == ["done", "needs_you", "recap", "reminders", "suggestions"])
        var all = NotificationSettings.Kinds()
        all.apply(["suggestions": false, "recap": false, "something_new": false])
        #expect(all == .init(needsYou: true, reminders: true, done: true, suggestions: false, recap: false))
    }

    @Test func patchSetsAndClearsQuietHours() throws {
        let set = try encoded(NotificationSettingsPatch(quiet: .set(.init(from: "23:00", to: "06:30"))))
        #expect(set["quiet"] as? [String: String] == ["from": "23:00", "to": "06:30"])
        // Clearing is an explicit null, so it can't be told from "no change".
        let clear = try encoded(NotificationSettingsPatch(quiet: .clear))
        #expect(clear.keys.contains("quiet"))
        #expect(clear["quiet"] is NSNull)
    }

    @Test func registrationCarriesHexTokenAndEnvironment() throws {
        let token = Data([0x0a, 0xff, 0x00, 0x7e])
        #expect(PushRegistration.hex(token) == "0aff007e")
        let body = try encoded(PushRegistration(token: PushRegistration.hex(token), environment: .production))
        #expect(body["token"] as? String == "0aff007e")
        #expect(body["environment"] as? String == "production")
        #expect(try encoded(PushRegistration(token: "ab", environment: .development))["environment"] as? String == "development")
    }

    @Test func debugBuildsUseTheSandboxService() {
        #if DEBUG
        #expect(PushEnvironment.current == .development)
        #else
        #expect(PushEnvironment.current == .production)
        #endif
    }

    @Test func quietTimesConvertBothWays() {
        #expect(NotificationSettings.Quiet.minutes("22:00") == 1320)
        #expect(NotificationSettings.Quiet.minutes("07:05") == 425)
        #expect(NotificationSettings.Quiet.minutes("24:00") == nil)
        #expect(NotificationSettings.Quiet.minutes("7") == nil)
        #expect(NotificationSettings.Quiet.text(minutes: 425) == "07:05")
        let calendar = Calendar(identifier: .gregorian)
        #expect(QuietTime.text(QuietTime.date("22:30", calendar: calendar), calendar: calendar) == "22:30")
    }
}

struct PushPayloadTests {
    @Test func readsTheJuneObject() throws {
        let info: [AnyHashable: Any] = [
            "aps": ["alert": ["title": "Order a latte", "body": "Corner Cafe, ready at 8:10"], "category": "june.proposal"],
            "june": ["card_id": "card_1", "proposal_id": "prop_email", "revision": 3, "link": "june://today"]
        ]
        let payload = try #require(PushPayload(userInfo: info))
        #expect(payload == PushPayload(cardId: "card_1", proposalId: "prop_email", revision: 3, link: "june://today",
                                       category: "june.proposal", title: "Order a latte"))
    }

    @Test func fieldsAreOptional() throws {
        #expect(PushPayload(userInfo: ["june": ["link": "june://activity"]]) == PushPayload(link: "june://activity"))
        #expect(PushPayload(userInfo: ["june": ["proposal_id": "prop_1", "revision": "2"]])?.revision == 2)
    }

    @Test func aNotificationWithoutJuneJustOpensTheApp() {
        #expect(PushPayload(userInfo: ["aps": ["alert": "Hi"]]) == nil)
        #expect(PushPayload(userInfo: ["june": [String: Any]()]) == nil)
        #expect(PushPayload(userInfo: ["june": "not an object"]) == nil)
    }

    @Test func theTitleCanBeAPlainAlertString() {
        #expect(PushPayload(userInfo: ["aps": ["alert": "Hello"], "june": ["link": "june://today"]])?.title == "Hello")
    }

    @Test func aBooleanIsNotARevision() {
        #expect(PushPayload(userInfo: ["june": ["proposal_id": "prop_1", "revision": true]])?.revision == nil)
    }

    @Test func aNotificationJuneSendsItselfOpensTheSameThing() {
        let payload = PushPayload(proposalId: "prop_1", revision: 4, link: "june://today", category: "june.info", title: "Hello")
        #expect(PushPayload(userInfo: payload.userInfo) == payload)
    }
}

struct PushCategoryTests {
    @Test func aProposalWithNothingToPayGetsApproveAndDeny() {
        #expect(PushCategory.needsYou.rawValue == "june.needs_you")
        #expect(PushCategory.needsYou.actions == [.approve, .deny])
    }

    @Test func aProposalWithACostOnlyOpensTheApp() {
        #expect(PushCategory.needsYouCost.rawValue == "june.needs_you.cost")
        // No buttons, so no way to approve from the lock screen: Face ID runs in the app.
        #expect(PushCategory.needsYouCost.actions.isEmpty)
    }

    @Test func everythingElseOnlyOpensItsLink() {
        #expect(PushCategory.info.rawValue == "june.info")
        #expect(PushCategory.info.actions.isEmpty)
    }

    @Test func theIdsAreTheOnesTheServerSends() {
        // server/docs/notifications.md, "Categories".
        #expect(Set(PushCategory.allCases.map(\.rawValue)) == ["june.needs_you", "june.needs_you.cost", "june.info"])
    }

    @Test func approveAndDenyNeedAnUnlockedPhoneAndWorkInTheBackground() {
        for action in PushAction.allCases {
            #expect(action.requiresUnlock)
            #expect(action.options.contains(.authenticationRequired))
            #expect(!action.options.contains(.foreground))   // they don't open the app
        }
        #expect(PushAction.deny.options.contains(.destructive))
        #expect(!PushAction.approve.options.contains(.destructive))
    }

    @Test func theSystemGetsOneCategoryForEach() {
        let categories = PushCategory.registered()
        #expect(Set(categories.map(\.identifier)) == ["june.needs_you", "june.needs_you.cost", "june.info"])
        let needsYou = categories.first { $0.identifier == "june.needs_you" }
        #expect(needsYou?.actions.map(\.identifier) == ["june.approve", "june.deny"])
        #expect(needsYou?.actions.map(\.title) == ["Approve", "Deny"])
        #expect(categories.first { $0.identifier == "june.needs_you.cost" }?.actions.isEmpty == true)
        #expect(categories.first { $0.identifier == "june.info" }?.actions.isEmpty == true)
    }

    @Test func hiddenPreviewsShowNoWordsOfOurs() {
        for category in PushCategory.registered() {
            #expect(category.hiddenPreviewsBodyPlaceholder == "June has something for you")
            #expect(!category.options.contains(.hiddenPreviewsShowTitle))   // the title hides too
        }
    }
}

/// What the Approve and Deny buttons do without opening June.
struct PushActionRunnerTests {
    private final class Calls: @unchecked Sendable {
        private let lock = NSLock()
        private var items: [(id: String, decision: ProposalDecisionRequest.Decision, revision: Int?)] = []
        func add(_ id: String, _ decision: ProposalDecisionRequest.Decision, _ revision: Int?) {
            lock.lock(); items.append((id, decision, revision)); lock.unlock()
        }
        var all: [(id: String, decision: ProposalDecisionRequest.Decision, revision: Int?)] { lock.lock(); defer { lock.unlock() }; return items }
    }

    private func proposal(cost: Money? = nil, status: Proposal.Status = .waiting, revision: Int? = 3) -> Proposal {
        var p = Proposal(id: "prop_1", kind: .email, title: "Send the reply", summary: "To someone", details: [],
                         revision: revision, cost: cost, canUndo: false)
        p.status = status
        return p
    }

    private func runner(_ proposal: Proposal?, failing error: Error? = nil, calls: Calls) -> PushActionRunner {
        PushActionRunner(
            fetch: { _ in
                guard let proposal else { throw URLError(.notConnectedToInternet) }
                return proposal
            },
            decide: { id, decision, revision in
                calls.add(id, decision, revision)
                if let error { throw error }
                return proposal ?? PushActionRunnerTests.blank
            })
    }

    private static let blank = Proposal(id: "prop_1", kind: .other, title: "", summary: "", details: [], canUndo: false)
    private let payload = PushPayload(proposalId: "prop_1", revision: 3, link: "june://today", title: "Send the reply")

    @Test func approveSendsThePayloadsRevision() async {
        let calls = Calls()
        let outcome = await runner(proposal(), calls: calls).run(.approve, payload: payload)
        #expect(outcome == .done)
        #expect(calls.all.count == 1)
        #expect(calls.all.first?.id == "prop_1")
        #expect(calls.all.first?.decision == .approve)
        #expect(calls.all.first?.revision == 3)
    }

    @Test func approveNeverRunsForAnythingThatCosts() async {
        let calls = Calls()
        let costly = proposal(cost: Money(amount: "6.75", currency: "USD"))
        let outcome = await runner(costly, calls: calls).run(.approve, payload: payload)
        #expect(outcome == .needsApp)
        #expect(calls.all.isEmpty)
    }

    @Test func approveIsTurnedDownWhenTheProposalChanged() async {
        let calls = Calls()
        #expect(await runner(proposal(revision: 4), calls: calls).run(.approve, payload: payload) == .changed)
        #expect(await runner(proposal(status: .approved), calls: calls).run(.approve, payload: payload) == .changed)
        #expect(calls.all.isEmpty)
    }

    @Test func approveNeedsTheRevisionTheNotificationTold() async {
        let calls = Calls()
        let outcome = await runner(proposal(), calls: calls).run(.approve, payload: PushPayload(proposalId: "prop_1"))
        #expect(outcome == .needsApp)
        #expect(calls.all.isEmpty)
    }

    @Test func aPhoneThatSignsApprovesInTheApp() async {
        let calls = Calls()
        var signing = runner(proposal(), calls: calls)
        signing.phoneSigns = true
        #expect(await signing.run(.approve, payload: payload) == .needsApp)
        #expect(calls.all.isEmpty)   // nothing unsigned goes out
        // Deny needs no signature.
        #expect(await signing.run(.deny, payload: payload) == .done)
        #expect(calls.all.map(\.decision) == [.deny])
    }

    @Test func aProposalWithAnIntentIsApprovedInTheApp() async {
        let calls = Calls()
        var p = proposal()
        p.intent = Intent(fields: ["proposal_id": .string("prop_1"), "revision": .number(3)])
        #expect(await runner(p, calls: calls).run(.approve, payload: payload) == .needsApp)
        #expect(calls.all.isEmpty)
    }

    @Test func aButtonActsOnlyOnAProposalThatLooksLikeTheAlert() async {
        // The alert came from another server (the phone switched): same id, a different proposal.
        let calls = Calls()
        var other = proposal()
        other.title = "Delete the backups"
        #expect(await runner(other, calls: calls).run(.approve, payload: payload) == .changed)
        #expect(await runner(other, calls: calls).run(.deny, payload: payload) == .changed)
        #expect(calls.all.isEmpty)
        // An alert with no title can't be checked, so the app opens.
        let untitled = PushPayload(proposalId: "prop_1", revision: 3)
        #expect(await runner(proposal(), calls: calls).run(.approve, payload: untitled) == .needsApp)
        #expect(await runner(proposal(), calls: calls).run(.deny, payload: untitled) == .needsApp)
        #expect(calls.all.isEmpty)
    }

    @Test func denyIsTurnedDownForAProposalThatIsNoLongerWaiting() async {
        let calls = Calls()
        #expect(await runner(proposal(status: .done), calls: calls).run(.deny, payload: payload) == .changed)
        #expect(calls.all.isEmpty)
    }

    @Test func titlesAreComparedTheWayTheServerWritesThem() {
        #expect(PushPayload.normalizedTitle("  Send   the\nreply \t") == "Send the reply")
        // The server's one_line: a title over 80 characters becomes 79 and an ellipsis.
        let long = String(repeating: "a", count: 120)
        let cut = PushPayload.normalizedTitle(long)
        #expect(cut == String(repeating: "a", count: 79) + "\u{2026}")
        #expect(cut.unicodeScalars.count == 80)
        #expect(PushPayload.normalizedTitle(cut) == cut)   // an alert's own title comes out as it is
        // Exactly 80 stays; a space before the cut is dropped.
        let eighty = String(repeating: "b", count: 80)
        #expect(PushPayload.normalizedTitle(eighty) == eighty)
        #expect(PushPayload.normalizedTitle(String(repeating: "c", count: 78) + " dddd") == String(repeating: "c", count: 78) + "\u{2026}")
        // Characters Python doesn't call printable (a non-breaking space, a zero-width joiner) become spaces or are dropped like it.
        #expect(PushPayload.normalizedTitle("Send\u{00A0}the\u{2028}reply") == "Send the reply")
    }

    @Test func aLongTitleStillMatchesItsAlert() async {
        // The server shows the cut title in the alert; the proposal itself holds the whole one.
        let calls = Calls()
        var p = proposal()
        p.title = String(repeating: "Back up the photo library and ", count: 6)
        let alert = PushPayload(proposalId: "prop_1", revision: 3, link: "june://today", title: PushPayload.normalizedTitle(p.title))
        #expect(alert.title?.unicodeScalars.count == 80)
        #expect(await runner(p, calls: calls).run(.approve, payload: alert) == .done)
        #expect(await runner(p, calls: calls).run(.deny, payload: alert) == .done)
        #expect(calls.all.count == 2)
    }

    @Test func approveWithoutAProposalOpensTheApp() async {
        let calls = Calls()
        #expect(await runner(proposal(), calls: calls).run(.approve, payload: nil) == .needsApp)
        #expect(await runner(proposal(), calls: calls).run(.approve, payload: PushPayload(link: "june://today")) == .needsApp)
        #expect(calls.all.isEmpty)
    }

    @Test func denySendsTheRevisionToo() async {
        let calls = Calls()
        let outcome = await runner(proposal(), calls: calls).run(.deny, payload: payload)
        #expect(outcome == .done)
        #expect(calls.all.first?.decision == .deny)
        #expect(calls.all.first?.revision == 3)
    }

    @Test func aConflictMeansItChanged() async {
        let calls = Calls()
        let conflict = JuneAPIError.server(status: 409, code: "conflict", message: "This changed")
        #expect(await runner(proposal(), failing: conflict, calls: calls).run(.approve, payload: payload) == .changed)
        #expect(await runner(proposal(), failing: conflict, calls: calls).run(.deny, payload: payload) == .changed)
    }

    @Test func anyOtherFailureIsReported() async {
        let calls = Calls()
        let offline = URLError(.notConnectedToInternet)
        #expect(await runner(proposal(), failing: offline, calls: calls).run(.deny, payload: payload) == .failed)
        // Approve can't even read the proposal.
        #expect(await runner(nil, calls: calls).run(.approve, payload: payload) == .failed)
    }

    @Test func runsAgainstTheSampleServer() async throws {
        // The sample server signs approvals (contract 0.10), so its proposals carry an intent and Approve opens the app
        // for them; prop_latte costs money as well. Nothing is sent for either.
        let api = MockJuneAPI()
        let free = PushPayload(proposalId: "prop_email", revision: 1, title: "Send the invoice reply")
        #expect(await PushActionRunner(api: api).run(.approve, payload: free) == .needsApp)
        #expect(try await api.proposal(id: "prop_email").status == .waiting)
        let costly = PushPayload(proposalId: "prop_latte", revision: 1, title: "Order a latte")
        #expect(await PushActionRunner(api: api).run(.approve, payload: costly) == .needsApp)
        #expect(try await api.proposal(id: "prop_latte").status == .waiting)
    }
}

/// Silent pushes: the app wakes and hands the notification to whoever registered.
@MainActor
@Suite(.serialized)
struct PushWakeTests {
    private final class Seen: @unchecked Sendable { var tasks: [Bool] = [] }

    @Test func aSilentPushReachesTheHandlerWithItsPayload() async {
        let seen = Seen()
        PushWake.handler = { info in
            seen.tasks.append((info["june"] as? [String: Any])?["tasks"] as? Bool ?? false)
            return .newData
        }
        defer { PushWake.handler = nil }
        _ = await PushWake.run(["aps": ["content-available": 1], "june": ["tasks": true]])
        _ = await PushWake.run(["aps": ["content-available": 1]])
        #expect(seen.tasks == [true, false])
    }

    @Test func withNoHandlerASilentPushDoesNothingAndSaysSo() async {
        PushWake.handler = nil
        let result = await PushWake.run(["aps": ["content-available": 1], "june": ["tasks": true]])
        #expect(result == .noData)
    }

    @Test func iosIsToldWhatTheHandlerReported() async {
        defer { PushWake.handler = nil }
        let delegate = PushAppDelegate()
        let info: [AnyHashable: Any] = ["aps": ["content-available": 1]]

        PushWake.handler = nil
        #expect(await delegate.application(.shared, didReceiveRemoteNotification: info) == .noData)
        PushWake.handler = { _ in .failed }
        #expect(await delegate.application(.shared, didReceiveRemoteNotification: info) == .failed)
        PushWake.handler = { _ in .newData }
        #expect(await delegate.application(.shared, didReceiveRemoteNotification: info) == .newData)
    }

    @Test func theAppAsksIosForSilentPushes() throws {
        let modes = try #require(Bundle.main.object(forInfoDictionaryKey: "UIBackgroundModes") as? [String])
        #expect(modes.contains("remote-notification"))
        #expect(modes.contains("audio"))   // still there
    }
}

/// The silent push that says the phone has tasks, as the server sends it.
@MainActor
@Suite(.serialized)
struct PhoneTasksWakeTests {
    @Test func onlyAPushSayingThereAreTasksIsWanted() {
        #expect(PhoneTasks.wants(["aps": ["content-available": 1], "june": ["tasks": true]]))
        #expect(!PhoneTasks.wants(["aps": ["content-available": 1]]))
        #expect(!PhoneTasks.wants(["june": ["tasks": false]]))
        #expect(!PhoneTasks.wants(["june": ["link": "june://today"]]))
    }

    @Test func iosIsToldHowTheWakeWent() {
        #expect(PhoneTasks.result(for: PhoneTaskOutcome(done: 2, failed: 0)) == .newData)
        #expect(PhoneTasks.result(for: PhoneTaskOutcome(done: 2, failed: 1)) == .failed)
        #expect(PhoneTasks.result(for: PhoneTaskOutcome(done: 0, failed: 0, skipped: 3)) == .noData)
        #expect(PhoneTasks.result(for: PhoneTaskOutcome()) == .noData)
    }

    @Test func aPushThatIsNotAboutTasksRunsNothing() async {
        #expect(await PhoneTasks.wake(["aps": ["content-available": 1]]) == .noData)
        #expect(await PhoneTasks.wake(["june": ["link": "june://today"]]) == .noData)
    }

    private static let tasksPush: [AnyHashable: Any] = ["aps": ["content-available": 1], "june": ["tasks": true]]

    @Test func aWakeThatFinishesAnswersFromTheOutcome() async {
        #expect(await PhoneTasks.wake(Self.tasksPush, work: { _ in PhoneTaskOutcome(done: 1) }) == .newData)
        #expect(await PhoneTasks.wake(Self.tasksPush, work: { _ in PhoneTaskOutcome(done: 1, failed: 1) }) == .failed)
        #expect(await PhoneTasks.wake(Self.tasksPush, work: { _ in PhoneTaskOutcome() }) == .noData)
    }

    @Test func aWakeAnswersOnTimeWhenTheNetworkDoesNot() async {
        // The work waits far longer than the budget (a request that never returns): iOS still gets its answer.
        let started = ContinuousClock.now
        let result = await PhoneTasks.wake(Self.tasksPush, budget: .milliseconds(150), work: { _ in
            try? await Task.sleep(for: .seconds(20))
            return PhoneTaskOutcome(done: 1)
        })
        #expect(result == .failed)
        #expect(ContinuousClock.now - started < .seconds(5))
    }

    @Test func noNewTaskStartsInTheLastSecondsOfTheBudget() async {
        final class Box: @unchecked Sendable { var deadline: Date? }
        let box = Box()
        let before = Date()
        _ = await PhoneTasks.wake(Self.tasksPush, budget: .seconds(25), work: { deadline in box.deadline = deadline; return PhoneTaskOutcome() })
        let stop = try? #require(box.deadline)
        // About 20 seconds out: the 25-second budget less the 5 seconds kept back.
        let wait = (stop ?? before).timeIntervalSince(before)
        #expect(wait > 19 && wait < 21)
    }

    @Test func theFirstOfTwoReturnsAndTheLateOneIsIgnored() async {
        #expect(await First.of({ 7 }, orNilAfter: .seconds(5)) == 7)
        let slow: Int? = await First.of({ try? await Task.sleep(for: .seconds(10)); return 1 }, orNilAfter: .milliseconds(50))
        #expect(slow == nil)
    }
}
