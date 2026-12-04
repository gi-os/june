import SwiftUI
import LocalAuthentication

/// Approve or deny a proposal.
///
/// With an `intent` (contract 0.10) the card is drawn from it, the full content is fetched and checked against its digest
/// and shown, and Approve signs with the phone's key: the `auth` key (Face ID) for an `auth` proposal, the `tap` key
/// otherwise. Without one (an older server) it works as before: with a cost, it confirms the total and asks for Face ID.
struct ProposalSheet: View {
    let proposalID: String

    @Environment(ActionsStore.self) private var actions
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var loadFailed = false
    @State private var values: [String: String] = [:]
    @State private var confirming = false
    @State private var working = false
    @State private var message: String?
    // The content the intent's digest covers, checked for `contentDigest`.
    @State private var contentCheck: ProposalCheck.ContentCheck?
    @State private var contentDigest: String?
    @State private var contentFailed = false
    @State private var grant: ApprovalGrant = .once
    @State private var grantUntil = Date.now.addingTimeInterval(86_400)

    private var proposal: Proposal? { actions.proposal(proposalID) }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let proposal {
                        content(proposal)
                    } else if loadFailed {
                        VStack(spacing: 12) {
                            Text(actions.errorMessage ?? "Could not load this.")
                                .font(.subheadline).foregroundStyle(Color.ink2)
                            Button("Try again") { Task { await load() } }
                                .buttonStyle(PillButtonStyle(height: 44))
                        }
                        .frame(maxWidth: .infinity).padding(.top, 40)
                    } else {
                        ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
                    }
                }
                .padding(20)
            }
            .background(Color.paper.ignoresSafeArea())
            // The decision stays pinned at the bottom, so it's reachable at the half-height detent too.
            .safeAreaBar(edge: .bottom) {
                if let proposal {
                    VStack(alignment: .leading, spacing: 8) {
                        statusAndButtons(proposal)
                        if let message { Text(message).font(.footnote).foregroundStyle(Color.clayText) }
                    }
                    .padding(.horizontal, 20)
                    .padding(.vertical, 12)
                    .accessibilityElement(children: .contain)
                    .accessibilityIdentifier("proposal.decision")
                }
            }
            .navigationTitle("Needs your OK")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) { Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } } }
            }
            .task { await load() }
            // A new revision has a new intent and digest: fetch and check its content again.
            .task(id: proposal?.intent?.digest) { await loadContent() }
        }
        .halfSheetDetents()
        .presentationDragIndicator(.visible)
    }

    private func load() async {
        loadFailed = false
        if await actions.load(proposal: proposalID) == nil { loadFailed = true }
    }

    /// Fetches the content and checks its SHA-256 against the intent, once per digest unless `again`.
    private func loadContent(again: Bool = false) async {
        guard let p = proposal, case .ready(let intent) = ProposalCheck.intentState(p) else { return }
        if !again, contentDigest == intent.digest, contentCheck != nil || !contentFailed { return }
        contentDigest = intent.digest
        contentCheck = nil
        contentFailed = false
        let result = await actions.content(for: p, intent: intent)
        guard !Task.isCancelled, contentDigest == intent.digest else { return }   // a newer revision arrived meanwhile
        contentCheck = result
        contentFailed = result == nil
    }

    /// After a mismatch: the proposal again, then its content.
    private func loadAgain() async {
        message = nil
        await load()
        await loadContent(again: true)
    }

    // MARK: Content

    private func expired(_ p: Proposal) -> Bool {
        p.status == .expired || (p.status == .waiting && (expiry(p).map { $0 < .now } ?? false))
    }

    /// From the intent when there is one: names and numbers come from what is signed.
    private func expiry(_ p: Proposal) -> Date? {
        if case .ready(let intent) = ProposalCheck.intentState(p), let text = intent.expiresAt,
           let at = ISO8601DateFormatter().date(from: text) { return at }
        return p.expiresAt
    }

    private func total(_ p: Proposal) -> Money? {
        if case .ready(let intent) = ProposalCheck.intentState(p) {
            return intent.amount.map { Money(amount: $0, currency: intent.currency ?? "USD") }
        }
        return p.cost
    }

    @ViewBuilder
    private func content(_ p: Proposal) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(p.title).serif(26, relativeTo: .title2).foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            if !p.summary.isEmpty {
                Text(p.summary).font(.subheadline).foregroundStyle(Color.ink3)
            }
        }

        if p.readOutside == true, p.status == .waiting {
            Label("June read a web page or message before asking. Check it closely.", systemImage: "exclamationmark.shield")
                .font(.footnote.weight(.medium)).foregroundStyle(Color.clayText)
        }

        if case .ready(let intent) = ProposalCheck.intentState(p) { intentCard(intent) }

        if let image = p.image {
            JuneImage(ref: image, size: .thumb)
                .frame(height: 140)
                .frame(maxWidth: .infinity)
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                .accessibilityLabel(image.alt ?? "Photo")
        }

        if !p.details.isEmpty { detailsCard(p) }

        if total(p) != nil || p.paysFrom != nil { costCard(p) }

        if p.intent != nil { fullContent(p) }

        if !p.canUndo && p.status == .waiting {
            Label("Cannot be undone", systemImage: "exclamationmark.triangle")
                .font(.footnote.weight(.medium)).foregroundStyle(Color.clayText)
                .background(Color.paper)
        }

        if p.status == .waiting, !expired(p), let at = expiry(p) {
            Text("Expires \(at.formatted(.relative(presentation: .named)))")
                .font(.footnote).foregroundStyle(Color.ink2)
        }
    }

    /// What it does, and to whom or where, straight from the intent. The total, also from the intent, is in the cost card.
    private func intentCard(_ intent: Intent) -> some View {
        var rows: [(String, String)] = [("Action", IntentWords.action(intent.kind))]
        if !intent.target.isEmpty { rows.append((IntentWords.targetLabel(intent.kind), IntentWords.target(intent.kind, intent.target))) }
        if let origin = intent.origin { rows.append((intent.kind == "device.add" ? "Returns to" : "Site", origin)) }
        if let started = IntentWords.trigger(intent.trigger) { rows.append(("Started by", started)) }
        return rowsCard(rows)
    }

    private func rowsCard(_ rows: [(String, String)]) -> some View {
        PaperCard(radius: 16) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(rows.enumerated()), id: \.offset) { i, row in
                    if i > 0 { Divider() }
                    labelled(row.0) {
                        Text(row.1).font(.subheadline.weight(.medium)).foregroundStyle(Color.ink)
                            .multilineTextAlignment(typeSize >= .xxLarge ? .leading : .trailing)
                    }
                    .padding(.vertical, 10)
                    .frame(minHeight: 44)
                    .accessibilityElement(children: .combine)
                }
            }
            .padding(.horizontal, 14)
        }
    }

    /// Label and value side by side, stacked once the text is large enough that they would squeeze each other.
    @ViewBuilder
    private func labelled<Value: View>(_ label: String, @ViewBuilder value: () -> Value) -> some View {
        if typeSize >= .xxLarge {
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(.subheadline).foregroundStyle(Color.ink2)
                value()
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(label).font(.subheadline).foregroundStyle(Color.ink2)
                Spacer(minLength: 8)
                value()
            }
        }
    }

    /// Everything the approval covers, in full: the whole message, the whole script, the order.
    @ViewBuilder
    private func fullContent(_ p: Proposal) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Full details").font(.headline).foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            switch ProposalCheck.intentState(p) {
            case .updateJune:
                notice("Update June on this phone to approve this.", symbol: "arrow.down.app")
            case .stale:
                notice("This changed while it loaded.", symbol: "arrow.clockwise", retry: "Load again")
            case .none:
                EmptyView()
            case .ready:
                switch contentCheck {
                case .matches(let text):
                    PaperCard(radius: 16) {
                        Text(text)
                            .font(.system(.footnote, design: .monospaced))
                            .foregroundStyle(Color.ink)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                            .padding(14)
                            .accessibilityIdentifier("proposal.content")
                    }
                case .changed:
                    notice("This changed while it loaded.", symbol: "arrow.clockwise", retry: "Load again")
                case nil:
                    if contentFailed {
                        notice("Could not load the full details.", symbol: "wifi.exclamationmark", retry: "Try again")
                    } else {
                        ProgressView().frame(maxWidth: .infinity).padding(.vertical, 12)
                    }
                }
            }
        }
    }

    private func notice(_ text: String, symbol: String, retry: String? = nil) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(text, systemImage: symbol)
                .font(.subheadline.weight(.medium)).foregroundStyle(Color.clayText)
            if let retry {
                Button(retry) { Task { await loadAgain() } }
                    .buttonStyle(PillButtonStyle(height: 44))
            }
        }
    }

    private func canEdit(_ p: Proposal) -> Bool {
        p.status == .waiting && !expired(p) && !confirming && !working
    }

    private func detailsCard(_ p: Proposal) -> some View {
        PaperCard(radius: 16) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(p.details.enumerated()), id: \.offset) { i, detail in
                    if i > 0 { Divider() }
                    labelled(detail.label) { detailValue(detail, p, trailing: typeSize < .xxLarge) }
                        .padding(.vertical, 10)
                        .frame(minHeight: 44)
                }
            }
            .padding(.horizontal, 14)
        }
    }

    @ViewBuilder private func detailValue(_ detail: Proposal.Detail, _ p: Proposal, trailing: Bool) -> some View {
        let align: TextAlignment = trailing ? .trailing : .leading
        if detail.editable && canEdit(p) {
            TextField(detail.label, text: binding(detail.id, detail.value))
                .multilineTextAlignment(align)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(Color.ink)
                .submitLabel(.done)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
                .accessibilityLabel(detail.label)
        } else {
            Text(detail.value).font(.subheadline.weight(.medium))
                .foregroundStyle(Color.ink).multilineTextAlignment(align)
        }
    }

    private func binding(_ id: String, _ original: String) -> Binding<String> {
        Binding(get: { values[id] ?? original }, set: { values[id] = $0 })
    }

    private func costCard(_ p: Proposal) -> some View {
        PaperCard(radius: 16) {
            VStack(alignment: .leading, spacing: 6) {
                if let cost = total(p) {
                    HStack {
                        Text("Total").font(.subheadline).foregroundStyle(Color.ink2)
                        Spacer()
                        Text(cost.formatted).serif(22, relativeTo: .title3).foregroundStyle(Color.ink)
                    }
                    .accessibilityElement(children: .combine)
                }
                if let from = p.paysFrom {
                    HStack {
                        Text("Pays from").font(.subheadline).foregroundStyle(Color.ink2)
                        Spacer()
                        Text(from).font(.subheadline.weight(.medium)).foregroundStyle(Color.ink)
                    }
                    .accessibilityElement(children: .combine)
                }
            }
            .padding(14)
        }
    }

    // MARK: Status and buttons

    @ViewBuilder
    private func statusAndButtons(_ p: Proposal) -> some View {
        if expired(p) {
            statusLine("clock.badge.xmark", "Expired", tint: .ink2)
        } else {
            switch p.status {
            case .waiting:
                if working {
                    HStack(spacing: 10) { ProgressView(); Text("Working on it").font(.subheadline) }
                        .foregroundStyle(Color.ink2)
                } else if confirming, let cost = total(p) {
                    confirmButtons(p, cost: cost)
                } else {
                    VStack(spacing: 10) {
                        if actions.waitingToBeLetIn, p.intent != nil {
                            Text("This phone cannot approve yet. Allow it on a device you already use.")
                                .font(.footnote).foregroundStyle(Color.ink2)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        if canApprove(p) {
                            grantPicker(p)
                            Button { startApprove(p) } label: {
                                Text("Approve").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
                        }
                        Button { Task { await decide(p, .deny) } } label: {
                            Text("Deny").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(PillButtonStyle(height: 48))
                    }
                }
            case .approved:
                HStack(spacing: 10) { ProgressView(); Text("Working on it").font(.subheadline) }
                    .foregroundStyle(Color.ink2)
            case .done:
                statusLine("checkmark.circle.fill", p.result ?? "Done", tint: .sageText)
            case .failed:
                statusLine("xmark.octagon.fill", p.result ?? "Could not finish", tint: .clayText)
            case .denied:
                statusLine("hand.raised.fill", "Denied", tint: .ink2)
            case .expired:
                statusLine("clock.badge.xmark", "Expired", tint: .ink2)
            }
        }
    }

    /// Approve is offered only for content that was checked against the intent, so what you see is what you sign.
    private func canApprove(_ p: Proposal) -> Bool {
        switch ProposalCheck.intentState(p) {
        case .none: return true
        case .updateJune, .stale: return false
        case .ready(let intent):
            if case .matches = contentCheck, contentDigest == intent.digest { return true }
            return false
        }
    }

    /// Once, for this task, or until a date, when the server offers more than once and this phone signs.
    @ViewBuilder
    private func grantPicker(_ p: Proposal) -> some View {
        let choices = ProposalCheck.grantChoices(p)
        if choices.count > 1, actions.hasSigningKeys {
            VStack(spacing: 6) {
                Picker("Allow", selection: $grant) {
                    ForEach(choices, id: \.self) { choice in
                        Text(IntentWords.grant(choice)).tag(choice)
                    }
                }
                .pickerStyle(.menu)
                .frame(maxWidth: .infinity, alignment: .leading)
                .frame(minHeight: 44)
                if grant == .until {
                    DatePicker("Until", selection: $grantUntil,
                               in: Date.now.addingTimeInterval(600)...Date.now.addingTimeInterval(ProposalCheck.longestGrant))
                        .font(.subheadline)
                }
            }
        }
    }

    private func statusLine(_ symbol: String, _ text: String, tint: Color) -> some View {
        Label(text, systemImage: symbol)
            .font(.headline).foregroundStyle(tint)
            .accessibilityElement(children: .combine)
    }

    private func confirmButtons(_ p: Proposal, cost: Money) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Approve \(cost.formatted)\(p.paysFrom.map { " from \($0)" } ?? "")?")
                .font(.headline).foregroundStyle(Color.ink)
            Button { Task { await approve(p) } } label: {
                Text("Confirm \(cost.formatted)").frame(maxWidth: .infinity)
            }
            .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
            Button { confirming = false } label: { Text("Back").frame(maxWidth: .infinity) }
                .buttonStyle(PillButtonStyle(height: 48))
        }
    }

    // MARK: Actions

    private func startApprove(_ p: Proposal) {
        message = nil
        Task {
            // Changes go first, so the cost you confirm is the cost that gets charged.
            guard let current = await saveEdits(p) else { return }
            if current.intent != nil, current.revision != p.revision {
                // A new revision is new content: show it before anything is signed.
                message = "Updated. Check it, then approve."
                return
            }
            if total(current) != nil { confirming = true } else { await approve(current) }
        }
    }

    /// Sends changed details with `PATCH`. Returns the proposal to approve, or nil if the change failed.
    private func saveEdits(_ p: Proposal) async -> Proposal? {
        let edits = p.details.compactMap { d -> ProposalEdit? in
            guard d.editable, let v = values[d.id], v != d.value else { return nil }
            return ProposalEdit(detailId: d.id, value: v)
        }
        guard !edits.isEmpty else { return p }
        working = true
        defer { working = false }
        guard let updated = await actions.edit(p, edits) else {
            message = actions.errorMessage ?? "Could not send that."
            values = [:]
            return nil
        }
        values = [:]
        return updated
    }

    /// Signs and approves a proposal with an intent; approves the 0.9 way without one, or when this phone has no keys
    /// the server took (then with Face ID first for anything that needs it).
    private func approve(_ p: Proposal) async {
        message = nil
        guard case .ready(let intent) = ProposalCheck.intentState(p) else {
            if ProposalCheck.tier(for: p) == .auth, !(await deviceCheck(p)) { confirming = false; return }
            await decide(p, .approve)
            return
        }
        guard case .matches = contentCheck, contentDigest == intent.digest else {
            confirming = false
            message = "This changed. Check it again."
            return
        }
        working = true
        guard let keys = await actions.signingKeys() else {
            working = false
            if ProposalCheck.tier(for: p) == .auth, !(await deviceCheck(p)) { confirming = false; return }
            await decide(p, .approve)
            return
        }
        do {
            let until = grant == .until ? ProposalCheck.timeText(grantUntil) : nil
            let request = try await ApprovalSigner.approval(for: p, intent: intent, keys: keys, grant: grant,
                                                            grantUntil: until, reason: "Approve \(p.title)")
            working = false
            await decide(p, .approve, signed: request)
        } catch {
            working = false
            confirming = false
            message = (error as? PhoneKeys.Failure).map(ProposalCheck.message(for:)) ?? "Could not approve this."
        }
    }

    /// Face ID, Touch ID or the passcode, for approving without a signature. The `auth` key asks for itself.
    private func deviceCheck(_ p: Proposal) async -> Bool {
        let context = LAContext()
        var error: NSError?
        #if DEBUG
        // UI tests can't type the simulator's passcode: `-JuneSkipDeviceAuth YES` skips the system check.
        let skip = UserDefaults.standard.bool(forKey: "JuneSkipDeviceAuth")
        #else
        let skip = false
        #endif
        if !skip, context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) {
            do {
                return try await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "Approve \(p.title)")
            } catch {
                message = ProposalCheck.message(for: PhoneKeys.failure(from: error))
                return false
            }
        }
        #if DEBUG
        // Simulators and test devices have no passcode: the confirm step is the check.
        return true
        #else
        // With no passcode, anyone holding the phone could approve. Ask for one instead.
        message = "Set a passcode on this phone to approve this."
        return false
        #endif
    }

    private func decide(_ p: Proposal, _ decision: ProposalDecisionRequest.Decision,
                        signed: ProposalDecisionRequest? = nil) async {
        guard !actions.deciding.contains(p.id) else { return }   // a second tap while one is in flight
        working = true
        defer { working = false; confirming = false }
        if await actions.decide(p, decision, signed: signed) == nil {
            // After a conflict the store has the newer proposal; the sheet shows it again.
            values = [:]
            message = actions.errorMessage ?? "Could not send that."
        }
    }
}

/// The words a card uses for an intent's fields.
enum IntentWords {
    static func action(_ kind: String) -> String {
        switch kind {
        case "purchase": "Buy"
        case "payment": "Pay"
        case "browser.checkout": "Check out"
        case "mail.send": "Send an email"
        case "message.send": "Send a message"
        case "browser.signin": "Sign in"
        case "browser.type": "Type on a site"
        case "browser.submit": "Submit a form"
        case "browser.download": "Download a file"
        case "mcp.call": "Use a connected service"
        case "mcp.connect": "Connect a service"
        case "device.add": "Add a device"
        case "policy.change": "Change settings"
        case "skill.install": "Add a skill"
        case "calendar.write": "Change your calendar"
        case "reminder.write": "Change your reminders"
        case "mail.file": "Sort mail"
        case "app.write": "Change an app"
        case "booking": "Book"
        default: kind.hasPrefix("command.") ? "Run a command" : kind
        }
    }

    static func targetLabel(_ kind: String) -> String {
        switch kind {
        case "mail.send", "message.send", "payment": "To"
        case "purchase", "browser.checkout": "Shop"
        case "booking": "Place"
        case "browser.signin": "Account"
        case "browser.type", "browser.submit", "browser.download": "Site"
        case "mcp.call": "Tool"
        case "mcp.connect": "Service"
        case "device.add": "Device"
        case "policy.change": "Setting"
        default: kind.hasPrefix("command.") ? "Folder" : "On"
        }
    }

    /// What the row names. A setting is named as its screen is, not by the key the signed message carries (what is signed
    /// stays as it is); a key this app does not know is shown as it came.
    static func target(_ kind: String, _ target: String) -> String {
        guard kind == "policy.change" else { return target }
        switch target {
        case "autonomy": return "What June may do on her own"
        case "gate": return "Safety"
        default: return target
        }
    }

    static func trigger(_ trigger: String) -> String? {
        switch trigger {
        case "schedule": "A scheduled job"
        case "app": "One of June's apps"
        default: nil
        }
    }

    static func grant(_ grant: ApprovalGrant) -> String {
        switch grant {
        case .once: "Just this once"
        case .task: "Until the task ends"
        case .until: "Until a date"
        }
    }
}
