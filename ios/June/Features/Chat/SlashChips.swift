import SwiftUI

/// One of the commands above the message field.
struct SlashChip: View {
    let command: String
    var pick: (String) -> Void = { _ in }

    var body: some View {
        Button { pick(command) } label: {
            Text(command)
                .font(.mono())
                .foregroundStyle(Color.ink3)
                // A command is one word: it keeps its own width, never squeezed into pieces.
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, 12)
                .frame(minHeight: 32)
                .background(Color.card.opacity(0.75), in: Capsule())
                .overlay(Capsule().stroke(Color.chipLine, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Command \(command)")
    }
}

/// The commands above the message field, in one row. Where the row does not fit (large text sizes) it scrolls sideways.
struct SlashChips: View {
    static let commands = ["/remember", "/brief", "/map"]
    var pick: (String) -> Void

    var body: some View {
        ViewThatFits(in: .horizontal) {
            row
            ScrollView(.horizontal, showsIndicators: false) { row }
                .scrollClipDisabled()
        }
    }

    private var row: some View {
        HStack(spacing: 6) {
            ForEach(Self.commands, id: \.self) { command in
                SlashChip(command: command, pick: pick)
            }
        }
    }
}
