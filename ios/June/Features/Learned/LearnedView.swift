import SwiftUI

struct LearnedView: View {
    @Environment(AppStore.self) private var store
    @State private var selectedID: String?
    @State private var headerHeight: CGFloat = 0
    @State private var topInset: CGFloat = 0

    private var nights: [Night] { store.nights }

    private var selected: Night? {
        if let selectedID, let n = nights.first(where: { $0.id == selectedID }) { return n }
        return nights.last(where: { !$0.changes.isEmpty }) ?? nights.last
    }

    var body: some View {
        ZStack {
            PaintingBackground(name: "SettingSun", focus: UnitPoint(x: 0.62, y: 0.5))
            Color.paper.opacity(0.1).ignoresSafeArea().allowsHitTesting(false)
            EdgeScrim(height: headerHeight)

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    header
                        // This page has no toolbar, so on a screen without a status bar on top (the Duo's outer
                        // screen) nothing keeps the title off the edge.
                        .padding(.top, max(6, 24 - topInset))
                        .padding(.bottom, 4)
                        .readHeight($headerHeight)
                    nightsRow.padding(.top, 10)
                    if let night = selected { details(night).padding(.top, 10) }
                }
            }
            .contentMargins(.bottom, 56, for: .scrollContent)
            .scrollIndicators(.hidden)
            .scrollEdgeEffectHidden(true, for: .bottom)
        }
        .onGeometryChange(for: CGFloat.self) { $0.safeAreaInsets.top } action: { topInset = $0 }
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationBarTitleDisplayMode(.inline)
        .task { await store.refreshNights() }
    }

    private static let words = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]

    /// "Nothing learned yet", "One change", "Two changes" up to "Nine changes", then "12 changes".
    static func changesLine(_ count: Int) -> String {
        switch count {
        case ..<1: "Nothing learned yet. June looks for patterns overnight and lists them here."
        case 1: "One change"
        case 2...9: "\(words[count]) changes"
        default: "\(count) changes"
        }
    }

    private var header: some View {
        let count = selected?.changes.count ?? 0
        return VStack(alignment: .leading, spacing: 6) {
            Text("Learned").serif(36, relativeTo: .largeTitle).accessibilityAddTraits(.isHeader)
            // Small text on the wash over the painting: ink, so it stays readable where the painting shows through.
            Text("While you slept").font(.footnote).foregroundStyle(Color.ink)
            ChangesRow(line: Self.changesLine(count),
                       retry: nights.isEmpty && store.nightsLoadFailed ? { Task { await store.refreshNights() } } : nil)
        }
        .padding(.horizontal, 20)
    }

    private func label(_ night: Night) -> String {
        night.date == store.todayKey && night.changes.isEmpty ? "Tonight" : DayKey.short(night.date)
    }

    private var nightsRow: some View {
        NightsRow(nights: nights, selectedID: selected?.id, label: label) { night in
            withAnimation(.snappy(duration: 0.25)) { selectedID = night.id }
        }
    }

    @ViewBuilder private func signalsRow(_ night: Night) -> some View {
        let s = night.signals
        let items: [String] = [
            s?.edits.map { "\($0) \($0 == 1 ? "edit" : "edits")" },
            s?.ratings.map { "\($0) \($0 == 1 ? "rating" : "ratings")" },
            s?.chats.map { "\($0) \($0 == 1 ? "chat" : "chats")" },
            s?.approvals.map { "\($0) \($0 == 1 ? "approval" : "approvals")" },
        ].compactMap { $0 }
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text("June learned from these").font(.caption).foregroundStyle(Color.ink2)
                ConsentFlow(spacing: 6) {
                    ForEach(items, id: \.self) { item in
                        Text(item).font(.caption.weight(.medium)).foregroundStyle(Color.ink3)
                            .padding(.horizontal, 11).frame(minHeight: 28)
                            .background(Color.card, in: Capsule())
                            .overlay(Capsule().stroke(Color.chipLine, lineWidth: 1))
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 4)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("June learned from these: \(items.joined(separator: ", "))")
        }
    }

    private func details(_ night: Night) -> some View {
        VStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 6) {
                Text(night.note).serif(20, italic: true, relativeTo: .title3)
                    .foregroundStyle(Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                if let score = night.score {
                    Text("Test score went from \(score.before) to \(score.after) · \(CountText.count(score.questions, "question"))")
                        .font(.caption).foregroundStyle(Color.ink2)
                }
                if let voice = night.voice?.summary {
                    Text(voice).font(.caption).foregroundStyle(Color.ink2)
                        .accessibilityIdentifier("nightVoice")
                }
                if let score = night.draftEditScore {
                    Text(score.summary).font(.caption).foregroundStyle(Color.ink2)
                        .accessibilityIdentifier("nightDraftEditScore")
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 14)
            .background {
                RoundedRectangle(cornerRadius: 20, style: .continuous).fill(Color.card)
                    .shadow(color: Color(hex: 0x14141E, opacity: 0.18), radius: 13, y: 10)
            }
            .overlay(RoundedRectangle(cornerRadius: 20, style: .continuous).stroke(Color.line, lineWidth: 1))

            signalsRow(night)

            ForEach(night.changes) { change in
                ChangeCard(change: change)
            }

            Label(store.staysHomeLine, systemImage: "lock")
                .font(.caption)
                .foregroundStyle(Color.ink3)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 12).padding(.vertical, 6)
                .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .frame(maxWidth: .infinity)
                .padding(.top, 2)
        }
        .padding(.horizontal, 16)
    }
}

extension DraftEditScore {
    var summary: String {
        "You changed about \(percent)% of each draft · \(drafts) \(drafts == 1 ? "draft" : "drafts") approved"
    }
}

private struct ChangeCard: View {
    @Environment(AppStore.self) private var store
    let change: Night.Change

    private var tag: (text: String, color: Color) {
        switch change.kind {
        case .habit: ("Habit", .ochreText)
        case .style: ("Style", .clayText)
        case .skill: ("New skill", .lilacText)
        case .model: ("Model", .sageText)
        case .wiki: ("Wiki", Color(hex: 0x3F5A75))
        }
    }

    var body: some View {
        let isUndone = store.undone.contains(change.id)
        let busy = store.undoing.contains(change.id)
        VStack(alignment: .leading, spacing: 2) {
            Text(tag.text).font(.caption.weight(.semibold)).foregroundStyle(tag.color)
            HStack(spacing: 10) {
                Text(change.text).font(.subheadline)
                    .foregroundStyle(isUndone ? Color.ink2 : Color.ink)
                    .strikethrough(isUndone)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if isUndone {
                    Text("Undone").font(.footnote.weight(.medium)).foregroundStyle(Color.ink2)
                        .frame(minHeight: 44)
                } else {
                    Button {
                        Task { await store.undo(change) }
                    } label: {
                        Text(change.undoLabel).font(.footnote.weight(.medium))
                    }
                    .buttonStyle(PillButtonStyle(height: 44))
                    .disabled(busy)
                    .opacity(busy ? 0.5 : 1)
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .background {
            RoundedRectangle(cornerRadius: 18, style: .continuous).fill(Color.card)
                .shadow(color: Color(hex: 0x14141E, opacity: 0.14), radius: 9, y: 6)
        }
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).stroke(Color.line, lineWidth: 1))
    }
}

/// The line about the changes and the way into "How you write": side by side, or the button under the line where the two do
/// not fit (large text sizes), so the line keeps the width it needs.
struct ChangesRow: View {
    let line: String
    /// Set when the nights could not be loaded: the row says so, with Try again, instead of the count.
    var retry: (() -> Void)?

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) { text; Spacer(minLength: 0); writeLink }
            VStack(alignment: .leading, spacing: 8) { text; writeLink }
        }
    }

    @ViewBuilder private var text: some View {
        if let retry {
            LoadFailedLine(text: "Could not load changes", retry: retry)
        } else {
            Text(line).font(.footnote).foregroundStyle(Color.ink)
        }
    }

    private var writeLink: some View {
        NavigationLink {
            WritingStyleView()
        } label: {
            Text("How you write")
        }
        .buttonStyle(PillButtonStyle(fill: .card, height: 44))
    }
}

/// One pebble and date for each night. In equal columns across the screen while every date fits its column; where one does not
/// (large text sizes, a small phone), the row scrolls sideways and no date is ever broken into letters.
struct NightsRow: View {
    let nights: [Night]
    let selectedID: String?
    let label: (Night) -> String
    let select: (Night) -> Void

    var body: some View {
        ViewThatFits(in: .horizontal) {
            EqualColumns { ForEach(nights) { column($0, fills: true) } }
            ScrollViewReader { proxy in
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(alignment: .bottom, spacing: 12) { ForEach(nights) { column($0, fills: false).id($0.id) } }
                        .padding(.horizontal, 4)
                }
                .onAppear {
                    if let target = selectedID ?? nights.last?.id { proxy.scrollTo(target, anchor: .center) }
                }
            }
        }
        .padding(.horizontal, 12)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Nights")
    }

    private func column(_ night: Night, fills: Bool) -> some View {
        let on = night.id == selectedID
        return Button { select(night) } label: {
            VStack(spacing: 8) {
                PebbleView(pebble: night.pebble, width: on ? 62 : 42, height: on ? 54 : 36)
                Text(label(night))
                    .font(.caption.weight(on ? .semibold : .medium))
                    .foregroundStyle(Color.ink)
                    .lineLimit(1).fixedSize()
                    .padding(.horizontal, 10).padding(.vertical, 5)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }
            .frame(maxWidth: fills ? .infinity : nil, minHeight: 104, alignment: .bottom)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Night of \(label(night))")
        .accessibilityAddTraits(on ? [.isSelected] : [])
    }
}

/// Columns of one width, the width of the widest, across what they are given. A row that needs more room than it is given says
/// so (its ideal width is every column at the widest), so a `ViewThatFits` can choose another layout.
private struct EqualColumns: Layout {
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let ideals = subviews.map { $0.sizeThatFits(.unspecified) }
        let needed = (ideals.map(\.width).max() ?? 0) * CGFloat(subviews.count)
        let offered = proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? needed
        return CGSize(width: max(needed, offered), height: ideals.map(\.height).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let column = bounds.width / CGFloat(max(subviews.count, 1))
        for (index, view) in subviews.enumerated() {
            view.place(at: CGPoint(x: bounds.minX + CGFloat(index) * column, y: bounds.minY), anchor: .topLeading,
                       proposal: ProposedViewSize(width: column, height: bounds.height))
        }
    }
}
