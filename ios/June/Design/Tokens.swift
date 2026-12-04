import SwiftUI
import UIKit

// Colors from docs/design.md plus the few extra tints the mockups use.
extension Color {
    init(hex: UInt32, opacity: Double = 1) {
        self.init(.sRGB,
                  red: Double((hex >> 16) & 0xFF) / 255,
                  green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255,
                  opacity: opacity)
    }

    static let paper = Color(hex: 0xF5EFE6)
    static let card = Color(hex: 0xFFFCF7)
    static let line = Color(hex: 0xE8DFD3)
    static let ink = Color(hex: 0x2A2420)
    static let ink2 = Color(hex: 0x645A51)
    static let ink3 = Color(hex: 0x4F463F)
    static let clay = Color(hex: 0xB8613F)
    static let clayText = Color(hex: 0x9A4B2E)
    static let ochre = Color(hex: 0xE2B56B)
    static let sage = Color(hex: 0xA9BCA0)
    static let mist = Color(hex: 0x9DB4C8)
    static let lilac = Color(hex: 0xC3B2D3)

    // Mockup extras
    static let chip = Color(hex: 0xEFE6DA)
    static let chipLine = Color(hex: 0xE2D8CB)
    static let cream = Color(hex: 0xFFF8EE)
    static let gridPaper = Color(hex: 0xFBF7EF)
    static let sageText = Color(hex: 0x4E6A47)
    static let sageDeep = Color(hex: 0x5E7A56)
    static let lilacText = Color(hex: 0x6A5684)
    static let ochreText = Color(hex: 0x7A5418)
}

extension Pebble {
    /// Radial gradient stops, light at top left (see design.md "Pebbles").
    var stops: [Gradient.Stop] {
        switch self {
        case .clay: [.init(color: Color(hex: 0xF2C1A6), location: 0), .init(color: Color(hex: 0xD98E69), location: 0.38),
                     .init(color: Color(hex: 0xB8613F), location: 0.78), .init(color: Color(hex: 0x9A4B2E), location: 1)]
        case .sage: [.init(color: Color(hex: 0xE4ECDD), location: 0), .init(color: Color(hex: 0xA9BCA0), location: 0.42),
                     .init(color: Color(hex: 0x7F9676), location: 0.8), .init(color: Color(hex: 0x6A8062), location: 1)]
        case .ochre: [.init(color: Color(hex: 0xF8E5C2), location: 0), .init(color: Color(hex: 0xE2B56B), location: 0.42),
                      .init(color: Color(hex: 0xC9933F), location: 0.8), .init(color: Color(hex: 0xA87828), location: 1)]
        case .lilac: [.init(color: Color(hex: 0xEEE7F4), location: 0), .init(color: Color(hex: 0xC3B2D3), location: 0.42),
                      .init(color: Color(hex: 0x9F8AB5), location: 0.8), .init(color: Color(hex: 0x85709B), location: 1)]
        case .mist: [.init(color: Color(hex: 0xE6EEF5), location: 0), .init(color: Color(hex: 0x9DB4C8), location: 0.45),
                     .init(color: Color(hex: 0x6F8AA3), location: 0.85), .init(color: Color(hex: 0x5D7690), location: 1)]
        }
    }

    var shadowTint: Color {
        switch self {
        case .clay: Color(hex: 0x501F0F)
        case .sage: Color(hex: 0x233020)
        case .ochre: Color(hex: 0x5A3C0F)
        case .lilac: Color(hex: 0x2E2140)
        case .mist: Color(hex: 0x1C2C3C)
        }
    }

    /// Text color and dot color for a card tag.
    var tagText: Color {
        switch self {
        case .clay: .clayText
        case .sage: .sageText
        case .lilac: .lilacText
        case .ochre: .ochreText
        case .mist: Color(hex: 0x3F5A75)
        }
    }

    var tagDot: Color {
        switch self {
        case .clay: .clay
        case .sage: Color(hex: 0x7F9676)
        case .lilac: Color(hex: 0x9F8AB5)
        case .ochre: Color(hex: 0xC9933F)
        case .mist: Color(hex: 0x6F8AA3)
        }
    }

    /// Ink color for day entries and handwriting.
    var inkColor: Color {
        switch self {
        case .clay: .clayText
        case .sage: Color(hex: 0x3F5A39)
        case .lilac: Color(hex: 0x5E4A75)
        case .ochre: .ochreText
        case .mist: Color(hex: 0x3F5A75)
        }
    }
}

// MARK: Fonts

extension Font {
    /// Handwriting. Bradley Hand for now (design.md).
    static func hand(_ size: CGFloat, relativeTo style: Font.TextStyle = .body) -> Font {
        .custom("BradleyHandITCTT-Bold", size: size, relativeTo: style)
    }

    /// Monospaced, scales with Dynamic Type.
    static func mono(_ style: Font.TextStyle = .caption) -> Font {
        .system(style, design: .monospaced)
    }
}

private struct SerifModifier: ViewModifier {
    @ScaledMetric private var size: CGFloat
    let italic: Bool

    init(size: CGFloat, italic: Bool, style: Font.TextStyle) {
        _size = ScaledMetric(wrappedValue: size, relativeTo: style)
        self.italic = italic
    }

    func body(content: Content) -> some View {
        let font = Font.system(size: size, design: .serif)
        content.font(italic ? font.italic() : font)
    }
}

extension View {
    /// June's voice: system serif, scales with Dynamic Type.
    func serif(_ size: CGFloat, italic: Bool = false, relativeTo style: Font.TextStyle = .body) -> some View {
        modifier(SerifModifier(size: size, italic: italic, style: style))
    }
}

// MARK: Dates (plain "yyyy-MM-dd" strings from the API)

enum DayKey {
    static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.locale = Locale(identifier: "en_US_POSIX")
        return c
    }()

    static func date(_ key: String) -> Date? {
        let p = key.split(separator: "-").compactMap { Int($0) }
        guard p.count == 3 else { return nil }
        return calendar.date(from: DateComponents(year: p[0], month: p[1], day: p[2], hour: 12))
    }

    static func key(_ date: Date) -> String {
        let c = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }

    static func shift(_ key: String, days: Int) -> String {
        guard let d = date(key), let s = calendar.date(byAdding: .day, value: days, to: d) else { return key }
        return Self.key(s)
    }

    /// What is shown follows the phone's own region and clock; only the keys above are fixed.
    private static func fmt(_ d: Date, _ style: Date.FormatStyle, _ locale: Locale) -> String {
        d.formatted(style.locale(locale))
    }

    /// "Nov 24"
    static func short(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.month(.abbreviated).day(), locale)
    }

    /// "Monday, Nov 30"
    static func long(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.weekday(.wide).month(.abbreviated).day(), locale)
    }

    static func weekdayShort(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.weekday(.abbreviated), locale)
    }

    static func weekdayWide(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.weekday(.wide), locale)
    }

    static func dayNumber(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.day(), locale)
    }

    static func monthYear(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.month(.wide).year(), locale)
    }

    static func ariaDay(_ key: String, locale: Locale = .autoupdatingCurrent) -> String {
        guard let d = date(key) else { return key }
        return fmt(d, .dateTime.weekday(.wide).day().month(.wide), locale)
    }
}
