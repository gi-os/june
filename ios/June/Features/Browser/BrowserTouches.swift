import SwiftUI
import UIKit

// What fingers do on the page. UIKit's recognizers, because SwiftUI's gestures can't say how many fingers are down, and
// the page needs one finger to click and scroll and two to zoom. They sit on a view that does not move or scale itself,
// so every location they report is a point in that view.

/// One finger, quickly down and up: a click.
struct PageTap: UIGestureRecognizerRepresentable {
    var onTap: @MainActor (CGPoint) -> Void

    func makeUIGestureRecognizer(context: Context) -> UITapGestureRecognizer {
        let tap = UITapGestureRecognizer()
        tap.numberOfTapsRequired = 1
        tap.numberOfTouchesRequired = 1
        return tap
    }

    func handleUIGestureRecognizerAction(_ recognizer: UITapGestureRecognizer, context: Context) {
        guard recognizer.state == .ended else { return }
        onTap(context.converter.localLocation)
    }
}

/// One finger moving: it moves a zoomed page, and what the page can't take scrolls the page itself.
struct PageDrag: UIGestureRecognizerRepresentable {
    /// `start` is where the finger came down and `delta` how far it has moved since the last call.
    var onMove: @MainActor (_ start: CGPoint, _ delta: CGSize) -> Void
    var onEnd: @MainActor (_ start: CGPoint) -> Void

    final class Track {
        var start = CGPoint.zero
        var last = CGPoint.zero
    }

    func makeCoordinator(converter: CoordinateSpaceConverter) -> Track { Track() }

    func makeUIGestureRecognizer(context: Context) -> UIPanGestureRecognizer {
        let pan = UIPanGestureRecognizer()
        pan.minimumNumberOfTouches = 1
        pan.maximumNumberOfTouches = 1
        pan.allowedScrollTypesMask = .all   // a mouse wheel or two fingers on a trackpad scroll the page too
        return pan
    }

    func handleUIGestureRecognizerAction(_ recognizer: UIPanGestureRecognizer, context: Context) {
        let track = context.coordinator
        let here = context.converter.localLocation
        switch recognizer.state {
        case .began:
            // A pan begins once the finger has moved a little: count from where it came down, so those points count too.
            let moved = context.converter.localTranslation ?? .zero
            track.start = CGPoint(x: here.x - moved.x, y: here.y - moved.y)
            track.last = track.start
            fallthrough
        case .changed:
            onMove(track.start, CGSize(width: here.x - track.last.x, height: here.y - track.last.y))
            track.last = here
        case .ended, .cancelled, .failed:
            onEnd(track.start)
        default:
            break
        }
    }
}

/// Two fingers: zoom, and the page goes along with their middle.
struct PagePinch: UIGestureRecognizerRepresentable {
    var onBegin: @MainActor () -> Void
    /// How much bigger since the fingers came down, about where they came down, and how far their middle has moved.
    var onChange: @MainActor (_ magnification: CGFloat, _ anchor: CGPoint, _ moved: CGSize) -> Void
    var onEnd: @MainActor () -> Void

    final class Track {
        var anchor = CGPoint.zero
    }

    func makeCoordinator(converter: CoordinateSpaceConverter) -> Track { Track() }

    func makeUIGestureRecognizer(context: Context) -> UIPinchGestureRecognizer {
        UIPinchGestureRecognizer()
    }

    func handleUIGestureRecognizerAction(_ recognizer: UIPinchGestureRecognizer, context: Context) {
        let track = context.coordinator
        let here = context.converter.localLocation
        switch recognizer.state {
        case .began:
            track.anchor = here
            onBegin()
        case .changed:
            onChange(recognizer.scale, track.anchor, CGSize(width: here.x - track.anchor.x, height: here.y - track.anchor.y))
        case .ended, .cancelled, .failed:
            onEnd()
        default:
            break
        }
    }
}
