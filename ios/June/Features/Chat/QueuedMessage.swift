import SwiftUI

/// Words for a message that waits its turn, kept apart so they can be tested. Position 1 is next.
enum QueueText {
    /// "Queued · next", "Queued · 2nd in line".
    static func line(position: Int) -> String {
        position <= 1 ? "Queued · next" : "Queued · \(ordinal(position)) in line"
    }

    /// One line under the first waiting message.
    static let answering = "June is still answering."

    /// What VoiceOver says for the bubble.
    static func speech(text: String, position: Int) -> String {
        let what = text.isEmpty ? "Queued photo" : "Queued message: \(text)"
        return "\(what). \(position <= 1 ? "Next in line" : "\(ordinal(position)) in line")."
    }

    static func ordinal(_ n: Int, locale: Locale = .autoupdatingCurrent) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .ordinal
        formatter.locale = locale
        return formatter.string(from: NSNumber(value: n)) ?? "\(n)"
    }
}

/// Where a waiting message stands, for the row that shows it.
struct QueuedInfo: Equatable {
    var position: Int
    /// The first one in line says that June is still answering, once.
    var isFirst: Bool
    var onTakeBack: () -> Void = {}

    static func == (a: QueuedInfo, b: QueuedInfo) -> Bool { a.position == b.position && a.isFirst == b.isFirst }
}

/// A message you sent while June was still answering: lighter than a sent one, with a clock and its place in line, and
/// "Take back" under it. It turns into a normal bubble in the same place the moment it goes out.
struct QueuedMessageBubble<Photos: View>: View {
    let text: String
    let info: QueuedInfo
    /// The photos sent with it (they open as they do on a sent message).
    @ViewBuilder var photos: () -> Photos
    @Environment(\.dynamicTypeSize) private var typeSize

    private var shape: UnevenRoundedRectangle {
        UnevenRoundedRectangle(topLeadingRadius: 18, bottomLeadingRadius: 18, bottomTrailingRadius: 6, topTrailingRadius: 18,
                               style: .continuous)
    }

    var body: some View {
        VStack(alignment: .trailing, spacing: 2) {
            photos()
            if !text.isEmpty {
                Text(text)
                    .font(.subheadline)
                    .foregroundStyle(Color.ink2)
                    .padding(.horizontal, 14).padding(.vertical, 10)
                    .background(Color.chip.opacity(0.35), in: shape)
                    .overlay(shape.strokeBorder(Color.ink3.opacity(0.7), style: StrokeStyle(lineWidth: 1.2, dash: [5, 3])))
                    .accessibilityLabel(QueueText.speech(text: text, position: info.position))
                    .accessibilityIdentifier("queuedBubble")
            } else {
                // A photo with no words: the line under it says what waits.
                Color.clear.frame(height: 0)
                    .accessibilityElement()
                    .accessibilityLabel(QueueText.speech(text: "", position: info.position))
                    .accessibilityIdentifier("queuedBubble")
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { status; takeBack }
                VStack(alignment: .trailing, spacing: 0) { status; takeBack }
            }
            .font(.caption)
            if info.isFirst {
                Text(QueueText.answering)
                    .font(.caption).foregroundStyle(Color.ink3)
                    .multilineTextAlignment(.trailing)
                    .accessibilityIdentifier("queuedAnswering")
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .padding(.leading, 60)
        .accessibilityElement(children: .contain)
    }

    private var status: some View {
        Label(QueueText.line(position: info.position), systemImage: "clock")
            .foregroundStyle(Color.ink2)
            .accessibilityHidden(true)       // the bubble's own label says it
    }

    private var takeBack: some View {
        Button("Take back", action: info.onTakeBack)
            .fontWeight(.semibold)
            .foregroundStyle(Color.clayText)
            .frame(minHeight: 44)
            .accessibilityHint("Cancels this message before June starts on it")
            .accessibilityIdentifier("takeBack")
    }
}
