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
        var lastTranslation = CGPoint.zero
    }

    func makeCoordinator(converter: CoordinateSpaceConverter) -> Track { Track() }

    /// Where the gesture began. A pan only begins once a finger has moved a little, so a finger's origin is where it is
    /// less how far it has gone. A mouse wheel or a trackpad has no finger and no place of its own: the pointer is
    /// where the gesture is, and what it has gone is a scroll, not a move of the pointer.
    static func origin(at here: CGPoint, moved: CGPoint, touches: Int) -> CGPoint {
        if touches == 0 { return here }
        return CGPoint(x: here.x - moved.x, y: here.y - moved.y)
    }

    func makeUIGestureRecognizer(context: Context) -> UIPanGestureRecognizer {
        let pan = UIPanGestureRecognizer()
        pan.minimumNumberOfTouches = 1
        pan.maximumNumberOfTouches = 1
        pan.allowedScrollTypesMask = .all   // a mouse wheel or two fingers on a trackpad scroll the page too
        return pan
    }

    func handleUIGestureRecognizerAction(_ recognizer: UIPanGestureRecognizer, context: Context) {
        let track = context.coordinator
        // How far the gesture has gone since it began. A finger moves the place it is at, a mouse wheel or a trackpad
        // doesn't (the pointer stays where it is), so the distance is read from the translation, not from the place.
        let moved = context.converter.localTranslation ?? .zero
        switch recognizer.state {
        case .began:
            // Count from where it came down, so the points moved before the pan began count too.
            let here = context.converter.localLocation
            track.start = Self.origin(at: here, moved: moved, touches: recognizer.numberOfTouches)
            track.lastTranslation = .zero
            fallthrough
        case .changed:
            onMove(track.start, CGSize(width: moved.x - track.lastTranslation.x, height: moved.y - track.lastTranslation.y))
            track.lastTranslation = moved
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

/// One finger held still, then moved: it presses on the page and drags, for a slider or a drag puzzle. Off unless the
/// server takes it (`enabled`): then a long press is a plain tap, as before.
struct PageHold: UIGestureRecognizerRepresentable {
    var enabled: Bool
    var onDown: @MainActor (CGPoint) -> Void
    var onMove: @MainActor (CGPoint) -> Void
    /// Called with where the finger was when it lifted or the gesture was taken away, so a press always ends.
    var onUp: @MainActor (CGPoint) -> Void

    func makeUIGestureRecognizer(context: Context) -> UILongPressGestureRecognizer {
        let hold = UILongPressGestureRecognizer()
        hold.minimumPressDuration = 0.35
        hold.numberOfTouchesRequired = 1
        hold.allowableMovement = 10   // a finger that moves sooner is a scroll, not a press
        hold.isEnabled = enabled
        return hold
    }

    func updateUIGestureRecognizer(_ recognizer: UILongPressGestureRecognizer, context: Context) {
        // Turned off while it is held, the recognizer is cancelled, and that ends the press too.
        recognizer.isEnabled = enabled
    }

    func handleUIGestureRecognizerAction(_ recognizer: UILongPressGestureRecognizer, context: Context) {
        let here = context.converter.localLocation
        switch recognizer.state {
        case .began: onDown(here)
        case .changed: onMove(here)
        case .ended, .cancelled, .failed: onUp(here)
        default: break
        }
    }
}
