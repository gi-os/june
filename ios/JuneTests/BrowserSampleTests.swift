import Foundation
import Testing
@testable import June

/// The sample browser: the person check, and what comes after it.
struct BrowserSampleTests {
    private final class Heard: @unchecked Sendable {
        private let lock = NSLock()
        private var seen: [String] = []
        func add(_ title: String) { lock.withLock { seen.append(title) } }
        var titles: [String] { lock.withLock { seen } }
    }

    private func eventually(_ what: @escaping @Sendable () -> Bool) async -> Bool {
        for _ in 0..<300 {
            if what() { return true }
            try? await Task.sleep(for: .milliseconds(10))
        }
        return what()
    }

    @Test func tickingTheBoxAndTappingContinueGoesOn() async throws {
        let live = MockBrowserLive()
        let heard = Heard()
        let reader = Task {
            for try await message in live.messages() {
                if case .page(_, let title, _, _) = message { heard.add(title) }
            }
        }
        #expect(await eventually { heard.titles.contains("Checkout") })

        // Continue does nothing before the check is done.
        try await live.send(.tap(x: 500, y: 560))
        try? await Task.sleep(for: .milliseconds(100))
        #expect(!heard.titles.contains("Your orders"))

        // Ticking the box clears it, and then Continue takes you on.
        try await live.send(.tap(x: 412, y: 420))
        #expect(await eventually { heard.titles.contains("Checkout, verified") })
        try await live.send(.tap(x: 500, y: 560))
        #expect(await eventually { heard.titles.contains("Your orders") })
        live.close()
        reader.cancel()
    }
}
