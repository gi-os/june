import Foundation

/// Sample gate, devices and autonomy (contract 0.10). Acts like a 0.10 server: pausing is at once, resuming and any
/// looser setting come back as a `policy.change` proposal that takes effect when it is approved.
final class MockGateState: @unchecked Sendable {
    static let shared = MockGateState()
    private let lock = NSLock()
    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    private var gate = MockGateState.seedGate()
    private var autonomy = MockGateState.seedAutonomy()
    private var devices = MockGateState.seedDevices()
    private var pending: [String: Pending] = [:]
    private var counter = 0

    /// What a waiting `policy.change` proposal does once approved.
    private enum Pending {
        case resume
        case settings(AutonomyPatch)
    }

    /// Puts everything back as seeded (tests start from it).
    func reset() {
        locked {
            // The counter keeps going: a proposal id is never used twice, since the sample's proposal list is shared and
            // keeps the old (decided) one under the same id.
            gate = Self.seedGate(); autonomy = Self.seedAutonomy(); devices = Self.seedDevices(); pending = [:]
        }
    }

    // MARK: Seeds

    private static func seedGate() -> Gate {
        Gate(paused: false, spentToday: Money(amount: "12.50"),
             caps: .init(perDay: Money(amount: "100.00"), perPurchase: Money(amount: "40.00"), justDoIt: Money(amount: "20.00")),
             signedOnly: false, unsignedApprovers: 1, log: .init(entries: 1042, head: "9f2c61d0"))
    }

    private static func seedAutonomy() -> Autonomy {
        func g(_ id: String, _ label: String, _ detail: String?, _ choice: AutonomyChoice, floor: AutonomyChoice? = nil,
               home: Bool = false) -> AutonomyGroup {
            AutonomyGroup(id: id, label: label, detail: detail, choice: choice, floor: floor, kinds: nil, staysHome: home ? true : nil)
        }
        return Autonomy(groups: [
            g("memory", "Remember things", "Add to her memory and skills", .allow),
            g("files", "Change her own files", nil, .allow),
            g("browsing", "Browse and click", "Open pages and look things up", .allow),
            g("reminders", "Reminders", "Add and complete reminders", .allow, home: true),
            g("mail_filing", "File and label mail", nil, .ask, home: true),
            g("drafts", "Save drafts to your mail", nil, .allow, home: true),
            g("calendar", "Calendar", "Add and change events", .ask),
            g("apps", "Make and change her apps", nil, .ask),
            g("jobs", "Plan work for later", nil, .ask),
            g("connectors", "Use connected services", nil, .ask),
            g("forms", "Type and submit on sites", nil, .ask),
            g("commands", "Run commands", nil, .ask, floor: .ask),
            g("sending", "Send as you", "Mail and messages in your name", .ask, floor: .ask),
            g("money", "Spend money", nil, .ask, floor: .ask),
            g("signins", "Sign in to sites", nil, .ask, floor: .ask),
            g("trust", "New connectors, skills and apps", nil, .ask, floor: .ask),
        ], money: .init(perDay: Money(amount: "100.00"), perPurchase: Money(amount: "40.00"), justDoIt: Money(amount: "20.00"),
                        savedCard: false),
                        signedOnly: false, sendMail: false)
    }

    private static func seedDevices() -> [Device] {
        let now = Date.now
        func ago(_ days: Double) -> Date { now.addingTimeInterval(-days * 86_400) }
        return [
            Device(id: "dev_sample", name: "iPhone", scope: "app", pairedAt: ago(40), lastSeenAt: now, signs: true,
                   canApprove: true, thisDevice: true, client: "ios"),
            Device(id: "dev_ipad", name: "iPad", scope: "app", pairedAt: ago(30), lastSeenAt: ago(3), signs: true,
                   canApprove: true, client: "ios"),
            Device(id: "dev_claude", name: "Claude", scope: "mcp", pairedAt: ago(12), lastSeenAt: ago(2), via: "sign_in",
                   returnsTo: "https://claude.ai", access: .init(read: "some", kinds: ["person", "project"], write: true)),
            Device(id: "dev_wall", name: "Kitchen screen", scope: "read", pairedAt: ago(20), lastSeenAt: ago(12), client: "web"),
        ]
    }

    // MARK: Reading and pausing

    func currentGate() -> Gate { locked { gate } }
    func currentAutonomy() -> Autonomy { locked { autonomy } }
    func currentDevices() -> [Device] { locked { devices } }

    func pause(why: String?) -> Gate {
        locked {
            guard !gate.paused else { return gate }
            gate.paused = true; gate.since = .now; gate.by = "iPhone"
            gate.why = (why ?? "").isEmpty ? nil : why
            return gate
        }
    }

    func unpair(_ id: String) -> Bool {
        locked {
            guard let device = devices.first(where: { $0.id == id }), device.thisDevice != true else { return false }
            devices.removeAll { $0.id == id }
            return true
        }
    }

    // MARK: Proposals

    /// The proposal that resuming waits on (the one already waiting, if there is one).
    func resumeProposal(now: Date = .now) -> Proposal {
        if let existing = locked({ pending.first { if case .resume = $0.value { true } else { false } }?.key }),
           let p = MockState.shared.proposal(existing) {
            if p.status == .waiting, (p.expiresAt ?? .distantFuture) > now { return p }
            // It was decided or has expired: it is not offered again, and a fresh one is made.
            _ = MockState.shared.updateProposal(existing) { if $0.status == .waiting { $0.status = .expired } }
            locked { pending[existing] = nil }
        }
        let p = makeProposal(title: "Let June act again", summary: "June has been paused. This lets her carry on.",
                             lines: [("Gate", "Resume")], pending: .resume)
        return p
    }

    private func makeProposal(title: String, summary: String, lines: [(String, String)], pending change: Pending) -> Proposal {
        let id: String = locked { counter += 1; return "prop_policy_\(counter)" }
        var p = Proposal(id: id, kind: .other, title: title, summary: summary,
                         details: lines.map { Proposal.Detail(label: $0.0, value: $0.1) }, revision: 1,
                         expiresAt: Date.now.addingTimeInterval(3600))
        p = MockSigning.withIntent(p)
        locked { pending[id] = change }
        MockState.shared.adopt(p)
        return p
    }

    /// Called when a proposal is approved: a policy change takes effect.
    func approved(_ proposalID: String) {
        locked {
            guard let change = pending.removeValue(forKey: proposalID) else { return }
            switch change {
            case .resume:
                gate.paused = false; gate.since = nil; gate.why = nil; gate.by = nil
            case .settings(let patch):
                apply(patch)
            }
        }
    }

    private func apply(_ patch: AutonomyPatch) {
        for change in patch.groups ?? [] {
            if let i = autonomy.groups.firstIndex(where: { $0.id == change.id }) { autonomy.groups[i].choice = change.choice }
        }
        if let on = patch.signedOnly { autonomy.signedOnly = on; gate.signedOnly = on }
        if let on = patch.sendMail { autonomy.sendMail = on }
    }

    // MARK: Autonomy

    /// Stricter settings apply now. Looser ones wait on a proposal. Past a floor is a 422.
    func change(_ patch: AutonomyPatch) throws -> AutonomyChange {
        var now = AutonomyPatch(), later = AutonomyPatch()
        var lines: [(String, String)] = []
        try locked {
            for change in patch.groups ?? [] {
                guard let group = autonomy.groups.first(where: { $0.id == change.id }) else {
                    throw JuneAPIError.server(status: 422, code: "invalid_request", message: "No such group")
                }
                if let floor = group.floor, change.choice > floor {
                    throw JuneAPIError.server(status: 422, code: "invalid_request", message: "That group always asks")
                }
                if change.choice == group.choice { continue }
                if change.choice < group.choice {
                    now.groups = (now.groups ?? []) + [change]
                } else {
                    later.groups = (later.groups ?? []) + [change]
                    lines.append((group.label, change.choice.label))
                }
            }
            if let on = patch.signedOnly, on != autonomy.signedOnly {
                if on { now.signedOnly = true } else { later.signedOnly = false; lines.append(("Signed only", "Off")) }
            }
            if let on = patch.sendMail, on != autonomy.sendMail {
                if on { later.sendMail = true; lines.append(("Sending mail", "On")) } else { now.sendMail = false }
            }
            apply(now)
        }
        guard !lines.isEmpty else { return AutonomyChange(autonomy: currentAutonomy(), proposal: nil) }
        let proposal = makeProposal(title: "Let June do more on her own", summary: "Changes how much June does without asking.",
                                    lines: lines, pending: .settings(later))
        return AutonomyChange(autonomy: currentAutonomy(), proposal: proposal)
    }
}

extension MockJuneAPI {
    private static func nap(_ ms: UInt64) async { try? await Task.sleep(nanoseconds: ms * 1_000_000) }
    private static let gateNotFound = JuneAPIError.server(status: 404, code: "not_found", message: "Not found")

    /// `-JuneNoGate YES`: the sample server answers like a 0.7.0 one, with autonomy and devices and no gate (for UI tests).
    static let noGateDemo = LaunchFlags.bool("JuneNoGate")

    func gate() async throws -> Gate {
        await Self.nap(80)
        if Self.noGateDemo { throw Self.gateNotFound }
        return MockGateState.shared.currentGate()
    }

    func pauseGate(why: String?) async throws -> Gate {
        await Self.nap(120)
        if Self.noGateDemo { throw Self.gateNotFound }
        return MockGateState.shared.pause(why: why)
    }

    func resumeGate() async throws -> GateResume {
        await Self.nap(120)
        if Self.noGateDemo { throw Self.gateNotFound }
        if MockGateState.shared.currentGate().hasProblem {
            throw JuneAPIError.server(status: 409, code: "conflict", message: "June can't resume until the problem is fixed")
        }
        return GateResume(gate: MockGateState.shared.currentGate(), proposal: MockGateState.shared.resumeProposal())
    }

    func devices() async throws -> [Device] { await Self.nap(80); return MockGateState.shared.currentDevices() }

    func unpairDevice(id: String) async throws {
        await Self.nap(120)
        guard MockGateState.shared.unpair(id) else { throw Self.gateNotFound }
    }

    func autonomy() async throws -> Autonomy { await Self.nap(80); return MockGateState.shared.currentAutonomy() }

    func patchAutonomy(_ patch: AutonomyPatch) async throws -> AutonomyChange {
        await Self.nap(120)
        return try MockGateState.shared.change(patch)
    }
}
