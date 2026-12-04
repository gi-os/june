import SwiftUI
import Testing
import UIKit
@testable import June

/// The commands above the message field stay readable at the largest text size (issue 617).
@MainActor
struct SlashChipsTests {
    /// An iPhone's width less the 16 pt of padding on each side of the composer.
    private let phone: CGFloat = 370

    private func size<V: View>(_ view: V, width: CGFloat, at type: DynamicTypeSize) -> CGSize {
        UIHostingController(rootView: view.environment(\.dynamicTypeSize, type))
            .sizeThatFits(in: CGSize(width: width, height: 10_000))
    }

    /// A chip on its own has all the room it needs, so its height is that of one line.
    private func oneLine(at type: DynamicTypeSize) -> CGFloat {
        size(SlashChip(command: "/remember"), width: 10_000, at: type).height
    }

    @Test func atTheLargestSizeNoChipIsBrokenIntoLines() {
        let row = size(SlashChips { _ in }, width: phone, at: .accessibility5)
        let line = oneLine(at: .accessibility5)
        #expect(row.height <= line + 0.5, "The row is \(row.height) pt high, one line is \(line)")
        #expect(row.width <= phone + 0.5, "The row is \(row.width) pt wide")
    }

    @Test func atTheDefaultSizeTheChipsAreOneRowThatHugsItsContent() {
        let row = size(SlashChips { _ in }, width: phone, at: .large)
        #expect(row.height <= oneLine(at: .large) + 0.5)
        // The plain row takes only what the chips need; the sideways scrolling one takes the whole width.
        #expect(row.width < phone, "The row is \(row.width) pt wide")
    }
}
