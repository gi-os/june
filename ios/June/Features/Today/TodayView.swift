import SwiftUI

struct TodayView: View {
    @Environment(AppStore.self) private var store
    @State private var ask = ""
    @State private var showCall = false

    var body: some View {
        ZStack {
            PaintingBackground(name: "Sunrise", focus: UnitPoint(x: 0.44, y: 0.5))
            LinearGradient(stops: [.init(color: Color(hex: 0x121620, opacity: 0.55), location: 0),
                                   .init(color: Color(hex: 0x121620, opacity: 0.28), location: 0.55),
                                   .init(color: .clear, location: 1)],
                           startPoint: .top, endPoint: .bottom)
                .frame(height: 300)
                .frame(maxHeight: .infinity, alignment: .top)
                .ignoresSafeArea()
                .allowsHitTesting(false)

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    header
                    greeting
                    cards.padding(.top, 30)
                }
                .padding(.horizontal, 20)
                .padding(.top, 6)
            }
            .scrollIndicators(.hidden)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 0) {
                AskBar(placeholder: "Ask anything", text: $ask,
                       onMic: { showCall = true },
                       onSubmit: sendAsk)
                    .padding(.horizontal, 16)
                Color.clear.frame(height: JuneLayout.tabBarReserve)
            }
        }
        .fullScreenCover(isPresented: $showCall) { CallView() }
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
            Text("Awake").font(.caption.weight(.medium))
            PebbleView(pebble: .clay, width: 30, height: 26)
            Button {
                store.showSettings = true
            } label: {
                Image(systemName: "gearshape")
                    .font(.system(size: 16))
                    .frame(width: 44, height: 44)
                    .background(Color.white.opacity(0.18), in: Circle())
            }
            .accessibilityLabel("Settings")
        }
        .foregroundStyle(Color.cream)
    }

    private var greeting: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(store.today?.greeting ?? "Good morning.")
                .serif(46, relativeTo: .largeTitle)
                .foregroundStyle(Color.cream)
                .shadow(color: Color(hex: 0x0A0E16, opacity: 0.35), radius: 6, y: 1)
                .accessibilityAddTraits(.isHeader)
            if let today = store.today {
                Text("\(DayKey.long(today.date)) · \(today.summary)")
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Color.cream)
                    .shadow(color: Color(hex: 0x0A0E16, opacity: 0.5), radius: 3, y: 1)
            } else if let error = store.errorMessage {
                Text(error).font(.subheadline.weight(.medium)).foregroundStyle(Color.cream)
            }
        }
        .padding(.top, 40)
    }

    private var cards: some View {
        VStack(spacing: 12) {
            ForEach(Array((store.today?.cards ?? []).enumerated()), id: \.element.id) { index, card in
                TodayCardView(card: card)
                    .padding(.trailing, [14.0, 0, 6][index % 3])
                    .padding(.leading, [0.0, 14, 0][index % 3])
            }
        }
    }
}

struct TodayCardView: View {
    @Environment(AppStore.self) private var store
    let card: Card
    @State private var viewing: ImageRef?

    var body: some View {
        let rating = store.rating(for: card.id)
        PaperCard {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 7) {
                    Circle().fill(card.pebble.tagDot).frame(width: 8, height: 8)
                    Text(card.tag).font(.caption.weight(.semibold))
                }
                .foregroundStyle(card.pebble.tagText)
                .accessibilityElement(children: .combine)

                HStack(alignment: .top, spacing: 12) {
                    VStack(alignment: .leading, spacing: 0) {
                        Text(card.title)
                            .serif(21, relativeTo: .title3)
                            .foregroundStyle(Color.ink)
                            .fixedSize(horizontal: false, vertical: true)

                        if let body = card.body {
                            // A preview: the full text (a draft, for example) opens from the card's action.
                            Text(body).font(.subheadline).foregroundStyle(Color.ink2).padding(.top, 4)
                                .lineLimit(2)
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

                HStack(spacing: 4) {
                    if let action = card.usableActions.first {
                        Button(action.label) { store.perform(action, card: card) }
                            .buttonStyle(PillButtonStyle())
                    }
                    Spacer(minLength: 0)
                    ratingButton(.up, current: rating)
                    ratingButton(.down, current: rating)
                }
                .padding(.top, 10)
            }
            .padding(EdgeInsets(top: 14, leading: 16, bottom: 10, trailing: 14))
        }
        .imageViewer($viewing)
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
                .background(on ? (up ? Color(hex: 0xE3ECDD) : Color(hex: 0xF3E1D8)) : .clear, in: Circle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(up ? "Useful" : "Not useful")
        .accessibilityAddTraits(on ? [.isSelected] : [])
    }
}
