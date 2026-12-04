import Foundation

/// The rules for showing and approving a proposal from a 0.10 server, with no UI in them (contract 0.10, Signed approvals,
/// "What the app does"). The app decides to sign by whether a proposal has an `intent`, never by the server's version.
enum ProposalCheck {
    /// What the app can do with a proposal's intent.
    enum IntentState: Equatable {
        /// No intent: an older server. Approve the 0.9 way.
        case none
        /// A `v` or a field this app doesn't know. It won't sign it, and says to update June.
        case updateJune
        /// The intent is for another proposal or revision than the one shown: load it again.
        case stale
        case ready(Intent)
    }

    static func intentState(_ p: Proposal) -> IntentState {
        guard let intent = p.intent else { return .none }
        guard intent.canSign else { return .updateJune }
        if intent.proposalId != p.id { return .stale }
        if let revision = p.revision, intent.revision != revision { return .stale }
        return .ready(intent)
    }

    /// Which key must sign. `auth` when the intent or the proposal says so. Without either (an older server), the 0.9 rule:
    /// Face ID before anything with a cost.
    static func tier(for p: Proposal) -> ApprovalTier {
        if p.intent?.tier == .auth || p.tier == .auth { return .auth }
        if p.intent == nil, p.tier == nil, p.cost != nil { return .auth }
        return .tap
    }

    // MARK: Content

    enum ContentCheck: Equatable {
        /// The bytes hash to the intent's digest: show this text, all of it.
        case matches(String)
        /// They don't: the proposal changed since it was loaded. Don't offer Approve; load it again.
        case changed
    }

    /// Checks the bytes of `GET /proposals/{id}/content` against `intent.digest`. The hash is of the bytes as they came,
    /// before any decoding, so what is shown is exactly what was signed for.
    static func check(content: Data, for intent: Intent) -> ContentCheck {
        guard ApprovalBytes.matches(content, digest: intent.digest),
              let text = String(data: content, encoding: .utf8) else { return .changed }
        return .matches(text)
    }

    // MARK: Grants

    /// Kinds that spend money. A grant for them needs a cap, which this app doesn't ask for yet, so they're approved once.
    static let moneyKinds: Set<String> = ["purchase", "payment", "browser.checkout"]

    /// The grants to offer under Approve: what the server offers, `once` first.
    static func grantChoices(_ p: Proposal) -> [ApprovalGrant] {
        guard case .ready(let intent) = intentState(p), !moneyKinds.contains(intent.kind) else { return [.once] }
        let offered = Set(p.grantOptions ?? [.once])
        return ApprovalGrant.allCases.filter { $0 == .once || offered.contains($0) }
    }

    /// The longest an `until` grant may last.
    static let longestGrant: TimeInterval = 30 * 86_400

    /// A time as the contract writes it: ISO 8601 with a numeric offset (never `Z`) and no fractional seconds.
    /// Sent in `grant_until` and signed as these exact characters.
    static func timeText(_ date: Date, timeZone: TimeZone = .current) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = timeZone
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ssxxx"
        return f.string(from: date)
    }

    // MARK: Notifications

    /// Whether a notification may offer Approve for this proposal. The notification code (another branch) asks this
    /// before it approves from the lock screen; anything else opens the app, where the card shows everything.
    ///
    /// - Not after outside text (`read_outside`): the app's card shows the full address, text or arguments.
    /// - Not for `auth`: that needs Face ID, in the app.
    /// - Not for an intent this app can't sign.
    static func approvableFromNotification(_ p: Proposal) -> Bool {
        guard p.status == .waiting, p.readOutside != true, tier(for: p) == .tap else { return false }
        if case .updateJune = intentState(p) { return false }
        return true
    }

    // MARK: Errors

    /// What to say when the server turns an approval down, in plain words. `hasKeys`: this phone has keys the server took.
    static func message(code: String, serverText: String, hasKeys: Bool, biometry: Biometry = .current) -> String? {
        switch code {
        case "conflict": "This changed. Check it again."
        case "expired": "This expired."
        case "paused": "June is paused. Nothing can be approved until she resumes."
        case "bad_signature": "June could not check this phone's approval. Pair it again in Settings."
        case "signature_required":
            hasKeys ? "This phone cannot approve yet. Allow it on a device you already use."
                    : "This needs approval with \(biometry.name). Pair this phone again in Settings."
        case "wrong_scope": "This pairing cannot approve. Pair this phone again in Settings."
        case "over_limit": serverText.isEmpty ? "This is over your spending limit." : serverText
        case "forbidden": serverText.isEmpty ? "Approving needs Tailscale or a secure connection." : serverText
        default: nil
        }
    }

    static func message(for failure: PhoneKeys.Failure) -> String {
        switch failure {
        case .cancelled: "Canceled. Nothing was approved."
        case .noPasscode: "Set a passcode on this phone to approve this."
        case .unavailable, .couldNotMake: "This phone cannot approve requests."
        case .couldNotSign: "Could not confirm it's you."
        }
    }
}

extension Proposal {
    /// The hook for notifications: see `ProposalCheck.approvableFromNotification`.
    var approvableFromNotification: Bool { ProposalCheck.approvableFromNotification(self) }
}

/// Makes the body of `POST /proposals/{id}` for a signed approval.
enum ApprovalSigner {
    /// Signs the intent, the decision and the grant with the key the tier needs, asking for Face ID first for `auth`.
    static func approval(for p: Proposal, intent: Intent, keys: PhoneKeys, grant: ApprovalGrant = .once,
                         grantUntil: String? = nil, reason: String) async throws -> ProposalDecisionRequest {
        let tier = ProposalCheck.tier(for: p)
        let bytes = try ApprovalBytes.signedBytes(intent: intent, grant: grant, grantUntil: grant == .until ? grantUntil : nil)
        let raw = try await keys.sign(bytes, with: tier, reason: reason)
        return ProposalDecisionRequest(decision: .approve, revision: intent.revision,
                                       signature: ApprovalBytes.signatureText(raw), signedWith: tier,
                                       grant: grant, grantUntil: grant == .until ? grantUntil : nil)
    }
}
