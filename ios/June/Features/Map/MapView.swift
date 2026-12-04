import SwiftUI

/// The map is laid out on a 390 x 650 reference canvas (the mockup below its header)
/// and scaled to the screen width. Item x/y from the API are 0 to 1 inside a board region.
struct MapView: View {
    @Environment(AppStore.self) private var store
    @Environment(PlacesStore.self) private var places
    @Environment(\.juneWide) private var wide
    @State private var selectedPlaceID: String? = LaunchFlags.string("JunePlace")
    @State private var fitToken = 0
    /// The last fit could not show every place at once (they are too far apart for a map this size).
    @State private var placesTooFar = false
    @State private var query = ""
    @State private var searchRoute: SearchRoute?
    @State private var checklist: [ChecklistEntry] = ChecklistEntry.sample
    @State private var headerHeight: CGFloat = 0

    private var shownMode: MapMode { places.shown }

    /// The boards as drawn: without the items that are places, once the places are on the map.
    private var boards: [Board] { places.hasMap ? BoardFilter.withoutPlaces(store.boards) : store.boards }

    private var selectedPlace: MapPlace? { places.places.first { $0.id == selectedPlaceID } }

    private struct Slot {
        var label: CGPoint
        var stack: [CGPoint] = []   // two mini cards
        var chip: CGPoint = .zero
    }

    // Reference positions (mockup coordinates, minus the 90 pt header).
    private static let originY: CGFloat = 90
    private static let slots: [Slot] = [
        Slot(label: CGPoint(x: 20, y: 180)),
        Slot(label: CGPoint(x: 258, y: 110), stack: [CGPoint(x: 292, y: 152), CGPoint(x: 280, y: 160)], chip: CGPoint(x: 284, y: 206)),
        Slot(label: CGPoint(x: 22, y: 650), stack: [CGPoint(x: 34, y: 694), CGPoint(x: 50, y: 700)], chip: CGPoint(x: 116, y: 710)),
        Slot(label: CGPoint(x: 266, y: 650), stack: [CGPoint(x: 270, y: 694), CGPoint(x: 286, y: 702)], chip: CGPoint(x: 284, y: 752))
    ]
    private static let region = CGRect(x: 22, y: 228, width: 336, height: 170)
    private static let cardWidths: [CGFloat] = [128, 150, 128]
    private static let cardHeight: CGFloat = 60

    /// The board drawn in full: the one opened last, else the first.
    private var openID: String? {
        let wanted = store.openBoardID
        return boards.first { $0.id == wanted }?.id ?? boards.first?.id
    }

    /// The open board first, so it takes the big slot; the rest follow as stacks in their own order.
    private var ordered: [Board] {
        guard let id = openID, let open = boards.first(where: { $0.id == id }) else { return boards }
        return [open] + boards.filter { $0.id != id }
    }

    private func open(_ board: Board) {
        withAnimation(.easeInOut(duration: 0.2)) { store.openBoardID = board.id }
    }

    private func slot(_ index: Int) -> Slot {
        if index < Self.slots.count { return Self.slots[index] }
        let n = index - Self.slots.count
        let x = 22 + CGFloat(n % 2) * 244, y = 800 + CGFloat(n / 2) * 130
        return Slot(label: CGPoint(x: x, y: y), stack: [CGPoint(x: x + 12, y: y + 44), CGPoint(x: x + 28, y: y + 50)],
                    chip: CGPoint(x: x + 90, y: y + 60))
    }

    private var canvasHeight: CGFloat {
        let extra = max(0, boards.count - Self.slots.count)
        return 730 + CGFloat((extra + 1) / 2) * 130
    }

    var body: some View {
        ZStack {
            PaintingBackground(name: "Footbridge", focus: UnitPoint(x: 0.46, y: 0.5))
            Color.paper.opacity(0.35).ignoresSafeArea().allowsHitTesting(false)
            EdgeScrim(height: headerHeight + 4)

            VStack(spacing: 0) {
                header.readHeight($headerHeight)
                if shownMode == .map {
                    mapPane
                } else {
                    ScrollView {
                        if wide { wideBoards } else { canvas }
                    }
                    .scrollIndicators(.hidden)
                }
            }
        }
        .task(id: store.apiVersion) { await places.load() }
        // A link to a board shows that board, not the places.
        .onChange(of: store.boardLinkCount, initial: true) { _, count in places.boardLinked(count) }
        .sheet(item: $searchRoute) { WikiSearchView(query: $0.query) }
        .onAppear {
            if let q = store.launchSearch {
                store.launchSearch = nil
                query = q
                searchRoute = SearchRoute(query: q)
            }
        }
        .safeAreaBar(edge: .bottom, spacing: 0) {
            AskBar(placeholder: "Find anything", text: $query, trailingSymbol: "magnifyingglass",
                   trailingLabel: "Search", showsMic: false,
                   shadow: Color(hex: 0x141910, opacity: 0.22),
                   onSubmit: search)
                .padding(.horizontal, 16)
                .padding(.bottom, 8)
        }
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button { store.openApps() } label: { Image(systemName: "square.grid.2x2") }
                    .accessibilityLabel("Apps")
                Button {
                    if shownMode == .map { fitToken += 1 } else { query = "" }
                } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                    .accessibilityLabel("Show everything")
                Button { searchRoute = SearchRoute(query: query.trimmingCharacters(in: .whitespacesAndNewlines)) } label: {
                    Image(systemName: "magnifyingglass")
                }
                .accessibilityLabel("Search")
            }
        }
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationBarTitleDisplayMode(.inline)
    }

    private func search() {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        searchRoute = SearchRoute(query: q)
    }

    private var summaryLine: String {
        shownMode == .map
            ? PlacesText.summary(places.places.count, tooFar: placesTooFar)
            : store.boardsLoaded && boards.isEmpty ? "Nothing on the map yet. Boards and places appear as June learns your life."
            : "Everything · \(CountText.count(boards.count, "board")) · \(CountText.count(boards.reduce(0) { $0 + $1.count }, "page"))"
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .top, spacing: 10) {
                Text("Map").serif(36, relativeTo: .largeTitle).accessibilityAddTraits(.isHeader)
                Spacer()
                if places.hasMap {
                    Picker("View", selection: Binding(get: { shownMode }, set: { places.choose($0) })) {
                        ForEach(MapMode.allCases) { Text($0.rawValue).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    .frame(maxWidth: 170)
                    .padding(.top, 4)
                }
            }
            // Under the switch rather than beside it, so the line has the whole width and breaks only between its parts.
            SegmentedLine(LineText.parts(summaryLine)).font(.footnote).foregroundStyle(Color.ink3)
            if places.available != true, let message = places.errorMessage {
                HStack(spacing: 8) {
                    Text(message).font(.footnote).foregroundStyle(Color.ink3)
                    Button("Try again") { Task { await places.load() } }.font(.footnote)
                }
            }
        }
        .padding(.horizontal, 20)
        .padding(.top, 6)
        .padding(.bottom, shownMode == .map ? 8 : 0)
    }

    // MARK: Places

    private var mapPane: some View {
        PlacesMapView(places: places.places, fitToken: fitToken, selectedID: $selectedPlaceID) { allShown, asked in
            placesTooFar = !allShown
            if !allShown, asked { AccessibilityNotification.Announcement(PlacesText.tooFar).post() }
        }
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 20, style: .continuous).stroke(Color.line, lineWidth: 1))
            // The map only. On the whole pane it would also cover the place card drawn over it, and the card could not be found.
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier(MapID.map)
            .padding(.horizontal, 16)
            .overlay(alignment: .bottom) {
                if let place = selectedPlace { placeCard(place).padding(.horizontal, 28).padding(.bottom, 12) }
            }
    }

    private func placeCard(_ place: MapPlace) -> some View {
        let text = VStack(alignment: .leading, spacing: 2) {
            Text(place.name).font(.headline).foregroundStyle(Color.ink)
            Text(PlacesText.detail(place)).font(.footnote).foregroundStyle(Color.ink3)
        }
        .accessibilityElement(children: .combine)
        let open = Button("Open") { store.openPage(place.pageId) }
            .buttonStyle(.borderedProminent)
            .tint(Color.clay)
            .accessibilityLabel("Open page \(place.name)")
        let close = Button { selectedPlaceID = nil } label: {
            Image(systemName: "xmark.circle.fill").font(.title3).foregroundStyle(Color.ink3)
                .frame(minWidth: 44, minHeight: 44)
        }
        .accessibilityLabel("Close")
        return PaperCard {
            // One row while the text and both buttons fit. At larger text sizes the buttons go under the text, which then
            // has the whole width (beside them it was squeezed and cut off).
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 12) { text; Spacer(minLength: 8); open; close }
                VStack(alignment: .leading, spacing: 8) {
                    text
                    HStack(spacing: 12) { open; Spacer(minLength: 8); close }
                }
            }
            .padding(.leading, 16).padding(.trailing, 4).padding(.vertical, 8)
        }
        .frame(maxWidth: 460)
        // One element for the card, so it has its own identifier and its text, Open and Close stay findable inside it.
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(MapID.card)
    }

    // MARK: Wide: every board at once

    /// With room to spare, every board shows with all its items; tapping one opens its page on the right.
    private var wideBoards: some View {
        VStack(alignment: .leading, spacing: 26) {
            ForEach(boards) { board in
                let dim = !matches(board.title) && !board.items.contains { matches($0.title, $0.subtitle) }
                VStack(alignment: .leading, spacing: 12) {
                    HStack(spacing: 10) {
                        Text(board.title)
                            .font(.hand(30, relativeTo: .title))
                            .foregroundStyle(board.pebble.inkColor)
                            .padding(.horizontal, 12)
                            .background(Color.card, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .accessibilityAddTraits(.isHeader)
                        Text(CountText.count(board.count, "page"))
                            .font(.caption).foregroundStyle(Color.ink3)
                            .padding(.horizontal, 8).padding(.vertical, 2)
                            .background(Color.card, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                    }
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 170), spacing: 12, alignment: .top)], spacing: 12) {
                        ForEach(Array(board.items.enumerated()), id: \.element.id) { i, item in
                            Button { store.openPage(item.pageId) } label: {
                                itemCard(item, width: nil, first: i == 0)
                            }
                            .buttonStyle(.plain)
                            .accessibilityHint("Opens the page")
                        }
                    }
                    ForEach(Array(board.notes.enumerated()), id: \.offset) { _, note in
                        Text(note.text)
                            .font(.hand(24, relativeTo: .title3))
                            .foregroundStyle(Color(hex: 0x8A3F24))
                            .padding(.horizontal, 10)
                            .background(Color.card, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                }
                .opacity(dim ? 0.35 : 1)
            }
        }
        .padding(.horizontal, 20)
        .padding(.top, 14)
        .padding(.bottom, 20)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: Canvas

    private var canvas: some View {
        GeometryReader { geo in
            let s = geo.size.width / 390
            ZStack(alignment: .topLeading) {
                inkLines(scale: s)
                ForEach(Array(ordered.enumerated()), id: \.element.id) { index, board in
                    boardView(board, index: index, scale: s)
                }
                if store.useSampleData, !boards.isEmpty { featured(scale: s) }
            }
            .frame(width: geo.size.width, height: canvasHeight * s, alignment: .topLeading)
        }
        .aspectRatio(390 / canvasHeight, contentMode: .fit)
    }

    private func place<V: View>(_ x: CGFloat, _ y: CGFloat, scale s: CGFloat, @ViewBuilder _ view: () -> V) -> some View {
        view().offset(x: x * s, y: (y - Self.originY) * s)
    }

    /// Where the open board's item cards go. Starts from the server's 0–1 positions (spread over a
    /// taller area when the sample checklist card isn't shown), then pushes any card that would
    /// overlap one already placed down until it's clear, so real data never stacks cards.
    private func itemOrigins(_ board: Board) -> [CGPoint] {
        let region = CGRect(x: Self.region.minX, y: Self.region.minY, width: Self.region.width,
                            height: store.useSampleData ? Self.region.height : 330)
        var placed: [CGRect] = []
        var origins: [CGPoint] = []
        for (i, item) in board.items.enumerated() {
            let w = Self.cardWidths[i % Self.cardWidths.count]
            var frame = CGRect(x: region.minX + item.x * (region.width - w),
                               y: region.minY + item.y * (region.height - Self.cardHeight),
                               width: w, height: Self.cardHeight)
            while let hit = placed.first(where: { $0.insetBy(dx: -6, dy: -6).intersects(frame) }) {
                frame.origin.y = hit.maxY + 12
            }
            placed.append(frame)
            origins.append(frame.origin)
        }
        return origins
    }

    /// Keeps a handwritten note inside the 390-wide canvas and clear of the item cards.
    private func noteOrigin(_ note: Board.Note, in board: Board) -> CGPoint {
        let size = CGSize(width: CGFloat(note.text.count) * 11 + 24, height: 34)
        let x = max(12, min(Self.region.minX + note.x * Self.region.width, 390 - 12 - size.width))
        var frame = CGRect(origin: CGPoint(x: x, y: Self.region.minY + note.y * Self.region.height), size: size)
        let cards = zip(itemOrigins(board), board.items.indices).map { origin, i in
            CGRect(origin: origin, size: CGSize(width: Self.cardWidths[i % Self.cardWidths.count], height: Self.cardHeight))
        }
        while let hit = cards.first(where: { $0.insetBy(dx: -4, dy: -4).intersects(frame) }) {
            frame.origin.y = hit.maxY + 8
        }
        return frame.origin
    }

    private func matches(_ text: String...) -> Bool {
        let q = query.trimmingCharacters(in: .whitespaces)
        return q.isEmpty || text.contains { $0.localizedCaseInsensitiveContains(q) }
    }

    @ViewBuilder
    private func boardView(_ board: Board, index: Int, scale s: CGFloat) -> some View {
        let slot = slot(index)
        let color = board.pebble.inkColor
        let isOpen = index == 0
        let dim = !matches(board.title) && !board.items.contains { matches($0.title, $0.subtitle) }

        Group {
            place(slot.label.x, slot.label.y, scale: s) {
                let label = Text(board.title)
                    .font(.hand(index == 0 ? 30 : 26, relativeTo: .title))
                    .foregroundStyle(color)
                    .padding(.horizontal, 12)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                if isOpen {
                    label
                } else {
                    // A closed board's label opens it (so does its card stack).
                    Button { open(board) } label: { label.frame(minHeight: 44) }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Open board \(board.title)")
                }
            }

            if !isOpen {
                ForEach(Array(slot.stack.enumerated()), id: \.offset) { i, p in
                    place(p.x, p.y, scale: s) {
                        Button { open(board) } label: {
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.card)
                            .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(Color.line, lineWidth: 1))
                            .frame(width: 52 + (index >= 2 ? 4 : 0), height: 38 + (index >= 2 ? 2 : 0))
                            .rotationEffect(.degrees(i == 0 ? (index == 2 ? -5 : 5) : (index == 2 ? 3 : -4)))
                            .shadow(color: Color(hex: 0x14190F, opacity: 0.18), radius: 5, y: 4)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Open board \(board.title)")
                    }
                }
                place(slot.chip.x, slot.chip.y, scale: s) {
                    Text(CountText.count(board.count, "page"))
                        .font(.caption).foregroundStyle(Color.ink3)
                        .padding(.horizontal, 8).padding(.vertical, 2)
                        .background(Color.card, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
            } else {
                let origins = itemOrigins(board)
                ForEach(Array(board.items.enumerated()), id: \.element.id) { i, item in
                    let p = origins[i]
                    place(p.x, p.y, scale: s) {
                        Button { store.openPage(item.pageId) } label: {
                            itemCard(item, width: Self.cardWidths[i % Self.cardWidths.count], first: i == 0)
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint("Opens the page")
                    }
                }
                ForEach(Array(board.notes.enumerated()), id: \.offset) { _, note in
                    let p = noteOrigin(note, in: board)
                    place(p.x, p.y, scale: s) {
                        Text(note.text)
                            .font(.hand(24, relativeTo: .title3))
                            .foregroundStyle(Color(hex: 0x8A3F24))
                            .padding(.horizontal, 10)
                            .background(Color.card, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .rotationEffect(.degrees(-3))
                    }
                }
            }
        }
        .opacity(dim ? 0.35 : 1)
    }

    private func itemCard(_ item: Board.Item, width: CGFloat?, first: Bool) -> some View {
        let warn = item.status == .warn
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                if first { PebbleView(pebble: .clay, width: 18, height: 16, dropShadow: false) }
                Text(item.title).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
            }
            Text(item.subtitle).font(.caption).foregroundStyle(warn ? Color(hex: 0x8A3F24) : Color.ink3)
        }
        .cardWidth(width)
        .padding(.horizontal, 12).padding(.vertical, 10)
        .background {
            RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color.card)
                .shadow(color: Color(hex: 0x14190F, opacity: 0.2), radius: 8, y: 6)
        }
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous)
            .stroke(warn ? Color(hex: 0xEBC9B8) : Color.line, lineWidth: 1))
        // A photo is pinned to the card's corner like a snapshot, so it never takes the text's room.
        .overlay(alignment: .topTrailing) {
            if let image = item.image {
                JuneImage(ref: image, size: .thumb)
                    .frame(width: 34, height: 34)
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                    .padding(3)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                    .shadow(color: Color(hex: 0x14190F, opacity: 0.25), radius: 4, y: 2)
                    .rotationEffect(.degrees(6))
                    // In the wide grid a card can sit at the page's edge, so the photo stays over the card there.
                    .offset(x: width == nil ? 4 : 22, y: -26)
            }
        }
        .opacity(matches(item.title, item.subtitle) ? 1 : 0.35)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(item.title), \(item.subtitle)\(warn ? ", needs attention" : "")")
    }

    private func inkLines(scale s: CGFloat) -> some View {
        var segments: [(CGPoint, CGPoint)] = []
        for board in ordered.prefix(1) {
            let origins = itemOrigins(board)
            func center(_ id: String) -> CGPoint? {
                guard let i = board.items.firstIndex(where: { $0.pageId == id }) else { return nil }
                let o = origins[i]
                return CGPoint(x: o.x + Self.cardWidths[i % Self.cardWidths.count] / 2, y: o.y + Self.cardHeight / 2)
            }
            for link in board.links {
                if let a = center(link.from), let b = center(link.to) { segments.append((a, b)) }
            }
        }
        return Path { p in
            for (a, b) in segments {
                let start = CGPoint(x: a.x * s, y: (a.y - Self.originY) * s)
                let end = CGPoint(x: b.x * s, y: (b.y - Self.originY) * s)
                p.move(to: start)
                p.addCurve(to: end, control1: CGPoint(x: start.x + (end.x - start.x) * 0.5, y: start.y),
                           control2: CGPoint(x: end.x - (end.x - start.x) * 0.5, y: end.y))
            }
        }
        .stroke(Color.ink.opacity(0.8), style: StrokeStyle(lineWidth: 1.6, lineCap: .round))
        .accessibilityHidden(true)
    }

    // MARK: Featured checklist

    private func featured(scale s: CGFloat) -> some View {
        place(50, 412, scale: s) {
            PaperCard {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Model server setup").serif(22, relativeTo: .title2)
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach($checklist) { $entry in
                            Button {
                                entry.done.toggle()
                            } label: {
                                HStack(spacing: 10) {
                                    Image(systemName: entry.done ? "checkmark.square.fill" : "square")
                                        .font(.system(size: 18))
                                        .foregroundStyle(entry.done ? Color.clay : Color.ink2)
                                    Text(entry.title).font(.subheadline).foregroundStyle(Color.ink)
                                    Spacer(minLength: 0)
                                }
                                .frame(minHeight: 36)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(entry.done ? [.isSelected] : [])
                        }
                    }
                }
                .padding(.horizontal, 16).padding(.vertical, 14)
            }
            .frame(width: 290 * s)
        }
    }
}

struct ChecklistEntry: Identifiable {
    let id = UUID()
    var title: String
    var done: Bool

    static let sample = [
        ChecklistEntry(title: "Install LM Studio", done: true),
        ChecklistEntry(title: "Give the GPU 96 GB", done: true),
        ChecklistEntry(title: "Turn on SSH", done: false)
    ]
}

private extension View {
    /// A fixed width on the phone canvas; the full width of the cell in the wide grid.
    @ViewBuilder
    func cardWidth(_ width: CGFloat?) -> some View {
        if let width { frame(width: width - 24, alignment: .leading) } else { frame(maxWidth: .infinity, alignment: .leading) }
    }
}

/// The accessibility identifiers of the places map and of the card over it. They differ, so a test or a tool finds each by its own.
enum MapID {
    static let map = "places-map"
    static let card = "place-card"
}
