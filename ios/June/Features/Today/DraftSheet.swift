import SwiftUI
import UIKit

/// A draft from the server: edit it (saved as you type), copy it, or send it. Sending as you needs approval.
struct DraftSheet: View {
    let draftID: String
    let fallbackText: String

    @Environment(AppStore.self) private var store
    @Environment(ActionsStore.self) private var actions
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail
    @State private var loadedDraft = false
    @State private var loaded = false
    @State private var text: String
    @State private var subject = ""
    @State private var to = ""
    @State private var copied = false
    @State private var saveState: SaveState = .idle
    @State private var saver: Task<Void, Never>?
    /// The save request in flight, so two PATCHes never overlap.
    @State private var inFlight: Task<Bool, Never>?
    @State private var sending = false

    private enum SaveState { case idle, saving, saved }

    init(draftID: String, fallbackText: String) {
        self.draftID = draftID
        self.fallbackText = fallbackText
        _text = State(initialValue: fallbackText)
    }

    private var draft: Draft? { loadedDraft ? actions.drafts[draftID] : nil }
    private var hasDraft: Bool { draft != nil }
    private var showsRecipients: Bool { draft.map { $0.kind == .email || $0.kind == .message } ?? false }
    private var showsSubject: Bool { draft?.kind == .email }

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 12) {
                if showsRecipients { field("To", text: $to, keyboard: .emailAddress) }
                if showsSubject { field("Subject", text: $subject, keyboard: .default) }
                TextEditor(text: $text)
                    .font(.body)
                    .scrollContentBackground(.hidden)
                    .padding(10)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
                    .accessibilityLabel("Draft")
                if let styleNote = draft?.styleNote {
                    Label(styleNote, systemImage: "pencil.line")
                        .font(.footnote).foregroundStyle(Color.ink2)
                        .accessibilityIdentifier("draftStyleNote")
                }
                HStack(spacing: 10) {
                    Button {
                        UIPasteboard.general.string = text
                        copied = true
                    } label: {
                        Label(copied ? "Copied" : "Copy", systemImage: copied ? "checkmark" : "doc.on.doc")
                    }
                    .buttonStyle(PillButtonStyle(height: 44))
                    if hasDraft {
                        Button { Task { await send() } } label: {
                            Label(sending ? "Sending" : "Send", systemImage: "paperplane")
                        }
                        .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
                        .disabled(sending)
                    }
                    Spacer(minLength: 0)
                    if hasDraft {
                        Text(saveState == .saving ? "Saving" : saveState == .saved ? "Saved" : "")
                            .font(.caption).foregroundStyle(Color.ink2)
                    }
                }
                if let error = actions.errorMessage, hasDraft {
                    Text(error).font(.footnote).foregroundStyle(Color.clayText)
                }
            }
            .padding(20)
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle("Draft")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } }.frame(minHeight: 44)
                }
            }
            .task { await load() }
            .onChange(of: text) { _, _ in copied = false; scheduleSave() }
            .onChange(of: subject) { _, _ in scheduleSave() }
            .onChange(of: to) { _, _ in scheduleSave() }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func field(_ label: String, text: Binding<String>, keyboard: UIKeyboardType) -> some View {
        HStack(spacing: 8) {
            Text(label).font(.subheadline).foregroundStyle(Color.ink2)
            TextField(label, text: text)
                .keyboardType(keyboard)
                .textInputAutocapitalization(label == "To" ? .never : .sentences)
                .autocorrectionDisabled(label == "To")
                .accessibilityLabel(label)
        }
        .padding(.horizontal, 14)
        .frame(minHeight: 44)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.line, lineWidth: 1))
    }

    // MARK: Loading and saving

    private func load() async {
        guard !loaded else { return }
        if !draftID.isEmpty, let d = await actions.loadDraft(draftID) {
            loadedDraft = true
            text = d.text
            subject = d.subject ?? ""
            to = (d.to ?? []).joined(separator: ", ")
            actions.errorMessage = nil
        }
        // A fallback to the card's body leaves `draft` nil: it can be copied but not sent.
        loaded = true
    }

    private func recipients() -> [String] {
        to.split(whereSeparator: { $0 == "," || $0 == ";" }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    private func scheduleSave() {
        guard loaded, hasDraft else { return }
        saver?.cancel()
        saver = Task {
            try? await Task.sleep(for: .milliseconds(800))
            if Task.isCancelled { return }
            await saveNow()
        }
    }

    /// Saves the current text. Waits for a save already running first, then saves what is on screen now.
    /// Returns false when the save failed.
    @discardableResult
    private func saveNow() async -> Bool {
        guard hasDraft else { return true }
        // Everything here runs on the main actor, so after this loop nothing else can slip in before `inFlight` is set.
        while let running = inFlight {
            _ = await running.value
            if inFlight == running { inFlight = nil }
        }
        saveState = .saving
        let id = draftID, body = text
        let subjectValue = showsSubject ? subject : nil
        let recipientsValue = showsRecipients ? recipients() : nil
        let task = Task { await actions.updateDraft(id, text: body, subject: subjectValue, to: recipientsValue) != nil }
        inFlight = task
        let ok = await task.value
        if inFlight == task { inFlight = nil }
        saveState = ok ? .saved : .idle
        return ok
    }

    private func send() async {
        saver?.cancel()
        sending = true
        defer { sending = false }
        // Never send older text than what is on screen: stop if the save fails.
        guard await saveNow() else {
            if actions.errorMessage == nil { actions.errorMessage = "Could not save this draft." }
            return
        }
        guard let proposal = await actions.sendDraft(draftID) else { return }
        // Let this sheet go first, then show the proposal.
        store.draftRoute = nil
        try? await Task.sleep(for: .milliseconds(450))
        store.proposalRoute = proposal.id
    }
}
