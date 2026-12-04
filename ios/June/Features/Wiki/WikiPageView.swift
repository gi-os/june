import SwiftUI

/// A wiki page in a sheet. Links open in the same sheet, with a Back button.
struct WikiPageView: View {
    @Environment(AppStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail

    /// Pages opened through links; the last one is showing.
    @State private var stack: [String]
    @State private var state: LoadState = .loading
    @State private var notice: String?
    @State private var busy = false

    // Summary
    @State private var editingSummary = false
    @State private var summaryDraft = ""

    // Photos
    @State private var sources = PhotoSources()
    @State private var photoTarget: PhotoTarget = .page
    @State private var viewing: ImageRef?

    // New fact
    @State private var factText = ""
    @State private var factPhoto: PendingPhoto?

    private enum LoadState {
        case loading
        case loaded(WikiPage)
        case failed
    }

    private enum PhotoTarget { case page, fact }

    init(pageID: String) {
        _stack = State(initialValue: [pageID])
    }

    private var currentID: String { stack.last ?? "" }

    var body: some View {
        NavigationStack {
            content
                .background(Color.paper.ignoresSafeArea())
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        if stack.count > 1 {
                            Button {
                                stack.removeLast()
                            } label: {
                                Label("Back", systemImage: "chevron.left")
                            }
                            .frame(minHeight: 44)
                        }
                    }
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } }
                    }
                }
                .navigationBarTitleDisplayMode(.inline)
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        .task(id: currentID) { await load() }
        .photoSources($sources, maxCount: photoTarget == .page ? 4 : 1) { datas in
            switch photoTarget {
            case .page: Task { await addPagephotos(datas) }
            case .fact: if let first = datas.first { factPhoto = PendingPhoto(data: first) }
            }
        }
        .imageViewer($viewing)
        .alert("Could not save", isPresented: Binding(get: { notice != nil }, set: { if !$0 { notice = nil } })) {
            Button("OK", role: .cancel) {}
        } message: {
            if let notice { Text(ErrorText.askingToTryAgain(notice)) }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch state {
        case .loading:
            ProgressView("Loading")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .failed:
            VStack(spacing: 14) {
                Text("Could not load this page.").serif(20, relativeTo: .title3).foregroundStyle(Color.ink)
                Button("Try again") { Task { await load() } }
                    .buttonStyle(PillButtonStyle(height: 44))
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(20)
        case .loaded(let page):
            list(page)
        }
    }

    // MARK: Loading and saving

    private func load() async {
        state = .loading
        editingSummary = false
        do {
            state = .loaded(try await store.wikiPage(id: currentID))
        } catch {
            if error.isCancellation { return }
            state = .failed
        }
    }

    /// Sends a patch and shows the page it returns. Returns false when it failed.
    @discardableResult
    private func save(_ patch: WikiPatch) async -> Bool {
        busy = true
        defer { busy = false }
        do {
            state = .loaded(try await store.patchWiki(id: currentID, patch))
            return true
        } catch {
            notice = error.userMessage
            return false
        }
    }

    private func addPagephotos(_ datas: [Data]) async {
        busy = true
        var ids: [String] = []
        for data in datas {
            do { ids.append(try await store.uploadPhoto(data).id) } catch { notice = error.userMessage }
        }
        busy = false
        guard !ids.isEmpty else { return }
        await save(WikiPatch(addImageIds: ids))
    }

    private func addFact() async {
        let text = factText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        busy = true
        var imageId: String?
        if let photo = factPhoto {
            do { imageId = try await store.uploadPhoto(photo.data).id } catch {
                busy = false
                notice = error.userMessage
                return
            }
        }
        busy = false
        if await save(WikiPatch(addFacts: [.init(text: text, date: nil, imageId: imageId)])) {
            factText = ""
            factPhoto = nil
        }
    }

    // MARK: Page

    private func list(_ page: WikiPage) -> some View {
        List {
            Section {
                header(page).listRowStyle()
            }
            if let images = page.images, !images.isEmpty {
                Section { imagesRow(images).listRowStyle() }
            } else {
                Section { addPhotoButton.listRowStyle() }
            }
            Section {
                sectionTitle("Facts").listRowStyle()
                if page.facts.isEmpty {
                    Text("No facts yet.").font(.subheadline).foregroundStyle(Color.ink2).listRowStyle()
                }
                ForEach(page.facts) { fact in
                    factRow(fact).listRowStyle()
                        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                            Button("Delete", role: .destructive) {
                                Task { await save(WikiPatch(removeFactIds: [fact.id])) }
                            }
                        }
                }
                addFactRow.listRowStyle()
            }
            if !page.history.isEmpty {
                Section {
                    sectionTitle("History").listRowStyle()
                    ForEach(Array(page.history.enumerated()), id: \.offset) { _, item in
                        historyRow(item).listRowStyle()
                    }
                }
            }
            if !page.links.isEmpty {
                Section {
                    sectionTitle("Links").listRowStyle()
                    FlowLayout(spacing: 8) {
                        ForEach(page.links) { link in
                            Button { stack.append(link.id) } label: {
                                Label(link.title, systemImage: "link")
                                    .font(.subheadline)
                                    .foregroundStyle(Color.ink)
                                    .padding(.horizontal, 14)
                                    .frame(minHeight: 44)
                                    .background(Color.chip, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .accessibilityHint("Opens the page")
                        }
                    }
                    .listRowStyle()
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .scrollDismissesKeyboard(.interactively)
        .disabled(busy)
        .overlay(alignment: .top) { if busy { ProgressView().padding(.top, 8) } }
    }

    private func sectionTitle(_ text: String) -> some View {
        Text(text).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink3)
            .textCase(nil)
            .accessibilityAddTraits(.isHeader)
    }

    // MARK: Header and summary

    private func header(_ page: WikiPage) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(page.title)
                .serif(34, relativeTo: .largeTitle)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            if editingSummary {
                TextEditor(text: $summaryDraft)
                    .font(.body)
                    .frame(minHeight: 120)
                    .scrollContentBackground(.hidden)
                    .padding(8)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Color.line, lineWidth: 1))
                    .accessibilityLabel("Summary")
                HStack(spacing: 8) {
                    Button("Save") {
                        let text = summaryDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                        Task { if await save(WikiPatch(summary: text)) { editingSummary = false } }
                    }
                    .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
                    Button("Cancel") { editingSummary = false }
                        .buttonStyle(PillButtonStyle(height: 44))
                }
            } else {
                Text(page.summary.isEmpty ? "No summary yet." : page.summary)
                    .serif(19, relativeTo: .body)
                    .foregroundStyle(page.summary.isEmpty ? Color.ink2 : Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                Button {
                    summaryDraft = page.summary
                    editingSummary = true
                } label: {
                    Label("Edit", systemImage: "pencil")
                }
                .buttonStyle(PillButtonStyle(height: 44))
            }
        }
        .padding(.top, 4)
    }

    // MARK: Photos

    private func imagesRow(_ images: [ImageRef]) -> some View {
        ScrollView(.horizontal) {
            HStack(spacing: 10) {
                ForEach(images) { image in
                    Button { viewing = image } label: {
                        JuneImage(ref: image, size: .thumb)
                            .frame(width: 112, height: 112)
                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.line, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(image.alt ?? "Photo")
                    .accessibilityHint("Opens the photo")
                    .contextMenu {
                        Button("Remove photo", systemImage: "trash", role: .destructive) {
                            Task { await save(WikiPatch(removeImageIds: [image.id])) }
                        }
                    }
                }
                addPhotoButton
            }
        }
        .scrollIndicators(.hidden)
    }

    private var addPhotoButton: some View {
        Menu {
            Button("Take photo", systemImage: "camera") { photoTarget = .page; sources.takePhoto() }
            Button("Choose photo", systemImage: "photo") { photoTarget = .page; sources.choosePhotos() }
        } label: {
            Label("Add photo", systemImage: "photo.badge.plus")
                .font(.subheadline.weight(.medium))
                .foregroundStyle(Color.ink)
                .padding(.horizontal, 14)
                .frame(minHeight: 44)
                .background(Color.chip, in: Capsule())
                .contentShape(Capsule())
        }
    }

    // MARK: Facts

    private func factRow(_ fact: WikiPage.Fact) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Text(DayKey.short(fact.date)).font(.caption.weight(.semibold)).foregroundStyle(Color.ink2)
                    if fact.setBy == .you {
                        Text("You")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Color.clayText)
                            .padding(.horizontal, 7).padding(.vertical, 2)
                            .background(Color(hex: 0xF3E1D8), in: Capsule())
                    }
                }
                Text(fact.text).font(.body).foregroundStyle(Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                if let source = fact.source { sourceChip(source) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let image = fact.image {
                Button { viewing = image } label: {
                    JuneImage(ref: image, size: .thumb)
                        .frame(width: 64, height: 64)
                        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
                .buttonStyle(.plain)
                .accessibilityLabel(image.alt ?? "Photo")
                .accessibilityHint("Opens the photo")
            }
        }
        .padding(14)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
        .accessibilityElement(children: .contain)
    }

    private func sourceChip(_ source: SourceRef) -> some View {
        Label(source.title, systemImage: Self.symbol(source.kind))
            .font(.caption)
            .foregroundStyle(Color.ink3)
            .padding(.horizontal, 9).padding(.vertical, 4)
            .background(Color.chip, in: Capsule())
            .accessibilityLabel("Source: \(source.title)")
    }

    private static func symbol(_ kind: SourceRef.Kind) -> String {
        switch kind {
        case .mail: "envelope"
        case .chat: "bubble.left"
        case .calendar: "calendar"
        case .note: "note.text"
        case .photo: "photo"
        case .message: "message"
        case .file: "doc"
        case .task: "checklist"
        case .web: "globe"
        case .meeting: "person.2"
        case .app: "square.grid.2x2"
        case .activity: "clock.arrow.circlepath"
        case .other: "link"
        }
    }

    private var addFactRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                TextField("Add a fact", text: $factText, axis: .vertical)
                    .font(.body)
                    .lineLimit(1...4)
                    .frame(minHeight: 44)
                Button {
                    photoTarget = .fact
                    sources.choosePhotos()
                } label: {
                    Image(systemName: "photo.badge.plus")
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                        .foregroundStyle(Color.ink2)
                }
                .accessibilityLabel("Add photo to fact")
                Button("Add") { Task { await addFact() } }
                    .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
                    .disabled(factText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            if let photo = factPhoto, let preview = photo.preview {
                HStack(spacing: 10) {
                    Image(uiImage: preview).resizable().scaledToFill()
                        .frame(width: 56, height: 56)
                        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .accessibilityLabel("Photo for this fact")
                    Button("Remove") { factPhoto = nil }
                        .font(.subheadline)
                        .frame(minHeight: 44)
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 4)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous)
            .stroke(Color.line, style: StrokeStyle(lineWidth: 1, dash: [4, 3])))
    }

    // MARK: History

    private func historyRow(_ item: WikiPage.HistoryItem) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(item.text).font(.subheadline).strikethrough().foregroundStyle(Color.ink2)
            Text(DayKey.short(item.date)).font(.caption).foregroundStyle(Color.ink2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Older: \(item.text), \(DayKey.short(item.date))")
    }
}

private extension View {
    /// Clear rows with room between them, so the cards carry the look.
    func listRowStyle() -> some View {
        self.listRowBackground(Color.clear)
            .listRowSeparator(.hidden)
            .listRowInsets(EdgeInsets(top: 5, leading: 20, bottom: 5, trailing: 20))
    }
}

/// Chips that wrap onto new lines.
struct FlowLayout: Layout {
    var spacing: CGFloat = 8
    /// An item wider than the row is asked to fit it (its label wraps), where it would otherwise keep its own width and
    /// make the layout wider than its row. Left off, items keep their own width; Today's cards turn it on at the
    /// largest text sizes, where one long label would push the whole page wider than the screen.
    var fitsWideItems = false

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(width: proposal.width ?? .infinity, subviews: subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let result = arrange(width: bounds.width, subviews: subviews)
        for (index, origin) in result.origins.enumerated() {
            subviews[index].place(at: CGPoint(x: bounds.minX + origin.x, y: bounds.minY + origin.y),
                                  proposal: result.proposals[index])
        }
    }

    private func arrange(width: CGFloat, subviews: Subviews) -> (size: CGSize, origins: [CGPoint], proposals: [ProposedViewSize]) {
        var origins: [CGPoint] = []
        var proposals: [ProposedViewSize] = []
        var x: CGFloat = 0, y: CGFloat = 0, rowHeight: CGFloat = 0, maxX: CGFloat = 0
        for view in subviews {
            var proposal = ProposedViewSize.unspecified
            var size = view.sizeThatFits(proposal)
            if fitsWideItems, size.width > width {
                proposal = ProposedViewSize(width: width, height: nil)
                size = view.sizeThatFits(proposal)
            }
            if x > 0, x + size.width > width {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            origins.append(CGPoint(x: x, y: y))
            proposals.append(proposal)
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
            maxX = max(maxX, x - spacing)
        }
        return (CGSize(width: maxX, height: y + rowHeight), origins, proposals)
    }
}
