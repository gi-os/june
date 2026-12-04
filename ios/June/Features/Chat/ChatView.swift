import SwiftUI

struct ChatView: View {
    @Environment(AppStore.self) private var store
    @Environment(ThreadsStore.self) private var threads
    @State private var draft = ""
    @State private var showThreads = false
    @State private var steerFailed = false
    /// `-JuneCall YES` as a launch argument opens the call screen (for screenshots and UI tests).
    @State private var showCall = LaunchFlags.bool("JuneCall")
    @State private var searching = false
    @State private var query = ""
    @State private var photos: [PendingPhoto] = []
    @State private var sources = PhotoSources()
    @State private var viewing: ImageRef?
    @State private var sentConsentDemo = false
    @FocusState private var composerFocused: Bool
    @Environment(\.dynamicTypeSize) private var typeSize

    private var visible: [Message] {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard searching, !q.isEmpty else { return store.messages }
        return store.messages.filter { $0.text.localizedCaseInsensitiveContains(q) }
    }

    var body: some View {
        ZStack {
            PaintingBackground(name: "WaterLilies", focus: UnitPoint(x: 0.5, y: 0.6))
            GeometryReader { _ in
                LinearGradient(stops: [.init(color: Color.paper.opacity(0.96), location: 0),
                                       .init(color: Color.paper.opacity(0.9), location: 0.18),
                                       .init(color: Color.paper.opacity(0.9), location: 0.84),
                                       .init(color: Color.paper.opacity(0.15), location: 1)],
                               startPoint: .top, endPoint: .bottom)
            }
            .ignoresSafeArea()
            .allowsHitTesting(false)

            VStack(spacing: 0) {
                header
                messageList
            }
        }
        .safeAreaBar(edge: .bottom, spacing: 0) {
            VStack(spacing: 10) {
                slashRow
                steerNoteRow
                if !photos.isEmpty { photoRow }
                composer
            }
            .padding(.horizontal, 16)
            .padding(.bottom, 8)
        }
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                photoMenu
                if threads.available == true {
                    Button { showThreads = true } label: { Image(systemName: "text.bubble") }
                        .accessibilityLabel("Threads")
                        .accessibilityIdentifier("openThreads")
                }
                Button { showCall = true } label: { Image(systemName: "phone") }
                    .accessibilityLabel("Call June")
                Button {
                    searching.toggle()
                    if !searching { query = "" }
                } label: { Image(systemName: searching ? "xmark" : "magnifyingglass") }
                    .accessibilityLabel(searching ? "Close search" : "Search the conversation")
                modelMenu
            }
        }
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationBarTitleDisplayMode(.inline)
        .fullScreenCover(isPresented: $showCall) { CallView() }
        .sheet(isPresented: $showThreads) { ThreadsListView() }
        .photoSources($sources, maxCount: max(1, 4 - photos.count)) { added in
            photos = Array((photos + added.map(PendingPhoto.init)).prefix(4))
        }
        .imageViewer($viewing)
        // What June said by herself while another tab was open. (Coming back to the app does this for every tab.)
        .task { await store.refreshChat() }
        .task { await threads.load() }
        .task {
            // Launch argument for screenshots: `-JuneConsent YES` asks something that needs the web.
            if LaunchFlags.bool("JuneConsent"), store.useSampleData, !sentConsentDemo {
                sentConsentDemo = true
                try? await Task.sleep(for: .milliseconds(600))
                _ = store.submit("search the web for Mac mini sleep settings")
            }
        }
    }

    // MARK: Header

    private var header: some View {
        VStack(spacing: 8) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("june").serif(28, relativeTo: .title)
                }
                Spacer()
            }
            if searching {
                TextField("Search the conversation", text: $query)
                    .font(.subheadline)
                    .padding(.horizontal, 14)
                    .frame(minHeight: 40)
                    .background(Color.card, in: Capsule())
                    .overlay(Capsule().stroke(Color.line, lineWidth: 1))
            }
        }
        .padding(.horizontal, 20)
        .padding(.top, 6)
    }

    // MARK: Messages

    private var messageList: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    let items = visible
                    if items.isEmpty, store.chatLoadFailed, !store.chatLoaded, !searching {
                        LoadFailedLine(text: "Could not load messages") { store.reload() }
                            .padding(.top, 8)
                    } else if items.isEmpty, store.chatLoaded, !searching {
                        Text("Say hello, or ask about your day.")
                            .serif(22, italic: true, relativeTo: .title3)
                            .foregroundStyle(Color.ink2)
                            .padding(.top, 8)
                    }
                    ForEach(Array(items.enumerated()), id: \.element.id) { index, message in
                        if index == 0 || DayKey.key(items[index - 1].createdAt) != DayKey.key(message.createdAt) {
                            DayDivider(label: dayLabel(message.createdAt))
                        }
                        if !store.hidesQueuedPlaceholder(message) {
                            MessageView(message: message,
                                        queuedPosition: store.queuedPositions[message.id],
                                        queued: store.queuedInfo(for: message),
                                        failed: store.failedMessageIDs.contains(message.id),
                                        cutOff: store.cutOffAnswers[message.id] != nil,
                                        onRetry: { store.retry(message.id) },
                                        onRetryCutOff: { store.retryCutOff(message.id) },
                                        onOpenImage: { viewing = $0 })
                                .id(message.id)
                        }
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .padding(.horizontal, 20)
                .padding(.top, 16)
                .padding(.bottom, 8)
            }
            .animation(.easeOut(duration: 0.2), value: store.queuedPositions)    // a message going out changes in place
            .scrollIndicators(.hidden)
            .defaultScrollAnchor(.bottom)
            .scrollDismissesKeyboard(.interactively)
            .overlay(alignment: .top) {
                // Older messages fade into the page. A mask would hide them from the accessibility audit.
                LinearGradient(colors: [Color.paper.opacity(0.9), .clear], startPoint: .top, endPoint: .bottom)
                    .frame(height: 56)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
            .onChange(of: store.messages.last?.text) { scrollDown(proxy) }
            .onChange(of: store.messages.count) { scrollDown(proxy) }
            .task(id: store.chatFocusID) { await showFocused(proxy) }
            .onDisappear { store.chatFocusID = nil }
        }
    }

    private func scrollDown(_ proxy: ScrollViewProxy) {
        // A check-in's Reply keeps Chat on that check-in until you send.
        guard store.chatFocusID == nil else { return }
        withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo("bottom", anchor: .bottom) }
    }

    private func showFocused(_ proxy: ScrollViewProxy) async {
        guard let id = store.chatFocusID else { return }
        if searching, !visible.contains(where: { $0.id == id }) {
            searching = false
            query = ""
        }
        // Let a message that was just loaded lay out first.
        await Task.yield()
        guard !Task.isCancelled else { return }
        withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo(id, anchor: .center) }
    }

    private func dayLabel(_ date: Date) -> String {
        let key = DayKey.key(date)
        if key == store.todayKey || key == DayKey.key(.now) { return "Today" }
        if key == DayKey.shift(store.todayKey, days: -1) { return "Yesterday" }
        return DayKey.weekdayWide(key)
    }

    // MARK: Composer

    private var slashRow: some View {
        SlashChips { command in
            draft = command + " "
            composerFocused = true
        }
    }

    /// Notes sent to June while she works, with what became of each.
    @ViewBuilder private var steerNoteRow: some View {
        if !store.steerNotes.isEmpty || store.steerError != nil {
            VStack(alignment: .trailing, spacing: 4) {
                if let error = store.steerError {
                    Text(error).font(.footnote).foregroundStyle(Color.clayText)
                        .accessibilityIdentifier("steerError")
                }
                ForEach(store.steerNotes) { note in
                    VStack(alignment: .trailing, spacing: 2) {
                        Text(note.text).font(.footnote).foregroundStyle(Color.ink2).lineLimit(2)
                            .padding(.horizontal, 12).padding(.vertical, 6)
                            .background(Color.chip.opacity(0.6), in: Capsule())
                        Text(note.statusText).font(.caption2).foregroundStyle(Color.ink3)
                    }
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("Note to June: \(note.text). \(note.statusText)")
                }
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
        }
    }

    private var modelMenu: some View {
        let name: String = switch store.agent {
        case .auto: "Auto"
        case .local: "Local"
        case .claude: "Cloud"
        }
        return Menu {
            Button("Auto") { store.agent = .auto }
            Button("Local") { store.agent = .local }
            Button("Cloud") { store.agent = .claude }
        } label: {
            Image(systemName: "cpu")
        }
        .accessibilityLabel("Model: \(name). Change model")
    }

    private var photoRow: some View {
        ScrollView(.horizontal) {
            HStack(spacing: 8) {
                ForEach(photos) { photo in
                    ZStack(alignment: .topTrailing) {
                        Group {
                            if let preview = photo.preview {
                                Image(uiImage: preview).resizable().scaledToFill()
                            } else {
                                Color.chip
                            }
                        }
                        .frame(width: 64, height: 64)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Color.line, lineWidth: 1))
                        .accessibilityLabel("Photo to send")
                        Button {
                            photos.removeAll { $0.id == photo.id }
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(Color.cream)
                                .frame(width: 22, height: 22)
                                .background(Color.ink.opacity(0.8), in: Circle())
                                .frame(width: 44, height: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .offset(x: 11, y: -11)
                        .accessibilityLabel("Remove photo")
                    }
                    .padding(.top, 8).padding(.trailing, 8)
                }
            }
        }
        .scrollIndicators(.hidden)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var photoMenu: some View {
        Menu {
            Button { sources.takePhoto() } label: { Label("Take photo", systemImage: "camera") }
            Button { sources.choosePhotos() } label: { Label("Choose photos", systemImage: "photo.on.rectangle") }
        } label: {
            Image(systemName: "photo")
        }
        .disabled(photos.count >= 4)
        .accessibilityLabel("Add photo")
    }

    private var composer: some View {
        let field = TextField("Message June", text: $draft)
            .font(.subheadline)
            .focused($composerFocused)
            .submitLabel(.send)
            .onSubmit(sendDraft)
            .accessibilityLabel("Message June")
        let mic = Button { showCall = true } label: {
            Image(systemName: "phone").font(.system(size: 16)).foregroundStyle(Color.ink2)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel("Call June")
        // While June works, a message waits its turn (on a server that has the queue), and a note can steer her.
        let canQueue = store.chatQueueing
        let send = PebbleButton(systemName: "arrow.up", label: store.isSending ? "Send and wait" : "Send", action: sendDraft)
            .disabled(store.isSending && !canQueue)
        let steer = Button {
            let text = draft
            Task { if await store.steer(text) { draft = "" } }
        } label: {
            Image(systemName: "arrow.turn.up.right").font(.system(size: 16)).foregroundStyle(Color.ink2)
                .frame(width: 44, height: 44).contentShape(Rectangle())
        }
        .accessibilityLabel("Steer June")
        .accessibilityHint("Sends this as a note she reads before her next step")
        .accessibilityIdentifier("steerButton")
        .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty)
        let showSteer = store.isSending && canQueue
        return Group {
            if typeSize.isAccessibilitySize {
                // The field gets its own line so it keeps its width.
                VStack(alignment: .leading, spacing: 0) {
                    field.frame(minHeight: 44)
                    HStack(spacing: 2) { Spacer(minLength: 0); mic; if showSteer { steer }; send }
                }
                .padding(.leading, 16).padding(.trailing, 4).padding(.top, 4)
            } else {
                HStack(spacing: 2) { field; mic; if showSteer { steer }; send }
                    .padding(.leading, 16).padding(.trailing, 4)
            }
        }
        .frame(minHeight: 52)
        .background {
            RoundedRectangle(cornerRadius: typeSize.isAccessibilitySize ? 26 : 40, style: .continuous).fill(Color.card)
                .shadow(color: Color(hex: 0x3C2814, opacity: 0.08), radius: 11, y: 8)
        }
        .overlay(RoundedRectangle(cornerRadius: typeSize.isAccessibilitySize ? 26 : 40, style: .continuous).stroke(Color.line, lineWidth: 1))
    }

    /// Clears the draft only once the store has taken it, so a refused send keeps your text.
    private func sendDraft() {
        if store.submit(draft, photos: photos.map(\.data)) {
            draft = ""
            photos = []
        }
    }
}

// MARK: Message row

private struct MessageView: View {
    @Environment(AppStore.self) private var store
    @Environment(ThreadsStore.self) private var threads
    let message: Message
    /// Where the reply waits in line, while June is busy: 1 is next.
    var queuedPosition: Int?
    /// This message of yours waits its turn: where, and what to do about it.
    var queued: QueuedInfo?
    var failed = false
    /// June's answer stopped short (the server stopped in the middle of it).
    var cutOff = false
    var onRetry: () -> Void = {}
    var onRetryCutOff: () -> Void = {}
    var onOpenImage: (ImageRef) -> Void = { _ in }

    /// A message the server knows by its own id (not one still being sent) can start a thread.
    private var canThread: Bool {
        threads.available == true && !message.id.hasPrefix("local_") && !message.id.hasPrefix("pending_")
            && (!message.text.isEmpty || message.images?.isEmpty == false)
    }

    /// What a thread started from this message is called until the server names it.
    private var titleHint: String { message.text.isEmpty ? "Photo" : String(message.text.prefix(60)) }

    /// The threads started from this message: what the server said, plus one this phone started since.
    private var threadLinks: [ThreadLink] {
        if let known = message.threads, !known.isEmpty { return known }
        guard let id = threads.existing(.message, message.id), let thread = threads.threads.first(where: { $0.id == id }) else { return [] }
        return [ThreadLink(id: thread.id, title: thread.title, count: thread.count)]
    }

    var body: some View {
        row
            .contextMenu {
                if canThread {
                    Button { ask() } label: { Label(askName, systemImage: "text.bubble") }
                }
            }
    }

    /// What a screen reader offers on a message that can start a thread. It is set on the message's own text and photos, not on the
    /// whole row: on the row it also sat on the small lines under a message (the tools it ran), which the accessibility audit
    /// reads as controls too small to hit (issue 674).
    private var askName: String { threads.existing(.message, message.id) == nil ? "Ask about this" : "Open thread" }

    private func ask() {
        Task {
            if let id = threads.existing(.message, message.id), let thread = threads.threads.first(where: { $0.id == id }) {
                threads.show(thread)
            } else {
                await threads.start(.message, id: message.id, title: titleHint)
            }
        }
    }

    /// "3 messages" under a message that threads started from.
    @ViewBuilder private var repliesLine: some View {
        if !threadLinks.isEmpty, threads.available == true {
            ForEach(threadLinks) { link in
                Button {
                    Task {
                        if let known = threads.threads.first(where: { $0.id == link.id }) { threads.show(known) }
                        else { await threads.start(.message, id: message.id, title: titleHint) }
                    }
                } label: {
                    Label(link.messagesText, systemImage: "text.bubble")
                        .font(.caption.weight(.semibold)).foregroundStyle(Color.ink3)
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint("Opens the thread")
            }
        }
    }

    @ViewBuilder private var row: some View {
        switch message.role {
        case .you where queued != nil:
            if let queued { QueuedMessageBubble(text: message.text, info: queued) { imageGrid(alignment: .trailing) } }
        case .you:
            VStack(alignment: .trailing, spacing: 4) {
                imageGrid(alignment: .trailing)
                if !message.text.isEmpty {
                    Text(message.text)
                        .font(.subheadline)
                        .foregroundStyle(Color.ink)
                        .padding(.horizontal, 14).padding(.vertical, 10)
                        .background(Color.chip, in: UnevenRoundedRectangle(topLeadingRadius: 18, bottomLeadingRadius: 18,
                                                                          bottomTrailingRadius: 6, topTrailingRadius: 18,
                                                                          style: .continuous))
                        .accessibilityLabel(failed ? "You, not sent: \(message.text)" : "You: \(message.text)")
                        .accessibilityAction(named: askName) { if canThread { ask() } }
                } else if failed {
                    Text("Photo not sent").font(.caption).foregroundStyle(Color.ink2)
                }
                repliesLine
                if failed {
                    HStack(spacing: 6) {
                        Image(systemName: "exclamationmark.circle").accessibilityHidden(true)
                        Text("Not sent")
                        Button("Try again", action: onRetry)
                            .fontWeight(.semibold)
                            .frame(minHeight: 44)
                    }
                    .font(.caption)
                    .foregroundStyle(Color(hex: 0x8A3F24))
                }
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
            .padding(.leading, 60)
        case .june:
            VStack(alignment: .leading, spacing: 8) {
                if message.text.isEmpty, queuedPosition != nil, store.queuedIDs[message.id] != nil {
                    Button("Take back") { Task { await store.takeBack(pending: message.id) } }
                        .font(.footnote.weight(.semibold))
                        .frame(minHeight: 44)
                        .accessibilityHint("Cancels this message before June starts on it")
                        .accessibilityIdentifier("takeBack")
                }
                if let why = store.answerFailures[message.id] {
                    if !message.text.isEmpty { Text(message.text).serif(19, relativeTo: .body).foregroundStyle(Color.ink) }
                    VStack(alignment: .leading, spacing: 2) {
                        Label("Could not answer.", systemImage: "exclamationmark.circle").font(.caption.weight(.semibold))
                        if !why.isEmpty { Text(verbatim: why).font(.caption) }
                    }
                    .foregroundStyle(Color(hex: 0x8A3F24))
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("June could not answer. \(why)")
                    .accessibilityIdentifier("couldNotAnswer")
                } else {
                Text(message.text.isEmpty ? (queuedPosition.map(QueueText.line(position:)) ?? "…") : message.text)
                    .serif(19, relativeTo: .body)
                    .foregroundStyle(message.text.isEmpty && queuedPosition != nil ? Color.ink3 : Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel(message.text.isEmpty && queuedPosition != nil
                                        ? QueueText.line(position: queuedPosition ?? 1) : "June: \(message.text)")
                    .accessibilityAction(named: askName) { if canThread { ask() } }
                if cutOff {
                    HStack(spacing: 6) {
                        Image(systemName: "exclamationmark.circle").accessibilityHidden(true)
                        Text("This answer was cut off.")
                        Button("Try again", action: onRetryCutOff)
                            .fontWeight(.semibold)
                            .frame(minHeight: 44)
                            .accessibilityIdentifier("retryCutOff")
                    }
                    .font(.caption)
                    .foregroundStyle(Color(hex: 0x8A3F24))
                    .accessibilityIdentifier("cutOffNote")
                }
                }
                imageGrid(alignment: .leading)
                MessageExtras(message: message)
                ForEach(message.memory, id: \.self) { ref in
                    Button { store.openPage(ref.pageId) } label: {
                        Chip(symbol: "clock", text: "From \(DayKey.short(ref.date)) · \(ref.title)",
                             fill: .chip, foreground: .ink3)
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityHint("Opens the page")
                    if store.useSampleData, ref.pageId == "pg_gpu_setup" { ChecklistProgressCard() }
                }
                if !message.tools.isEmpty {
                    Text("› ran \(message.tools.count) \(message.tools.count == 1 ? "tool" : "tools") · "
                         + message.tools.map(\.summary).joined(separator: ", "))
                        .font(.mono())
                        .foregroundStyle(Color.ink3)
                }
                ForEach(message.skills, id: \.self) { skill in
                    Chip(symbol: "sparkle", text: "\(skill.event == .new ? "New skill" : "Used skill") · \(skill.name)",
                         fill: Color(hex: 0xEDE6F3), foreground: Color.lilacText)
                }
                repliesLine
            }
        }
    }
}

extension MessageView {
    /// Photos on a message: large for one, a small grid for more. Tap opens the viewer.
    @ViewBuilder fileprivate func imageGrid(alignment: HorizontalAlignment) -> some View {
        if let images = message.images, !images.isEmpty {
            let single = images.count == 1
            let side: CGFloat = single ? 200 : 110
            FlowRow(spacing: 6, alignment: alignment == .trailing ? .trailing : .leading) {
                ForEach(images) { image in
                    Button { onOpenImage(image) } label: {
                        JuneImage(ref: image, size: single ? .full : .thumb)
                            .frame(width: single ? side : side, height: single ? side * 0.75 : side)
                            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(image.alt ?? "Photo")
                    .accessibilityHint("Opens the photo")
                    .accessibilityAction(named: askName) { if canThread { ask() } }
                }
            }
        }
    }
}

/// Wraps its children onto new lines, aligned to one side.
private struct FlowRow: Layout {
    var spacing: CGFloat = 6
    var alignment: HorizontalAlignment = .leading

    private func rows(_ subviews: Subviews, width: CGFloat) -> [[Int]] {
        var out: [[Int]] = [[]]
        var x: CGFloat = 0
        for (i, v) in subviews.enumerated() {
            let w = v.sizeThatFits(.unspecified).width
            if x > 0, x + w > width { out.append([]); x = 0 }
            out[out.count - 1].append(i)
            x += w + spacing
        }
        return out
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        let r = rows(subviews, width: width)
        let heights = r.map { $0.map { subviews[$0].sizeThatFits(.unspecified).height }.max() ?? 0 }
        let widest = r.map { row in row.reduce(CGFloat(0)) { $0 + subviews[$1].sizeThatFits(.unspecified).width } + spacing * CGFloat(max(0, row.count - 1)) }.max() ?? 0
        return CGSize(width: min(width, widest), height: heights.reduce(0, +) + spacing * CGFloat(max(0, r.count - 1)))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in rows(subviews, width: bounds.width) {
            let sizes = row.map { subviews[$0].sizeThatFits(.unspecified) }
            let total = sizes.reduce(0) { $0 + $1.width } + spacing * CGFloat(max(0, row.count - 1))
            var x = alignment == .trailing ? bounds.maxX - total : bounds.minX
            for (n, i) in row.enumerated() {
                subviews[i].place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(sizes[n]))
                x += sizes[n].width + spacing
            }
            y += (sizes.map(\.height).max() ?? 0) + spacing
        }
    }
}

private struct Chip: View {
    let symbol: String
    let text: String
    let fill: Color
    let foreground: Color

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: symbol).font(.caption.weight(.semibold)).accessibilityHidden(true)
            Text(text).font(.footnote)
        }
        .foregroundStyle(foreground)
        .padding(.horizontal, 11)
        .frame(minHeight: 28)
        .background(fill, in: Capsule())
    }
}

/// Sample wiki card shown under the sample setup memory chip.
private struct ChecklistProgressCard: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Model server setup").font(.subheadline.weight(.semibold))
                Spacer()
                Text("4 of 6 done").font(.footnote).foregroundStyle(Color.ink3)
            }
            GeometryReader { geo in
                Capsule().fill(Color.chip)
                    .overlay(alignment: .leading) { Capsule().fill(Color.clay).frame(width: geo.size.width * 0.66) }
            }
            .frame(height: 6)
            .padding(.top, 8)
            Text("Next · Turn on SSH · Reserve its address")
                .font(.subheadline).foregroundStyle(Color.ink3).padding(.top, 10)
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .background {
            RoundedRectangle(cornerRadius: 18, style: .continuous).fill(Color.card)
                .shadow(color: Color(hex: 0x3C2814, opacity: 0.06), radius: 11, y: 8)
        }
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).stroke(Color.line, lineWidth: 1))
        .accessibilityElement(children: .combine)
    }
}
