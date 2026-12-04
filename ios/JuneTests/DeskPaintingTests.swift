import SwiftUI
import Testing
import UIKit
@testable import June

/// Desk's page shows its painting, Water Lilies, as `docs/design.md` says (issue 697): a page of plain paper is one color.
@MainActor
struct DeskPaintingTests {
    /// How many different colors (8 levels a channel) a grid of points has, from `fraction` of the way down the image.
    private func distinctColors(_ image: CGImage, from fraction: Double) -> Int {
        let width = image.width, height = image.height
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        let drawn = bytes.withUnsafeMutableBytes { buffer -> Bool in
            guard let context = CGContext(data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8,
                                          bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard drawn else { return 0 }
        var seen = Set<Int>()
        for y in stride(from: Int(Double(height) * fraction), to: height, by: max(1, height / 60)) {
            for x in stride(from: 0, to: width, by: max(1, width / 60)) {
                let i = (y * width + x) * 4
                seen.insert((Int(bytes[i]) >> 5) << 6 | (Int(bytes[i + 1]) >> 5) << 3 | (Int(bytes[i + 2]) >> 5))
            }
        }
        return seen.count
    }

    private func page<V: View>(_ view: V) throws -> CGImage {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let renderer = ImageRenderer(content: view.environment(app).environment(DeskStore(app: app)).frame(width: 390, height: 844))
        renderer.scale = 1
        return try #require(renderer.cgImage)
    }

    @Test func theDeskPageIsNotPlainPaper() throws {
        let image = try page(DeskListView())
        #expect(distinctColors(image, from: 0.6) > 8, "The lower part of the page has \(distinctColors(image, from: 0.6)) colors")
    }

    @Test func thePaperItselfIsOneColor() throws {
        // The way of counting: a page of plain paper has one color.
        let image = try page(Color.paper)
        #expect(distinctColors(image, from: 0.6) == 1)
    }
}
