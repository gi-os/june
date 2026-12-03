import CryptoKit
import Foundation

/// Sample data for signed approvals (contract 0.10). The sample server acts like a 0.10 server: each proposal has an
/// intent and its content, the phone sends its keys once, and an approval must then be signed with the right key.
final class MockSigningState: @unchecked Sendable {
    static let shared = MockSigningState()
    private let lock = NSLock()
    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    private var keys: DeviceKeys?
    private var nonces: Set<String> = []
    private var fetched: Set<String> = []

    var phoneKeys: DeviceKeys? { locked { keys } }

    /// Sets the keys once. False if different keys are already there.
    func take(_ new: DeviceKeys) -> Bool {
        locked {
            if let keys, keys != new { return false }
            keys = new
            return true
        }
    }

    /// A signature counts once.
    func use(nonce: String) -> Bool { locked { nonces.insert(nonce).inserted } }

    /// True the first time a proposal's content is fetched.
    func firstFetch(_ id: String) -> Bool { locked { fetched.insert(id).inserted } }
}

enum MockSigning {
    /// `prop_changed` changes after its content is first fetched, like a proposal edited while the card loads.
    static let changingID = "prop_changed"
    private static let changedBefore = "Lunch with Avery\nFriday 12:30 to 13:30\nAt Fig & Olive\n"
    private static let changedAfter = "Lunch with Avery\nFriday 13:00 to 14:00\nAt Fig & Olive\n"

    /// What each sample proposal's digest covers: the whole message, the whole script, the order.
    static func content(for p: Proposal) -> String {
        switch p.id {
        case "prop_email":
            return """
            To: billing@example.com
            Subject: Re: Invoice 1042

            Hi, thanks for the invoice. I'll pay it by Friday. Could you confirm the account number is unchanged? Best, Sam

            """
        case "prop_command":
            return """
            Runs in ~/projects/garden-site
            $ ./scripts/deploy.sh --env preview

            ./scripts/deploy.sh:
            #!/bin/sh
            set -e
            npm run build
            rsync -a dist/ preview.example.com:/srv/garden/

            """
        case changingID:
            return changedAfter
        default:
            var lines = [p.title, p.summary] + p.details.map { "\($0.label): \($0.value)" }
            if let cost = p.cost { lines.append("Total \(cost.amount) \(cost.currency)") }
            if let from = p.paysFrom { lines.append("Paid from \(from)") }
            return lines.joined(separator: "\n") + "\n"
        }
    }

    private static let kinds: [String: (kind: String, target: String, origin: String?)] = [
        "prop_latte": ("purchase", "Corner Cafe", "https://cornercafe.example"),
        "prop_table": ("booking", "Fig & Olive", nil),
        "prop_email": ("mail.send", "billing@example.com", nil),
        "prop_command": ("command.run", "~/projects/garden-site", nil),
        changingID: ("calendar.write", "Your calendar", nil),
    ]

    /// The proposal with its tier, a new intent for its revision, and the grants the sample server offers.
    static func withIntent(_ p: Proposal, content override: String? = nil) -> Proposal {
        var p = p
        let (kind, target, origin) = p.id.hasPrefix("prop_job_") ? ("job.change", "job", nil)
            : p.id.hasPrefix("prop_policy_") ? ("policy.change", "gate", nil) : (kinds[p.id] ?? ("other", p.title, nil))
        let tier: ApprovalTier = ["purchase", "mail.send", "command.run", "policy.change", "job.change"].contains(kind) || p.cost != nil ? .auth : .tap
        if p.expiresAt == nil { p.expiresAt = Date.now.addingTimeInterval(24 * 3600) }
        var fields: [String: Intent.Value] = [
            "v": .number(Intent.version), "proposal_id": .string(p.id), "revision": .number(p.revision ?? 1),
            "kind": .string(kind), "tier": .string(tier.rawValue), "target": .string(target),
            "digest": .string(ApprovalBytes.digest(Data((override ?? content(for: p)).utf8))),
            "expires_at": .string(ProposalCheck.timeText(p.expiresAt ?? .now)),
            "nonce": .string(ApprovalBytes.base64url(Data((0..<16).map { _ in UInt8.random(in: 0...255) }))),
        ]
        if let origin { fields["origin"] = .string(origin) }
        if let cost = p.cost {
            fields["amount"] = .string(cost.amount)
            fields["currency"] = .string(cost.currency)
        }
        p.revision = p.revision ?? 1
        p.tier = tier
        p.intent = Intent(fields: fields)
        p.grantOptions = kind == "booking" || kind == "calendar.write" ? [.once, .task, .until] : [.once]
        return p
    }

    /// Two more samples: a command June wants to run after reading a web page, and one that changes while it loads.
    static var extraProposals: [Proposal] {
        [withIntent(Proposal(id: "prop_command", kind: .other, title: "Deploy the garden site",
                             summary: "Runs the deploy script for the preview", revision: 1, canUndo: false,
                             expiresAt: Date.now.addingTimeInterval(3 * 3600)))
            .with { $0.readOutside = true },
         withIntent(Proposal(id: changingID, kind: .calendar, title: "Add lunch with Avery",
                             summary: "Friday at Fig & Olive", revision: 1, canUndo: true,
                             expiresAt: Date.now.addingTimeInterval(8 * 3600)),
                    content: changedBefore)]
    }
}

private extension Proposal {
    func with(_ change: (inout Proposal) -> Void) -> Proposal { var p = self; change(&p); return p }
}

extension MockJuneAPI {
    // MARK: Signed approvals

    func proposalContent(id: String) async throws -> Data {
        try? await Task.sleep(nanoseconds: 150_000_000)
        guard let p = MockState.shared.proposal(id) else {
            throw JuneAPIError.server(status: 404, code: "not_found", message: "Not found")
        }
        let text = MockSigning.content(for: p)
        if id == MockSigning.changingID, MockSigningState.shared.firstFetch(id) {
            // It changed after the card loaded: a new revision, whose digest covers what is served now.
            _ = MockState.shared.updateProposal(id) { p in
                p.revision = (p.revision ?? 1) + 1
                p = MockSigning.withIntent(p)
            }
        }
        return Data(text.utf8)
    }

    func decideProposal(id: String, request: ProposalDecisionRequest) async throws -> Proposal {
        guard let current = MockState.shared.proposal(id) else {
            throw JuneAPIError.server(status: 404, code: "not_found", message: "Not found")
        }
        if request.decision == .approve, current.status == .waiting, let intent = current.intent {
            // Pause and revision are checked before the signature is, so a refusal doesn't use up the signature's nonce
            // and the same proposal can still be approved once June is resumed.
            if MockGateState.shared.currentGate().paused, !id.hasPrefix("prop_policy_") {
                throw JuneAPIError.server(status: 409, code: "paused", message: "June is paused")
            }
            guard request.revision == current.revision else {
                throw JuneAPIError.server(status: 409, code: "conflict", message: "This changed")
            }
            try Self.checkSignature(request, intent: intent)
        }
        return try await decideProposal(id: id, decision: request.decision, revision: request.revision)
    }

    /// The server's checks: a phone with keys must sign, with a key strong enough for the tier, over exactly these bytes.
    private static func checkSignature(_ request: ProposalDecisionRequest, intent: Intent) throws {
        func refuse(_ code: String) -> JuneAPIError { .server(status: 403, code: code, message: "Not signed") }
        guard let keys = MockSigningState.shared.phoneKeys else { return }   // a phone without keys approves unsigned
        guard let signature = request.signature, let with = request.signedWith else { throw refuse("signature_required") }
        if intent.tier == .auth, with != .auth { throw refuse("bad_signature") }
        let bytes = try ApprovalBytes.signedBytes(intent: intent, grant: request.grant ?? .once, grantUntil: request.grantUntil)
        guard ApprovalBytes.verify(signature: signature, publicKey: with == .auth ? keys.auth : keys.tap, bytes: bytes),
              MockSigningState.shared.use(nonce: intent.nonce ?? "") else { throw refuse("bad_signature") }
    }

    func sendDeviceKeys(_ keys: DeviceKeys) async throws -> Device {
        guard MockSigningState.shared.take(keys) else {
            throw JuneAPIError.server(status: 409, code: "conflict", message: "This device has keys")
        }
        return Device(id: "dev_sample", name: "iPhone", scope: "app", signs: true, canApprove: true, thisDevice: true)
    }
}
