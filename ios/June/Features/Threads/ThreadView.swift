import SwiftUI

/// A side thread: a short conversation about one message or one card, with the queue and steer notes (contract 0.11).
struct ThreadView: View {
    let thread: ChatThread
    @Environment(AppStore.self) private var app
    @Environment(ThreadsStore.self) private var threads
    @Environment(\.dismiss) private var dismiss
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var chat: ThreadChatStore?
    /// What is typed and not sent yet is kept with the thread's chat, not in this sheet, so it survives the sheet closing.
    private var draft: String {
        get { chat?.draft ?? "" }
        nonmutating set { chat?.draft = newValue }
    }
    private var draftBinding: Binding<String> {
        Binding(get: { draft }, set: { draft = $0 })
    }
    @State private var renaming = false
    @State private var newTitle = ""
    @FocusState private var focused: Bool

    private var current: ChatThread { threads.open?.id == thread.id ? (threads.open ?? thread) : thread }

    var body: some View {
        NavigationStack {
            Group {
                if let chat { content(chat) } else { ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity) }
            }
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle(current.shownTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Menu {
                        Button("Rename") { newTitle = current.shownTitle; renaming = true }
                        Button("Archive") { Task { await threads.archive(current, true); dismiss() } }
                    } label: { Image(systemName: "ellipsis.circle") }
                        .accessibilityLabel("Thread options")
                }
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
            .alert("Rename thread", isPresented: $renaming) {
                TextField("Name", text: $newTitle)
                Button("Save") { Task { await threads.rename(current, to: newTitle) } }
                Button("Cancel", role: .cancel) {}
            }
        }
        .task {
            let store = threads.chat(for: thread.id)
            chat = store
            await store.load()
        }
        .presentationDetents([.large])
        // A cloud question has to be answerable while the thread is up, or the reply waits for it.
        .sheet(isPresented: Binding(get: { app.pendingConsent != nil },
                                    set: { if !$0, app.pendingConsent != nil { app.answerConsent(allow: false, remember: false) } })) {
            if let consent = app.pendingConsent { ConsentSheet(consent: consent) }
        }
    }

    @ViewBuilder
    private func content(_ chat: ThreadChatStore) -> some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        Text(ThreadText.fromLine(current))
                            .font(.footnote).foregroundStyle(Color.ink3)
                            .accessibilityIdentifier("threadFrom")
                        if chat.hasEarlier {
                            Button {
                                // Stay where you were: the older messages go above, and the view must not jump down.
                                let anchor = chat.messages.first?.id
                                Task {
                                    await chat.loadEarlier()
                                    if let anchor { proxy.scrollTo(anchor, anchor: .top) }
                                }
                            } label: {
                                HStack(spacing: 6) {
                                    Text("Show earlier messages")
                                    if chat.isLoadingEarlier { ProgressView() }
                                }
                                .frame(maxWidth: .infinity, minHeight: 44)
                            }
                            .font(.footnote.weight(.semibold))
                            .accessibilityIdentifier("showEarlier")
                        }
                        ForEach(chat.messages) { message in bubble(message).id(message.id) }
                        ForEach(chat.waiting) { item in waitingRow(item, chat) }
                        ForEach(chat.steerNotes) { note in steerRow(note) }
                        if let error = chat.errorMessage {
                            Text(error).font(.footnote).foregroundStyle(Color.clayText).accessibilityIdentifier("threadError")
                        }
                        Color.clear.frame(height: 1).id("bottom")
                    }
                    .padding(.horizontal, 20).padding(.top, 12)
                }
                .scrollDismissesKeyboard(.interactively)
                .onChange(of: chat.messages.last?.text) { withAnimation { proxy.scrollTo("bottom", anchor: .bottom) } }
                .onChange(of: chat.messages.last?.id) { withAnimation { proxy.scrollTo("bottom", anchor: .bottom) } }
            }
            composer(chat)
        }
    }

    @ViewBuilder
    private func bubble(_ message: Message) -> some View {
        switch message.role {
        case .you:
            Text(message.text)
                .font(.subheadline).foregroundStyle(Color.ink)
                .padding(.horizontal, 14).padding(.vertical, 10)
                .background(Color.chip, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                .frame(maxWidth: .infinity, alignment: .trailing)
                .padding(.leading, 48)
                .accessibilityLabel("You: \(message.text)")
        case .june:
            VStack(alignment: .leading, spacing: 8) {
                Text(message.text.isEmpty ? "…" : message.text)
                    .serif(18, relativeTo: .body).foregroundStyle(Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("June: \(message.text)")
                ForEach(message.proposals ?? []) { proposal in proposalRow(proposal) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// A request June made in the thread. Review closes the thread first, so the review sheet can open.
    private func proposalRow(_ proposal: Proposal) -> some View {
        Button {
            threads.open = nil
            Task {
                try? await Task.sleep(for: .milliseconds(450))
                app.perform(Action(id: "act_\(proposal.id)", label: "Review", kind: .approve, target: proposal.id))
            }
        } label: {
            HStack(spacing: 8) {
                Image(systemName: "checkmark.seal").font(.footnote.weight(.semibold))
                Text(proposal.title + (proposal.cost.map { " · " + $0.formatted } ?? ""))
                    .font(.subheadline).lineLimit(2).multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.caption.weight(.bold)).foregroundStyle(Color.ink2)
            }
            .foregroundStyle(Color.ink)
            .padding(.horizontal, 14).frame(minHeight: 44)
            .background(Color.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.line, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(proposal.title)
        .accessibilityHint("Opens the request")
        .accessibilityIdentifier("threadProposal-\(proposal.id)")
    }

    private func waitingRow(_ item: ThreadChatStore.Waiting, _ chat: ThreadChatStore) -> some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 8) {
                Image(systemName: "clock").accessibilityHidden(true)
                Text(ThreadText.waitingLine(position: item.position))
                Button("Take back") { Task { await chat.cancel(item) } }
                    .fontWeight(.semibold)
                    .frame(minHeight: 44)
                    .accessibilityHint("Cancels this message before June starts on it")
            }
            .font(.caption).foregroundStyle(Color.ink3)
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("waiting-\(item.id)")
    }

    private func steerRow(_ note: Steer) -> some View {
        VStack(alignment: .trailing, spacing: 2) {
            Text(note.text)
                .font(.footnote).foregroundStyle(Color.ink2)
                .padding(.horizontal, 12).padding(.vertical, 8)
                .background(Color.chip.opacity(0.6), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            Text(note.statusText).font(.caption2).foregroundStyle(Color.ink3)
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Note to June: \(note.text). \(note.statusText)")
    }

    private func composer(_ chat: ThreadChatStore) -> some View {
        let field = TextField("Message June", text: draftBinding)
            .font(.subheadline)
            .focused($focused)
            .submitLabel(.send)
            .onSubmit { self.send(chat) }
            .accessibilityLabel("Message June")
            .accessibilityIdentifier("threadField")
        let steer = Button {
            let text = draft
            Task { if await chat.steer(text) { chat.clearDraft(ifSent: text) } }
        } label: {
            Image(systemName: "arrow.turn.up.right").font(.system(size: 16)).foregroundStyle(Color.ink2)
                .frame(width: 44, height: 44).contentShape(Rectangle())
        }
        .accessibilityLabel("Steer June")
        .accessibilityHint("Sends this as a note she reads before her next step")
        .accessibilityIdentifier("steerButton")
        .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty)
        let sendButton = PebbleButton(systemName: "arrow.up", label: chat.working ? "Send and wait" : "Send") { self.send(chat) }
            .accessibilityIdentifier("threadSend")
        return Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 0) {
                    field.frame(minHeight: 44)
                    HStack(spacing: 2) { Spacer(minLength: 0); if chat.canSteer { steer }; sendButton }
                }
            } else {
                HStack(spacing: 2) { field; if chat.canSteer { steer }; sendButton }
            }
        }
        .padding(.leading, 16).padding(.trailing, 4)
        .frame(minHeight: 52)
        .background(Color.card, in: RoundedRectangle(cornerRadius: typeSize.isAccessibilitySize ? 26 : 40, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: typeSize.isAccessibilitySize ? 26 : 40, style: .continuous).stroke(Color.line, lineWidth: 1))
        .padding(.horizontal, 16).padding(.bottom, 8)
    }

    private func send(_ chat: ThreadChatStore) {
        let text = draft
        guard !text.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        draft = ""
        chat.send(text)
    }
}

/// Words for threads, kept apart so they can be tested.
enum ThreadText {
    /// "About a message: Last Tuesday. SSH was off", "About a card: …".
    static func fromLine(_ thread: ChatThread) -> String {
        let what = thread.from.kind == .card ? "card" : "message"
        guard let title = thread.from.title, !title.isEmpty else { return "About a \(what)" }
        return "About a \(what): \(title)"
    }

    /// Position 1 is next.
    static func waitingLine(position: Int) -> String {
        position <= 1 ? "Waiting, next" : "Waiting, \(position - 1) ahead"
    }
}
