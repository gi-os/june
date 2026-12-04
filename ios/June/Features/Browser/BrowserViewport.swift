import CoreGraphics
import Foundation

/// Which part of the page the live view shows, and where a touch lands on it. Plain numbers, so it can be tested
/// without a screen.
///
/// `scale` 1 shows the whole page, aspect-fit and centered in the view. Above 1 the page is drawn larger about the
/// view's center and moved by `offset` (view points). On a side where it is bigger than the view it always covers the
/// view, so there is never a gap at an edge; where it is smaller it stays centered.
struct BrowserViewport: Equatable, Sendable {
    static let maxScale: CGFloat = 6

    var scale: CGFloat = 1
    var offset: CGSize = .zero

    var isZoomed: Bool { scale > 1.01 }

    /// Where the page is drawn, in view points.
    func pageRect(view: CGSize, frame: CGSize) -> CGRect {
        let fit = BrowserGeometry.imageRect(view: view, frame: frame)
        guard fit.width > 0 else { return .zero }
        let size = CGSize(width: fit.width * scale, height: fit.height * scale)
        let x = view.width / 2 + offset.width - size.width / 2
        let y = view.height / 2 + offset.height - size.height / 2
        return CGRect(x: x, y: y, width: size.width, height: size.height)
    }

    /// A point in the view as a pixel in the page, or nil when it falls on the bars around the page.
    func framePoint(_ point: CGPoint, view: CGSize, frame: CGSize) -> CGPoint? {
        let rect = pageRect(view: view, frame: frame)
        guard rect.width > 0, rect.contains(point) else { return nil }
        let pixelsPerPoint = frame.width / rect.width
        let x = (point.x - rect.minX) * pixelsPerPoint
        let y = (point.y - rect.minY) * pixelsPerPoint
        return CGPoint(x: min(max(x, 0), frame.width - 1), y: min(max(y, 0), frame.height - 1))
    }

    /// Like `framePoint`, but a point past the edge of the page counts as the edge: a drag that runs off the page is
    /// still a drag, and lets go at the edge.
    func framePointClamped(_ point: CGPoint, view: CGSize, frame: CGSize) -> CGPoint? {
        let rect = pageRect(view: view, frame: frame)
        guard rect.width > 0 else { return nil }
        let inside = CGPoint(x: min(max(point.x, rect.minX), rect.maxX - 0.001),
                             y: min(max(point.y, rect.minY), rect.maxY - 0.001))
        return framePoint(inside, view: view, frame: frame)
    }

    /// A move in view points as a distance in page pixels.
    func frameDistance(_ points: CGSize, view: CGSize, frame: CGSize) -> CGSize {
        let rect = pageRect(view: view, frame: frame)
        guard rect.width > 0 else { return .zero }
        let pixelsPerPoint = frame.width / rect.width
        return CGSize(width: points.width * pixelsPerPoint, height: points.height * pixelsPerPoint)
    }

    /// The same view, kept inside what is allowed: the scale between 1 and `maxScale`, and the page covering the view.
    /// A scale or an offset that is not a number (a gesture that reported one) is the whole page: kept as it is, no
    /// touch would land and nothing would show that the page is zoomed.
    func clamped(view: CGSize, frame: CGSize) -> BrowserViewport {
        guard scale.isFinite, offset.width.isFinite, offset.height.isFinite else { return BrowserViewport() }
        var out = self
        out.scale = min(max(scale, 1), Self.maxScale)
        let fit = BrowserGeometry.imageRect(view: view, frame: frame)
        guard fit.width > 0 else { out.offset = .zero; return out }
        let spareX = max(0, (fit.width * out.scale - view.width) / 2)
        let spareY = max(0, (fit.height * out.scale - view.height) / 2)
        let x = min(max(offset.width, -spareX), spareX)
        let y = min(max(offset.height, -spareY), spareY)
        out.offset = CGSize(width: x, height: y)
        return out
    }

    /// Zooms to `newScale` and keeps the point under `anchor` (a point in the view) where it is.
    mutating func zoom(to newScale: CGFloat, around anchor: CGPoint, view: CGSize, frame: CGSize) {
        let target = min(max(newScale, 1), Self.maxScale)
        let ratio = target / scale
        let dx = anchor.x - view.width / 2
        let dy = anchor.y - view.height / 2
        let x = dx - (dx - offset.width) * ratio
        let y = dy - (dy - offset.height) * ratio
        offset = CGSize(width: x, height: y)
        scale = target
        self = clamped(view: view, frame: frame)
    }

    /// A pinch: the view as it was when the fingers came down, zoomed by `magnification` about where they came down
    /// and moved with them by `moved`. The page is kept inside the view once, at the end: keeping it inside half way
    /// loses the part of the move that the fingers would have brought back.
    static func pinched(from start: BrowserViewport, magnification: CGFloat, around anchor: CGPoint, moved: CGSize,
                        view: CGSize, frame: CGSize) -> BrowserViewport {
        let target = min(max(start.scale * magnification, 1), maxScale)
        let ratio = target / start.scale
        let dx = anchor.x - view.width / 2
        let dy = anchor.y - view.height / 2
        let x = dx - (dx - start.offset.width) * ratio
        let y = dy - (dy - start.offset.height) * ratio
        var out = start
        out.scale = target
        out.offset = CGSize(width: x + moved.width, height: y + moved.height)
        return out.clamped(view: view, frame: frame)
    }

    /// Moves the page by `delta` view points as far as it can go. Returns what is left of the move, in view points:
    /// all of it when the whole page is showing, which is what then scrolls the page itself.
    @discardableResult
    mutating func pan(by delta: CGSize, view: CGSize, frame: CGSize) -> CGSize {
        let before = offset
        offset = CGSize(width: offset.width + delta.width, height: offset.height + delta.height)
        self = clamped(view: view, frame: frame)
        return CGSize(width: delta.width - (offset.width - before.width),
                      height: delta.height - (offset.height - before.height))
    }

    /// Zooms to `target` (never out from what is showing) and puts the page pixel `point` in the middle of the view.
    /// What the keyboard is up for: the field being typed in stays in sight.
    mutating func focus(on point: CGPoint, scale target: CGFloat, view: CGSize, frame: CGSize) {
        let fit = BrowserGeometry.imageRect(view: view, frame: frame)
        guard fit.width > 0, frame.width > 0 else { return }
        scale = min(max(target, scale), Self.maxScale)
        let pointsPerPixel = fit.width * scale / frame.width
        let x = -(point.x - frame.width / 2) * pointsPerPixel
        let y = -(point.y - frame.height / 2) * pointsPerPixel
        offset = CGSize(width: x, height: y)
        self = clamped(view: view, frame: frame)
    }

    /// One step of zoom about the middle of the view, for the buttons VoiceOver and Switch Control use.
    mutating func step(by factor: CGFloat, view: CGSize, frame: CGSize) {
        zoom(to: scale * factor, around: CGPoint(x: view.width / 2, y: view.height / 2), view: view, frame: frame)
    }
}
