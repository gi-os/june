import SwiftUI

struct ChatView: View {
    @Environment(AppStore.self) private var store
    @State private var draft = ""
    /// `-JuneCall YES` as a launch argument opens the call screen (for screenshots and UI tests).
    @State private var showCall = UserDefaults.standard.bool(forKey: "JuneCall")
    @State private var searching = false
    @State private var query = ""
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
                composer
                Color.clear.frame(height: JuneLayout.tabBarReserve - 12)
            }
            .padding(.horizontal, 16)
        }
        .fullScreenCover(isPresented: $showCall) { CallView() }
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
                                    onRetry: { store.retry(message.id) })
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
        let local = store.agent == .local
        return Menu {
            Button("Z13 · local") { store.agent = .local }
            Button("Claude · cloud") { store.agent = .claude }
        } label: {
            HStack(spacing: 6) {
                Circle().fill(local ? Color.sageDeep : Color(hex: 0x9F8AB5)).frame(width: 7, height: 7)
                Text(local ? "Z13 · local" : "Claude · cloud").font(.caption.weight(.semibold))
                    .lineLimit(1).fixedSize(horizontal: true, vertical: false)
                Image(systemName: "chevron.down").font(.system(size: 10, weight: .bold))
            }
            .foregroundStyle(local ? Color(hex: 0x3F5A39) : Color.lilacText)
            .padding(.leading, 12).padding(.trailing, 10)
            .frame(minHeight: 32)
            .background(local ? Color(hex: 0xE9F0E4) : Color(hex: 0xEDE6F3), in: Capsule())
            .overlay(Capsule().stroke(local ? Color(hex: 0xC9D8C1) : Color(hex: 0xD9CCE6), lineWidth: 1))
        }
        .accessibilityLabel("Model: \(local ? "Z13, local" : "Claude, cloud"). Change model")
    }

    private var composer: some View {
        HStack(spacing: 6) {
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
        .padding(.leading, 18).padding(.trailing, 4)
        .frame(minHeight: 52)
        .background(Color.card, in: Capsule())
        .overlay(Capsule().stroke(Color.line, lineWidth: 1))
        .shadow(color: Color(hex: 0x3C2814, opacity: 0.08), radius: 11, y: 8)
    }

    /// Clears the draft only once the store has taken it, so a refused send keeps your text.
    private func sendDraft() {
        if store.submit(draft) { draft = "" }
    }
}

// MARK: Message row

private struct MessageView: View {
    let message: Message
    var failed = false
    var onRetry: () -> Void = {}

    var body: some View {
        switch message.role {
        case .you:
            VStack(alignment: .trailing, spacing: 4) {
                Text(message.text)
                    .font(.subheadline)
                    .foregroundStyle(Color.ink)
                    .padding(.horizontal, 14).padding(.vertical, 10)
                    .background(Color.chip, in: UnevenRoundedRectangle(topLeadingRadius: 18, bottomLeadingRadius: 18,
                                                                      bottomTrailingRadius: 6, topTrailingRadius: 18,
                                                                      style: .continuous))
                    .accessibilityLabel(failed ? "You, not sent: \(message.text)" : "You: \(message.text)")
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
                ForEach(message.memory, id: \.self) { ref in
                    Chip(symbol: "clock", text: "From \(DayKey.short(ref.date)) · \(ref.title)",
                         fill: .chip, foreground: .ink3)
                    if ref.pageId == "pg_z13_setup" { ChecklistProgressCard() }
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

/// Sample wiki card shown under the Z13 memory chip.
private struct ChecklistProgressCard: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Z13 setup").font(.subheadline.weight(.semibold))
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
