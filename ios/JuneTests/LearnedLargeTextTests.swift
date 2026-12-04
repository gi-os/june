import Foundation
import SwiftUI
import Testing
import UIKit
@testable import June

/// Learned's date pebbles at the largest text size on a small phone (issue 689): a date is never broken into letters.
@MainActor
struct LearnedLargeTextTests {
    private func nights() throws -> [Night] {
        let json = """
        [ { "date": "2026-11-26", "pebble": "clay", "note": "A", "changes": [] },
          { "date": "2026-11-27", "pebble": "ochre", "note": "B", "changes": [] },
          { "date": "2026-11-28", "pebble": "lilac", "note": "C", "changes": [] },
          { "date": "2026-11-29", "pebble": "sage", "note": "D", "changes": [] },
          { "date": "2026-11-30", "pebble": "mist", "note": "E", "changes": [] } ]
        """
        return try JuneCoding.makeDecoder().decode([Night].self, from: Data(json.utf8))
    }

    private func row(_ nights: [Night]) -> NightsRow {
        NightsRow(nights: nights, selectedID: nights.last?.id, label: { DayKey.short($0.date) }, select: { _ in })
    }

    private func size<V: View>(_ view: V, width: CGFloat, at type: DynamicTypeSize) -> CGSize {
        UIHostingController(rootView: view.environment(\.dynamicTypeSize, type))
            .sizeThatFits(in: CGSize(width: width, height: 10_000))
    }

    @Test func onASmallPhoneAtTheLargestSizeEveryDateStaysOnOneLine() throws {
        let list = try nights()
        // With all the room it needs, a date is one line, so that is the height of the row.
        let oneLine = size(row(list), width: 10_000, at: .accessibility5)
        let small = size(row(list), width: 320, at: .accessibility5)
        #expect(abs(small.height - oneLine.height) < 1, "The row is \(small.height) pt high, with one line for each date it is \(oneLine.height)")
        #expect(small.width <= 320.5, "The row is \(small.width) pt wide")
    }

    @Test func atTheDefaultSizeTheNightsShareTheWidthAsBefore() throws {
        let list = try nights()
        let wide = size(row(list), width: 390, at: .large)
        #expect(abs(wide.width - 390) < 1, "The row is \(wide.width) pt wide")
        let oneLine = size(row(list), width: 10_000, at: .large)
        #expect(abs(wide.height - oneLine.height) < 1)
    }
}
