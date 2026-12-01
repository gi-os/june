import SwiftUI

// One view per CardView type. Each takes the data and a way to run a server action.

// MARK: Media

struct MediaCardView: View {
    let media: CardView.Media
    let actions: [Action]
    let busy: Bool
    let run: (Action) -> Void

    private func clock(_ s: Int) -> String { String(format: "%d:%02d", s / 60, s % 60) }

    private func position(start: Int, length: Int, now: Date) -> Int {
        var pos = start
        if media.playing, let at = media.positionAt { pos += max(0, Int(now.timeIntervalSince(at))) }
        return min(max(pos, 0), length)
    }

    private func symbol(_ action: Action) -> String? {
        switch action.label.lowercased() {
        case "play": "play.fill"
        case "pause": "pause.fill"
        case "next": "forward.fill"
        case "previous", "back": "backward.fill"
        default: nil
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) { content }
    }

    @ViewBuilder private var content: some View {
        HStack(alignment: .center, spacing: 12) {
            Group {
                if let image = media.image {
                    JuneImage(ref: image, size: .thumb)
                } else {
                    Color.chip.overlay(Image(systemName: "music.note").foregroundStyle(Color.ink2))
                }
            }
            .frame(width: 64, height: 64)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .accessibilityHidden(true)

            VStack(alignment: .leading, spacing: 4) {
                Text(media.title).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                Text(media.artist).font(.caption).foregroundStyle(Color.ink2)
                if let start = media.positionS, let len = media.lengthS, len > 0 {
                    // While playing, the bar moves on from `positionAt`; the server sends a new card on pause, skip or seek.
                    TimelineView(.periodic(from: .now, by: 1)) { context in
                        let pos = position(start: start, length: len, now: context.date)
                        VStack(alignment: .leading, spacing: 4) {
                            ProgressView(value: Double(pos), total: Double(len))
                                .tint(Color.clay)
                                .accessibilityHidden(true)
                            HStack {
                                Text(clock(pos)); Spacer(); Text(clock(len))
                            }
                            .font(.caption.monospacedDigit()).foregroundStyle(Color.ink2)
                            .accessibilityHidden(true)
                        }
                        // One element for the bar and both times, so the thin bar is not its own target.
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("Progress")
                        .accessibilityValue("\(clock(pos)) of \(clock(len))")
                    }
                }
            }
        }
        HStack(spacing: 6) {
            ForEach(actions) { action in
                Button { run(action) } label: {
                    if let name = symbol(action) {
                        Image(systemName: name).font(.system(size: 18)).frame(width: 44, height: 44)
                    } else {
                        Text(action.label).font(.subheadline.weight(.medium)).frame(minHeight: 44).padding(.horizontal, 8)
                    }
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.ink)
                .background(Color.paper, in: Capsule())
                .contentShape(Capsule())
                .accessibilityLabel(action.label)
                .disabled(busy)
            }
            Spacer(minLength: 0)
        }
    }
}

// MARK: Ticket

struct TicketCardView: View {
    let ticket: CardView.Ticket

    var body: some View {
        HStack(alignment: .top, spacing: 14) {
            VStack(alignment: .leading, spacing: 6) {
                Text(ticket.event).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                line("clock", CardTime.text(ticket.when))
                line("mappin.and.ellipse", ticket.location)
                if let seat = ticket.seat { line("ticket", seat) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let image = CodeImage.make(ticket.code, kind: ticket.codeKind) {
                Image(uiImage: image)
                    .interpolation(.none)
                    .resizable()
                    .scaledToFit()
                    .frame(width: ticket.codeKind == .qr ? 96 : 130, height: ticket.codeKind == .qr ? 96 : 60)
                    .padding(6)
                    .background(Color.white, in: RoundedRectangle(cornerRadius: 8))
                    .accessibilityLabel("Ticket code")
            }
        }
    }

    private func line(_ symbol: String, _ text: String) -> some View {
        Label { Text(text).font(.footnote).foregroundStyle(Color.ink2) } icon: {
            Image(systemName: symbol).font(.caption).foregroundStyle(Color.ink2)
        }
    }
}

// MARK: Order

struct OrderCardView: View {
    let order: CardView.Order

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(order.merchant).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                Text(order.items.joined(separator: ", ")).font(.footnote).foregroundStyle(Color.ink2)
            }
            HStack(alignment: .top, spacing: 0) {
                ForEach(Array(order.steps.enumerated()), id: \.offset) { i, name in
                    VStack(spacing: 5) {
                        HStack(spacing: 0) {
                            Rectangle().fill(i <= order.step && i > 0 ? Color.clay : Color.line).frame(height: 2)
                                .opacity(i == 0 ? 0 : 1)
                            Circle().fill(i <= order.step ? Color.clay : Color.line).frame(width: 12, height: 12)
                            Rectangle().fill(i < order.step ? Color.clay : Color.line).frame(height: 2)
                                .opacity(i == order.steps.count - 1 ? 0 : 1)
                        }
                        Text(name).font(.caption.weight(i == order.step ? .semibold : .regular))
                            .foregroundStyle(i == order.step ? Color.ink : Color.ink2)
                            .multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity)
                }
            }
            .animation(.easeInOut(duration: 0.4), value: order.step)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Order status")
            .accessibilityValue(order.steps.indices.contains(order.step) ? order.steps[order.step] : "")
            if let eta = order.eta {
                Text(CardTime.text(eta)).font(.footnote.weight(.medium)).foregroundStyle(Color.clayText)
            }
        }
    }
}

// MARK: Money

struct MoneyCardView: View {
    let money: CardView.MoneyCard
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline) {
                    Text(money.account).font(.footnote).foregroundStyle(Color.ink2)
                    Spacer()
                    Text(money.balance.formatted).serif(22, relativeTo: .title3).foregroundStyle(Color.ink)
                }
                if money.series.count > 1 {
                    Sparkline(series: money.series).frame(height: 44)
                }
                ForEach(money.recent.prefix(3)) { TransactionRow(transaction: $0) }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint("Opens your money")
    }
}

// MARK: Docs

struct DocsCardView: View {
    let docs: CardView.Docs

    private func symbol(_ kind: CardView.Docs.File.Kind) -> String {
        switch kind {
        case .doc: "doc.text"
        case .sheet: "tablecells"
        case .slides: "rectangle.on.rectangle"
        case .pdf: "doc.richtext"
        case .image: "photo"
        case .other: "doc"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(docs.files) { file in
                HStack(spacing: 10) {
                    Image(systemName: symbol(file.kind))
                        .frame(width: 32, height: 32)
                        .background(Color.chip, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .foregroundStyle(Color.ink3)
                    VStack(alignment: .leading, spacing: 0) {
                        Text(file.title).font(.subheadline).foregroundStyle(Color.ink)
                        Text(file.source.title).font(.caption).foregroundStyle(Color.ink2)
                    }
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}

// MARK: Place

struct PlaceCardView: View {
    let place: CardView.PlaceCard

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            if let image = place.image {
                JuneImage(ref: image, size: .thumb)
                    .frame(width: 72, height: 72)
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(place.name).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                Text(place.address).font(.footnote).foregroundStyle(Color.ink2)
                HStack(spacing: 8) {
                    if let rating = place.rating {
                        Label(String(format: "%.1f", rating), systemImage: "star.fill")
                            .font(.footnote).foregroundStyle(Color.ochreText)
                            .accessibilityLabel("Rated \(String(format: "%.1f", rating))")
                    }
                    if let price = place.price { Text(price).font(.footnote).foregroundStyle(Color.ink2) }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

// MARK: Photos

struct PhotosCardView: View {
    let photos: CardView.Photos
    @State private var viewing: ImageRef?

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(Array(photos.images.enumerated()), id: \.offset) { _, ref in
                    Button { viewing = ref } label: {
                        JuneImage(ref: ref, size: .thumb)
                            .frame(width: 88, height: 88)
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(ref.alt ?? "Photo")
                }
            }
        }
        .imageViewer($viewing)
    }
}

// MARK: Dispatcher

/// Draws a card's `view`. Plain cards and unknown types draw nothing here.
struct CardViewContent: View {
    let card: Card
    let view: CardView
    let busy: Bool
    let run: (Action) -> Void
    let openMoney: () -> Void

    var body: some View {
        switch view {
        case .media(let m): MediaCardView(media: m, actions: card.usableActions.filter { $0.kind == .server }, busy: busy, run: run)
        case .ticket(let t): TicketCardView(ticket: t)
        case .order(let o): OrderCardView(order: o)
        case .money(let m): MoneyCardView(money: m, open: openMoney)
        case .docs(let d): DocsCardView(docs: d)
        case .place(let p): PlaceCardView(place: p)
        case .photos(let p): PhotosCardView(photos: p)
        case .unknown: EmptyView()
        }
    }
}


/// `ticket.when` and `order.eta` are times in the contract; older text like "Ready at 8:10" shows as sent.
enum CardTime {
    static func text(_ raw: String) -> String {
        let plain = ISO8601DateFormatter()
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        guard let date = plain.date(from: raw) ?? fractional.date(from: raw) else { return raw }
        if Calendar.current.isDateInToday(date) { return date.formatted(.dateTime.hour().minute()) }
        return date.formatted(.dateTime.weekday(.abbreviated).month(.abbreviated).day().hour().minute())
    }
}
