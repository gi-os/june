import SwiftUI

/// What the Map's "Find anything" bar looks up.
struct SearchRoute: Identifiable, Hashable {
    let query: String
    var id: String { query }
}

/// Results of a wiki search, in a sheet. Tapping one opens the page.
struct WikiSearchView: View {
    @Environment(AppStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let query: String
    @State private var results: [WikiPageSummary]?
    @State private var failed = false
    @State private var opened: WikiRoute?

    var body: some View {
        NavigationStack {
            Group {
                if let results {
                    if results.isEmpty {
                        message("Nothing found for \"\(query)\".")
                    } else {
                        List(results) { page in
                            Button { opened = WikiRoute(id: page.id) } label: { row(page) }
                                .buttonStyle(.plain)
                                .listRowBackground(Color.clear)
                                .listRowSeparatorTint(Color.line)
                        }
                        .listStyle(.plain)
                        .scrollContentBackground(.hidden)
                    }
                } else if failed {
                    VStack(spacing: 12) {
                        Text("Could not search.").serif(20, relativeTo: .title3).foregroundStyle(Color.ink)
                        Button("Try again") { Task { await load() } }.buttonStyle(PillButtonStyle(height: 44))
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ProgressView("Searching").frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle("Results")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }.frame(minHeight: 44)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
        .task(id: query) { await load() }
        .sheet(item: $opened) { WikiPageView(pageID: $0.id).consentSheet() }
        .consentSheet(enabled: opened == nil)
    }

    private func message(_ text: String) -> some View {
        Text(text).serif(20, relativeTo: .title3).foregroundStyle(Color.ink)
            .multilineTextAlignment(.center)
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func row(_ page: WikiPageSummary) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(page.title).serif(20, relativeTo: .title3).foregroundStyle(Color.ink)
            Text(page.summary).font(.subheadline).foregroundStyle(Color.ink2).lineLimit(1)
            Text(page.updatedAt.formatted(.dateTime.month(.abbreviated).day()))
                .font(.caption).foregroundStyle(Color.ink2)
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .padding(.vertical, 4)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the page")
    }

    private func load() async {
        results = nil
        failed = false
        do { results = try await store.searchWiki(query) }
        catch { if !error.isCancellation { failed = true } }
    }
}
