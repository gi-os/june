import SwiftUI

struct TodayView: View {
    @Environment(AppStore.self) private var store
    @Environment(LiveCardsStore.self) private var live
    @Environment(\.juneWide) private var wide
    @State private var ask = ""
    @State private var showCall = false
    @State private var headerHeight: CGFloat = 0

    var body: some View {
        ZStack {
            PaintingBackground(name: "Sunrise", focus: UnitPoint(x: 0.44, y: 0.5))
            // Dark behind the name and the greeting, and no further: the cards have their own paper.
            EdgeScrim(color: Color(hex: 0x121620), outer: 0.78, inner: 0.72, height: headerHeight, fade: 48)

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    VStack(alignment: .leading, spacing: 0) {
                        header
                        greeting
                    }
                    .padding(.top, 6)
                    .padding(.bottom, 10)
                    .readHeight($headerHeight)
                    cards.padding(.top, 20)
                }
                .padding(.horizontal, 20)
            }
            .scrollIndicators(.hidden)
            .scrollEdgeEffectHidden(true, for: .bottom)
        }
        .safeAreaBar(edge: .bottom, spacing: 0) {
            AskBar(placeholder: "Ask anything", text: $ask,
                   onMic: { showCall = true },
                   onSubmit: sendAsk)
                .padding(.horizontal, 16)
                .padding(.bottom, 8)
        }
        .toolbar {
            // On wide layouts the tab bar floats over the middle of the window, on top of this page's
            // trailing toolbar slot, so the button sits in the header there.
            if !wide {
                ToolbarItem(placement: .topBarTrailing) { settingsButton }
            }
        }
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationBarTitleDisplayMode(.inline)
        .fullScreenCover(isPresented: $showCall) { CallView() }
        .onAppear { live.start() }
        .onDisappear { live.stop() }
        .task {
            // Launch arguments for screenshots: `-JuneProposal <id>`.
            if let id = LaunchFlags.string("JuneProposal") {
                try? await Task.sleep(for: .milliseconds(800))
                store.proposalRoute = id
            }
        }
    }

    /// Moves to Chat only once the store has taken the question; otherwise the text stays here.
    private func sendAsk() {
        guard store.submit(ask) else { return }
        ask = ""
        store.tab = .chat
    }

    private var header: some View {
        HStack(spacing: 10) {
            Text("june").serif(28, relativeTo: .title)
            Spacer()
            PebbleView(pebble: .clay, width: 30, height: 26)
            if wide { settingsButton }
        }
        .foregroundStyle(Color.cream)
    }

    private var settingsButton: some View {
        Button { store.showSettings = true } label: { Image(systemName: "gearshape") }
            .accessibilityLabel("Settings")
    }

    private var greeting: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(live.greeting.isEmpty ? (store.today?.greeting ?? Greeting.text()) : live.greeting)
                .serif(46, relativeTo: .largeTitle)
                .foregroundStyle(Color.cream)
                .shadow(color: Color(hex: 0x0A0E16, opacity: 0.35), radius: 6, y: 1)
                .accessibilityAddTraits(.isHeader)
            if let today = store.today {
                SegmentedLine(LineText.parts("\(DayKey.long(live.date.isEmpty ? today.date : live.date)) · \(live.summary.isEmpty ? today.summary : live.summary)",
                                             keepNumbersWithNouns: true))
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Color.cream)
                    .shadow(color: Color(hex: 0x0A0E16, opacity: 0.5), radius: 3, y: 1)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(Color(hex: 0x121620, opacity: 0.5), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .padding(.leading, -8)
            } else if let error = store.errorMessage {
                Text(error).font(.subheadline.weight(.medium)).foregroundStyle(Color.cream)
            }
            if live.hasLoaded, live.cards.isEmpty, store.today != nil {
                Text("Nothing new right now. Cards from June show up here.")
                    .font(.subheadline).foregroundStyle(Color.cream)
                    .shadow(color: Color(hex: 0x0A0E16, opacity: 0.5), radius: 3, y: 1)
            }
        }
        .padding(.top, 40)
    }

    private var cards: some View {
        let list = live.hasLoaded ? live.cards : (store.today?.cards ?? [])
        return VStack(spacing: 12) {
            ForEach(Array(list.enumerated()), id: \.element.id) { index, card in
                TodayCardView(card: card, openMoney: { store.moneyRoute = true })
                    .padding(.trailing, [14.0, 0, 6][index % 3])
                    .padding(.leading, [0.0, 14, 0][index % 3])
                    .transition(.opacity)
            }
        }
        .animation(.easeInOut(duration: 0.35), value: list.map(\.id))
    }
}

private extension View {
    /// Names a button for the UI tests. Buttons without a name keep being found by their label.
    @ViewBuilder func optionalIdentifier(_ id: String?) -> some View {
        if let id { accessibilityIdentifier(id) } else { self }
    }
}

struct TodayCardView: View {
    @Environment(AppStore.self) private var store
    @Environment(LiveCardsStore.self) private var live
    @Environment(ActionsStore.self) private var actions
    @Environment(ThreadsStore.self) private var threads
    @Environment(\.dynamicTypeSize) private var typeSize
    let card: Card
    var openMoney: () -> Void = {}
    @State private var viewing: ImageRef?

    private func run(_ action: Action) {
        if action.kind == .server { Task { await live.perform(action, on: card) } } else { store.perform(action, card: card) }
    }

    var body: some View {
        let rating = store.rating(for: card.id)
        PaperCard {
            VStack(alignment: .leading, spacing: 0) {
                TagRow { tag; badge }

                HStack(alignment: .top, spacing: 12) {
                    VStack(alignment: .leading, spacing: 0) {
                        Text(card.title)
                            .serif(21, relativeTo: .title3)
                            .foregroundStyle(Color.ink)
                            .fixedSize(horizontal: false, vertical: true)

                        if let body = card.body {
                            // A preview: the full text (a draft, for example) opens from the card's action.
                            Text(body).font(.subheadline).foregroundStyle(Color.ink2).padding(.top, 4)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    if let image = card.image {
                        Button { viewing = image } label: {
                            JuneImage(ref: image, size: .thumb)
                                .frame(width: 72, height: 72)
                                .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                                .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.line, lineWidth: 1))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(image.alt ?? "Photo")
                        .accessibilityHint("Opens the photo")
                    }
                }
                .padding(.top, 6)

                if let stream = card.stream { StreamNote(stream: stream, sources: card.sources).padding(.top, 8) }

                if let view = card.view {
                    CardViewContent(card: card, view: view, busy: live.busy.contains(card.id), run: run, openMoney: openMoney)
                        .padding(.top, 10)
                }

                if typeSize.isAccessibilitySize {
                    // Beside the buttons there is no room for the three icons at these sizes, and a row that does not fit
                    // makes the whole page wider than the screen. The buttons take the width and the icons sit under them.
                    VStack(alignment: .leading, spacing: 4) {
                        actionButtons
                        HStack(spacing: 4) {
                            Spacer(minLength: 0)
                            askButton
                            ratingButton(.up, current: rating)
                            ratingButton(.down, current: rating)
                        }
                    }
                    .padding(.top, 10)
                } else {
                    HStack(alignment: .top, spacing: 4) {
                        actionButtons
                        Spacer(minLength: 0)
                        askButton
                        ratingButton(.up, current: rating)
                        ratingButton(.down, current: rating)
                    }
                    .padding(.top, 10)
                }
            }
            .padding(EdgeInsets(top: 14, leading: 16, bottom: 10, trailing: 14))
        }
        .imageViewer($viewing)
        .task(id: card.proposalId) {
            // The badge needs the proposal's real status, which this store may not have seen yet.
            if let id = card.proposalId, actions.proposal(id) == nil { await actions.load(proposal: id) }
        }
    }

    private var actionButtons: some View {
        // At the largest sizes a long label wraps inside its button, so no button is wider than the card.
        FlowLayout(spacing: 8, fitsWideItems: typeSize.isAccessibilitySize) {
            ForEach(buttonActions) { action in
                Button { run(action) } label: {
                    // Done on a reminder is the card's main action.
                    if isDone(action) { Label(action.label, systemImage: "checkmark") } else { Text(action.label) }
                }
                .buttonStyle(PillButtonStyle(fill: action.kind == .approve || isDone(action) ? .ink : .paper,
                                             foreground: action.kind == .approve || isDone(action) ? .cream : .ink,
                                             height: 44))
                .optionalIdentifier(isDone(action) ? "cardDone_\(card.id)" : nil)
                .disabled(live.busy.contains(card.id))
            }
        }
    }

    private var tag: some View {
        HStack(spacing: 7) {
            Circle().fill(card.pebble.tagDot).frame(width: 8, height: 8).accessibilityHidden(true)
            Text(card.tag).font(.caption.weight(.semibold))
        }
        .foregroundStyle(card.pebble.tagText)
    }

    @ViewBuilder private var badge: some View {
        if let badge = proposalBadge {
            Text(badge).font(.caption.weight(.semibold))
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(Color.ochre.opacity(0.3), in: Capsule())
                .foregroundStyle(Color.ochreText)
        }
    }

    /// The proposal this card points at, as the store last heard of it.
    private var proposal: Proposal? { card.proposalId.flatMap { actions.proposal($0) } }

    /// "Needs your OK" until the proposal is decided, then what became of it.
    private var proposalBadge: String? {
        guard card.proposalId != nil else { return nil }
        switch proposal?.status ?? .waiting {
        case .waiting: return "Needs your OK"
        case .approved: return "Approved"
        case .done: return "Done"
        case .failed: return "Failed"
        case .denied: return "Denied"
        case .expired: return "Expired"
        }
    }

    private func isDone(_ action: Action) -> Bool { card.kind == .reminder && action.kind == .server }

    /// Media controls draw inside the media view; every other usable action is a button here.
    /// Once the proposal is decided, its review button goes away.
    private var buttonActions: [Action] {
        var list = card.usableActions
        if let stream = card.stream { list = StreamNote.actions(list, stream: stream) }
        if case .media = card.view { list = list.filter { $0.kind != .server } }
        if let status = proposal?.status, status != .waiting { list = list.filter { $0.kind != .approve } }
        return list
    }

    /// "Ask about this card" opens a side thread that starts from the card (contract 0.11). A card that has one opens it.
    @ViewBuilder private var askButton: some View {
        if threads.available == true {
            let known = card.threadId ?? threads.existing(.card, card.id)
            Button {
                Task {
                    if let known, let thread = threads.threads.first(where: { $0.id == known }) { threads.show(thread) }
                    else { await threads.start(.card, id: card.id, title: card.title) }
                }
            } label: {
                Image(systemName: known == nil ? "text.bubble" : "text.bubble.fill")
                    .font(.system(size: 17))
                    .foregroundStyle(Color.ink2)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(known == nil ? "Ask about this card" : "Open the thread about this card")
            .accessibilityIdentifier("askAbout-\(card.id)")
        }
    }

    private func ratingButton(_ value: Rating, current: Rating?) -> some View {
        let on = current == value
        let up = value == .up
        return Button {
            store.rate(card: card.id, value)
        } label: {
            Image(systemName: on ? (up ? "hand.thumbsup.fill" : "hand.thumbsdown.fill")
                                 : (up ? "hand.thumbsup" : "hand.thumbsdown"))
                .font(.system(size: 17))
                .foregroundStyle(on ? (up ? Color(hex: 0x3F5A39) : Color(hex: 0x8A3F24)) : Color.ink2)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
                .background(on ? (up ? Color(hex: 0xE3ECDD) : Color(hex: 0xF3E1D8)) : .clear, in: Circle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(up ? "Useful" : "Not useful")
        .accessibilityAddTraits(on ? [.isSelected] : [])
    }
}

/// A card's tag at the left and its badge at the right of one row. When the two do not fit side by side (the text is
/// larger), the badge goes under the tag, and a text wider than the card wraps. It is one layout with the same two views
/// in both cases, not two layouts to choose from, so each keeps its place in the tree while the text grows and the
/// Dynamic Type check can follow it.
private struct TagRow: Layout {
    var spacing: CGFloat = 8
    var stackedSpacing: CGFloat = 6

    /// Where the views go for a row `width` wide.
    private struct Arrangement {
        var size: CGSize
        var frames: [CGRect]
        var proposals: [ProposedViewSize]
    }

    private func arrange(width proposed: CGFloat?, subviews: Subviews) -> Arrangement {
        let width = proposed.flatMap { $0.isFinite ? $0 : nil }
        let ideal = subviews.map { $0.sizeThatFits(.unspecified) }
        guard let first = ideal.first else { return Arrangement(size: .zero, frames: [], proposals: []) }
        guard ideal.count > 1 else {
            // A card with a tag and no badge.
            let own = subviews[0].sizeThatFits(ProposedViewSize(width: width, height: nil))
            return Arrangement(size: CGSize(width: width ?? first.width, height: own.height),
                               frames: [CGRect(origin: .zero, size: own)],
                               proposals: [ProposedViewSize(width: width, height: nil)])
        }
        let side = ideal[0].width + spacing + ideal[1].width
        if let width, side > width {
            // Two rows: each text takes the width of the card at most, and wraps when it is wider.
            let wrap = ProposedViewSize(width: width, height: nil)
            let tag = subviews[0].sizeThatFits(wrap)
            let badge = subviews[1].sizeThatFits(wrap)
            return Arrangement(
                size: CGSize(width: width, height: tag.height + stackedSpacing + badge.height),
                frames: [CGRect(origin: .zero, size: tag),
                         CGRect(x: 0, y: tag.height + stackedSpacing, width: badge.width, height: badge.height)],
                proposals: [wrap, wrap])
        }
        // One row: the tag at the left, the badge at the right, both centered on the row.
        let rowWidth = width ?? side
        let height = max(ideal[0].height, ideal[1].height)
        return Arrangement(
            size: CGSize(width: rowWidth, height: height),
            frames: [CGRect(x: 0, y: (height - ideal[0].height) / 2, width: ideal[0].width, height: ideal[0].height),
                     CGRect(x: rowWidth - ideal[1].width, y: (height - ideal[1].height) / 2,
                            width: ideal[1].width, height: ideal[1].height)],
            proposals: [.unspecified, .unspecified])
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(width: proposal.width, subviews: subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let result = arrange(width: bounds.width, subviews: subviews)
        for (index, frame) in result.frames.enumerated() {
            subviews[index].place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                                  proposal: result.proposals[index])
        }
    }
}

/// What a stream card rests on, or that it was not checked against its sources, and whether you kept it (contract 0.11, The stream).
struct StreamNote: View {
    let stream: StreamInfo
    let sources: [SourceRef]

    var body: some View {
        let text = Self.text(stream, sources: sources)
        HStack(spacing: 6) {
            Image(systemName: stream.isChecked ? "checkmark.circle" : "exclamationmark.circle").accessibilityHidden(true)
            Text(text)
        }
        .font(.caption)
        .foregroundStyle(stream.isChecked ? Color.ink3 : Color.ochreText)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("streamNote")
    }

    /// "Not checked", or "Based on Mail and Calendar". A kept card says so, and a note from an app names the app. "Could not" is how
    /// a failure is said in this app, and a card that was not checked is not one.
    static func text(_ stream: StreamInfo, sources: [SourceRef]) -> String {
        var parts: [String] = []
        if let app = stream.app { parts.append("From \(app.title)") }
        if !stream.isChecked {
            parts.append("Not checked")
        } else if !sources.isEmpty {
            let names = sources.prefix(3).map(\.title)
            let list = names.count == 1 ? names[0] : names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1]
            parts.append("Based on \(list)")
        }
        if stream.isKept { parts.append("Kept") }
        return parts.joined(separator: " · ")
    }

    /// The buttons to draw. A card June couldn't check offers only Keep and Not now, and nothing acts on it. A kept card drops Keep.
    static func actions(_ list: [Action], stream: StreamInfo) -> [Action] {
        var out = list
        if !stream.isChecked { out = out.filter { $0.id == StreamAction.keep || $0.id == StreamAction.notNow } }
        if stream.isKept { out = out.filter { $0.id != StreamAction.keep } }
        // Keep and Not now come last, in that order, whatever the server sent first.
        let choices = [StreamAction.keep, StreamAction.notNow]
        return out.filter { !choices.contains($0.id) } + choices.compactMap { id in out.first { $0.id == id } }
    }
}
