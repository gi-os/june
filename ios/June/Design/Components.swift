import SwiftUI
import UIKit

/// A painting filling the screen, positioned like CSS object-fit: cover + object-position.
struct PaintingBackground: View {
    let name: String
    var focus: UnitPoint = .center

    var body: some View {
        GeometryReader { geo in
            let size = UIImage(named: name)?.size ?? CGSize(width: 4, height: 3)
            let scale = max(geo.size.width / size.width, geo.size.height / size.height)
            let w = size.width * scale, h = size.height * scale
            Image(name)
                .resizable()
                .frame(width: w, height: h)
                .offset(x: -(w - geo.size.width) * focus.x, y: -(h - geo.size.height) * focus.y)
                .frame(width: geo.size.width, height: geo.size.height, alignment: .topLeading)
                .clipped()
        }
        .ignoresSafeArea()
        .accessibilityHidden(true)
    }
}

/// Paper surface used for cards.
struct PaperCard<Content: View>: View {
    var radius: CGFloat = 20
    var fill: Color = .card
    var border: Color = .line
    @ViewBuilder var content: Content

    var body: some View {
        // The shadows belong to the paper only. On the whole card they also drew a halo under every letter.
        content
            .background {
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .fill(fill)
                    .shadow(color: Color(hex: 0x0A0E16, opacity: 0.12), radius: 2, y: 2)
                    .shadow(color: Color(hex: 0x0A0E16, opacity: 0.2), radius: 15, y: 12)
            }
            .overlay(RoundedRectangle(cornerRadius: radius, style: .continuous).stroke(border, lineWidth: 1))
    }
}

/// Pill button used on cards ("Show me", "Undo").
struct PillButtonStyle: ButtonStyle {
    var fill: Color = .paper
    var foreground: Color = .ink
    var height: CGFloat = 36

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.subheadline.weight(.medium))
            .foregroundStyle(foreground)
            .padding(.horizontal, 14)
            .frame(minHeight: height)
            .background(fill, in: Capsule())
            .overlay(Capsule().stroke(Color.line, lineWidth: 1))
            .opacity(configuration.isPressed ? 0.7 : 1)
    }
}

/// Round icon button with the paper look (search, gear).
struct RoundIconButton: View {
    let systemName: String
    let label: String
    var fill: Color = .card
    var foreground: Color = .ink
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 16, weight: .regular))
                .foregroundStyle(foreground)
                .frame(width: 44, height: 44)
                .background(fill, in: Circle())
                .overlay(Circle().stroke(Color.line, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }
}

/// Day divider with hairlines either side.
struct DayDivider: View {
    let label: String
    var body: some View {
        HStack(spacing: 10) {
            Rectangle().fill(Color.chipLine).frame(height: 1)
            Text(label).font(.footnote).foregroundStyle(Color.ink3).fixedSize()
            Rectangle().fill(Color.chipLine).frame(height: 1)
        }
    }
}

/// Ask or search bar used on Today and Map.
struct AskBar: View {
    let placeholder: String
    @Binding var text: String
    var trailingSymbol: String = "arrow.up"
    var trailingLabel: String = "Send"
    var showsMic: Bool = true
    var shadow: Color = Color(hex: 0x0A0E16, opacity: 0.2)
    var onMic: () -> Void = {}
    var onSubmit: () -> Void = {}

    var body: some View {
        HStack(spacing: 6) {
            TextField(placeholder, text: $text)
                .font(.subheadline)
                .foregroundStyle(Color.ink)
                .submitLabel(.send)
                .onSubmit(onSubmit)
                .accessibilityLabel(placeholder)
            if showsMic {
                Button(action: onMic) {
                    Image(systemName: "mic")
                        .font(.system(size: 16))
                        .foregroundStyle(Color.ink2)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("Talk")
            }
            PebbleButton(systemName: trailingSymbol, label: trailingLabel, action: onSubmit)
        }
        .padding(.leading, 18)
        .padding(.trailing, 4)
        .frame(minHeight: 52)
        .background(Color.card, in: Capsule())
        .overlay(Capsule().stroke(Color.line, lineWidth: 1))
        .shadow(color: shadow, radius: 13, y: 10)
    }
}
