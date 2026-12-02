import SwiftUI

struct WritingStyleView: View {
    @Environment(AppStore.self) private var store
    @State private var items: [StyleItem]?
    @State private var editing: StyleItem?
    @State private var replacement = ""
    @State private var busy = false
    @State private var errorMessage: String?

    private var trimmedReplacement: String { replacement.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text("How you write").serif(36, relativeTo: .largeTitle)
                    .accessibilityAddTraits(.isHeader)
                Text("What June has learned from your writing. Fix anything that sounds wrong, or hide it so June won’t use it.")
                    .font(.subheadline).foregroundStyle(Color.ink2)
                    .padding(.bottom, 4)

                if let items {
                    if items.isEmpty {
                        Text("No writing habits learned yet.").foregroundStyle(Color.ink2)
                    }
                    ForEach(items) { item in row(item) }
                } else if errorMessage != nil {
                    Button("Try again") { Task { await load() } }
                        .buttonStyle(PillButtonStyle(height: 44))
                } else {
                    ProgressView().accessibilityLabel("Loading writing style")
                }
                if let errorMessage {
                    Text(errorMessage).font(.footnote).foregroundStyle(Color.clayText)
                }

                if let night = store.nights.last(where: { $0.draftEditScore != nil }),
                   let score = night.draftEditScore {
                    PaperCard(radius: 18) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Draft edits · \(DayKey.short(night.date))")
                                .font(.caption.weight(.semibold)).foregroundStyle(Color.ink2)
                            Text(score.summary).font(.subheadline.weight(.medium))
                            Text("Lower means less rewriting before approval.")
                                .font(.caption).foregroundStyle(Color.ink2)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(14)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
        }
        .foregroundStyle(Color.ink)
        .background(Color.paper.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
        .task(id: store.apiVersion) {
            async let refreshed: Void = store.refreshNights()
            await load()
            await refreshed
        }
        .alert("Fix writing style", isPresented: Binding(get: { editing != nil }, set: { if !$0 { editing = nil } }),
               presenting: editing) { item in
            TextField("Replacement", text: $replacement)
            Button("Cancel", role: .cancel) {}
            Button("Save") {
                let text = trimmedReplacement
                Task { await decide(item, .init(decision: .fix, text: text)) }
            }
            .disabled(trimmedReplacement.isEmpty || trimmedReplacement.unicodeScalars.count > StyleDecision.maxTextLength)
        } message: { item in
            Text("Replace “\(item.text)” with what June should do in 240 characters or fewer.")
        }
    }

    private func row(_ item: StyleItem) -> some View {
        PaperCard(radius: 18) {
            VStack(alignment: .leading, spacing: 4) {
                let scope = item.scope.rawValue.capitalized
                Text(item.label.map { "\(scope) · \($0)" } ?? scope)
                    .font(.caption.weight(.semibold)).foregroundStyle(Color.clayText)
                Text(item.text).font(.subheadline)
                HStack(spacing: 8) {
                    Button("Fix") { replacement = ""; editing = item }
                        .buttonStyle(PillButtonStyle(height: 44))
                        .accessibilityLabel("Fix: \(item.text)")
                    Button("Hide") { Task { await decide(item, .init(decision: .hide)) } }
                        .buttonStyle(PillButtonStyle(height: 44))
                        .accessibilityLabel("Hide: \(item.text)")
                        .disabled(item.status == .hidden)
                    if item.status != .learned {
                        Text(item.status.rawValue.capitalized).font(.caption).foregroundStyle(Color.ink2)
                    }
                }
                .disabled(busy)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14).padding(.vertical, 10)
        }
    }

    private func load() async {
        errorMessage = nil
        do {
            guard let api = store.api else { throw JuneAPIError.notConfigured }
            items = try await api.styleItems()
        } catch {
            if !error.isCancellation { errorMessage = error.userMessage }
        }
    }

    private func decide(_ item: StyleItem, _ decision: StyleDecision) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        errorMessage = nil
        do {
            guard let api = store.api else { throw JuneAPIError.notConfigured }
            let updated = try await api.decideStyle(id: item.id, decision: decision)
            if let index = items?.firstIndex(where: { $0.id == updated.id }) {
                items?[index] = updated
            }
        } catch {
            if !error.isCancellation { errorMessage = error.userMessage }
        }
    }
}
