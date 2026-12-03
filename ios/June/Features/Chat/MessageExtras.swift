import SwiftUI

/// Where June ran, the sources it used, and proposals it made. Shown under one of June's messages.
struct MessageExtras: View {
    @Environment(AppStore.self) private var store
    @Environment(\.openURL) private var openURL
    let message: Message

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let place = message.where {
                Text(place == .local ? "local" : "cloud")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(place == .local ? Color.sageText : Color.lilacText)
                    .padding(.horizontal, 8).frame(minHeight: 20)
                    .background(place == .local ? Color(hex: 0xE9F0E4) : Color(hex: 0xEDE6F3), in: Capsule())
                    .accessibilityLabel("Ran \(place == .local ? "locally" : "in the cloud")")
            }
            if let sources = message.sources, !sources.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Sources").font(.caption.weight(.semibold)).foregroundStyle(Color.ink2)
                    ConsentFlow(spacing: 6) {
                        ForEach(Array(sources.enumerated()), id: \.offset) { _, source in
                            sourceChip(source)
                        }
                    }
                }
            }
            ForEach(message.proposals ?? []) { proposal in
                proposalRow(proposal)
            }
        }
    }

    private func icon(_ kind: SourceRef.Kind) -> String {
        switch kind {
        case .mail: "envelope"
        case .chat, .message: "bubble.left"
        case .calendar: "calendar"
        case .note: "note.text"
        case .photo: "photo"
        case .file: "doc"
        case .task: "checklist"
        case .web: "globe"
        case .meeting: "person.2"
        case .app: "square.grid.2x2"
        case .activity: "clock.arrow.circlepath"
        case .other: "circle"
        }
    }

    @ViewBuilder private func sourceChip(_ source: SourceRef) -> some View {
        let label = HStack(spacing: 5) {
            Image(systemName: icon(source.kind)).font(.caption.weight(.semibold))
            Text(source.title).font(.caption).lineLimit(1)
        }
        .foregroundStyle(Color.ink3)
        .padding(.horizontal, 11)
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        let chip = label.background(Color.chip, in: Capsule()).padding(.vertical, 0)
        if source.kind == .web, let text = source.url, let url = URL(string: text) {
            Button { openURL(url) } label: { chip }
                .buttonStyle(.plain)
                .accessibilityLabel("Source, \(source.title)")
                .accessibilityHint("Opens the link")
        } else if source.kind == .note {
            Button { store.openPage(source.id) } label: { chip }
                .buttonStyle(.plain)
                .accessibilityLabel("Source, \(source.title)")
                .accessibilityHint("Opens the page")
        } else {
            chip.accessibilityElement(children: .combine)
        }
    }

    private func proposalRow(_ proposal: Proposal) -> some View {
        var parts = [proposal.title]
        if let cost = proposal.cost { parts.append(cost.formatted) }
        parts.append(status(proposal))
        let text = parts.joined(separator: " · ")
        return Button {
            store.perform(Action(id: "act_\(proposal.id)", label: "Review", kind: .approve, target: proposal.id))
        } label: {
            HStack(spacing: 8) {
                Image(systemName: "checkmark.seal").font(.footnote.weight(.semibold))
                Text(text).font(.subheadline).lineLimit(2).multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.caption.weight(.bold)).foregroundStyle(Color.ink2)
            }
            .foregroundStyle(Color.ink)
            .padding(.horizontal, 14).frame(minHeight: 44)
            .background(Color.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.line, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(text)
        .accessibilityHint("Opens the request")
    }

    private func status(_ p: Proposal) -> String {
        switch p.status {
        case .waiting: "Needs your OK"
        case .approved: "Approved"
        case .denied: "Denied"
        case .done: "Done"
        case .failed: "Did not work"
        case .expired: "Expired"
        }
    }
}
