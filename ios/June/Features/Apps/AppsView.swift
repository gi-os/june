import SwiftUI

/// The apps June made. Opens from Map and from `june://apps`; `opening` is an app a link named, shown
/// straight away with the list behind it.
struct AppsView: View {
    let opening: String?

    @Environment(AppsStore.self) private var apps
    @Environment(AppStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail
    @State private var path: [String]

    init(opening: String? = nil) {
        self.opening = opening
        _path = State(initialValue: opening.map { [$0] } ?? [])
    }

    private func close() { if let closeDetail { closeDetail() } else { dismiss() } }

    var body: some View {
        NavigationStack(path: $path) {
            list
                .navigationTitle("Apps")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) { Button("Done", action: close).frame(minHeight: 44) }
                }
                .navigationDestination(for: String.self) { id in
                    AppPageView(appID: id, close: close)
                }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        // The page you are on is kept in the route, so folding or unfolding the Duo opens the same page, and a link to
        // another app while this is open moves to it.
        .onChange(of: path) { _, now in
            if store.appsRoute != nil, store.appsRoute?.app != now.last { store.appsRoute = AppsRoute(app: now.last) }
        }
        .onChange(of: store.appsRoute) { _, route in
            if let route, route.app != path.last { path = route.app.map { [$0] } ?? [] }
        }
    }

    private var list: some View {
        ScrollView {
            VStack(spacing: 10) {
                if apps.summaries.isEmpty {
                    placeholder
                } else {
                    ForEach(apps.summaries.filter { $0.status != .suggested }) { summary in
                        NavigationLink(value: summary.id) { row(summary) }
                            .buttonStyle(.plain)
                            .accessibilityIdentifier("app-\(summary.id)")
                    }
                    // June's own offers, apart from the apps you kept.
                    let offered = apps.summaries.filter { $0.status == .suggested }
                    if !offered.isEmpty {
                        Text("Suggested").font(.caption.weight(.semibold)).tracking(0.6).textCase(.uppercase)
                            .foregroundStyle(Color.ink2)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.top, 10)
                            .accessibilityAddTraits(.isHeader)
                        ForEach(offered) { summary in
                            NavigationLink(value: summary.id) { row(summary) }
                                .buttonStyle(.plain)
                                .accessibilityIdentifier("app-\(summary.id)")
                        }
                    }
                }
            }
            .frame(maxWidth: 680)
            .frame(maxWidth: .infinity)
            .padding(20)
        }
        .background(Color.paper.ignoresSafeArea())
        .refreshable { await apps.loadList() }
        // Each time the list shows, including when you come back to it from an app.
        .task { await apps.loadList() }
    }

    private func row(_ summary: AppSummary) -> some View {
        PaperCard(radius: 16) {
            HStack(spacing: 14) {
                PebbleView(pebble: summary.pebble, width: 36, dropShadow: false).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(summary.title).font(.headline).foregroundStyle(Color.ink)
                    if let line = summary.status == .suggested ? summary.why ?? summary.summary : summary.summary {
                        Text(line).font(.subheadline).foregroundStyle(Color.ink2)
                    }
                }
                Spacer(minLength: 8)
                Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(Color.ink3)
                    .accessibilityHidden(true)
            }
            .padding(14)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
            .accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder private var placeholder: some View {
        if apps.isLoadingList {
            ProgressView().padding(.top, 60)
        } else if let error = apps.listError {
            ContentUnavailableView {
                Label("Could not load apps", systemImage: "exclamationmark.triangle")
            } description: {
                Text(error)
            } actions: {
                Button("Try Again") { Task { await apps.loadList() } }
                    .buttonStyle(PillButtonStyle(height: 44))
            }
            .padding(.top, 40)
        } else {
            ContentUnavailableView {
                Label("No Apps Yet", systemImage: "square.grid.2x2")
            } description: {
                Text("Ask June in chat to make one.")
            } actions: {
                Button("Open Chat") { close(); store.tab = .chat }
                    .buttonStyle(PillButtonStyle(height: 44))
            }
            .padding(.top, 40)
        }
    }
}
