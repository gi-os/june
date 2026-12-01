import SwiftUI

extension EnvironmentValues {
    /// True while the two-page spread is showing (open iPhone Duo in landscape, iPad, Mac).
    @Entry var juneWide = false
    /// Set by the right page: closes the detail there. Detail views call it instead of `dismiss()` when present.
    @Entry var closeDetail: CloseDetailAction? = nil
}

/// Closes the detail on the right page. Compared by `id`, so storing it in the environment doesn't redraw dependents on every update.
struct CloseDetailAction: Equatable, Sendable {
    let id: Int
    let run: @MainActor @Sendable () -> Void
    static func == (a: Self, b: Self) -> Bool { a.id == b.id }
    @MainActor func callAsFunction() { run() }
}

enum SpreadLayout {
    /// Width from which the app draws two pages.
    static let wideWidth: CGFloat = 900
    /// Width from which sheets use the larger page size on the phone layout.
    static let mediumWidth: CGFloat = 600

    /// `-JuneWide YES` forces the spread at any size (for screenshots).
    static var forced: Bool { UserDefaults.standard.bool(forKey: "JuneWide") }

    static func isWide(width: CGFloat) -> Bool { forced || width >= wideWidth }
}

/// The screen for a tab: the left page on the spread, the whole screen on the phone.
struct TabScreen: View {
    let tab: JuneTab

    var body: some View {
        NavigationStack {
            switch tab {
            case .today: TodayView()
            case .days: DaysView()
            case .chat: ChatView()
            case .map: MapView()
            case .learned: LearnedView()
            case .desk: DeskListView()
            }
        }
    }
}
