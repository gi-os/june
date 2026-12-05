import Foundation
import CoreGraphics

/// What part of the idea map is on screen: the point of the map at the middle of the view, and how many screen points
/// one unit of the map takes.
struct GraphCamera: Equatable, Sendable {
    var scale: CGFloat = 1
    var center: CGPoint = .zero

    func screen(_ point: CGPoint, in size: CGSize) -> CGPoint {
        CGPoint(x: (point.x - center.x) * scale + size.width / 2, y: (point.y - center.y) * scale + size.height / 2)
    }

    func world(_ point: CGPoint, in size: CGSize) -> CGPoint {
        CGPoint(x: (point.x - size.width / 2) / scale + center.x, y: (point.y - size.height / 2) / scale + center.y)
    }

    /// Moved by a drag of `translation` screen points.
    func panned(by translation: CGSize) -> GraphCamera {
        GraphCamera(scale: scale, center: CGPoint(x: center.x - translation.width / scale, y: center.y - translation.height / scale))
    }

    /// At another scale, with the point of the map under `anchor` (a screen point) still under it.
    func zoomed(to newScale: CGFloat, around anchor: CGPoint, in size: CGSize) -> GraphCamera {
        let held = world(anchor, in: size)
        return GraphCamera(scale: newScale, center: CGPoint(x: held.x - (anchor.x - size.width / 2) / newScale,
                                                           y: held.y - (anchor.y - size.height / 2) / newScale))
    }

    /// With the point `point` of the map at `spot` on screen.
    func showing(_ point: CGPoint, at spot: CGPoint, in size: CGSize) -> GraphCamera {
        GraphCamera(scale: scale, center: CGPoint(x: point.x - (spot.x - size.width / 2) / scale,
                                                  y: point.y - (spot.y - size.height / 2) / scale))
    }

    /// A camera that shows the whole rectangle with `padding` screen points around it, never closer than `most`.
    static func fit(_ rect: CGRect, in size: CGSize, padding: CGFloat = 28, most: CGFloat = GraphZoom.fitMost) -> GraphCamera {
        let width = max(size.width - 2 * padding, 40), height = max(size.height - 2 * padding, 40)
        guard rect.width > 0 || rect.height > 0 else { return GraphCamera(scale: most, center: CGPoint(x: rect.midX, y: rect.midY)) }
        let scale = min(width / max(rect.width, 1), height / max(rect.height, 1), most)
        return GraphCamera(scale: max(scale, GraphZoom.least), center: CGPoint(x: rect.midX, y: rect.midY))
    }

    /// The rectangle around these points, each with its radius.
    static func bounds(_ points: [CGPoint], radii: [CGFloat]) -> CGRect {
        var rect = CGRect.null
        for (point, radius) in zip(points, radii) {
            rect = rect.union(CGRect(x: point.x - radius, y: point.y - radius, width: 2 * radius, height: 2 * radius))
        }
        return rect.isNull ? .zero : rect
    }
}

/// The three zoom levels of the idea map, and what each one labels.
enum GraphZoom {
    enum Level: String, Sendable {
        /// Far out: groups with their names. A tap on a group zooms into it.
        case groups = "Groups"
        /// In between: pages, the ones with the most links named first.
        case pages = "Pages"
        /// Close: every page in view is named.
        case close = "Close up"
    }

    static let least: CGFloat = 0.04
    static let most: CGFloat = 3
    static let fitMost: CGFloat = 1.6
    static let pagesFrom: CGFloat = 0.5
    static let closeFrom: CGFloat = 1.3

    /// How much the dots grow with the zoom. Past a point only the room between them grows, so a close view shows
    /// names and links, not a few huge dots.
    static func dot(_ scale: CGFloat) -> CGFloat { min(scale, 1.3) }

    static func level(_ scale: CGFloat) -> Level {
        scale < pagesFrom ? .groups : scale < closeFrom ? .pages : .close
    }

    /// The fewest links a page needs for its label to show at this scale; nil when no page is labeled. At the far end of
    /// the middle level only the pages with the most links (`top`) are named, and the bar drops to zero as you zoom in.
    static func labelWeight(scale: CGFloat, top: Int) -> Int? {
        switch level(scale) {
        case .groups: return nil
        case .close: return 0
        case .pages:
            let left = (closeFrom - scale) / (closeFrom - pagesFrom)
            return Int((Double(left) * Double(max(top, 0)) * 0.7).rounded(.down))
        }
    }

    /// How far the user may zoom out: a little past the view that shows everything, and always as far as the groups.
    static func floor(fit: CGFloat) -> CGFloat { max(least, min(fit * 0.85, pagesFrom * 0.9)) }

    static func clamp(_ scale: CGFloat, fit: CGFloat) -> CGFloat { min(max(scale, floor(fit: fit)), most) }
}

enum GraphHit {
    /// The node under a tap: the nearest one whose circle, grown to a finger's size, holds the point.
    static func node(at point: CGPoint, points: [CGPoint], radii: [CGFloat], camera: GraphCamera, in size: CGSize,
                     finger: CGFloat = 22) -> Int? {
        var found: (distance: CGFloat, index: Int)?
        for (i, world) in points.enumerated() {
            let spot = camera.screen(world, in: size)
            let distance = hypot(spot.x - point.x, spot.y - point.y)
            guard distance <= max(radii[i] * GraphZoom.dot(camera.scale), finger) else { continue }
            if found == nil || distance < found!.distance { found = (distance, i) }
        }
        return found?.index
    }

    /// The group under a tap: the one whose disc holds the point, the nearest middle when two do.
    static func group(at point: CGPoint, discs: [GraphLayout.Disc], camera: GraphCamera, in size: CGSize) -> Int? {
        var found: (distance: CGFloat, index: Int)?
        for (i, disc) in discs.enumerated() {
            let spot = camera.screen(disc.center, in: size)
            let distance = hypot(spot.x - point.x, spot.y - point.y)
            guard distance <= max(disc.radius * camera.scale, 22) else { continue }
            if found == nil || distance < found!.distance { found = (distance, i) }
        }
        return found?.index
    }
}

enum GraphLabels {
    /// Which labels are drawn. `wanted` lists them with the most important first; a label that would cover one already
    /// chosen is left out, so the names never pile up however many pages are in view.
    /// `taken` is room already used (the names of the groups).
    static func choose(_ wanted: [(index: Int, frame: CGRect)], taken: [CGRect] = [], spacing: CGFloat = 4,
                       limit: Int = 70) -> [(index: Int, frame: CGRect)] {
        var chosen: [(index: Int, frame: CGRect)] = []
        for label in wanted {
            if chosen.count >= limit { break }
            let padded = label.frame.insetBy(dx: -spacing, dy: -spacing)
            if taken.contains(where: { $0.intersects(padded) }) || chosen.contains(where: { $0.frame.intersects(padded) }) { continue }
            chosen.append(label)
        }
        return chosen
    }
}
