import SwiftUI

/// Asks before a message goes to a cloud agent.
struct ConsentSheet: View {
    @Environment(AppStore.self) private var store
    let consent: Consent

    private var agent: String { consent.agent.isEmpty ? "the cloud" : consent.agent }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Send this to \(agent)?")
                .serif(26, relativeTo: .title2)
                .accessibilityAddTraits(.isHeader)
            if !consent.reason.isEmpty {
                Text(consent.reason).font(.subheadline).foregroundStyle(Color.ink3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !consent.shares.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("It would share").font(.caption.weight(.semibold)).foregroundStyle(Color.ink2)
                    ConsentFlow(spacing: 6) {
                        ForEach(consent.shares, id: \.self) { share in
                            Text(share).font(.caption)
                                .foregroundStyle(Color.ink3)
                                .padding(.horizontal, 11).frame(minHeight: 28)
                                .background(Color.chip, in: Capsule())
                        }
                    }
                }
                .accessibilityElement(children: .combine)
            }
            if let message = store.consentAuthMessage {
                Label(message, systemImage: "exclamationmark.triangle")
                    .font(.footnote).foregroundStyle(Color.clayText)
                    .accessibilityIdentifier("consentAuthMessage")
            }
            VStack(spacing: 8) {
                Button { store.answerConsent(allow: true, remember: false) } label: {
                    Text("Send once").frame(maxWidth: .infinity)
                }
                .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
                Button { store.answerConsent(allow: true, remember: true) } label: {
                    Text("Always for this").frame(maxWidth: .infinity)
                }
                .buttonStyle(PillButtonStyle(height: 44))
                Button { store.answerConsent(allow: false, remember: false) } label: {
                    Text("Keep it local").frame(maxWidth: .infinity)
                }
                .buttonStyle(PillButtonStyle(height: 44))
            }
            .padding(.top, 4)
        }
        .padding(.horizontal, 20).padding(.top, 24).padding(.bottom, 12)
        // Fills the sheet at any height, so the paper reaches every edge at half height and at full height.
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color.paper.ignoresSafeArea())
        .halfSheetDetents()
        .presentationDragIndicator(.visible)
    }
}

/// Wraps its children onto new lines.
struct ConsentFlow: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, rowH: CGFloat = 0, maxX: CGFloat = 0
        for v in subviews {
            let s = v.sizeThatFits(.unspecified)
            if x > 0, x + s.width > width { y += rowH + spacing; x = 0; rowH = 0 }
            x += s.width + spacing; rowH = max(rowH, s.height); maxX = max(maxX, x - spacing)
        }
        return CGSize(width: min(width, maxX), height: y + rowH)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, rowH: CGFloat = 0
        for v in subviews {
            let s = v.sizeThatFits(.unspecified)
            if x > bounds.minX, x + s.width > bounds.maxX { y += rowH + spacing; x = bounds.minX; rowH = 0 }
            v.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(s))
            x += s.width + spacing; rowH = max(rowH, s.height)
        }
    }
}
