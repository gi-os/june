import SwiftUI
import Testing
import UIKit
@testable import June

/// At the largest text size nothing on Today is wider than the phone, so no part of the page is cut off (issue 616).
/// A page is as wide as the widest of its parts can be made narrow, so these measure how narrow a view can go, and how
/// wide it is when asked for the phone's width.
@MainActor
struct LargeTextTests {
    /// An iPhone's width less the 20 pt of page on each side.
    private let phone: CGFloat = 362

    private func widths<V: View>(_ view: V) -> (narrowest: CGFloat, fitted: CGFloat) {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let host = UIHostingController(rootView: view
            .environment(app).environment(LiveCardsStore(app: app)).environment(ActionsStore(app: app))
            .environment(ThreadsStore(app: app))
            .environment(\.dynamicTypeSize, .accessibility5))
        return (host.sizeThatFits(in: CGSize(width: 1, height: 10_000)).width,
                host.sizeThatFits(in: CGSize(width: phone, height: 10_000)).width)
    }

    private func card(_ labels: [String]) -> Card {
        let actions = labels.enumerated().map { Action(id: "act_\($0.offset)", label: $0.element, kind: .link, target: "june://chat") }
        return Card(id: "card_large", kind: .promise, tag: "Promise", pebble: .clay, title: "You owe Robin the quote by Friday.",
                    body: "Based on Project check-in notes", actions: actions, sources: [], createdAt: .now)
    }

    /// The measuring itself: a view that is wider than the phone is reported as wider.
    @Test func aViewWiderThanThePhoneIsMeasuredAsWider() {
        let measured = widths(Color.clear.frame(width: 1000, height: 10))
        #expect(measured.narrowest > phone)
        #expect(measured.fitted > phone)
    }

    @Test func aCardWithSeveralButtonsFitsThePhoneAtTheLargestSize() {
        let measured = widths(TodayCardView(card: card(["Review the request", "Keep", "Not now"])))
        #expect(measured.narrowest <= phone, "The card cannot be narrower than \(measured.narrowest) pt")
        #expect(measured.fitted <= phone + 0.5, "The card is \(measured.fitted) pt wide")
    }

    @Test func aButtonLongerThanTheRowWrapsInsteadOfPushingTheCardWider() {
        let measured = widths(TodayCardView(card: card(["Open the shared budget and the trip plan together"])))
        #expect(measured.narrowest <= phone, "The card cannot be narrower than \(measured.narrowest) pt")
        #expect(measured.fitted <= phone + 0.5, "The card is \(measured.fitted) pt wide")
    }

    private var chips: some View {
        Group {
            Text("A long label that cannot fit on one line of this row at the largest size").padding(.horizontal, 14)
            Text("Short").padding(.horizontal, 14)
        }
    }

    @Test func aFlowOfChipsAsksAnItemTooWideToFitTheRow() {
        let measured = widths(FlowLayout(spacing: 8, fitsWideItems: true) { chips })
        #expect(measured.narrowest <= phone, "The chips cannot be narrower than \(measured.narrowest) pt")
        #expect(measured.fitted <= phone + 0.5, "The chips are \(measured.fitted) pt wide")
    }

    /// The layout is also Wiki's links, and Today's buttons at the sizes below the largest: they keep their own width.
    @Test func aFlowOfChipsKeepsItsItemsOwnWidthUnlessAskedToFitThem() {
        let measured = widths(FlowLayout(spacing: 8) { chips })
        #expect(measured.fitted > phone)
    }
}
