import SwiftUI

/// The idea map's graph and where its nodes are. The layout is worked out off the main thread.
@MainActor
@Observable
final class IdeaMapModel {
    private(set) var graph = IdeaGraph()
    private(set) var layout: GraphLayout.Result?
    private(set) var discs: [GraphLayout.Disc] = []
    private(set) var radii: [CGFloat] = []
    /// The nodes, the ones with the most links first.
    private(set) var byWeight: [Int] = []
    private(set) var topWeight = 0
    /// Goes up each time a new layout is ready.
    private(set) var version = 0
    @ObservationIgnored private var boards: [Board]?

    func load(_ boards: [Board]) async {
        guard boards != self.boards else { return }
        let made = await Task.detached(priority: .userInitiated) { () -> (IdeaGraph, GraphLayout.Result, [GraphLayout.Disc]) in
            let graph = IdeaGraph(boards: boards)
            let layout = GraphLayout.settle(graph)
            return (graph, layout, GraphLayout.discs(graph, at: layout.end))
        }.value
        guard !Task.isCancelled else { return }
        self.boards = boards
        (graph, layout, discs) = made
        radii = graph.nodes.map { CGFloat(GraphLayout.radius(weight: $0.weight)) }
        byWeight = graph.byWeight
        topWeight = graph.nodes.map(\.weight).max() ?? 0
        version += 1
    }

    /// The rectangle around everything.
    var bounds: CGRect { GraphCamera.bounds(layout?.end ?? [], radii: radii) }

    func bounds(ofGroup group: Int) -> CGRect {
        guard let layout, graph.groups.indices.contains(group) else { return .zero }
        let nodes = graph.groups[group].nodes
        return GraphCamera.bounds(nodes.map { layout.end[$0] }, radii: nodes.map { radii[$0] })
    }
}

/// What the Map screen asks of the graph.
enum IdeaMapCommand: Equatable {
    /// Show everything.
    case fit
    /// Go to a page and show its card.
    case page(String)
    /// Zoom into a group (a board's id).
    case group(String)
}

/// The idea map: pages as dots, links as lines, groups as soft discs. Drag to move, pinch to zoom, tap a page for its card,
/// tap a group from far out to zoom into it. Everything is drawn in one canvas.
struct IdeaGraphView: View {
    let model: IdeaMapModel
    let query: String
    @Binding var command: IdeaMapCommand?
    @Binding var selectedID: String?
    /// How much of the bottom a card covers, so a chosen page is put above it.
    var covered: CGFloat = 130

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var camera = GraphCamera()
    @State private var settle = 1.0
    @State private var size = CGSize.zero
    @State private var shownVersion = 0
    @State private var pinchStart: GraphCamera?
    @State private var dragStart: DragStart?
    @State private var labelSizes = LabelSizes()

    private struct DragStart {
        var camera: GraphCamera
        var translation: CGSize
    }

    private var graph: IdeaGraph { model.graph }
    private var fit: GraphCamera { GraphCamera.fit(model.bounds, in: size) }
    private var selected: Int? { selectedID.flatMap { graph.index(of: $0) } }

    var body: some View {
        ZStack {
            if let layout = model.layout, size != .zero {
                GraphCanvas(settle: settle, scale: camera.scale, centerX: camera.center.x, centerY: camera.center.y,
                            graph: graph, layout: layout, discs: model.discs, radii: model.radii, byWeight: model.byWeight,
                            topWeight: model.topWeight, selected: selected, matches: GraphSearch.matches(query, in: graph),
                            labelSizes: labelSizes, typeSize: typeSize)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .contentShape(Rectangle())
        .onGeometryChange(for: CGSize.self) { $0.size } action: { new in
            let first = size == .zero
            size = new
            if first { present() }
        }
        .onChange(of: model.version) { present() }
        .onChange(of: command) { run() }
        .gesture(pan.simultaneously(with: pinch))
        .simultaneousGesture(SpatialTapGesture().onEnded { tapped($0.location) })
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Idea map")
        .accessibilityValue(IdeaMapText.value(pages: graph.nodes.count, groups: graph.groups.count, scale: camera.scale))
        .accessibilityHint("Pinch to zoom. The list has every page.")
        .accessibilityAdjustableAction { direction in
            let factor: CGFloat = direction == .increment ? 1.5 : 1 / 1.5
            zoom(to: camera.scale * factor, around: CGPoint(x: size.width / 2, y: size.height / 2))
        }
        .accessibilityAction(named: "Show everything") { move(to: fit) }
        .accessibilityIdentifier(MapID.ideas)
    }

    // MARK: Showing a layout

    /// A new layout, or the first size: show everything, and let the nodes drift from their start to where they settle.
    /// With Reduce Motion they are simply there.
    private func present() {
        guard model.layout != nil, size != .zero else { return }
        if shownVersion != model.version {
            shownVersion = model.version
            labelSizes.reset()
            camera = fit
            if reduceMotion || command != nil {
                settle = 1
            } else {
                settle = 0
                withAnimation(.easeOut(duration: 0.9)) { settle = 1 }
            }
        }
        run()
    }

    private func run() {
        // A command waits until there are pages: the boards arrive a moment after the screen.
        guard let command, let layout = model.layout, size != .zero, !graph.isEmpty else { return }
        self.command = nil
        switch command {
        case .fit:
            selectedID = nil
            move(to: fit)
        case .page(let id):
            guard let index = graph.index(of: id) else { return }
            selectedID = id
            var target = camera
            target.scale = max(camera.scale, 1)
            move(to: target.showing(layout.end[index], at: spot, in: size))
        case .group(let id):
            guard let group = graph.groups.firstIndex(where: { $0.id == id }) else { return }
            zoom(intoGroup: group)
        }
    }

    /// Where a chosen page is put: the middle of what a card leaves free.
    private var spot: CGPoint { CGPoint(x: size.width / 2, y: max(40, (size.height - covered) / 2)) }

    private func move(to target: GraphCamera) {
        if reduceMotion { camera = target } else { withAnimation(.easeInOut(duration: 0.4)) { camera = target } }
    }

    private func zoom(to scale: CGFloat, around anchor: CGPoint) {
        move(to: camera.zoomed(to: GraphZoom.clamp(scale, fit: fit.scale), around: anchor, in: size))
    }

    private func zoom(intoGroup group: Int) {
        var target = GraphCamera.fit(model.bounds(ofGroup: group), in: size, padding: 36)
        // Always far enough in to see the pages.
        target.scale = max(target.scale, GraphZoom.pagesFrom * 1.1)
        selectedID = nil
        move(to: target)
        AccessibilityNotification.Announcement("Zoomed into \(graph.groups[group].title)").post()
    }

    // MARK: Touch

    private var pan: some Gesture {
        DragGesture(minimumDistance: 6)
            .onChanged { value in
                // While two fingers pinch, the pinch moves the map.
                guard pinchStart == nil else { dragStart = nil; return }
                let start = dragStart ?? DragStart(camera: camera, translation: value.translation)
                dragStart = start
                camera = start.camera.panned(by: CGSize(width: value.translation.width - start.translation.width,
                                                        height: value.translation.height - start.translation.height))
            }
            .onEnded { _ in dragStart = nil }
    }

    private var pinch: some Gesture {
        MagnifyGesture()
            .onChanged { value in
                let start = pinchStart ?? camera
                pinchStart = start
                camera = start.zoomed(to: GraphZoom.clamp(start.scale * value.magnification, fit: fit.scale),
                                      around: value.startLocation, in: size)
            }
            .onEnded { _ in
                pinchStart = nil
                dragStart = nil
            }
    }

    private func tapped(_ point: CGPoint) {
        guard let layout = model.layout, settle >= 1 else { return }
        if GraphZoom.level(camera.scale) == .groups, graph.groups.count > 1 {
            if let group = GraphHit.group(at: point, discs: model.discs, camera: camera, in: size) { zoom(intoGroup: group) }
            else { selectedID = nil }
            return
        }
        guard let index = GraphHit.node(at: point, points: layout.end, radii: model.radii, camera: camera, in: size) else {
            selectedID = nil
            return
        }
        selectedID = graph.nodes[index].id
        // A page the card would cover moves up above it.
        if camera.screen(layout.end[index], in: size).y > size.height - covered - 20 {
            move(to: camera.showing(layout.end[index], at: spot, in: size))
        }
    }
}

enum IdeaMapText {
    /// "60 pages · 6 groups · 84 links".
    static func summary(_ graph: IdeaGraph) -> String {
        "\(CountText.count(graph.nodes.count, "page")) · \(CountText.count(graph.groups.count, "group")) · \(CountText.count(graph.links.count, "link"))"
    }

    /// What VoiceOver reads as the map's value: "60 pages, 6 groups. Pages, zoom 75%".
    static func value(pages: Int, groups: Int, scale: CGFloat) -> String {
        "\(CountText.count(pages, "page")), \(CountText.count(groups, "group")). \(GraphZoom.level(scale).rawValue), zoom \(percent(scale))%"
    }

    static func percent(_ scale: CGFloat) -> Int { Int((scale * 100).rounded()) }

    /// Under a page's title on its card: "home lab · 4 links".
    static func detail(group: String, links: Int) -> String { "\(group) · \(CountText.count(links, "link"))" }

    /// A long title is cut for its label on the map.
    static func label(_ title: String, limit: Int = 26) -> String {
        title.count <= limit ? title : title.prefix(limit - 1).trimmingCharacters(in: .whitespaces) + "…"
    }
}

/// The measured sizes of the labels, kept between frames: measuring text is the slow part of drawing.
final class LabelSizes {
    private var sizes: [Int: CGSize] = [:]
    private var typeSize: DynamicTypeSize?

    func reset() { sizes = [:] }

    func size(of index: Int, at typeSize: DynamicTypeSize, measure: () -> CGSize) -> CGSize {
        if self.typeSize != typeSize { sizes = [:]; self.typeSize = typeSize }
        if let known = sizes[index] { return known }
        let size = measure()
        sizes[index] = size
        return size
    }
}

/// One canvas for the whole graph. `settle` (0 at the start positions, 1 at rest) and the camera animate.
private struct GraphCanvas: View, @MainActor Animatable {
    var settle: Double
    var scale: CGFloat
    var centerX: CGFloat
    var centerY: CGFloat
    let graph: IdeaGraph
    let layout: GraphLayout.Result
    let discs: [GraphLayout.Disc]
    let radii: [CGFloat]
    let byWeight: [Int]
    let topWeight: Int
    let selected: Int?
    let matches: Set<Int>?
    let labelSizes: LabelSizes
    let typeSize: DynamicTypeSize

    var animatableData: AnimatablePair<Double, AnimatablePair<CGFloat, AnimatablePair<CGFloat, CGFloat>>> {
        get { AnimatablePair(settle, AnimatablePair(scale, AnimatablePair(centerX, centerY))) }
        set { settle = newValue.first; scale = newValue.second.first; centerX = newValue.second.second.first; centerY = newValue.second.second.second }
    }

    var body: some View {
        Canvas { context, size in draw(&context, size) }
    }

    private func draw(_ context: inout GraphicsContext, _ size: CGSize) {
        let camera = GraphCamera(scale: scale, center: CGPoint(x: centerX, y: centerY))
        let count = graph.nodes.count
        let t = CGFloat(min(max(settle, 0), 1))
        let points: [CGPoint] = (0..<count).map { i in
            let a = layout.start[i], b = layout.end[i]
            return camera.screen(t >= 1 ? b : CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t), in: size)
        }
        let view = CGRect(origin: .zero, size: size).insetBy(dx: -30, dy: -30)
        let level = GraphZoom.level(scale)
        let dot = GraphZoom.dot(scale)
        // 1 far out, 0 close: the discs and the names of the groups fade back as the pages take over.
        let far = 1 - min(max((scale - 0.35) / 0.75, 0), 1)
        let tints = graph.groups.map(\.pebble.tagDot)
        // What stays bright: a chosen page and what it links to, else what the search found.
        let lit: Set<Int>? = selected.map { Set(graph.neighbors[$0] + [$0]) } ?? matches

        // Groups.
        var discFrames: [CGRect] = []
        for (g, disc) in discs.enumerated() {
            let middle = camera.screen(disc.center, in: size), radius = disc.radius * scale
            let frame = CGRect(x: middle.x - radius, y: middle.y - radius, width: 2 * radius, height: 2 * radius)
            discFrames.append(frame)
            guard frame.intersects(view) else { continue }
            let shape = Path(ellipseIn: frame)
            context.fill(shape, with: .color(tints[g].opacity((0.1 + 0.16 * far) * t)))
            context.stroke(shape, with: .color(tints[g].opacity(0.4 * t)), lineWidth: 1)
        }

        // Links.
        var plain = Path(), strong = Path()
        for link in graph.links {
            let a = points[link.a], b = points[link.b]
            guard view.intersects(CGRect(x: min(a.x, b.x), y: min(a.y, b.y), width: abs(a.x - b.x) + 1, height: abs(a.y - b.y) + 1)) else { continue }
            if link.a == selected || link.b == selected {
                strong.move(to: a); strong.addLine(to: b)
            } else {
                plain.move(to: a); plain.addLine(to: b)
            }
        }
        context.stroke(plain, with: .color(Color.ink.opacity(lit == nil ? 0.3 : 0.1)), lineWidth: 1)
        context.stroke(strong, with: .color(Color.clay), style: StrokeStyle(lineWidth: 2, lineCap: .round))

        // Pages: one path for each group's color.
        var bright = Array(repeating: Path(), count: graph.groups.count), dim = bright
        var warned = Path()
        for i in 0..<count {
            let radius = max(radii[i] * dot, 2.5), p = points[i]
            let frame = CGRect(x: p.x - radius, y: p.y - radius, width: 2 * radius, height: 2 * radius)
            guard frame.intersects(view) else { continue }
            let isLit = lit?.contains(i) ?? true
            if isLit { bright[graph.nodes[i].group].addEllipse(in: frame) } else { dim[graph.nodes[i].group].addEllipse(in: frame) }
            if graph.nodes[i].warn, isLit { warned.addEllipse(in: frame.insetBy(dx: -2.5, dy: -2.5)) }
        }
        for g in graph.groups.indices {
            context.fill(dim[g], with: .color(tints[g].opacity(0.25)))
            context.fill(bright[g], with: .color(tints[g]))
            if scale >= GraphZoom.pagesFrom { context.stroke(bright[g], with: .color(Color.card), lineWidth: 1) }
        }
        context.stroke(warned, with: .color(Color.clay), lineWidth: 1.5)
        if let selected {
            let radius = max(radii[selected] * dot, 2.5) + 4, p = points[selected]
            context.stroke(Path(ellipseIn: CGRect(x: p.x - radius, y: p.y - radius, width: 2 * radius, height: 2 * radius)),
                           with: .color(Color.clay), lineWidth: 3)
        }
        guard t >= 1 else { return }

        // The names of the groups, the largest group first. From far out a name sits in the middle of its disc with the
        // page count; once the pages show it moves above the disc, out of their way.
        var taken: [CGRect] = []
        let largestFirst = graph.groups.indices.sorted {
            graph.groups[$0].nodes.count != graph.groups[$1].nodes.count ? graph.groups[$0].nodes.count > graph.groups[$1].nodes.count : $0 < $1
        }
        for g in largestFirst where discFrames[g].intersects(view) {
            let group = graph.groups[g]
            let name = context.resolve(Text(group.title).font(.hand(level == .groups ? 20 : 17, relativeTo: .title3))
                .foregroundStyle(group.pebble.inkColor))
            let nameSize = name.measure(in: CGSize(width: 320, height: 200))
            if level == .groups {
                let pages = context.resolve(Text(CountText.count(group.nodes.count, "page")).font(.caption2).foregroundStyle(Color.ink3))
                let pagesSize = pages.measure(in: CGSize(width: 320, height: 200))
                let width = max(nameSize.width, pagesSize.width) + 16, height = nameSize.height + pagesSize.height
                let frame = CGRect(x: discFrames[g].midX - width / 2, y: discFrames[g].midY - height / 2, width: width, height: height)
                if taken.contains(where: { $0.intersects(frame) }) { continue }
                context.fill(Path(roundedRect: frame, cornerRadius: 10, style: .continuous), with: .color(Color.card.opacity(0.9)))
                context.draw(name, at: CGPoint(x: frame.midX, y: frame.minY + nameSize.height / 2))
                context.draw(pages, at: CGPoint(x: frame.midX, y: frame.maxY - 2 - pagesSize.height / 2))
                taken.append(frame)
            } else {
                let frame = CGRect(x: discFrames[g].midX - nameSize.width / 2 - 8, y: discFrames[g].minY - nameSize.height + 4,
                                   width: nameSize.width + 16, height: nameSize.height)
                if taken.contains(where: { $0.intersects(frame) }) { continue }
                context.fill(Path(roundedRect: frame, cornerRadius: 10, style: .continuous), with: .color(Color.card.opacity(0.94)))
                context.draw(name, at: CGPoint(x: frame.midX, y: frame.midY))
                taken.append(frame)
            }
        }

        // The names of the pages: the chosen one, then what the search found, then by links, as far as there is room.
        let least = GraphZoom.labelWeight(scale: scale, top: topWeight)
        var wanted: [(index: Int, frame: CGRect)] = []
        func want(_ i: Int) {
            let p = points[i]
            guard view.contains(p) else { return }
            let textSize = labelSizes.size(of: i, at: typeSize) { label(i, context).measure(in: CGSize(width: 400, height: 200)) }
            let radius = max(radii[i] * dot, 2.5)
            wanted.append((i, CGRect(x: p.x - textSize.width / 2 - 5, y: p.y + radius + 3, width: textSize.width + 10, height: textSize.height + 2)))
        }
        if let selected { want(selected) }
        for i in byWeight where i != selected {
            if wanted.count >= 240 { break }
            if let lit {
                // Only what is bright is named; a search names what it found at every zoom level.
                guard lit.contains(i), self.selected == nil || least != nil else { continue }
            } else {
                guard let least, graph.nodes[i].weight >= least else { continue }
            }
            want(i)
        }
        for (i, frame) in GraphLabels.choose(wanted, taken: taken) {
            context.fill(Path(roundedRect: frame, cornerRadius: 6, style: .continuous), with: .color(Color.card.opacity(0.88)))
            context.draw(label(i, context), at: CGPoint(x: frame.midX, y: frame.midY))
        }
    }

    private func label(_ i: Int, _ context: GraphicsContext) -> GraphicsContext.ResolvedText {
        context.resolve(Text(IdeaMapText.label(graph.nodes[i].title)).font(i == selected ? .caption.weight(.semibold) : .caption)
            .foregroundStyle(Color.ink))
    }
}

/// Every page of the idea map as a list, group by group, the pages with the most links first. It is how VoiceOver, Switch
/// Control and anyone who would rather read than pan reach every page.
struct IdeaListView: View {
    let graph: IdeaGraph
    @Environment(\.dismiss) private var dismiss
    @State private var opened: WikiRoute?

    var body: some View {
        NavigationStack {
            List {
                ForEach(Array(graph.groups.enumerated()), id: \.element.id) { _, group in
                    Section {
                        ForEach(group.nodes, id: \.self) { index in
                            let node = graph.nodes[index]
                            Button { opened = WikiRoute(id: node.id) } label: { row(node) }
                                .buttonStyle(.plain)
                                .listRowBackground(Color.clear)
                                .listRowSeparatorTint(Color.line)
                                .accessibilityHint("Opens the page")
                        }
                    } header: {
                        Text("\(group.title) · \(CountText.count(group.nodes.count, "page"))")
                            .font(.footnote.weight(.semibold)).foregroundStyle(group.pebble.inkColor)
                            .textCase(nil)
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle("Pages")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }.frame(minHeight: 44)
                }
            }
        }
        .presentationDragIndicator(.visible)
        .sheet(item: $opened) { WikiPageView(pageID: $0.id).consentSheet() }
        .consentSheet(enabled: opened == nil)
        .accessibilityIdentifier(MapID.ideaList)
    }

    private func row(_ node: IdeaGraph.Node) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(node.title).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
            Text(node.summary.isEmpty ? CountText.count(node.weight, "link") : "\(node.summary) · \(CountText.count(node.weight, "link"))")
                .font(.caption).foregroundStyle(Color.ink3)
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(node.title), \(node.summary)\(node.warn ? ", needs attention" : ""), \(CountText.count(node.weight, "link"))")
    }
}
