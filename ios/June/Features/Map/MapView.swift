import SwiftUI

/// The Map tab: the places on a real map, and the idea map, a graph of pages and their links (`IdeaGraphView`).
struct MapView: View {
    @Environment(AppStore.self) private var store
    @Environment(PlacesStore.self) private var places
    @State private var selectedPlaceID: String? = LaunchFlags.string("JunePlace")
    @State private var fitToken = 0
    /// The last fit could not show every place at once (they are too far apart for a map this size).
    @State private var placesTooFar = false
    @State private var query = ""
    @State private var searchRoute: SearchRoute?
    @State private var headerHeight: CGFloat = 0
    @State private var ideas = IdeaMapModel()
    /// `-JuneIdea pg_x` opens the idea map on that page, for screenshots and UI tests.
    @State private var ideaCommand: IdeaMapCommand? = LaunchFlags.string("JuneIdea").map { .page($0) }
    @State private var selectedIdeaID: String?
    @State private var showsIdeaList = false
    @State private var ideaCardHeight: CGFloat = 0

    private var shownMode: MapMode { places.shown }

    /// The boards behind the idea map: without the items that are places, once the places are on the map.
    private var boards: [Board] { places.hasMap ? BoardFilter.withoutPlaces(store.boards) : store.boards }

    private var selectedPlace: MapPlace? { places.places.first { $0.id == selectedPlaceID } }

    var body: some View {
        ZStack {
            PaintingBackground(name: "Footbridge", focus: UnitPoint(x: 0.46, y: 0.5))
            Color.paper.opacity(0.35).ignoresSafeArea().allowsHitTesting(false)
            EdgeScrim(height: headerHeight + 4)

            VStack(spacing: 0) {
                header.readHeight($headerHeight)
                if shownMode == .map { mapPane } else { ideaPane }
            }
        }
        .task(id: store.apiVersion) { await places.load() }
        .task(id: boards) { await ideas.load(boards) }
        // A link to a board shows the idea map, zoomed into that board's group.
        .onChange(of: store.boardLinkCount, initial: true) { _, count in
            if places.boardLinked(count), let id = store.openBoardID { ideaCommand = .group(id) }
        }
        .sheet(item: $searchRoute) { WikiSearchView(query: $0.query) }
        .sheet(isPresented: $showsIdeaList) { IdeaListView(graph: ideas.graph) }
        .onAppear {
            if ideaCommand != nil { places.choose(.board) }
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
                // The idea map has this button on its own panel, with List (see `ideaControls`).
                if shownMode == .map {
                    Button { fitToken += 1 } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                        .accessibilityLabel("Show everything")
                }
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
        // On the idea map a search goes to the page it finds. What isn't on the map is looked up in the wiki.
        if shownMode == .board, let found = GraphSearch.best(q, in: ideas.graph) {
            ideaCommand = .page(ideas.graph.nodes[found].id)
        } else {
            searchRoute = SearchRoute(query: q)
        }
    }

    private var summaryLine: String {
        shownMode == .map
            ? PlacesText.summary(places.places.count, tooFar: placesTooFar)
            : store.boardsLoaded && boards.allSatisfy(\.items.isEmpty) ? "Nothing on the map yet. Pages and places appear as June learns your life."
            : ideas.graph.isEmpty ? "Loading" : IdeaMapText.summary(ideas.graph)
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
        .padding(.bottom, 8)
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
        card(title: place.name, lines: [PlacesText.detail(place)], id: MapID.card,
             open: { store.openPage(place.pageId) }, close: { selectedPlaceID = nil })
    }

    /// The card over a map: what was tapped, with Open and Close.
    private func card(title: String, lines: [String], id: String, open: @escaping () -> Void, close: @escaping () -> Void) -> some View {
        let text = VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.headline).foregroundStyle(Color.ink)
            ForEach(lines, id: \.self) { Text($0).font(.footnote).foregroundStyle(Color.ink3) }
        }
        .accessibilityElement(children: .combine)
        let open = Button("Open", action: open)
            .buttonStyle(.borderedProminent)
            .accessibilityLabel("Open page \(title)")
        let close = Button(action: close) {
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
        .accessibilityIdentifier(id)
    }

    // MARK: Idea map

    private var selectedIdea: IdeaGraph.Node? { ideas.graph.nodes.first { $0.id == selectedIdeaID } }

    private var ideaPane: some View {
        IdeaGraphView(model: ideas, query: query, command: $ideaCommand, selectedID: $selectedIdeaID,
                      covered: selectedIdea == nil ? 130 : ideaCardHeight + 24)
            .background(Color.card.opacity(0.94))
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 20, style: .continuous).stroke(Color.line, lineWidth: 1))
            .overlay(alignment: .topTrailing) { if !ideas.graph.isEmpty { ideaControls.padding(10) } }
            .padding(.horizontal, 16)
            .overlay(alignment: .bottom) {
                if let node = selectedIdea {
                    card(title: node.title,
                         lines: (node.summary.isEmpty ? [] : [node.summary])
                            + [IdeaMapText.detail(group: ideas.graph.groups[node.group].title, links: node.weight)],
                         id: MapID.ideaCard, open: { store.openPage(node.id) }, close: { selectedIdeaID = nil })
                        .readHeight($ideaCardHeight)
                        .padding(.horizontal, 28).padding(.bottom, 12)
                }
            }
    }
}

extension MapView {
    /// List and Show everything, on the idea map's own panel. On a wide layout the tabs take the top bar's room and
    /// toolbar buttons end up behind them, and these two are the way in for anyone who can't pinch or see the graph.
    fileprivate var ideaControls: some View {
        VStack(spacing: 8) {
            ideaControl("list.bullet", "List") { showsIdeaList = true }
            ideaControl("arrow.up.left.and.arrow.down.right", "Show everything") {
                query = ""
                ideaCommand = .fit
            }
        }
    }

    private func ideaControl(_ symbol: String, _ label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(Color.clayText)
                .frame(width: 44, height: 44)
                .background(Color.card, in: Circle())
                .overlay(Circle().stroke(Color.line, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }
}

/// The accessibility identifiers of the places map, of the idea map, and of the cards over them. They differ, so a test or
/// a tool finds each by its own.
enum MapID {
    static let map = "places-map"
    static let card = "place-card"
    static let ideas = "idea-map"
    static let ideaCard = "idea-card"
    static let ideaList = "idea-list"
}
