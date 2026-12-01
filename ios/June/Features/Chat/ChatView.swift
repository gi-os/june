import SwiftUI

struct ChatView: View {
    @Environment(AppStore.self) private var store
    @State private var draft = ""
    /// `-JuneCall YES` as a launch argument opens the call screen (for screenshots and UI tests).
    @State private var showCall = UserDefaults.standard.bool(forKey: "JuneCall")
    @State private var searching = false
    @State private var query = ""
    @State private var photos: [PendingPhoto] = []
    @State private var sources = PhotoSources()
    @State private var viewing: ImageRef?
    @FocusState private var composerFocused: Bool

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
                                       .init(color: Color.paper.opacity(0.8), location: 0.18),
                                       .init(color: Color.paper.opacity(0.8), location: 0.66),
                                       .init(color: Color.paper.opacity(0.12), location: 1)],
                               startPoint: .top, endPoint: .bottom)
            }
            .ignoresSafeArea()
            .allowsHitTesting(false)

            VStack(spacing: 0) {
                header
                messageList
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 10) {
                slashRow
                if !photos.isEmpty { photoRow }
                composer
                Color.clear.frame(height: JuneLayout.tabBarReserve - 12)
            }
            .padding(.horizontal, 16)
        }
        .fullScreenCover(isPresented: $showCall) { CallView() }
        .photoSources($sources, maxCount: max(1, 4 - photos.count)) { added in
            photos = Array((photos + added.map(PendingPhoto.init)).prefix(4))
        }
        .imageViewer($viewing)
    }

    // MARK: Header

    private var header: some View {
        VStack(spacing: 8) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("june").serif(28, relativeTo: .title)
                    Text("One conversation since Oct 2").font(.footnote).foregroundStyle(Color.ink2)
                }
                Spacer()
                RoundIconButton(systemName: "phone", label: "Call June") { showCall = true }
                RoundIconButton(systemName: searching ? "xmark" : "magnifyingglass",
                                label: searching ? "Close search" : "Search the conversation") {
                    searching.toggle()
                    if !searching { query = "" }
                }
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
                    ForEach(Array(items.enumerated()), id: \.element.id) { index, message in
                        if index == 0 || DayKey.key(items[index - 1].createdAt) != DayKey.key(message.createdAt) {
                            DayDivider(label: dayLabel(message.createdAt))
                        }
                        MessageView(message: message,
                                    failed: store.failedMessageIDs.contains(message.id),
                                    onRetry: { store.retry(message.id) },
                                    onOpenImage: { viewing = $0 })
                            .id(message.id)
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .padding(.horizontal, 20)
                .padding(.top, 16)
                .padding(.bottom, 8)
            }
            .scrollIndicators(.hidden)
            .defaultScrollAnchor(.bottom)
            .scrollDismissesKeyboard(.interactively)
            .mask {
                VStack(spacing: 0) {
                    LinearGradient(colors: [.clear, .black], startPoint: .top, endPoint: .bottom).frame(height: 56)
                    Rectangle()
                }
            }
            .onChange(of: store.messages.last?.text) { scrollDown(proxy) }
            .onChange(of: store.messages.count) { scrollDown(proxy) }
        }
    }

    private func scrollDown(_ proxy: ScrollViewProxy) {
        withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo("bottom", anchor: .bottom) }
    }

    private func dayLabel(_ date: Date) -> String {
        let key = DayKey.key(date)
        if key == store.todayKey || key == DayKey.key(.now) { return "Today" }
        if key == DayKey.shift(store.todayKey, days: -1) { return "Yesterday" }
        return DayKey.weekdayWide(key)
    }

    // MARK: Composer

    private var slashRow: some View {
        HStack(spacing: 6) {
            ForEach(["/remember", "/brief", "/map"], id: \.self) { command in
                Button {
                    draft = command + " "
                    composerFocused = true
                } label: {
                    Text(command)
                        .font(.mono(12))
                        .foregroundStyle(Color.ink3)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 32)
                        .background(Color.card.opacity(0.75), in: Capsule())
                        .overlay(Capsule().stroke(Color.chipLine, lineWidth: 1))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Command \(command)")
            }
            Spacer(minLength: 0)
            modelChip
        }
    }

    private var modelChip: some View {
        let local = store.agent != .claude
        let name = store.activeAgent?.name ?? (local ? "Local" : "Cloud")
        let place = local ? "local" : "cloud"
        return Menu {
            if store.agents.isEmpty {
                Button("Local") { store.agent = .local }
                Button("Cloud") { store.agent = .claude }
            } else {
                ForEach(store.agents) { agent in
                    Button("\(agent.name) · \(agent.where == .local ? "local" : "cloud")") {
                        store.agent = agent.where == .local ? .local : .claude
                    }
                }
            }
        } label: {
            HStack(spacing: 6) {
                Circle().fill(local ? Color.sageDeep : Color(hex: 0x9F8AB5)).frame(width: 7, height: 7)
                Text("\(name) · \(place)").font(.caption.weight(.semibold))
                    .lineLimit(1).fixedSize(horizontal: true, vertical: false)
                Image(systemName: "chevron.down").font(.system(size: 10, weight: .bold))
            }
            .foregroundStyle(local ? Color(hex: 0x3F5A39) : Color.lilacText)
            .padding(.leading, 12).padding(.trailing, 10)
            .frame(minHeight: 32)
            .background(local ? Color(hex: 0xE9F0E4) : Color(hex: 0xEDE6F3), in: Capsule())
            .overlay(Capsule().stroke(local ? Color(hex: 0xC9D8C1) : Color(hex: 0xD9CCE6), lineWidth: 1))
        }
        .accessibilityLabel("Model: \(name), \(place). Change model")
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
            Image(systemName: "photo").font(.system(size: 16)).foregroundStyle(Color.ink2)
                .frame(width: 44, height: 44)
        }
        .disabled(photos.count >= 4)
        .accessibilityLabel("Add photo")
    }

    private var composer: some View {
        HStack(spacing: 2) {
            photoMenu
            TextField("Message June", text: $draft)
                .font(.subheadline)
                .focused($composerFocused)
                .submitLabel(.send)
                .onSubmit(sendDraft)
                .accessibilityLabel("Message June")
            Button { showCall = true } label: {
                Image(systemName: "mic").font(.system(size: 16)).foregroundStyle(Color.ink2)
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel("Talk")
            PebbleButton(systemName: "arrow.up", label: "Send", action: sendDraft)
                .disabled(store.isSending)
        }
        .padding(.leading, 4).padding(.trailing, 4)
        .frame(minHeight: 52)
        .background(Color.card, in: Capsule())
        .overlay(Capsule().stroke(Color.line, lineWidth: 1))
        .shadow(color: Color(hex: 0x3C2814, opacity: 0.08), radius: 11, y: 8)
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
    let message: Message
    var failed = false
    var onRetry: () -> Void = {}
    var onOpenImage: (ImageRef) -> Void = { _ in }

    var body: some View {
        switch message.role {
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
                } else if failed {
                    Text("Photo not sent").font(.caption).foregroundStyle(Color.ink2)
                }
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
                Text(message.text.isEmpty ? "…" : message.text)
                    .serif(19, relativeTo: .body)
                    .foregroundStyle(Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("June: \(message.text)")
                imageGrid(alignment: .leading)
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
                        .font(.mono(12))
                        .foregroundStyle(Color.ink2)
                }
                ForEach(message.skills, id: \.self) { skill in
                    Chip(symbol: "sparkle", text: "\(skill.event == .new ? "New skill" : "Used skill") · \(skill.name)",
                         fill: Color(hex: 0xEDE6F3), foreground: Color.lilacText)
                }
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
            Image(systemName: symbol).font(.system(size: 11, weight: .semibold))
            Text(text).font(.caption)
        }
        .foregroundStyle(foreground)
        .padding(.horizontal, 11)
        .frame(minHeight: 28)
        .background(fill, in: Capsule())
        .accessibilityElement(children: .combine)
    }
}

/// Sample wiki card shown under the sample setup memory chip.
private struct ChecklistProgressCard: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("GPU box setup").font(.subheadline.weight(.semibold))
                Spacer()
                Text("4 of 6 done").font(.footnote).foregroundStyle(Color.ink2)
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
        .background(Color.card, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).stroke(Color.line, lineWidth: 1))
        .shadow(color: Color(hex: 0x3C2814, opacity: 0.06), radius: 11, y: 8)
        .accessibilityElement(children: .combine)
    }
}
