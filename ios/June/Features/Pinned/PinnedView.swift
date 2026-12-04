import SwiftUI

/// The profile and the instructions: two short texts June always has in view (contract 0.11).
struct PinnedView: View {
    @Environment(PinnedStore.self) private var pinned
    @Environment(AppStore.self) private var app
    @State private var profile = ""
    @State private var instructions = ""
    @State private var loaded = false

    var body: some View {
        Form {
            editor(.profile, title: "Profile", text: $profile,
                   footer: "Who you are, the people and places that matter, how your weeks go. June reads this every time.")
            editor(.instructions, title: "Instructions", text: $instructions,
                   footer: "How you want June to work for you, like \"Answer in French\". They don't let her do more than your settings allow.")
            if let waiting = pinned.pinned?.proposals, !waiting.isEmpty {
                Section {
                    ForEach(waiting) { proposal in
                        Button(proposal.title) {
                            app.showSettings = false
                            app.perform(Action(id: "act_pinned_proposal", label: "Review", kind: .approve, target: proposal.id))
                        }
                        .frame(minHeight: 44)
                    }
                } header: {
                    Text("Waiting for your OK")
                }
            }
            if let message = pinned.errorMessage {
                Section { Text(message).foregroundStyle(Color.clayText).accessibilityIdentifier("pinnedError") }
            }
        }
        .navigationTitle("Profile and instructions")
        .navigationBarTitleDisplayMode(.inline)
        .sheetGround()
        .task {
            await pinned.load()
            fill()
        }
    }

    private func fill() {
        guard !loaded, let value = pinned.pinned else { return }
        profile = value.profile.text
        instructions = value.instructions.text
        loaded = true
    }

    @ViewBuilder
    private func editor(_ field: PinnedStore.Field, title: String, text: Binding<String>, footer: String) -> some View {
        let max = pinned.saved(field)?.max ?? (field == .profile ? 2000 : 1500)
        let over = PinnedStore.isOver(text.wrappedValue, max: max)
        let changed = text.wrappedValue != (pinned.saved(field)?.text ?? "")
        Section {
            TextEditor(text: text)
                .frame(minHeight: 120)
                // Not until the saved text is in: typing before that would be thrown away, or saved over what was there.
                .disabled(!loaded)
                .accessibilityLabel(title)
                .accessibilityIdentifier("pinned-\(field.rawValue)")
            HStack {
                Text(PinnedStore.counter(text.wrappedValue, max: max))
                    .font(.footnote.monospacedDigit())
                    .foregroundStyle(over ? Color.clayText : Color.ink3)
                    .accessibilityLabel(over ? "\(text.wrappedValue.count - max) characters over the limit" : "\(text.wrappedValue.count) of \(max) characters")
                Spacer()
                Button {
                    Task { await pinned.save(field, text: text.wrappedValue) }
                } label: {
                    HStack(spacing: 6) {
                        Text("Save")
                        if pinned.saving.contains(field.rawValue) { ProgressView() }
                    }
                }
                .disabled(!loaded || !changed || over || pinned.saving.contains(field.rawValue))
                .frame(minHeight: 44)
                .accessibilityIdentifier("save-\(field.rawValue)")
            }
        } header: {
            Text(title)
        } footer: {
            Text(footer)
        }
    }
}
