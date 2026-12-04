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
                    Image(systemName: "phone")
                        .font(.system(size: 16))
                        .foregroundStyle(Color.ink2)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("Call June")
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

/// The wash between a painting and the text over it at the top (a page's header) or the bottom of the screen.
/// It is even from the screen's edge to the far edge of what it sits behind, then fades out over a short distance.
/// Sized from that content, so it is the same on a small outer screen and on a tall one.
struct EdgeScrim: View {
    var edge: VerticalEdge = .top
    var color: Color = .paper
    /// Opacity at the screen's edge, and at the far edge of the content.
    var outer = 0.96
    var inner = 0.9
    /// How far the content reaches into the safe area from that edge.
    let height: CGFloat
    var fade: CGFloat = 36

    var body: some View {
        GeometryReader { geo in
            let insets = geo.safeAreaInsets
            let solid = (edge == .top ? insets.top : insets.bottom) + max(0, height)
            let total = solid + fade
            LinearGradient(stops: [.init(color: color.opacity(outer), location: 0),
                                   .init(color: color.opacity(inner), location: solid / total),
                                   .init(color: color.opacity(0), location: 1)],
                           startPoint: edge == .top ? .top : .bottom,
                           endPoint: edge == .top ? .bottom : .top)
                .frame(width: geo.size.width + insets.leading + insets.trailing, height: total)
                .offset(x: -insets.leading,
                        y: edge == .top ? -insets.top : geo.size.height + insets.bottom - total)
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

extension View {
    /// Reports this view's height, for a scrim that follows it.
    func readHeight(_ height: Binding<CGFloat>) -> some View {
        onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height.wrappedValue = $0 }
    }
}

extension EnvironmentValues {
    /// The height of the window the app is drawn in, safe areas included. RootView keeps it up to date as the window
    /// changes (rotating, folding an iPhone Duo, resizing in Stage Manager). Taken as tall until it is known.
    @Entry var windowHeight: CGFloat = .infinity
}

/// The detents of a sheet that opens at half height. In a window too short for a useful half sheet (the small outer
/// screen of an iPhone Duo, an iPhone on its side, a short Stage Manager window) it opens at full height instead.
/// Decided from the window's height at that moment, so a sheet that is open follows the window as it changes.
private struct HalfSheetDetents: ViewModifier {
    /// Below this window height, half a sheet shows about one row under its title.
    static let shortWindow: CGFloat = 700
    @Environment(\.windowHeight) private var windowHeight

    func body(content: Content) -> some View {
        content.presentationDetents(windowHeight < Self.shortWindow ? [.large] : [.medium, .large])
    }
}

extension View {
    /// A sheet that opens at half height and pulls up to full, or opens at full height where half would be too short.
    func halfSheetDetents() -> some View {
        modifier(HalfSheetDetents())
    }
}

/// A line of short parts joined by " · ". It never breaks inside a part, and never leaves a dot at the end or the start of a
/// line: when the parts do not fit on one line, each gets its own line and the dots go. Give it the font and the color.
struct SegmentedLine: View {
    let parts: [String]

    init(_ parts: [String]) { self.parts = parts }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            Text(parts.joined(separator: " · "))
            VStack(alignment: .leading, spacing: 2) {
                ForEach(Array(parts.enumerated()), id: \.offset) { Text($0.element) }
            }
        }
        // The same words whichever layout is drawn, so the line can be followed when the text size changes.
        .accessibilityElement(children: .combine)
        .accessibilityLabel(parts.joined(separator: " · "))
    }
}

extension View {
    /// The ground of a sheet's list or form: paper, as on every other page, whatever the system draws behind a list (its grey,
    /// or the glass of the sheet).
    func sheetGround() -> some View {
        scrollContentBackground(.hidden).background(Color.paper.ignoresSafeArea())
    }
}

/// A form on the sheets' paper ground with its rows as white cards, like Today's (the system draws them a little darker than the
/// paper in a half-height sheet).
struct SheetForm<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        Form { Group { content }.listRowBackground(Color.card) }.sheetGround()
    }
}

/// The same for a list.
struct SheetList<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        List { Group { content }.listRowBackground(Color.card) }.sheetGround()
    }
}

/// What a screen shows when its data could not be loaded: the words, and Try again. The same on every screen, so an empty
/// screen always means empty.
struct LoadFailedLine: View {
    let text: String
    let retry: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            Text(text).font(.footnote).foregroundStyle(Color.ink3)
            Button("Try again", action: retry).font(.footnote).frame(minHeight: 44)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("loadFailed")
    }
}
