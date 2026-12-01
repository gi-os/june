import SwiftUI
import LocalAuthentication

/// Approve or deny a proposal. With a cost, it confirms the total and asks for Face ID first.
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
                }
            }
            .navigationTitle("Needs your OK")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) { Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } } }
            }
            .task { await load() }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func load() async {
        loadFailed = false
        if await actions.load(proposal: proposalID) == nil { loadFailed = true }
    }

    // MARK: Content

    private func expired(_ p: Proposal) -> Bool {
        p.status == .expired || (p.status == .waiting && (p.expiresAt.map { $0 < .now } ?? false))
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

        if let image = p.image {
            JuneImage(ref: image, size: .thumb)
                .frame(height: 140)
                .frame(maxWidth: .infinity)
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                .accessibilityLabel(image.alt ?? "Photo")
        }

        if !p.details.isEmpty { detailsCard(p) }

        if p.cost != nil || p.paysFrom != nil { costCard(p) }

        if !p.canUndo && p.status == .waiting {
            Label("Can't be undone", systemImage: "exclamationmark.triangle")
                .font(.footnote.weight(.medium)).foregroundStyle(Color.clayText)
                .background(Color.paper)
        }

        if p.status == .waiting, !expired(p), let at = p.expiresAt {
            Text("Expires \(at.formatted(.relative(presentation: .named)))")
                .font(.footnote).foregroundStyle(Color.ink2)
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
                    // Label and value stack once the text is large enough that they would squeeze each other.
                    Group {
                    if typeSize >= .xxLarge {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(detail.label).font(.subheadline).foregroundStyle(Color.ink2)
                            detailValue(detail, p, trailing: false)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    } else {
                        HStack(alignment: .firstTextBaseline, spacing: 12) {
                            Text(detail.label).font(.subheadline).foregroundStyle(Color.ink2)
                            Spacer(minLength: 8)
                            detailValue(detail, p, trailing: true)
                        }
                    }
                    }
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
                if let cost = p.cost {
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
            statusLine("clock.badge.xmark", "This expired.", tint: .ink2)
        } else {
            switch p.status {
            case .waiting:
                if working {
                    HStack(spacing: 10) { ProgressView(); Text("Working on it").font(.subheadline) }
                        .foregroundStyle(Color.ink2)
                } else if confirming, let cost = p.cost {
                    confirmButtons(p, cost: cost)
                } else {
                    VStack(spacing: 10) {
                        Button { startApprove(p) } label: {
                            Text("Approve").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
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
                statusLine("xmark.octagon.fill", p.result ?? "Could not finish this.", tint: .clayText)
            case .denied:
                statusLine("hand.raised.fill", "You said no.", tint: .ink2)
            case .expired:
                statusLine("clock.badge.xmark", "This expired.", tint: .ink2)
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
            Button { Task { await authenticateAndApprove(p) } } label: {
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
            if current.cost != nil { confirming = true } else { await decide(current, .approve) }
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

    private func authenticateAndApprove(_ p: Proposal) async {
        message = nil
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
                let ok = try await context.evaluatePolicy(.deviceOwnerAuthentication,
                                                          localizedReason: "Approve \(p.title)")
                guard ok else { return }
            } catch {
                message = "Could not confirm it's you."
                return
            }
        } else {
            #if DEBUG
            // Simulators and test devices have no passcode: the confirm step above is the check.
            #else
            // With no passcode, anyone holding the phone could pay. Ask for one instead.
            message = "Set a passcode on this phone to approve payments."
            return
            #endif
        }
        await decide(p, .approve)
    }

    private func decide(_ p: Proposal, _ decision: ProposalDecisionRequest.Decision) async {
        guard !actions.deciding.contains(p.id) else { return }   // a second tap while one is in flight
        working = true
        defer { working = false; confirming = false }
        if await actions.decide(p, decision) == nil {
            // After a conflict the store has the newer proposal; the sheet shows it again.
            values = [:]
            message = actions.errorMessage ?? "Could not send that."
        }
    }
}
