import SwiftUI
import Testing
import UIKit
@testable import June

/// Small things in the pictures (issue 648): lines that break only between their parts, and a number kept with its noun.
struct LineTextTests {
    private let nb = "\u{00A0}"

    @Test func aLineSplitsAtItsDots() {
        #expect(LineText.parts("Everything · 4 boards · 19 pages") == ["Everything", "4 boards", "19 pages"])
        #expect(LineText.parts("5 places") == ["5 places"])
        #expect(LineText.parts("").isEmpty)
    }

    @Test func aNumberStaysWithItsNoun() {
        #expect(LineText.parts("Monday, Nov 30 · 2 reminders due", keepNumbersWithNouns: true) == ["Monday, Nov 30", "2\(nb)reminders due"])
        #expect(LineText.keepNumbersWithNouns("1 draft waiting") == "1\(nb)draft waiting")
        // Only a number before a word: a word before a number, and two numbers, keep their spaces.
        #expect(LineText.keepNumbersWithNouns("Nov 30") == "Nov 30")
        #expect(LineText.keepNumbersWithNouns("2 3") == "2 3")
    }
}

@MainActor
struct SegmentedLineTests {
    private func size<V: View>(_ view: V, width: CGFloat, at type: DynamicTypeSize) -> CGSize {
        UIHostingController(rootView: view.environment(\.dynamicTypeSize, type))
            .sizeThatFits(in: CGSize(width: width, height: 10_000))
    }

    private let parts = ["Everything", "4 boards", "19 pages"]

    @Test func aLineThatFitsIsOneLineWithItsDots() {
        let one = size(Text("Everything · 4 boards · 19 pages").font(.footnote), width: 10_000, at: .large)
        let line = size(SegmentedLine(parts).font(.footnote), width: 362, at: .large)
        #expect(abs(line.height - one.height) < 1, "The line is \(line.height) pt high, one line is \(one.height)")
    }

    @Test func aLineThatDoesNotFitBreaksOnlyBetweenItsPartsAndLosesTheDots() {
        let own = size(Text("Everything").font(.footnote), width: 10_000, at: .accessibility3).height
        let line = size(SegmentedLine(parts).font(.footnote), width: 220, at: .accessibility3)
        #expect(line.height >= own * 3, "The line is \(line.height) pt high, three parts of \(own) each")
        #expect(line.width <= 220.5, "The line is \(line.width) pt wide")
    }
}
