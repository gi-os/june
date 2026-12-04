import SwiftUI

/// The side threads, most recent first, with the archived ones a tap away (contract 0.11).
struct ThreadsListView: View {
    @Environment(ThreadsStore.self) private var threads
    @Environment(\.dismiss) private var dismiss
    @State private var showArchived = false

    var body: some View {
        NavigationStack {
            SheetList {
                Section {
                    if threads.threads.isEmpty, !threads.isLoading {
                        Text("No threads yet. Ask about a message or a card to start one.").foregroundStyle(Color.ink3)
                    }
                    ForEach(threads.threads) { thread in
                        row(thread)
                            .swipeActions { Button("Archive") { Task { await threads.archive(thread, true) } }.tint(.ink3) }
                    }
                }
                Section {
                    Button(showArchived ? "Hide archived" : "Show archived") {
                        showArchived.toggle()
                        if showArchived { Task { await threads.loadArchived() } }
                    }
                    .frame(minHeight: 44)
                    if showArchived {
                        ForEach(threads.archived) { thread in
                            row(thread)
                                .swipeActions { Button("Restore") { Task { await threads.archive(thread, false) } }.tint(.sage) }
                        }
                    }
                }
                if let message = threads.errorMessage {
                    Section { Text(message).foregroundStyle(Color.clayText) }
                }
            }
            .navigationTitle("Threads")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .task { await threads.load() }
        }
        .halfSheetDetents()
    }

    private func row(_ thread: ChatThread) -> some View {
        Button {
            dismiss()
            threads.show(thread)
        } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(thread.shownTitle).font(.body).foregroundStyle(Color.ink)
                Text(ThreadText.rowDetail(thread)).font(.footnote).foregroundStyle(Color.ink3)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .frame(minHeight: 44)
        }
        .accessibilityIdentifier("thread-\(thread.id)")
    }
}

extension ThreadText {
    /// "2 messages", and "2 messages · from a card" for a thread that started from a card (every thread starts from a message
    /// or a card, so only the card is worth saying).
    static func rowDetail(_ thread: ChatThread) -> String {
        let count = thread.count ?? 0
        let size = count == 1 ? "1 message" : "\(count) messages"
        return thread.from.kind == .card ? "\(size) · from a card" : size
    }
}
