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
        return CGRect(x: view.width / 2 + offset.width - size.width / 2,
                      y: view.height / 2 + offset.height - size.height / 2,
                      width: size.width, height: size.height)
    }

    /// A point in the view as a pixel in the page, or nil when it falls on the bars around the page.
    func framePoint(_ point: CGPoint, view: CGSize, frame: CGSize) -> CGPoint? {
        let rect = pageRect(view: view, frame: frame)
        guard rect.width > 0, rect.contains(point) else { return nil }
        let pixelsPerPoint = frame.width / rect.width
        return CGPoint(x: min(max((point.x - rect.minX) * pixelsPerPoint, 0), frame.width - 1),
                       y: min(max((point.y - rect.minY) * pixelsPerPoint, 0), frame.height - 1))
    }

    /// A move in view points as a distance in page pixels.
    func frameDistance(_ points: CGSize, view: CGSize, frame: CGSize) -> CGSize {
        let rect = pageRect(view: view, frame: frame)
        guard rect.width > 0 else { return .zero }
        let pixelsPerPoint = frame.width / rect.width
        return CGSize(width: points.width * pixelsPerPoint, height: points.height * pixelsPerPoint)
    }

    /// The same view, kept inside what is allowed: the scale between 1 and `maxScale`, and the page covering the view.
    func clamped(view: CGSize, frame: CGSize) -> BrowserViewport {
        var out = self
        out.scale = min(max(scale, 1), Self.maxScale)
        let fit = BrowserGeometry.imageRect(view: view, frame: frame)
        guard fit.width > 0 else { out.offset = .zero; return out }
        let spare = CGSize(width: max(0, (fit.width * out.scale - view.width) / 2),
                           height: max(0, (fit.height * out.scale - view.height) / 2))
        out.offset = CGSize(width: min(max(offset.width, -spare.width), spare.width),
                            height: min(max(offset.height, -spare.height), spare.height))
        return out
    }

    /// Zooms to `newScale` and keeps the point under `anchor` (a point in the view) where it is.
    mutating func zoom(to newScale: CGFloat, around anchor: CGPoint, view: CGSize, frame: CGSize) {
        let target = min(max(newScale, 1), Self.maxScale)
        let ratio = target / scale
        let dx = anchor.x - view.width / 2, dy = anchor.y - view.height / 2
        offset = CGSize(width: dx - (dx - offset.width) * ratio, height: dy - (dy - offset.height) * ratio)
        scale = target
        self = clamped(view: view, frame: frame)
    }

    /// A pinch: the view as it was when the fingers came down, zoomed by `magnification` about where they came down
    /// and moved with them by `moved`.
    static func pinched(from start: BrowserViewport, magnification: CGFloat, around anchor: CGPoint, moved: CGSize,
                        view: CGSize, frame: CGSize) -> BrowserViewport {
        var out = start
        out.zoom(to: start.scale * magnification, around: anchor, view: view, frame: frame)
        out.offset = CGSize(width: out.offset.width + moved.width, height: out.offset.height + moved.height)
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
        offset = CGSize(width: -(point.x - frame.width / 2) * pointsPerPixel,
                        height: -(point.y - frame.height / 2) * pointsPerPixel)
        self = clamped(view: view, frame: frame)
    }

    /// One step of zoom about the middle of the view, for the buttons VoiceOver and Switch Control use.
    mutating func step(by factor: CGFloat, view: CGSize, frame: CGSize) {
        zoom(to: scale * factor, around: CGPoint(x: view.width / 2, y: view.height / 2), view: view, frame: frame)
    }
}
