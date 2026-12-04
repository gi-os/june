import Foundation
import Testing
@testable import June

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
}

struct GateDecodingTests {
    @Test func readsAPausedGate() throws {
        let gate = try decode(Gate.self, """
        { "paused": true, "since": "2026-12-03T09:00:00-05:00", "why": "Checking a bill", "by": "iPhone",
          "spent_today": { "amount": "12.50", "currency": "USD" },
          "caps": { "per_day": { "amount": "100.00", "currency": "USD" } },
          "signed_only": false, "unsigned_approvers": 2, "log": { "entries": 1042, "head": "abc" } }
        """)
        #expect(gate.paused && gate.by == "iPhone" && gate.why == "Checking a bill")
        #expect(gate.spentToday?.formatted == "$12.50" && gate.caps?.perDay?.formatted == "$100.00")
        #expect(gate.caps?.perPurchase == nil && gate.unsignedApprovers == 2 && gate.log?.entries == 1042)
        #expect(!gate.hasProblem)
    }

    @Test func aProblemStopsResuming() throws {
        let gate = try decode(Gate.self, #"{ "paused": true, "by": "June", "problem": "The log can't be written" }"#)
        #expect(gate.hasProblem && gate.problem == "The log can't be written")
    }

    @Test func aBareGateIsFine() throws {
        let gate = try decode(Gate.self, #"{ "paused": false }"#)
        #expect(!gate.paused && gate.spentToday == nil && gate.unsignedApprovers == nil)
    }

    @Test func readsAutonomyAndKeepsGroupsItDoesNotKnow() throws {
        let autonomy = try decode(Autonomy.self, """
        { "groups": [
            { "id": "reminders", "label": "Reminders", "detail": "Add and complete reminders", "choice": "allow", "stays_home": true },
            { "id": "sending", "label": "Send as you", "choice": "ask", "floor": "ask" },
            { "id": "brand_new", "label": "Something new", "choice": "later" } ],
          "money": { "per_day": { "amount": "100.00", "currency": "USD" }, "saved_card": false },
          "signed_only": true, "send_mail": false }
        """)
        #expect(autonomy.groups.map(\.id) == ["reminders", "sending", "brand_new"])
        #expect(autonomy.groups[0].choice == .allow && autonomy.groups[0].staysHome == true)
        #expect(autonomy.groups[2].choice == .ask)          // a choice it doesn't know reads as Ask me
        #expect(autonomy.signedOnly == true && autonomy.sendMail == false)
    }

    @Test func readsADeviceList() throws {
        let list = try decode(TolerantList<Device>.self, """
        [ { "id": "dev_a", "name": "iPhone", "scope": "app", "paired_at": "2026-10-01T10:00:00Z", "signs": true,
            "can_approve": true, "this_device": true, "client": "ios" },
          { "id": "dev_b", "name": "Claude", "scope": "mcp", "via": "sign_in", "returns_to": "https://claude.ai",
            "access": { "read": "some", "kinds": ["person", "project"], "write": true } },
          { "nope": 1 } ]
        """).elements
        #expect(list.map(\.id) == ["dev_a", "dev_b"])
        #expect(list[0].thisDevice == true && list[0].pairedAt != nil)
        #expect(list[1].access?.kinds == ["person", "project"] && list[1].returnsTo == "https://claude.ai")
    }
}

struct AutonomyChoiceTests {
    @Test func labelsAreTheContractsWords() {
        #expect(AutonomyChoice.allow.label == "Just do it" && AutonomyChoice.ask.label == "Ask me" && AutonomyChoice.deny.label == "Never")
    }

    @Test func looserAndStricter() {
        #expect(AutonomyChoice.deny < .ask && AutonomyChoice.ask < .allow)
    }

    @Test func aFloorHidesWhatIsLooser() {
        let free = AutonomyGroup(id: "a", label: "A", choice: .ask)
        let floored = AutonomyGroup(id: "b", label: "B", choice: .ask, floor: .ask)
        #expect(free.choices == [.deny, .ask, .allow])
        #expect(floored.choices == [.deny, .ask])
    }

    @Test func patchesSendOnlyWhatChanges() throws {
        let data = try JuneCoding.makeEncoder().encode(AutonomyPatch(groups: [.init(id: "reminders", choice: .deny)], signedOnly: true))
        let json = try #require(String(data: data, encoding: .utf8))
        #expect(json.contains("\"signed_only\":true") && json.contains("\"choice\":\"deny\""))
        #expect(!json.contains("send_mail"))
    }
}

@MainActor
struct AddressAppliedTests {
    @Test func theGateWaitsUntilTheTypedAddressIsTheOneInUse() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.useSampleData = false
        app.serverURL = "https://home.example.com"
        app.applyServerAddress()
        #expect(app.addressIsApplied)
        app.serverURL = "https://studio.example.com"                  // typed over, not applied
        #expect(!app.addressIsApplied)
        app.applyServerAddress()
        #expect(app.addressIsApplied)
    }

    @Test func sampleDataHasNoAddressToWaitFor() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.useSampleData = true
        app.serverURL = "https://anything.example.com"
        #expect(app.addressIsApplied)
    }
}

struct AutonomySwitchTests {
    private func autonomy(signed: Bool?, mail: Bool?) -> Autonomy { Autonomy(groups: [], money: nil, signedOnly: signed, sendMail: mail) }

    @Test func aSwitchTheServerDoesNotHaveIsNotShown() {
        let older = autonomy(signed: false, mail: nil)             // a 0.10 server: no mail switch
        #expect(older.sendMail == nil && AutonomyText.hasSwitches(older))
        #expect(AutonomyText.switchesFooter(older) == "")
        #expect(!AutonomyText.hasSwitches(autonomy(signed: nil, mail: nil)))
    }

    @Test func aMailSwitchThatIsOffOrOnIsShownWithItsWords() {
        for mail in [false, true] {
            let value = autonomy(signed: false, mail: mail)
            #expect(AutonomyText.switchesFooter(value).hasPrefix("While sending mail is off"))
        }
    }
}

struct GateTextTests {
    private let now = Date(timeIntervalSince1970: 1_796_300_000)

    @Test func pausedLines() {
        var gate = Gate(paused: true, since: now.addingTimeInterval(-300), why: "Checking a bill", by: "iPhone")
        #expect(GateText.pausedLine(gate, now: now) == "Paused from iPhone, 5 minutes ago. Checking a bill")
        gate.by = "June"; gate.why = nil
        #expect(GateText.pausedLine(gate, now: now) == "June paused herself, 5 minutes ago")
        gate.by = "server"; gate.since = nil
        #expect(GateText.pausedLine(gate, now: now) == "Paused from the server")
        #expect(GateText.pausedLine(Gate(paused: true), now: now) == nil)
    }

    @Test func unsignedApprovers() {
        #expect(GateText.unsignedLine(1, biometry: .faceID) == "1 device can approve without Face ID. Update June on it.")
        #expect(GateText.unsignedLine(3, biometry: .touchID) == "3 devices can approve without Touch ID. Update June on them.")
    }

    @Test func limitRowsSkipWhatTheServerLeftOut() {
        #expect(GateText.limitRows(Gate(paused: false)).isEmpty)
        let rows = GateText.limitRows(Gate(paused: false, spentToday: Money(amount: "12.50"),
                                           caps: .init(perDay: Money(amount: "100.00")), signedOnly: true), biometry: .faceID)
        #expect(rows.map(\.label) == ["Spent today", "Daily limit", "Approve only with Face ID"])
        #expect(rows.last?.value == "On")
    }

    @Test func deviceWords() {
        let phone = Device(id: "dev_a", name: "iPhone", scope: "app", signs: true, canApprove: true, thisDevice: true, client: "ios")
        #expect(DeviceText.kind(phone) == "Phone or tablet" && DeviceText.warning(phone) == nil && DeviceText.seen(phone) == nil)
        let claude = Device(id: "dev_b", name: "Claude", scope: "mcp", via: "sign_in", returnsTo: "https://claude.ai",
                            access: .init(read: "some", kinds: ["person", "project"], write: true))
        #expect(DeviceText.kind(claude) == "Connected app, signed in from claude.ai")
        #expect(DeviceText.access(claude) == "Reads person, project pages. Can add facts.")
        #expect(DeviceText.access(Device(id: "x", scope: "mcp", access: .init(read: "none", write: false))) == "Reads nothing.")
        let waiting = Device(id: "dev_c", name: "iPad", scope: "app", signs: true, canApprove: false)
        #expect(DeviceText.warning(waiting) == "Waiting to be allowed on another device")
        let unsigned = Device(id: "dev_d", name: "Old phone", scope: "app", signs: false, canApprove: true)
        #expect(DeviceText.warning(unsigned, biometry: .touchID) == "Approves without Touch ID")
        #expect(DeviceText.kind(Device(id: "dev_e", scope: "read", client: "web")) == "Web browser, view only")
        #expect(DeviceText.name(Device(id: "dev_f")) == "Device")
        #expect(DeviceText.spoken(phone).hasPrefix("iPhone, this phone. Phone or tablet"))
    }
}

/// The sample server stands in for a 0.10 server: pausing is at once, resuming and looser settings wait on a signed approval.
@Suite(.serialized) @MainActor
struct GateStoreTests {
    private func makeStore() -> (store: GateStore, api: MockJuneAPI, proposals: Box) {
        MockGateState.shared.reset()
        let api = MockJuneAPI()
        let box = Box()
        let store = GateStore(api: api)
        store.onProposal = { box.seen.append($0) }
        return (store, api, box)
    }

    final class Box { var seen: [Proposal] = [] }

    @Test func loadsEverythingAndHidesNothing() async {
        let (store, _, _) = makeStore()
        await store.load()
        #expect(store.available == true)
        #expect(store.gate?.paused == false)
        #expect(store.devices.count == 4)
        #expect(store.autonomy?.groups.count == 16)
    }

    @Test func anotherServerIsAskedAgainAfterAReset() async {
        let (store, _, _) = makeStore()
        await store.load()
        store.reset()                                                   // a new connection forgets what it knew
        #expect(store.available == nil && store.devicesAvailable == nil)
        await store.load()                                              // what JuneApp does right after the reset
        #expect(store.available == true && store.devicesAvailable == true && !store.devices.isEmpty)
    }

    @Test func pausingIsAtOnce() async {
        let (store, _, _) = makeStore()
        await store.load()
        await store.pause()
        #expect(store.gate?.paused == true && store.gate?.by == "iPhone")
        #expect(store.gate?.since != nil)
    }

    @Test func resumingWaitsForASignedApproval() async throws {
        let (store, api, seen) = makeStore()
        await store.load()
        await store.pause()
        await store.resume()
        #expect(store.gate?.paused == true)                       // still paused: nothing was approved yet
        let proposal = try #require(seen.seen.first)
        #expect(proposal.intent?.kind == "policy.change" && proposal.tier == .auth)
        // Asking again hands back the same proposal, not a second one.
        await store.resume()
        #expect(seen.seen.last?.id == proposal.id)
        // Approving it lets June act again.
        _ = try await api.decideProposal(id: proposal.id, decision: .approve, revision: proposal.revision)
        await store.refreshAfterApproval()
        #expect(store.gate?.paused == false)
    }

    @Test func aStricterChoiceAppliesAtOnce() async throws {
        let (store, _, seen) = makeStore()
        await store.load()
        let reminders = try #require(store.autonomy?.groups.first { $0.id == "reminders" })
        #expect(reminders.choice == .allow)
        await store.setChoice(.ask, for: reminders)
        #expect(store.autonomy?.groups.first { $0.id == "reminders" }?.choice == .ask)
        #expect(seen.seen.isEmpty)
    }

    @Test func aLooserChoiceWaitsOnAProposalAndKeepsTheOldChoiceShown() async throws {
        let (store, api, seen) = makeStore()
        await store.load()
        let calendar = try #require(store.autonomy?.groups.first { $0.id == "calendar" })
        #expect(calendar.choice == .ask)
        await store.setChoice(.allow, for: calendar)
        #expect(store.autonomy?.groups.first { $0.id == "calendar" }?.choice == .ask)    // not yet
        let proposal = try #require(seen.seen.first)
        #expect(proposal.intent?.kind == "policy.change" && proposal.tier == .auth)
        #expect(proposal.details.contains { $0.label == "Calendar" && $0.value == "Just do it" })
        _ = try await api.decideProposal(id: proposal.id, decision: .approve, revision: proposal.revision)
        await store.refreshAfterApproval()
        #expect(store.autonomy?.groups.first { $0.id == "calendar" }?.choice == .allow)
    }

    @Test func whilePausedOrdinaryApprovalsAreRefusedButResumingAndDenyingWork() async throws {
        let (store, api, seen) = makeStore()
        await store.load()
        await store.pause()
        // An ordinary proposal can't be approved now, and stays waiting.
        let ordinary = try #require(try await api.proposals(status: .waiting).first { !$0.id.hasPrefix("prop_policy_") })
        await #expect(throws: JuneAPIError.self) { _ = try await api.decideProposal(id: ordinary.id, decision: .approve, revision: ordinary.revision) }
        #expect(try await api.proposal(id: ordinary.id).status == .waiting)
        // The paused message the proposal sheet shows is the one it already has.
        let message = ProposalCheck.message(code: "paused", serverText: "", hasKeys: true)
        #expect(message == "June is paused. Nothing can be approved until she resumes.")
        // Resuming still works.
        await store.resume()
        let proposal = try #require(seen.seen.first)
        _ = try await api.decideProposal(id: proposal.id, decision: .approve, revision: proposal.revision)
        await store.refreshAfterApproval()
        #expect(store.gate?.paused == false)
    }

    @Test func thePauseIsLookedAtBeforeTheRevisionAndTheSignature() async throws {
        let (store, api, _) = makeStore()
        await store.load()
        let ordinary = try #require(try await api.proposals(status: .waiting).first {
            !$0.id.hasPrefix("prop_policy_") && $0.intent != nil
        })
        await store.pause()
        // Even with a wrong revision (and no signature), a paused gate answers `paused` first. The signature is checked
        // after, so a refusal while paused never uses up its one-time nonce.
        let request = ProposalDecisionRequest(decision: .approve, revision: (ordinary.revision ?? 1) + 7)
        var code: String?
        do { _ = try await api.decideProposal(id: ordinary.id, request: request) } catch JuneAPIError.server(_, let answered, _) { code = answered }
        #expect(code == "paused")
        // Denying still works while paused (the resume proposal is this test's own, so nothing shared is used up).
        await store.resume()
        let resume = try await api.resumeGate().proposal
        let denied = try await api.decideProposal(id: try #require(resume).id, request: ProposalDecisionRequest(decision: .deny, revision: resume?.revision))
        #expect(denied.status == .denied)
    }

    @Test func aDeniedProposalChangesNothing() async throws {
        let (store, api, seen) = makeStore()
        await store.load()
        let calendar = try #require(store.autonomy?.groups.first { $0.id == "calendar" })
        await store.setChoice(.allow, for: calendar)
        let proposal = try #require(seen.seen.first)
        _ = try await api.decideProposal(id: proposal.id, decision: .deny, revision: proposal.revision)
        await store.refreshAfterApproval()
        #expect(store.autonomy?.groups.first { $0.id == "calendar" }?.choice == .ask)
    }

    @Test func aGroupWithAFloorRefusesAndSaysSo() async throws {
        let (store, _, seen) = makeStore()
        await store.load()
        let money = try #require(store.autonomy?.groups.first { $0.id == "money" })
        #expect(!money.choices.contains(.allow))
        await store.setChoice(.allow, for: money)            // not offered, but a stale screen could still send it
        #expect(store.errorMessage == "That group always asks")
        #expect(store.autonomy?.groups.first { $0.id == "money" }?.choice == .ask)
        #expect(seen.seen.isEmpty)
    }

    @Test func switchesFollowTheSameRule() async throws {
        let (store, api, seen) = makeStore()
        await store.load()
        await store.setSignedOnly(true)                       // stricter: at once
        #expect(store.autonomy?.signedOnly == true && store.gate?.signedOnly == true && seen.seen.isEmpty)
        await store.setSendMail(true)                         // looser: waits
        #expect(store.autonomy?.sendMail == false)
        let proposal = try #require(seen.seen.first)
        _ = try await api.decideProposal(id: proposal.id, decision: .approve, revision: proposal.revision)
        await store.refreshAfterApproval()
        #expect(store.autonomy?.sendMail == true)
        await store.setSignedOnly(false)                      // looser again
        #expect(store.autonomy?.signedOnly == true)
        #expect(seen.seen.count == 2)
    }

    @Test func unpairingAnotherDeviceTakesItOutOfTheList() async throws {
        let (store, _, _) = makeStore()
        await store.load()
        let claude = try #require(store.devices.first { $0.id == "dev_claude" })
        await store.unpair(claude)
        #expect(!store.devices.contains { $0.id == "dev_claude" } && store.devices.count == 3)
    }

    @Test func thisPhoneIsNotUnpairedFromTheList() async throws {
        let (store, _, _) = makeStore()
        await store.load()
        let me = try #require(store.devices.first { $0.thisDevice == true })
        #expect(!GateStore.canUnpair(me))
        await store.unpair(me)
        #expect(store.devices.contains { $0.id == me.id })
    }

    @Test func aDeviceThatIsAlreadyGoneJustLeavesTheList() async throws {
        let (store, _, _) = makeStore()
        await store.load()
        let ghost = Device(id: "dev_gone", name: "Gone", scope: "app")
        await store.unpair(ghost)
        #expect(store.errorMessage != nil)
        #expect(store.devices.count == 4)
    }

    @Test func anExpiredResumeRequestIsNotOfferedAgain() async throws {
        let (store, api, _) = makeStore()
        await store.load()
        await store.pause()
        let first = MockGateState.shared.resumeProposal()
        #expect(MockGateState.shared.resumeProposal().id == first.id)                 // the same one while it is good
        let later = MockGateState.shared.resumeProposal(now: .now.addingTimeInterval(2 * 3600))
        #expect(later.id != first.id && later.status == .waiting)
        #expect(MockState.shared.proposal(first.id)?.status == .expired)
        _ = try await api.decideProposal(id: later.id, decision: .approve, revision: later.revision)
        await store.refreshAfterApproval()
        #expect(store.gate?.paused == false)
    }

    @Test func resetForgetsEverything() async {
        let (store, _, _) = makeStore()
        await store.load()
        store.reset()
        #expect(store.gate == nil && store.devices.isEmpty && store.autonomy == nil && store.available == nil)
    }
}

/// What goes over the wire, and an older server that has no gate.
@Suite(.serialized)
struct GateWireTests {
    private func api(_ host: String) throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [GateStubProtocol.self]
        return try HTTPJuneAPI(serverAddress: "https://\(host)", token: "sample", session: URLSession(configuration: config))
    }

    @Test func theRoutesAndBodies() async throws {
        let host = "gate-routes.example.com"
        let client = try api(host)
        GateStubProtocol.answer(host: host, status: 200, body: #"{"paused":true,"by":"iPhone"}"#)
        let paused = try await client.pauseGate(why: "Checking a bill")
        #expect(paused.paused)
        var seen = try #require(GateStubProtocol.seen(host: host))
        #expect(seen.method == "POST" && seen.path == "/v1/gate/pause")
        #expect(String(data: seen.body ?? Data(), encoding: .utf8) == #"{"why":"Checking a bill"}"#)

        GateStubProtocol.answer(host: host, status: 200, body: #"{"gate":{"paused":true},"proposal":null}"#)
        let resumed = try await client.resumeGate()
        #expect(resumed.gate.paused && resumed.proposal == nil)
        seen = try #require(GateStubProtocol.seen(host: host))
        #expect(seen.method == "POST" && seen.path == "/v1/gate/resume" && String(data: seen.body ?? Data(), encoding: .utf8) == "{}")

        GateStubProtocol.answer(host: host, status: 204)
        try await client.unpairDevice(id: "dev_abc123")
        seen = try #require(GateStubProtocol.seen(host: host))
        #expect(seen.method == "DELETE" && seen.path == "/v1/devices/dev_abc123" && seen.authorization == "Bearer sample")

        GateStubProtocol.answer(host: host, status: 200, body: #"{"autonomy":{"groups":[]},"proposal":null}"#)
        _ = try await client.patchAutonomy(AutonomyPatch(groups: [.init(id: "calendar", choice: .allow)]))
        seen = try #require(GateStubProtocol.seen(host: host))
        #expect(seen.method == "PATCH" && seen.path == "/v1/settings/autonomy")
        #expect(String(data: seen.body ?? Data(), encoding: .utf8) == #"{"groups":[{"choice":"allow","id":"calendar"}]}"#
                || String(data: seen.body ?? Data(), encoding: .utf8) == #"{"groups":[{"id":"calendar","choice":"allow"}]}"#)
    }

    @Test func anIdThatIsNotAnIdNeverGoesIntoAPath() async throws {
        let client = try api("gate-ids.example.com")
        await #expect(throws: JuneAPIError.self) { try await client.unpairDevice(id: "../pair") }
        await #expect(throws: JuneAPIError.self) { try await client.unpairDevice(id: "") }
    }

    @MainActor @Test func anOlderServerHasNoGateAndTheScreensHide() async throws {
        let host = "gate-older.example.com"
        let client = try api(host)
        GateStubProtocol.answer(host: host, status: 404, body: #"{"error":{"code":"not_found","message":"Not found"}}"#)
        let store = GateStore(api: client)
        await store.load()
        #expect(store.available == false)
        #expect(store.gate == nil && store.errorMessage == nil)
    }

    @MainActor @Test func aServerWithDevicesAndNoGateStillShowsDevices() async throws {
        let host = "gate-devices-only.example.com"
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [GatePathStubProtocol.self]
        let client = try HTTPJuneAPI(serverAddress: "https://\(host)", token: "t", session: URLSession(configuration: config))
        GatePathStubProtocol.answer(host: host, path: "/v1/gate", status: 404, body: #"{"error":{"code":"not_found","message":"Not found"}}"#)
        GatePathStubProtocol.answer(host: host, path: "/v1/devices", status: 200, body: #"[{"id":"dev_a","name":"iPhone","this_device":true},{"id":"dev_b","name":"Browser"}]"#)
        GatePathStubProtocol.answer(host: host, path: "/v1/settings/autonomy", status: 404, body: "{}")
        let store = GateStore(api: client)
        await store.load()
        #expect(store.available == false && store.devicesAvailable == true && store.devices.map(\.id) == ["dev_a", "dev_b"])
        #expect(store.gate == nil && store.errorMessage == nil)
    }

    @MainActor @Test func aServerWithNeitherHidesBoth() async throws {
        let host = "gate-neither.example.com"
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [GatePathStubProtocol.self]
        let client = try HTTPJuneAPI(serverAddress: "https://\(host)", token: "t", session: URLSession(configuration: config))
        GatePathStubProtocol.answer(host: host, path: "/v1/gate", status: 404, body: "{}")
        GatePathStubProtocol.answer(host: host, path: "/v1/devices", status: 404, body: "{}")
        GatePathStubProtocol.answer(host: host, path: "/v1/settings/autonomy", status: 404, body: "{}")
        let store = GateStore(api: client)
        await store.load()
        #expect(store.available == false && store.devicesAvailable == false && store.autonomyAvailable == false && store.errorMessage == nil)
    }

    // MARK: A 0.7.0 server: autonomy answers, the gate does not

    private static let notFound = #"{"error":{"code":"not_found","message":"Not found"}}"#
    private static let autonomyBody = """
    { "groups": [ { "id": "reminders", "label": "Reminders", "choice": "ask" } ],
      "money": { "per_day": { "amount": "100.00", "currency": "USD" } }, "signed_only": true, "send_mail": false }
    """

    private func pathClient(_ host: String, _ routes: [String: (Int, String)]) throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [GatePathStubProtocol.self]
        for (path, answer) in routes { GatePathStubProtocol.answer(host: host, path: "/v1/" + path, status: answer.0, body: answer.1) }
        return try HTTPJuneAPI(serverAddress: "https://\(host)", token: "t", session: URLSession(configuration: config))
    }

    @MainActor @Test func autonomyLoadsOnItsOwnWhenThereIsNoGate() async throws {
        let client = try pathClient("gate-autonomy-only.example.com", [
            "gate": (404, Self.notFound), "devices": (404, Self.notFound), "settings/autonomy": (200, Self.autonomyBody)])
        let store = GateStore(api: client)
        await store.load()
        #expect(store.available == false && store.devicesAvailable == false && store.autonomyAvailable == true)
        #expect(store.autonomy?.groups.map(\.id) == ["reminders"] && store.autonomy?.signedOnly == true)
        #expect(store.gate == nil && store.errorMessage == nil)
    }

    @MainActor @Test func aServerWithAGateAndNoAutonomyLeavesAutonomyOut() async throws {
        let client = try pathClient("gate-no-autonomy.example.com", [
            "gate": (200, #"{ "paused": false }"#), "devices": (200, "[]"), "settings/autonomy": (404, Self.notFound)])
        let store = GateStore(api: client)
        await store.load()
        #expect(store.available == true && store.autonomyAvailable == false && store.autonomy == nil && store.errorMessage == nil)
    }

    @MainActor @Test func aSettingChangedWithNoGateStillRefreshesAfterApproval() async throws {
        let host = "gate-autonomy-refresh.example.com"
        let client = try pathClient(host, [
            "gate": (404, Self.notFound), "devices": (404, Self.notFound), "settings/autonomy": (200, Self.autonomyBody)])
        let store = GateStore(api: client)
        await store.load()
        GatePathStubProtocol.answer(host: host, path: "/v1/settings/autonomy", status: 200,
                                    body: Self.autonomyBody.replacingOccurrences(of: #""choice": "ask""#, with: #""choice": "allow""#))
        await store.refreshAfterApproval()
        #expect(store.autonomy?.groups.first?.choice == .allow)
    }

    @MainActor @Test func aGateWithoutPauseOrResumeLeavesThoseOutAndShowsNoError() async throws {
        let client = try pathClient("gate-no-pause.example.com", [
            "gate": (200, #"{ "paused": false }"#), "devices": (200, "[]"), "settings/autonomy": (200, Self.autonomyBody),
            "gate/pause": (404, Self.notFound), "gate/resume": (404, Self.notFound)])
        let store = GateStore(api: client)
        await store.load()
        #expect(store.canPause == nil)
        await store.pause()
        #expect(store.canPause == false && store.errorMessage == nil)
        await store.resume()
        #expect(store.canPause == false && store.errorMessage == nil)
        store.reset()
        #expect(store.canPause == nil)
    }

    @Test func settingsOffersWhatTheServerAnswers() {
        // The gate answers: one row, and the gate screen holds devices and autonomy.
        #expect(GateRows.settings(gateAvailable: true, devicesAvailable: true, autonomyAvailable: true) == [.gate])
        #expect(GateRows.settings(gateAvailable: nil, devicesAvailable: nil, autonomyAvailable: nil) == [.gate])
        // No gate, autonomy answers: a way in to it.
        #expect(GateRows.settings(gateAvailable: false, devicesAvailable: false, autonomyAvailable: true) == [.autonomy])
        #expect(GateRows.settings(gateAvailable: false, devicesAvailable: true, autonomyAvailable: true) == [.devices, .autonomy])
        #expect(GateRows.settings(gateAvailable: false, devicesAvailable: true, autonomyAvailable: false) == [.devices])
        // Neither answers: nothing.
        #expect(GateRows.settings(gateAvailable: false, devicesAvailable: false, autonomyAvailable: false).isEmpty)
        #expect(GateRows.footer(for: [.autonomy]) == "Choose what June may do on her own.")
        #expect(GateRows.footer(for: [.devices, .autonomy]) == "See your devices, and choose what June may do on her own.")
    }

    @MainActor @Test func aWrongScopeSaysToPairAgain() async throws {
        let host = "gate-scope.example.com"
        let client = try api(host)
        GateStubProtocol.answer(host: host, status: 403, body: #"{"error":{"code":"wrong_scope","message":"No"}}"#)
        let store = GateStore(api: client)
        await store.pause()
        #expect(store.errorMessage == "This phone's pairing cannot change that. Pair it again in Settings.")
    }
}

private final class GateStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var method: String; var path: String; var body: Data?; var authorization: String? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]
    nonisolated(unsafe) private static var requests: [String: Seen] = [:]

    static func answer(host: String, status: Int, body: String = "") { lock.withLock { answers[host] = (status, Data(body.utf8)) } }
    static func seen(host: String) -> Seen? { lock.withLock { requests[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        var body = request.httpBody
        if body == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            body = data
        }
        let seen = Seen(method: request.httpMethod ?? "", path: url.path, body: body,
                        authorization: request.value(forHTTPHeaderField: "Authorization"))
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            Self.requests[host] = seen
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

/// Answers by host and path, so one server can have one route and not another.
private final class GatePathStubProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]

    static func answer(host: String, path: String, status: Int, body: String) { lock.withLock { answers[host + path] = (status, Data(body.utf8)) } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        let (status, data) = Self.lock.withLock { Self.answers[host + url.path] ?? (500, Data()) }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

/// `june://gate` and `june://settings/autonomy`.
@Suite(.serialized) @MainActor
struct GateLinkTests {
    private func parse(_ text: String, from origin: DeepLink.Origin = .outside) -> DeepLink? {
        URL(string: text).flatMap { DeepLink.parse($0, from: origin) }
    }

    @Test func theTwoLinksAreKnownAndNothingAroundThemIs() {
        #expect(parse("june://settings/autonomy") == .autonomySettings)
        #expect(parse("june://settings/autonomy", from: .server) == .autonomySettings)
        #expect(parse("june://gate") == .gate)
        #expect(parse("june://settings/notifications") == .notificationSettings)
        for text in ["june://settings/autonomy/x", "june://settings/autonomy?x=1", "june://gate/pause", "june://gate?x=1",
                     "june://settings/other", "june://settings", "june://gate#x", "june://settings/autonomy#x"] {
            #expect(parse(text) == nil, "\(text) should be dropped")
        }
        #expect(parse("june://gate")?.asksFirst == false)
    }

    @Test func followingTheLinksSetsTheRouteAndClosesSettings() {
        let app = AppStore(defaults: UserDefaults(suiteName: "GateLinkTests-\(UUID().uuidString)")!)
        app.showWelcome = false
        app.showSettings = true
        app.open(URL(string: "june://settings/autonomy")!)
        #expect(app.gateRoute == .autonomy && !app.showSettings)
        app.gateRoute = nil
        app.open(URL(string: "june://gate")!)
        #expect(app.gateRoute == .gate)
    }

    @Test func theSheetShowsWhatTheServerHas() {
        // june://gate: the gate when there is one, Autonomy when there is none, nothing when there is neither.
        #expect(GateRoute.gate.screen(gateAvailable: true, autonomyAvailable: true) == .gate)
        #expect(GateRoute.gate.screen(gateAvailable: false, autonomyAvailable: true) == .autonomy)
        #expect(GateRoute.gate.screen(gateAvailable: false, autonomyAvailable: false) == .nothing)
        #expect(GateRoute.gate.screen(gateAvailable: nil, autonomyAvailable: nil) == .loading)
        #expect(GateRoute.gate.screen(gateAvailable: false, autonomyAvailable: nil) == .loading)
        // june://settings/autonomy: Autonomy whenever the server answers it, gate or no gate.
        #expect(GateRoute.autonomy.screen(gateAvailable: false, autonomyAvailable: true) == .autonomy)
        #expect(GateRoute.autonomy.screen(gateAvailable: true, autonomyAvailable: true) == .autonomy)
        #expect(GateRoute.autonomy.screen(gateAvailable: true, autonomyAvailable: false) == .nothing)
        #expect(GateRoute.autonomy.screen(gateAvailable: nil, autonomyAvailable: nil) == .loading)
    }
}

/// A link that arrives behind another sheet is kept, not dropped: the sheet on top asks `AppStore` which route is set.
@Suite(.serialized) @MainActor
struct LinkBehindSheetTests {
    @Test func aLinkWaitsWhileSetupOrAnotherSheetIsUp() {
        let app = AppStore(defaults: UserDefaults(suiteName: "LinkBehindSheetTests-\(UUID().uuidString)")!)
        app.showWelcome = false
        app.setupDismissed = false          // Setup is showing
        app.open(URL(string: "june://settings/autonomy")!)
        #expect(app.gateRoute == .autonomy)
        app.setupDismissed = true           // Setup closes: the route is still there for the next sheet
        #expect(app.gateRoute == .autonomy)
        // A sheet that was already up (Activity) is closed by the link, and the route is the one that shows.
        app.activityRoute = true
        app.open(URL(string: "june://gate")!)
        #expect(app.gateRoute == .gate && !app.activityRoute)
    }
}
