import SwiftUI

/// How much June does on her own, per group: Ask me, Just do it or Never (contract 0.10, Autonomy). The groups, their
/// names and what they may be set to come from the server.
struct AutonomyView: View {
    @Environment(GateStore.self) private var gate

    var body: some View {
        SheetForm {
            if let autonomy = gate.autonomy {
                Section {
                    ForEach(autonomy.groups) { group in
                        AutonomyRow(group: group)
                    }
                } footer: {
                    Text(AutonomyText.moreFooter())
                }
                if AutonomyText.hasSwitches(autonomy) { Section {
                    if let signedOnly = autonomy.signedOnly {
                        Toggle(AutonomyText.signedOnlyTitle(), isOn: Binding(
                            get: { signedOnly },
                            set: { value in Task { await gate.setSignedOnly(value) } }))
                            .tint(.clay)
                            .frame(minHeight: 44)
                            .disabled(gate.working.contains("signed_only"))
                            .accessibilityIdentifier("signedOnly")
                    }
                    // Only a 0.11 server has the mail switch; an older one sends no `send_mail`.
                    if let sendMail = autonomy.sendMail {
                        Toggle("Let June send mail", isOn: Binding(
                            get: { sendMail },
                            set: { value in Task { await gate.setSendMail(value) } }))
                            .tint(.clay)
                            .frame(minHeight: 44)
                            .disabled(gate.working.contains("send_mail"))
                            .accessibilityIdentifier("sendMail")
                    }
                } footer: {
                    Text(AutonomyText.switchesFooter(autonomy))
                } }
                if let money = autonomy.money, !AutonomyText.moneyRows(money).isEmpty {
                    Section {
                        ForEach(AutonomyText.moneyRows(money), id: \.label) { row in
                            LabeledContent(row.label, value: row.value).accessibilityElement(children: .combine)
                        }
                    } header: {
                        Text("Money")
                    } footer: {
                        Text("Spending always asks first, up to these limits.")
                    }
                }
            } else if gate.isLoading {
                Section { ProgressView().frame(maxWidth: .infinity) }
            }
            if let message = gate.errorMessage {
                Section { Text(message).foregroundStyle(Color.clayText) }
            }
        }
        .navigationTitle("What June may do on her own")
        .navigationBarTitleDisplayMode(.inline)
        .task { await gate.loadAutonomy() }
        .refreshable { await gate.loadAutonomy() }
    }
}

private struct AutonomyRow: View {
    @Environment(GateStore.self) private var gate
    @Environment(\.dynamicTypeSize) private var typeSize
    let group: AutonomyGroup

    var body: some View {
        // The menu stays on the right for every row and a long description wraps beside it. Only at the large text sizes,
        // where there is no room beside it, are they on two lines.
        Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 6) { labels; picker }
            } else {
                HStack(alignment: .firstTextBaseline) { labels; Spacer(minLength: 12); picker.fixedSize() }
            }
        }
        .frame(minHeight: 44)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("autonomy-\(group.id)")
    }

    private var labels: some View {
        VStack(alignment: .leading, spacing: 2) {
            // The picker beside it carries the name, so VoiceOver does not read it twice.
            Text(group.label).accessibilityHidden(true)
            if let detail = group.detail, !detail.isEmpty {
                Text(detail).font(.footnote).foregroundStyle(Color.ink3)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var picker: some View {
        // No title of its own: the label below names it, and a title as well made VoiceOver read the name twice.
        Picker(selection: Binding(
            get: { group.choice },
            set: { value in Task { await gate.setChoice(value, for: group) } })) {
            ForEach(group.choices, id: \.self) { Text($0.label).tag($0) }
        } label: { EmptyView() }
        .pickerStyle(.menu)
        .labelsHidden()
        .disabled(gate.working.contains(group.id))
        .accessibilityLabel(group.label)
        .accessibilityValue(group.choice.label)
    }
}

enum AutonomyText {
    /// The switch that keeps approvals to devices that check it is you, in this device's word.
    static func signedOnlyTitle(_ biometry: Biometry = .current) -> String { "Approve only with \(biometry.name)" }

    /// Under the groups: what loosening a setting asks for.
    static func moreFooter(_ biometry: Biometry = .current) -> String {
        "Letting June do more asks for \(biometry.name). Making her ask more doesn't."
    }

    /// Under the switches: only about the switches the server has.
    static func switchesFooter(_ autonomy: Autonomy) -> String {
        autonomy.sendMail != nil ? "While sending mail is off, June sends none. When it's on, each mail still asks." : ""
    }

    /// Whether the server has any switch to show at all.
    static func hasSwitches(_ autonomy: Autonomy) -> Bool { autonomy.signedOnly != nil || autonomy.sendMail != nil }

    static func moneyRows(_ money: Autonomy.MoneySettings) -> [GateText.Row] {
        var rows: [GateText.Row] = []
        if let cap = money.perDay { rows.append(.init(label: "Per day", value: cap.formatted)) }
        if let cap = money.perPurchase { rows.append(.init(label: "Per purchase", value: cap.formatted)) }
        if let cap = money.justDoIt { rows.append(.init(label: "Grants, per day", value: cap.formatted)) }
        if let card = money.savedCard { rows.append(.init(label: "Saved card", value: card ? "On" : "Off")) }
        return rows
    }
}
