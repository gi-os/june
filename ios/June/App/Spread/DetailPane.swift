import SwiftUI

/// The right page: paper showing what the phone shows as a sheet, or a calm empty state.
struct DetailPane: View {
    @Environment(AppStore.self) private var store

    /// On the iPad the tab bar floats at the top of the window and runs across the gutter, over the start of this page's
    /// navigation bar, so the page's title was half covered. The page starts below the bar instead. On the Mac the bar
    /// sits in the title bar, above the page, so nothing is added there.
    static var topInset: CGFloat {
        #if targetEnvironment(macCatalyst)
        0
        #else
        56
        #endif
    }

    var body: some View {
        ZStack {
            Color.gridPaper.ignoresSafeArea()
            VStack(spacing: 0) {
                // A spacer, not safeAreaPadding: a page that is its own NavigationStack keeps its bar at the top of the
                // window whatever padding sits around it, but it does follow where its frame starts.
                Color.clear.frame(height: Self.topInset)
                if let detail = store.detail {
                    content(detail)
                        .environment(\.closeDetail, CloseDetailAction(id: 0) { store.closeDetail() })
                } else {
                    emptyState
                }
            }
        }
    }

    @ViewBuilder
    private func content(_ detail: DetailRoute) -> some View {
        switch detail {
        case .proposal(let id): ProposalSheet(proposalID: id).id("proposal-\(id)")
        case .draft(let route): DraftSheet(draftID: route.id, fallbackText: route.text).id("draft-\(route.id)")
        case .money: MoneyView()
        case .browser: BrowserView()
        case .reminders: RemindersView()
        case .apps(let route): AppsView(opening: route.app)
        case .wiki(let id): WikiPageView(pageID: id).id("wiki-\(id)")
        case .task(let id):
            NavigationStack {
                DeskTaskView(taskID: id)
                    .toolbar { ToolbarItem(placement: .topBarTrailing) { Button("Done") { store.closeDetail() } } }
            }
            .id("task-\(id)")
        }
    }

    private var emptyState: some View {
        VStack(spacing: 12) {
            Spacer()
            PebbleView(pebble: .clay, width: 44, height: 38, dropShadow: false)
                .accessibilityHidden(true)
            Text("Tap anything on the left and it opens here.")
                .serif(22, relativeTo: .title3)
                .foregroundStyle(Color.ink2)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 32)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }
}
