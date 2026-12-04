import SwiftUI
import Testing
import UIKit
@testable import June

/// The app has one accent, clay. The asset catalog's `AccentColor` and the `clay` token must be the same color.
struct AccentColorTests {

    private func components(_ color: UIColor) -> [Int] {
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        color.getRed(&r, green: &g, blue: &b, alpha: &a)
        return [r, g, b, a].map { Int(($0 * 255).rounded()) }
    }

    @Test func theAccentAssetIsClay() throws {
        let asset = try #require(UIColor(named: "AccentColor", in: Bundle(for: Fake.self), compatibleWith: nil)
            ?? UIColor(named: "AccentColor"))
        #expect(components(asset) == components(UIColor(Color.clay)))
    }

    private final class Fake {}
}
