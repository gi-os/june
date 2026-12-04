import Foundation
import Testing
@testable import June

/// Contract 0.5: June's browser.
struct BrowserCodecTests {

    private func json(_ message: URLSessionWebSocketTask.Message) throws -> [String: Any] {
        guard case .string(let text) = message else { Issue.record("expected a text frame"); return [:] }
        return try #require(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
    }

    @Test func encodesTapAndScroll() throws {
        let tap = try json(BrowserCodec.encode(.tap(x: 640, y: 400)))
        #expect(tap["type"] as? String == "tap")
        #expect(tap["x"] as? Double == 640)
        #expect(tap["y"] as? Double == 400)
        let scroll = try json(BrowserCodec.encode(.scroll(x: 10, y: 20, dx: 0, dy: -300)))
        #expect(scroll["type"] as? String == "scroll")
        #expect(scroll["dy"] as? Double == -300)
        #expect(scroll["dx"] as? Double == 0)
    }

    @Test func encodesAPressThatStaysDown() throws {
        let down = try json(BrowserCodec.encode(.pointer(.down, x: 640, y: 412)))
        #expect(down["type"] as? String == "pointer")
        #expect(down["phase"] as? String == "down")
        #expect(down["x"] as? Double == 640 && down["y"] as? Double == 412)
        #expect(try json(BrowserCodec.encode(.pointer(.move, x: 702, y: 414)))["phase"] as? String == "move")
        #expect(try json(BrowserCodec.encode(.pointer(.up, x: 905, y: 415)))["phase"] as? String == "up")
    }

    @Test func encodesTextKeysAndNavigation() throws {
        #expect(try json(BrowserCodec.encode(.text("hello")))["text"] as? String == "hello")
        let key = try json(BrowserCodec.encode(.key(.backspace)))
        #expect(key["type"] as? String == "key")
        #expect(key["key"] as? String == "Backspace")
        #expect(try json(BrowserCodec.encode(.key(.up)))["key"] as? String == "ArrowUp")
        #expect(try json(BrowserCodec.encode(.go("https://example.com")))["url"] as? String == "https://example.com")
        #expect(try json(BrowserCodec.encode(.back))["type"] as? String == "back")
        #expect(try json(BrowserCodec.encode(.handBack))["type"] as? String == "hand_back")
    }

    @Test func decodesFrame() throws {
        let bytes = Data([0xFF, 0xD8, 0xFF, 0xD9])
        let text = #"{"type":"frame","image":"\#(bytes.base64EncodedString())","width":1280,"height":800}"#
        #expect(BrowserCodec.decode(text) == .frame(image: bytes, width: 1280, height: 800))
        #expect(BrowserCodec.decode(#"{"type":"frame","image":"not base64!","width":1,"height":1}"#) == nil)
    }

    @Test func decodesPageAndState() {
        #expect(BrowserCodec.decode(#"{"type":"page","url":"https://example.com","title":"Example"}"#)
                == .page(url: "https://example.com", title: "Example"))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"needs_you","note":"Enter the code"}"#)
                == .state(.needsYou, note: "Enter the code"))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"working"}"#) == .state(.working, note: nil))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"somethingnew"}"#) == .state(.idle, note: nil))
    }

    @Test func decodesWhatJuneAskedWithTheState() {
        let asked = #"{"type":"state","state":"needs_you","note":"shop.example is checking for a person","help":{"reason":"person_check","site":"shop.example"}}"#
        #expect(BrowserCodec.decode(asked) == .state(.needsYou, note: "shop.example is checking for a person",
                                                     help: BrowserHelp(reason: .personCheck, site: "shop.example")))
        let done = #"{"type":"state","state":"yours","help":{"reason":"person_check","site":"shop.example","done":true}}"#
        #expect(BrowserCodec.decode(done) == .state(.yours, note: nil,
                                                    help: BrowserHelp(reason: .personCheck, site: "shop.example", done: true)))
        // A reason this app doesn't know reads as `other`; a blank page has no site.
        #expect(BrowserCodec.decode(#"{"type":"state","state":"needs_you","help":{"reason":"something_new"}}"#)
                == .state(.needsYou, note: nil, help: BrowserHelp(reason: .other)))
        // A server that sends no help is an older one.
        #expect(BrowserCodec.decode(#"{"type":"state","state":"needs_you","note":"Enter the code"}"#)
                == .state(.needsYou, note: "Enter the code", help: nil))
    }

    @Test func decodesWhereThePageIsAndWhatIsOnItThatACheckHasNoUseFor() {
        let page = #"{"type":"page","url":"https://login.shop.example/","title":"Sign in","site":"shop.example","host":"login.shop.example"}"#
        #expect(BrowserCodec.decode(page) == .page(url: "https://login.shop.example/", title: "Sign in", site: "shop.example", host: "login.shop.example"))
        // An older server says neither.
        #expect(BrowserCodec.decode(#"{"type":"page","url":"https://example.com","title":"Example"}"#)
                == .page(url: "https://example.com", title: "Example", site: nil, host: nil))
        let warned = #"{"type":"state","state":"yours","help":{"reason":"person_check","site":"shop.example","host":"pay.shop.example","warning":"password_field"}}"#
        #expect(BrowserCodec.decode(warned) == .state(.yours, note: nil,
                help: BrowserHelp(reason: .personCheck, site: "shop.example", host: "pay.shop.example", warning: .passwordField)))
        // A warning this app doesn't know is still a warning.
        let unknown = #"{"type":"state","state":"yours","help":{"reason":"person_check","warning":"something_new"}}"#
        #expect(BrowserCodec.decode(unknown) == .state(.yours, note: nil, help: BrowserHelp(reason: .personCheck, warning: .other)))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"yours","help":{"reason":"person_check","warning":"card_field"}}"#)
                == .state(.yours, note: nil, help: BrowserHelp(reason: .personCheck, warning: .cardField)))
    }

    @Test func decodesTheStatusWithHelp() throws {
        let data = Data(#"{"state":"needs_you","url":"https://shop.example/cart","note":"shop.example wants a code","help":{"reason":"one_time_code","site":"shop.example"}}"#.utf8)
        let status = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: data)
        #expect(status.help == BrowserHelp(reason: .oneTimeCode, site: "shop.example"))
        let older = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: Data(#"{"state":"idle"}"#.utf8))
        #expect(older.help == nil && older.site == nil && older.host == nil)
        let where_ = Data(#"{"state":"yours","url":"https://login.shop.example/","site":"shop.example","host":"login.shop.example"}"#.utf8)
        let placed = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: where_)
        #expect(placed.site == "shop.example" && placed.host == "login.shop.example")
    }

    @Test func ignoresUnknownMessages() {
        #expect(BrowserCodec.decode(#"{"type":"cursor","x":1}"#) == nil)
        #expect(BrowserCodec.decode("nonsense") == nil)
    }

    @Test func decodesStatus() throws {
        let data = Data(#"{"state":"needs_you","url":"https://example.com","title":"Example","note":"Solve the check"}"#.utf8)
        let status = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: data)
        #expect(status == BrowserStatus(state: .needsYou, url: "https://example.com", title: "Example", note: "Solve the check"))
        let bare = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: Data(#"{"state":"idle"}"#.utf8))
        #expect(bare.url == nil)
    }
}

struct BrowserGeometryTests {
    let frame = CGSize(width: 1280, height: 800)

    @Test func fillsViewOfSameShape() throws {
        let view = CGSize(width: 640, height: 400)
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 320, y: 200), view: view, frame: frame))
        #expect(p == CGPoint(x: 640, y: 400))
    }

    @Test func accountsForBarsAboveAndBelow() throws {
        // A tall view: the picture is 400 wide and 250 tall, centered, with 125 above and below.
        let view = CGSize(width: 400, height: 500)
        let rect = BrowserGeometry.imageRect(view: view, frame: frame)
        #expect(rect == CGRect(x: 0, y: 125, width: 400, height: 250))
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 200, y: 250), view: view, frame: frame))
        #expect(p == CGPoint(x: 640, y: 400))
        #expect(BrowserGeometry.framePoint(CGPoint(x: 200, y: 100), view: view, frame: frame) == nil)
        #expect(BrowserGeometry.framePoint(CGPoint(x: 200, y: 400), view: view, frame: frame) == nil)
    }

    @Test func accountsForBarsAtTheSides() throws {
        // A wide view: the picture is 800 tall and 1280 wide at scale 1, with 360 on each side.
        let view = CGSize(width: 2000, height: 800)
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 360, y: 0), view: view, frame: frame))
        #expect(p == CGPoint(x: 0, y: 0))
        #expect(BrowserGeometry.framePoint(CGPoint(x: 100, y: 400), view: view, frame: frame) == nil)
    }

    @Test func keepsEdgesInsideTheFrame() throws {
        let view = CGSize(width: 640, height: 400)
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 640, y: 400), view: view, frame: frame).map { $0 }
                             ?? BrowserGeometry.framePoint(CGPoint(x: 639.9, y: 399.9), view: view, frame: frame))
        #expect(p.x <= 1279 && p.y <= 799)
    }

    @Test func convertsDragDistance() {
        let d = BrowserGeometry.frameDistance(CGSize(width: 10, height: -50), view: CGSize(width: 640, height: 400), frame: frame)
        #expect(d == CGSize(width: 20, height: -100))
        #expect(BrowserGeometry.frameDistance(CGSize(width: 1, height: 1), view: .zero, frame: frame) == .zero)
    }
}

/// The page can be zoomed and moved, and a tap still lands under the finger.
struct PageDragTests {
    @Test func aFingerBeganWhereItCameDownAndAWheelWhereThePointerIs() {
        let here = CGPoint(x: 200, y: 150)
        // A finger that has moved 30 points right and 12 down came down at 170, 138.
        #expect(PageDrag.origin(at: here, moved: CGPoint(x: 30, y: 12), touches: 1) == CGPoint(x: 170, y: 138))
        // A wheel or a trackpad has no finger: what it has scrolled is not how far the pointer has moved.
        #expect(PageDrag.origin(at: here, moved: CGPoint(x: 0, y: -40), touches: 0) == here)
    }
}

struct BrowserViewportTests {
    let frame = CGSize(width: 1280, height: 800)
    let view = CGSize(width: 640, height: 400)

    @Test func theWholePageMapsAsBefore() {
        let v = BrowserViewport()
        for view in [CGSize(width: 640, height: 400), CGSize(width: 361, height: 410), CGSize(width: 2000, height: 800)] {
            for point in [CGPoint(x: 0, y: 0), CGPoint(x: 100, y: 120), CGPoint(x: 330, y: 205), CGPoint(x: 360, y: 400)] {
                #expect(v.framePoint(point, view: view, frame: frame) == BrowserGeometry.framePoint(point, view: view, frame: frame))
            }
        }
        #expect(!v.isZoomed)
    }

    @Test func aTapLandsUnderTheFingerWhenZoomed() throws {
        var v = BrowserViewport()
        v.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        #expect(v.isZoomed)
        // Twice as big, so the 640x400 view shows the middle of the page at one point to the pixel.
        #expect(v.framePoint(CGPoint(x: 320, y: 200), view: view, frame: frame) == CGPoint(x: 640, y: 400))
        #expect(v.framePoint(CGPoint(x: 0, y: 0), view: view, frame: frame) == CGPoint(x: 320, y: 200))
        let corner = try #require(v.framePoint(CGPoint(x: 639, y: 399), view: view, frame: frame))
        #expect(corner == CGPoint(x: 959, y: 599))
    }

    @Test func aTapAfterMovingThePageLandsWhereItWent() {
        var v = BrowserViewport()
        v.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        v.pan(by: CGSize(width: -100, height: -50), view: view, frame: frame)
        // The finger took the page left and up, so what was further right and down is now under the corner.
        #expect(v.framePoint(CGPoint(x: 0, y: 0), view: view, frame: frame) == CGPoint(x: 420, y: 250))
    }

    @Test func zoomingKeepsThePointUnderTheFingersWhereItWas() throws {
        var v = BrowserViewport()
        v.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        let fingers = CGPoint(x: 400, y: 100)
        let before = try #require(v.framePoint(fingers, view: view, frame: frame))
        v.zoom(to: 3.5, around: fingers, view: view, frame: frame)
        let after = try #require(v.framePoint(fingers, view: view, frame: frame))
        #expect(abs(after.x - before.x) < 0.01 && abs(after.y - before.y) < 0.01)
        #expect(v.scale == 3.5)
    }

    @Test func aPinchFollowsTheFingersAndNeverGoesPastTheEnds() throws {
        let narrow = CGSize(width: 361, height: 410)
        var start = BrowserViewport()
        start.zoom(to: 1.4, around: CGPoint(x: 100, y: 100), view: narrow, frame: frame)
        let anchor = CGPoint(x: 150, y: 220)
        let moved = CGSize(width: 12, height: -8)
        let pixel = try #require(start.framePoint(anchor, view: narrow, frame: frame))
        let end = BrowserViewport.pinched(from: start, magnification: 2, around: anchor, moved: moved, view: narrow, frame: frame)
        let now = try #require(end.framePoint(CGPoint(x: anchor.x + moved.width, y: anchor.y + moved.height), view: narrow, frame: frame))
        #expect(abs(now.x - pixel.x) < 1 && abs(now.y - pixel.y) < 1)
        #expect(abs(end.scale - 2.8) < 0.0001)
        #expect(BrowserViewport.pinched(from: start, magnification: 100, around: anchor, moved: .zero, view: narrow, frame: frame).scale == BrowserViewport.maxScale)
        #expect(BrowserViewport.pinched(from: start, magnification: 0.01, around: anchor, moved: .zero, view: narrow, frame: frame) == BrowserViewport())
    }

    @Test func aPinchThatLeavesThePageAndComesBackKeepsThePointUnderTheFingers() throws {
        let tall = CGSize(width: 361, height: 410)
        let start = BrowserViewport()
        let anchor = CGPoint(x: 180, y: 305)
        let moved = CGSize(width: 0, height: 80)
        let pixel = try #require(start.framePoint(anchor, view: tall, frame: frame))
        let end = BrowserViewport.pinched(from: start, magnification: 2, around: anchor, moved: moved, view: tall, frame: frame)
        // Zoomed alone, the page would be pushed past the edge here and held back; with the fingers' move it is inside
        // again, and the point that was under the fingers is still under them.
        let under = try #require(end.framePoint(CGPoint(x: anchor.x + moved.width, y: anchor.y + moved.height), view: tall, frame: frame))
        #expect(abs(under.x - pixel.x) < 1)
        #expect(abs(under.y - pixel.y) < 1)
    }

    @Test func theZoomedPageAlwaysCoversTheViewAndBarsStayBars() {
        // A tall view: the page is 361 wide and 226 tall with bars above and below at first.
        let tall = CGSize(width: 361, height: 410)
        var v = BrowserViewport()
        #expect(v.framePoint(CGPoint(x: 180, y: 20), view: tall, frame: frame) == nil)
        v.zoom(to: 1.5, around: CGPoint(x: 180, y: 205), view: tall, frame: frame)
        #expect(v.framePoint(CGPoint(x: 180, y: 20), view: tall, frame: frame) == nil)      // still shorter than the view
        v.zoom(to: 4, around: CGPoint(x: 180, y: 205), view: tall, frame: frame)
        v.pan(by: CGSize(width: 5000, height: 5000), view: tall, frame: frame)
        // Pushed as far as it goes, the page's corner is at the view's corner and nothing shows past it.
        let rect = v.pageRect(view: tall, frame: frame)
        #expect(rect.minX == 0 && rect.minY == 0)
        for corner in [CGPoint(x: 0, y: 0), CGPoint(x: 360, y: 0), CGPoint(x: 0, y: 409), CGPoint(x: 360, y: 409)] {
            #expect(v.framePoint(corner, view: tall, frame: frame) != nil)
        }
    }

    @Test func movingThePagePassesOnWhatItCannotTake() {
        var v = BrowserViewport()
        // The whole page showing has nothing to move: all of it is left, and that scrolls the page itself.
        #expect(v.pan(by: CGSize(width: 30, height: -50), view: view, frame: frame) == CGSize(width: 30, height: -50))
        #expect(v.offset == .zero)
        v.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        #expect(v.pan(by: CGSize(width: 100, height: 0), view: view, frame: frame) == .zero)
        // 320 points of room on each side: 100 are used, so 300 of the next 400 fit.
        #expect(v.pan(by: CGSize(width: 400, height: 0), view: view, frame: frame) == CGSize(width: 180, height: 0))
        #expect(v.offset.width == 320)
    }

    @Test func scrollingKeepsToTheDirectionTheViewCannotMove() {
        let tall = CGSize(width: 361, height: 410)
        var v = BrowserViewport()
        v.zoom(to: 1.5, around: CGPoint(x: 180, y: 205), view: tall, frame: frame)
        // Wider than the view, but not yet taller: a sideways move pans, an up and down move scrolls the page.
        let left = v.pan(by: CGSize(width: 20, height: 60), view: tall, frame: frame)
        #expect(left.width == 0 && left.height == 60)
    }

    @Test func aDragThatRunsOffThePageLetsGoAtItsEdge() {
        let v = BrowserViewport()
        // The page fills this view: past its right edge is its right edge, past the corner is the corner.
        #expect(v.framePointClamped(CGPoint(x: 700, y: 200), view: view, frame: frame) == CGPoint(x: 1279, y: 400))
        #expect(v.framePointClamped(CGPoint(x: -50, y: -50), view: view, frame: frame) == CGPoint(x: 0, y: 0))
        // On the bars of a taller view the same: a finger above the page is on its top edge, at the same distance across.
        let tall = CGSize(width: 400, height: 500)
        #expect(v.framePointClamped(CGPoint(x: 200, y: 10), view: tall, frame: frame) == CGPoint(x: 640, y: 0))
        #expect(v.framePointClamped(CGPoint(x: 200, y: 495), view: tall, frame: frame) == CGPoint(x: 640, y: 799))
        // Inside, it is the plain mapping, at any zoom.
        var zoomed = BrowserViewport()
        zoomed.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        #expect(zoomed.framePointClamped(CGPoint(x: 0, y: 0), view: view, frame: frame) == CGPoint(x: 320, y: 200))
        #expect(v.framePointClamped(CGPoint(x: 5, y: 5), view: .zero, frame: frame) == nil)
    }

    @Test func aPressStartsOnThePageButItsMovesAndLiftMayRunOffIt() {
        let v = BrowserViewport()
        let tall = CGSize(width: 400, height: 500)    // the page is 400 by 250 here, with paper above and below it
        // A finger on the paper beside the page starts nothing: `framePoint`, as for a tap.
        #expect(v.framePoint(CGPoint(x: 200, y: 10), view: tall, frame: frame) == nil)
        #expect(v.framePoint(CGPoint(x: 200, y: 490), view: tall, frame: frame) == nil)
        // A move or a lift that runs off the page counts as its edge: `framePointClamped`.
        #expect(v.framePointClamped(CGPoint(x: 200, y: 10), view: tall, frame: frame) == CGPoint(x: 640, y: 0))
        // On the page the two say the same.
        #expect(v.framePoint(CGPoint(x: 200, y: 250), view: tall, frame: frame)
                == v.framePointClamped(CGPoint(x: 200, y: 250), view: tall, frame: frame))
    }

    @Test func aDistanceCountsInPagePixels() {
        var v = BrowserViewport()
        #expect(v.frameDistance(CGSize(width: 10, height: -50), view: view, frame: frame) == CGSize(width: 20, height: -100))
        v.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        #expect(v.frameDistance(CGSize(width: 10, height: -50), view: view, frame: frame) == CGSize(width: 10, height: -50))
        #expect(v.frameDistance(CGSize(width: 1, height: 1), view: .zero, frame: frame) == .zero)
    }

    @Test func theKeyboardBringsTheFieldThatWasTappedIntoView() throws {
        var v = BrowserViewport()
        v.focus(on: CGPoint(x: 900, y: 300), scale: 1.8, view: view, frame: frame)
        let middle = try #require(v.framePoint(CGPoint(x: 320, y: 200), view: view, frame: frame))
        #expect(abs(middle.x - 900) < 1 && abs(middle.y - 300) < 1)
        // Zoomed further than that already, it stays.
        v.zoom(to: 4, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        v.focus(on: CGPoint(x: 900, y: 300), scale: 1.8, view: view, frame: frame)
        #expect(v.scale == 4)
        // A field at the edge can't be centered, but nothing past the page shows.
        var edge = BrowserViewport()
        edge.focus(on: CGPoint(x: 10, y: 10), scale: 2, view: view, frame: frame)
        #expect(edge.pageRect(view: view, frame: frame).minX == 0)
        #expect(edge.framePoint(CGPoint(x: 5, y: 5), view: view, frame: frame) != nil)
    }

    @Test func aStepZoomsAboutTheMiddleAndTheEndsHold() {
        var v = BrowserViewport()
        v.step(by: 1.6, view: view, frame: frame)
        #expect(abs(v.scale - 1.6) < 0.0001)
        #expect(v.framePoint(CGPoint(x: 320, y: 200), view: view, frame: frame) == CGPoint(x: 640, y: 400))
        v.step(by: 1 / 1.6 / 1.6, view: view, frame: frame)
        #expect(v == BrowserViewport())
        for _ in 0..<20 { v.step(by: 1.6, view: view, frame: frame) }
        #expect(v.scale == BrowserViewport.maxScale)
    }

    @Test func aScaleOrOffsetThatIsNotANumberIsTheWholePage() {
        for bad in [CGFloat.nan, CGFloat.infinity, -CGFloat.infinity] {
            #expect(BrowserViewport(scale: bad).clamped(view: view, frame: frame) == BrowserViewport())
            let sideways = BrowserViewport(scale: 2, offset: CGSize(width: bad, height: 0))
            #expect(sideways.clamped(view: view, frame: frame) == BrowserViewport())
            let upDown = BrowserViewport(scale: 2, offset: CGSize(width: 0, height: bad))
            #expect(upDown.clamped(view: view, frame: frame) == BrowserViewport())
        }
        // A pinch that reports no number leaves the whole page, and a tap on it still lands.
        var zoomed = BrowserViewport()
        zoomed.zoom(to: 2, around: CGPoint(x: 320, y: 200), view: view, frame: frame)
        let pinched = BrowserViewport.pinched(from: zoomed, magnification: .nan, around: CGPoint(x: 100, y: 100),
                                              moved: .zero, view: view, frame: frame)
        #expect(pinched == BrowserViewport())
        #expect(pinched.framePoint(CGPoint(x: 320, y: 200), view: view, frame: frame) != nil)
    }
}

/// What the banner above the page says, for each state June and you can leave the browser in.
struct BrowserBannerTests {
    private let t0 = Date(timeIntervalSince1970: 1_800_000_000)
    private let asked = BrowserHandoff(note: "Solve the check on example.com")

    private func make(_ state: BrowserState, handoff: BrowserHandoff? = nil, help: BrowserHelp? = nil,
                      back: TimeInterval? = nil, input: TimeInterval? = nil, at seconds: TimeInterval = 0,
                      place: BrowserPlace? = nil) -> BrowserBanner? {
        BrowserBanner.make(state: state, handoff: handoff, help: help, handedBackAt: back.map { t0.addingTimeInterval($0) },
                           lastInput: input.map { t0.addingTimeInterval($0) }, now: t0.addingTimeInterval(seconds),
                           place: place, idleLimit: 120, warning: 30)
    }

    @Test func wordsTheRequestFromWhyAndWhere() {
        func request(_ reason: BrowserHelpReason, _ site: String?) -> String { BrowserHelp(reason: reason, site: site).request }
        #expect(request(.personCheck, "shop.example") == "shop.example is checking for a person")
        #expect(request(.personCheck, nil) == "A page is checking for a person")
        #expect(request(.oneTimeCode, "shop.example") == "shop.example wants a code")
        #expect(request(.oneTimeCode, nil) == "A page wants a code")
        #expect(request(.signIn, "shop.example") == "Finish signing in to shop.example")
        #expect(request(.signIn, nil) == "Finish signing in")
        #expect(request(.payment, "shop.example") == "Pay on shop.example")
        #expect(request(.payment, nil) == "Pay on this page")
        #expect(request(.other, "shop.example") == "June needs you on shop.example")
        #expect(request(.other, nil) == "June needs you in the browser")
    }

    @Test func theRequestLeadsAndHerOwnWordsFollowWhenTheyAddSomething() throws {
        let help = BrowserHelp(reason: .personCheck, site: "shop.example")
        let same = try #require(make(.needsYou, handoff: BrowserHandoff(note: "shop.example is checking for a person"), help: help))
        #expect(same.message == "shop.example is checking for a person")
        #expect(same.detail == nil)
        let own = try #require(make(.needsYou, handoff: BrowserHandoff(note: "Slide it all the way across"), help: help))
        #expect(own.message == "shop.example is checking for a person")
        #expect(own.detail == "Slide it all the way across")
        // Through your first tap too: the server's `yours` carries the help, and the note is kept.
        let yours = try #require(make(.yours, handoff: BrowserHandoff(note: "Slide it all the way across"), help: help, input: 0, at: 5))
        #expect(yours.message == "shop.example is checking for a person")
        #expect(yours.detail == "Slide it all the way across")
        // An older server sends no help: her note is the message, as before, and nothing says "done".
        let older = try #require(make(.needsYou, handoff: BrowserHandoff(note: "Enter the code")))
        #expect(older.message == "Enter the code")
        #expect(older.detail == nil)
        #expect(older.doneLine == nil)
        // No words at all: only the heading and the button.
        #expect(make(.needsYou, handoff: BrowserHandoff(note: nil))?.message == nil)
    }

    @Test func sayHowToSlideOnlyOnAPersonCheckTheServerAskedAbout() throws {
        let check = BrowserHelp(reason: .personCheck, site: "shop.example")
        #expect(make(.needsYou, handoff: asked, help: check)?.dragHint == "To slide something, press and hold, then drag.")
        #expect(make(.yours, handoff: asked, help: check, input: 0, at: 5)?.dragHint == "To slide something, press and hold, then drag.")
        // Not for a code, a sign-in or a payment, not from an older server (no help), and not once it is handed back.
        #expect(make(.needsYou, handoff: asked, help: BrowserHelp(reason: .oneTimeCode))?.dragHint == nil)
        #expect(make(.needsYou, handoff: asked)?.dragHint == nil)
        #expect(make(.needsYou, handoff: asked, help: check, back: 100, at: 102)?.dragHint == nil)
    }

    @Test func saysWhenTheCheckLooksDone() throws {
        var help = BrowserHelp(reason: .personCheck, site: "shop.example", done: true)
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.doneLine == "The check looks done")
        help.reason = .signIn
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.doneLine == "Looks done")
        help.done = nil
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.doneLine == nil)
        // The button is the same: handing back is one tap whether or not the check looks done.
        help.done = true
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.buttonTitle == "Let June continue")
        // Once it is handed back, "done" says nothing more.
        #expect(make(.needsYou, handoff: asked, help: help, back: 100, at: 102)?.doneLine == nil)
    }

    @Test func theSiteIsTheHostOfTheAddressAsItIs() {
        #expect(BrowserBanner.host(of: "https://pay.shop.example/cart?step=2#top") == "pay.shop.example")
        #expect(BrowserBanner.host(of: "http://Shop.Example:8080/a") == "shop.example")
        #expect(BrowserBanner.host(of: "https://shop.example./") == "shop.example")
        // What comes before an at sign is not the host: this is a page on other.test, with a familiar name in front.
        // (The sign is written as an escape so the line isn't taken for an email address.)
        #expect(BrowserBanner.host(of: "https://shop.example\u{40}other.test/login") == "other.test")
        // Nothing to name on a blank page or a text that is no address.
        #expect(BrowserBanner.host(of: "about:blank") == nil)
        #expect(BrowserBanner.host(of: "") == nil)
        #expect(BrowserBanner.host(of: "not an address") == nil)
    }

    @Test func theSiteLineShowsTheHostInASCIIAsTheAddressHasIt() {
        // An address that already has an international name in its `xn--` form keeps it.
        #expect(BrowserBanner.host(of: "https://xn--shp-jma.example/") == "xn--shp-jma.example")
        // One written with other letters in it comes out in that form, never as those letters.
        #expect(BrowserBanner.host(of: "https://sh\u{F6}p.example/") == "xn--shp-tna.example")
        // Nothing in the host is decoded: an escape stays an escape, so a slash is not turned into a slash.
        #expect(BrowserBanner.host(of: "https://shop.example%2F.other.test/") == "shop.example%2f.other.test")
        // Whatever the address, the line holds ASCII only, and what it holds is the host.
        let addresses = [
            "https://xn--shp-jma.example/", "https://sh\u{F6}p.example/", "https://shop.example%2F.other.test/",
            "https://Sh\u{F6}p.Example:8443/a?b#c", "https://user\u{40}sh\u{F6}p.example/",
            "https://shop.example\u{40}sh\u{F6}p.test/", "https://xn--shp-tna.example./", "https://[2001:db8::1]/",
        ]
        for address in addresses {
            let host = BrowserBanner.host(of: address)
            let ascii = host?.unicodeScalars.allSatisfy { $0.isASCII }
            #expect(host != nil, "\(address)")
            #expect(ascii == true, "\(address)")
            #expect(host?.contains("/") == false, "\(address)")
        }
    }

    @Test func anySiteTheBannerShowsIsASCIIOrNothing() {
        #expect(BrowserBanner.asciiHost("Shop.Example.") == "shop.example")
        #expect(BrowserBanner.asciiHost("xn--shp-jma.example") == "xn--shp-jma.example")
        // Letters of other alphabets are not shown, whoever sends them (the server's `site` and `host` come here too),
        // and a letter that lowercases to ASCII is still not ASCII.
        #expect(BrowserBanner.asciiHost("sh\u{F6}p.example") == nil)
        #expect(BrowserBanner.asciiHost("shop.exampl\u{212A}") == nil)
        // No space or control character either, and nothing to show for nothing.
        #expect(BrowserBanner.asciiHost("shop example") == nil)
        #expect(BrowserBanner.asciiHost("shop.example\n") == nil)
        #expect(BrowserBanner.asciiHost("") == nil)
        #expect(BrowserBanner.asciiHost(".") == nil)
        #expect(BrowserBanner.asciiHost(nil) == nil)
    }

    @Test func namesWhosePageItIsWhileYouHaveTheBrowser() {
        let here = BrowserPlace(site: "shop.example", host: "pay.shop.example")
        #expect(make(.needsYou, handoff: asked, place: here)?.place == here)
        #expect(make(.yours, handoff: asked, input: 0, at: 5, place: here)?.place == here)
        #expect(make(.yours, input: 0, at: 5, place: here)?.place == here)
        // Once you have given it back there is nothing left to name.
        #expect(make(.needsYou, handoff: asked, back: 100, at: 102, place: here)?.place == nil)
    }

    @Test func showsTheRegisteredDomainAndTheFullHostUnderIt() {
        let both = BrowserPlace(site: "shop.example", host: "pay.shop.example")
        #expect(both.headline == "shop.example")
        #expect(both.detail == "pay.shop.example")
        // The same, or an older server that says only the host: one line.
        #expect(BrowserPlace(site: "shop.example", host: "shop.example").detail == nil)
        let older = BrowserPlace(site: nil, host: "pay.shop.example")
        #expect(older.headline == "pay.shop.example")
        #expect(older.detail == nil)
    }

    @Test func readsWhereThePageIsFromTheServerOrElseFromItsAddress() {
        #expect(BrowserPlace.make(site: "shop.example", host: "login.shop.example", url: "https://other.test/") ==
                BrowserPlace(site: "shop.example", host: "login.shop.example"))
        #expect(BrowserPlace.make(site: nil, host: nil, url: "https://pay.shop.example/cart") ==
                BrowserPlace(site: nil, host: "pay.shop.example"))
        #expect(BrowserPlace.make(site: "", host: "", url: "https://pay.shop.example/cart") ==
                BrowserPlace(site: nil, host: "pay.shop.example"))
        #expect(BrowserPlace.make(site: nil, host: nil, url: "about:blank") == nil)
        #expect(BrowserPlace.make(site: nil, host: nil, url: "") == nil)
    }

    @Test func theServersSiteAndHostShowInASCIIOrNotAtAll() {
        // The server's names go through the same rule as the address's host: case and a last dot are tidied.
        #expect(BrowserPlace.make(site: "Shop.Example.", host: "Pay.Shop.Example", url: "https://other.test/") ==
                BrowserPlace(site: "shop.example", host: "pay.shop.example"))
        // A name with other letters in it is not shown: the host of the address (in ASCII) takes the host's place,
        // and without a site the first line is that host.
        #expect(BrowserPlace.make(site: "sh\u{F6}p.example", host: "pay.sh\u{F6}p.example", url: "https://xn--shp-tna.example/") ==
                BrowserPlace(site: nil, host: "xn--shp-tna.example"))
        // Only the site has other letters: the host the server said stays, and it is the first line.
        #expect(BrowserPlace.make(site: "sh\u{F6}p.example", host: "pay.shop.example", url: "https://other.test/") ==
                BrowserPlace(site: nil, host: "pay.shop.example"))
        // The words of the request leave such a site out, and tidy the others.
        #expect(BrowserHelp(reason: .personCheck, site: "sh\u{F6}p.example").request == "A page is checking for a person")
        #expect(BrowserHelp(reason: .signIn, site: "shop.example\n").request == "Finish signing in")
        #expect(BrowserHelp(reason: .personCheck, site: "Shop.Example").request == "shop.example is checking for a person")
    }

    @Test func warnsPlainlyWhenAPasswordOrCardFieldIsOnACheckPage() throws {
        var help = BrowserHelp(reason: .personCheck, site: "shop.example")
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.caution == nil)
        help.warning = .passwordField
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.caution == "A person check never needs your password.")
        #expect(make(.needsYou, handoff: asked, help: help)?.caution == "A person check never needs your password.")
        help.warning = .cardField
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.caution == "A person check never needs your card.")
        // A kind this app doesn't know is a warning all the same.
        help.warning = .other
        #expect(make(.yours, handoff: asked, help: help, input: 0, at: 5)?.caution == "A person check never needs a password or a card.")
        // Only on a person check, and not once it is handed back.
        let code = BrowserHelp(reason: .oneTimeCode, warning: .passwordField)
        #expect(make(.yours, handoff: asked, help: code, input: 0, at: 5)?.caution == nil)
        #expect(make(.needsYou, handoff: asked, help: help, back: 100, at: 102)?.caution == nil)
    }

    @Test func saysNothingWhileJuneWorksOrIsIdle() {
        #expect(make(.idle) == nil)
        #expect(make(.working) == nil)
    }

    @Test func saysWhatJuneNeedsAndOffersTheOneButton() throws {
        let banner = try #require(make(.needsYou, handoff: asked))
        #expect(banner.kind == .needsYou)
        #expect(banner.heading == "June needs you")
        #expect(banner.note == "Solve the check on example.com")
        #expect(banner.buttonTitle == "Let June continue")
        #expect(banner.idleLine == nil)
    }

    @Test func keepsHerWordsOnceYouHaveTheBrowser() throws {
        let banner = try #require(make(.yours, handoff: asked, input: 0, at: 10))
        #expect(banner.kind == .yours)
        #expect(banner.heading == "You have it")
        #expect(banner.note == "Solve the check on example.com")
        #expect(banner.buttonTitle == "Let June continue")
        #expect(banner.idleLine == nil)
    }

    @Test func aBrowserYouTookYourselfSaysHandBack() throws {
        let banner = try #require(make(.yours, input: 0, at: 10))
        #expect(banner.note == nil)
        #expect(!banner.asked)
        #expect(banner.buttonTitle == "Hand back")
    }

    @Test func warnsInTheLastThirtySecondsOfTheIdleTime() {
        #expect(make(.yours, handoff: asked, input: 0, at: 89)?.idleLine == nil)
        #expect(make(.yours, handoff: asked, input: 0, at: 90)?.idleLine == "June takes it back in 30 seconds")
        #expect(make(.yours, handoff: asked, input: 0, at: 100.4)?.idleLine == "June takes it back in 20 seconds")
        #expect(make(.yours, handoff: asked, input: 0, at: 119.2)?.idleLine == "June takes it back in 1 second")
        #expect(make(.yours, handoff: asked, input: 0, at: 125)?.idleLine == "June is taking it back")
        // Any input starts the time again.
        #expect(make(.yours, handoff: asked, input: 110, at: 125)?.idleLine == nil)
        // Nothing was sent from here, so there is nothing to count from.
        #expect(make(.yours, handoff: asked, input: nil, at: 500)?.idleLine == nil)
    }

    @Test func handingBackSaysJuneCarriesOnForAFewSeconds() throws {
        // Even before the server has said anything: the old state is still what it was.
        let banner = try #require(make(.needsYou, handoff: asked, back: 100, at: 102))
        #expect(banner.kind == .carryingOn)
        #expect(banner.heading == "June is carrying on")
        #expect(banner.buttonTitle == nil)
        #expect(banner.note == nil)
        #expect(make(.idle, back: 100, at: 105.9)?.kind == .carryingOn)
        #expect(make(.idle, back: 100, at: 106) == nil)
        #expect(make(.working, back: 100, at: 130) == nil)
    }

    @Test func aStaleHandBackDoesNotHideWhatJuneAsksNext() {
        #expect(make(.needsYou, handoff: asked, back: 100, at: 110)?.kind == .needsYou)
    }
}

// MARK: The model

/// A browser connection the test drives by hand.
private final class FakeBrowser: BrowserLive, @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: AsyncThrowingStream<BrowserDown, Error>.Continuation?
    private var sentMessages: [BrowserUp] = []
    private var isClosed = false
    /// When set, the connection fails as soon as it opens.
    var failOnOpen: Error?

    var sent: [BrowserUp] { lock.withLock { sentMessages } }
    var closed: Bool { lock.withLock { isClosed } }

    func messages() -> AsyncThrowingStream<BrowserDown, Error> {
        AsyncThrowingStream { continuation in
            lock.withLock { self.continuation = continuation }
            if let failOnOpen { continuation.finish(throwing: failOnOpen) }
        }
    }
    func send(_ message: BrowserUp) async throws { lock.withLock { sentMessages.append(message) } }
    func close() { lock.withLock { isClosed = true; continuation?.finish() } }

    func push(_ message: BrowserDown) { lock.withLock { continuation }?.yield(message) }
    func end(with error: Error? = nil) { lock.withLock { continuation }?.finish(throwing: error) }
}

/// Collects the connections a model asks for.
@MainActor
private final class Maker {
    var made: [FakeBrowser] = []
    var failWith: Error?
    var failOnOpen: Error?
    func make() throws -> any BrowserLive {
        if let failWith { throw failWith }
        let fake = FakeBrowser()
        fake.failOnOpen = failOnOpen
        made.append(fake)
        return fake
    }
}

@MainActor
private func eventually(_ what: String = "", _ check: () -> Bool) async -> Bool {
    for _ in 0..<300 {
        if check() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return check()
}

@MainActor
struct BrowserModelTests {
    let fast: (Int) -> Duration = { _ in .milliseconds(5) }

    private func model(_ maker: Maker) -> BrowserModel {
        BrowserModel(retryDelay: fast) { try maker.make() }
    }

    @Test func sendsNothingWhileDisconnected() async {
        let maker = Maker()
        let model = model(maker)
        model.send(.tap(x: 1, y: 2))               // before start
        #expect(model.state == .idle)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        model.send(.tap(x: 1, y: 2))               // started, nothing heard yet
        #expect(model.state == .idle)
        #expect(maker.made[0].sent.isEmpty)
        model.stop()
    }

    @Test func inputTakesTheBrowserAndGoesOutInOrder() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Enter the code"))
        #expect(await eventually { model.connected })
        #expect(model.banner(at: .now)?.note == "Enter the code")
        #expect(model.canHandBack)

        for n in 0..<20 { model.send(.text("\(n)")) }
        model.send(.key(.enter))
        #expect(await eventually { maker.made[0].sent.count == 21 })
        #expect(maker.made[0].sent == (0..<20).map { .text("\($0)") } + [.key(.enter)])
        #expect(model.state == .yours)
        #expect(model.note == nil)                  // the server's note goes with the first input; the banner keeps it
        #expect(model.banner(at: .now)?.note == "Enter the code")
        #expect(model.canHandBack)

        model.send(.handBack)
        #expect(await eventually { maker.made[0].sent.last == .handBack })
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.state == .working })
        #expect(!model.canHandBack)
        model.stop()
    }

    @Test func resumesFromNeedsYouWithoutInput() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Check this page"))
        #expect(await eventually { model.canHandBack })
        model.send(.handBack)
        #expect(await eventually { maker.made[0].sent == [.handBack] })
        #expect(model.state == .needsYou)
        maker.made[0].push(.state(.idle, note: nil))
        #expect(await eventually { model.state == .idle })
        #expect(!model.canHandBack)
        model.stop()
    }

    /// A clock the test moves by hand.
    @MainActor private final class Clock { var date = Date(timeIntervalSince1970: 1_800_000_000) }

    @Test func theBannerKeepsWhatJuneAskedThroughYourFirstTapAndSaysSheCarriesOn() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = BrowserModel(retryDelay: fast, idleLimit: 120, now: { clock.date }) { try maker.make() }
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Solve the check on example.com"))
        #expect(await eventually { model.connected })

        var banner = try #require(model.banner(at: clock.date))
        #expect(banner.kind == .needsYou && banner.note == "Solve the check on example.com" && banner.buttonTitle == "Let June continue")

        // Your tap takes the browser; the server's `yours` has no note. June's words and the button stay.
        model.send(.tap(x: 5, y: 5))
        maker.made[0].push(.state(.yours, note: nil))
        #expect(await eventually { maker.made[0].sent == [.tap(x: 5, y: 5)] })
        banner = try #require(model.banner(at: clock.date))
        #expect(banner.kind == .yours && banner.note == "Solve the check on example.com" && banner.buttonTitle == "Let June continue")
        #expect(banner.idleLine == nil)

        // Left alone, it says so near the end of the idle time.
        clock.date.addTimeInterval(100)
        #expect(model.banner(at: clock.date)?.idleLine == "June takes it back in 20 seconds")

        // Handing back: the line shows at once, before the server answers, and the haptic has something to follow.
        model.send(.handBack)
        #expect(model.handBacks == 1)
        #expect(model.banner(at: clock.date)?.kind == .carryingOn)
        maker.made[0].push(.state(.idle, note: nil))
        #expect(await eventually { model.state == .idle })
        #expect(model.banner(at: clock.date)?.kind == .carryingOn)
        #expect(model.banner(at: clock.date.addingTimeInterval(7)) == nil)

        // She runs into another check: the banner is back, with the new words, even straight after a hand back.
        maker.made[0].push(.state(.needsYou, note: "Another check"))
        #expect(await eventually { model.state == .needsYou })
        banner = try #require(model.banner(at: clock.date))
        #expect(banner.kind == .needsYou && banner.note == "Another check")
        model.stop()
    }

    @Test func aBrowserYouTakeYourselfIsHandedBackWithHandBack() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = BrowserModel(retryDelay: fast, idleLimit: 120, now: { clock.date }) { try maker.make() }
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.connected })
        #expect(model.banner(at: clock.date) == nil)
        model.send(.key(.enter))
        let banner = try #require(model.banner(at: clock.date))
        #expect(banner.kind == .yours && banner.note == nil && banner.buttonTitle == "Hand back")
        // The server gave it back by itself after the idle time.
        maker.made[0].push(.state(.idle, note: nil))
        #expect(await eventually { model.state == .idle })
        #expect(model.banner(at: clock.date) == nil)
        model.stop()
    }

    @Test func theSiteFollowsThePageWhileJuneWaitsForYouOrYouHaveIt() async throws {
        let maker = Maker()
        let model = BrowserModel(retryDelay: fast, idleLimit: 120) { try maker.make() }
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Solve the check",
                                  help: BrowserHelp(reason: .personCheck, site: "shop.example", host: "pay.shop.example")))
        maker.made[0].push(.page(url: "https://pay.shop.example/check?id=7", title: "Check", site: "shop.example", host: "pay.shop.example"))
        #expect(await eventually { model.url != "" && model.connected })
        #expect(model.place == BrowserPlace(site: "shop.example", host: "pay.shop.example"))
        #expect(model.banner(at: .now)?.place == model.place)

        // The page moves on while you have the browser: the place moves with it, and says where you are now, which is
        // not where she asked.
        model.send(.tap(x: 1, y: 1))
        maker.made[0].push(.page(url: "https://login.other.test/", title: "Sign in", site: "other.test", host: "login.other.test"))
        #expect(await eventually { model.url == "https://login.other.test/" })
        #expect(model.place == BrowserPlace(site: "other.test", host: "login.other.test"))
        #expect(model.help?.host == nil || model.help?.host == "pay.shop.example")

        // An older server says neither: the host is read from the address.
        maker.made[0].push(.page(url: "https://shop.example.other.test/login", title: "Sign in"))
        #expect(await eventually { model.url == "https://shop.example.other.test/login" })
        #expect(model.place == BrowserPlace(site: nil, host: "shop.example.other.test"))

        // June has it again: nothing to name.
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.state == .working })
        #expect(model.place == nil)
        model.stop()
    }

    @Test func aWarningComesAndGoesWithTheFieldOnThePage() async throws {
        let maker = Maker()
        let model = BrowserModel(retryDelay: fast, idleLimit: 120) { try maker.make() }
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        let asked = BrowserHelp(reason: .personCheck, site: "shop.example", host: "pay.shop.example")
        maker.made[0].push(.state(.yours, note: nil, help: asked))
        #expect(await eventually { model.connected })
        #expect(model.caution == nil)
        var warned = asked
        warned.warning = .passwordField
        maker.made[0].push(.state(.yours, note: nil, help: warned))
        #expect(await eventually { model.caution != nil })
        #expect(model.caution == "A person check never needs your password.")
        // The field goes, and so does the warning.
        maker.made[0].push(.state(.yours, note: nil, help: asked))
        #expect(await eventually { model.caution == nil })
        model.stop()
    }

    private func connectedToAServerThatTakesAPress(_ maker: Maker, _ clock: Clock,
                                                   keepAlive: Duration = .seconds(60)) async -> BrowserModel {
        let model = BrowserModel(retryDelay: fast, idleLimit: 120, now: { clock.date }, keepAliveEvery: keepAlive) { try maker.make() }
        model.start()
        _ = await eventually { maker.made.count == 1 }
        maker.made[0].push(.state(.needsYou, note: nil, help: BrowserHelp(reason: .personCheck, site: "shop.example")))
        _ = await eventually { model.connected }
        return model
    }

    @Test func aPressGoesOutInOrderAndMovesFasterThanTheServerTakesAreDropped() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock)
        #expect(model.canDrag)

        model.send(.pointer(.down, x: 640, y: 412))
        clock.date.addTimeInterval(0.01)
        model.send(.pointer(.move, x: 650, y: 412))    // 10 ms after: faster than about 30 a second, dropped
        clock.date.addTimeInterval(0.05)
        model.send(.pointer(.move, x: 700, y: 414))    // 60 ms after the down: goes
        clock.date.addTimeInterval(0.01)
        model.send(.pointer(.move, x: 720, y: 414))    // dropped
        model.send(.pointer(.up, x: 905, y: 415))      // a lift is never dropped
        #expect(await eventually { maker.made[0].sent.count == 3 })
        #expect(maker.made[0].sent == [.pointer(.down, x: 640, y: 412), .pointer(.move, x: 700, y: 414),
                                       .pointer(.up, x: 905, y: 415)])
        #expect(model.pointerAt == nil)
        #expect(model.state == .yours)       // a press takes the browser like any input
        model.stop()
    }

    @Test func movesAndLiftsWithoutAPressGoNowhere() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock)
        model.send(.pointer(.move, x: 1, y: 1))
        model.send(.pointer(.up, x: 1, y: 1))
        try? await Task.sleep(for: .milliseconds(100))
        #expect(maker.made[0].sent.isEmpty)
        #expect(model.state == .needsYou)
        model.stop()
    }

    @Test func aPressIsLetGoOfBeforeTheHandBackAndWhenTheViewGoesAway() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock)
        model.send(.pointer(.down, x: 640, y: 412))
        model.send(.handBack)
        #expect(await eventually { maker.made[0].sent.count == 3 })
        #expect(maker.made[0].sent == [.pointer(.down, x: 640, y: 412), .pointer(.up, x: 640, y: 412), .handBack])
        #expect(model.pointerAt == nil)

        model.send(.pointer(.down, x: 10, y: 20))
        #expect(model.pointerAt == CGPoint(x: 10, y: 20))
        model.stop()
        #expect(model.pointerAt == nil)
    }

    @Test func aLiftThatCannotBePlacedStillLetsGoWhereThePressLastWas() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock)
        model.releasePointer()                          // nothing is down: nothing goes
        model.send(.pointer(.down, x: 640, y: 412))
        clock.date.addTimeInterval(0.01)
        model.send(.pointer(.move, x: 650, y: 413))     // dropped as too soon, but it is where the press is now
        model.releasePointer()
        #expect(await eventually { maker.made[0].sent.count == 2 })
        #expect(maker.made[0].sent == [.pointer(.down, x: 640, y: 412), .pointer(.up, x: 650, y: 413)])
        #expect(model.pointerAt == nil)
        model.releasePointer()                          // and once only
        try? await Task.sleep(for: .milliseconds(100))
        #expect(maker.made[0].sent.count == 2)
        model.stop()
    }

    @Test func aPressTheServerHasLetGoOfIsForgottenAndItsLateLiftSendsNothing() async throws {
        // The server ends a request under a held finger (a hand back from another phone or the web client, June using the
        // browser again, the wait ending) and lets go of the press itself. What the finger says after that goes nowhere:
        // an `up` is your input, and it would take the browser back from her for two minutes.
        let check = BrowserHelp(reason: .personCheck, site: "shop.example")
        let later: [(message: BrowserDown, state: BrowserState)] = [
            (.state(.idle, note: nil), .idle),
            (.state(.working, note: nil), .working),
            (.state(.needsYou, note: "Again", help: check), .needsYou),   // she asks again: she used the browser
            (.state(.yours, note: nil), .yours),                          // yours, but no request any more
        ]
        for (message, state) in later {
            let maker = Maker()
            let clock = Clock()
            let model = await connectedToAServerThatTakesAPress(maker, clock)
            model.send(.pointer(.down, x: 640, y: 412))
            #expect(await eventually { maker.made[0].sent.count == 1 })
            maker.made[0].push(message)
            #expect(await eventually { model.pointerAt == nil })
            #expect(model.state == state)
            // The recognizer is turned off and cancelled, and the finger lifts: none of it goes up, or turns the state.
            model.send(.pointer(.move, x: 700, y: 414))
            model.send(.pointer(.up, x: 700, y: 414))
            model.releasePointer()
            try? await Task.sleep(for: .milliseconds(100))
            #expect(maker.made[0].sent == [.pointer(.down, x: 640, y: 412)])
            #expect(model.state == state)
            model.stop()
        }
    }

    @Test func aPressStaysWhileTheServerSaysTheBrowserIsYoursAndTheRequestStands() async throws {
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock)
        model.send(.pointer(.down, x: 640, y: 412))
        // The server's answer to the press: yours, with the request. Messages come in order, so the page after it says
        // the answer has been read.
        maker.made[0].push(.state(.yours, note: nil, help: BrowserHelp(reason: .personCheck, site: "shop.example")))
        maker.made[0].push(.page(url: "https://shop.example/check", title: "Answer read"))
        #expect(await eventually { model.title == "Answer read" })
        #expect(model.pointerAt == CGPoint(x: 640, y: 412))
        model.send(.pointer(.up, x: 700, y: 414))
        #expect(await eventually { maker.made[0].sent.count == 2 })
        #expect(maker.made[0].sent == [.pointer(.down, x: 640, y: 412), .pointer(.up, x: 700, y: 414)])
        model.stop()
    }

    @Test func aPressIsLetGoWhenThePageViewIsRebuiltUnderTheFinger() async throws {
        // A turn of the phone or a bigger text size builds the page view again, and the finger's recognizer goes with the
        // old one without a word. The view lets go of the press as it goes (`releasePointer()`): what the finger says after
        // that goes nowhere, and nothing repeats the press.
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock, keepAlive: .milliseconds(60))
        model.send(.pointer(.down, x: 640, y: 412))
        clock.date.addTimeInterval(0.1)
        model.send(.pointer(.move, x: 700, y: 414))
        model.releasePointer()                                      // the page view goes away
        #expect(await eventually { maker.made[0].sent.count == 3 })
        #expect(maker.made[0].sent == [.pointer(.down, x: 640, y: 412), .pointer(.move, x: 700, y: 414),
                                       .pointer(.up, x: 700, y: 414)])
        #expect(model.pointerAt == nil)
        model.send(.pointer(.move, x: 710, y: 414))                 // a late move or lift from the old recognizer
        model.send(.pointer(.up, x: 710, y: 414))
        try? await Task.sleep(for: .milliseconds(250))              // several turns of the keep-alive, if it were alive
        #expect(maker.made[0].sent.count == 3)
        model.stop()
    }

    @Test func aPressTheFingerHasNotMovedForAMinuteIsLetGo() async throws {
        // The keep-alive says "still here" every few seconds. It must not go on for ever: a finger that has not moved for a
        // minute is let go of, so a press whose end never came can't be held for as long as the view is open.
        let maker = Maker()
        let clock = Clock()
        let model = await connectedToAServerThatTakesAPress(maker, clock, keepAlive: .milliseconds(60))
        model.send(.pointer(.down, x: 640, y: 412))
        clock.date.addTimeInterval(40)
        model.send(.pointer(.move, x: 700, y: 414))                 // the finger moves: a minute counts from here
        clock.date.addTimeInterval(40)                              // 40 s since it moved: still held
        #expect(await eventually { maker.made[0].sent.count >= 3 })
        #expect(maker.made[0].sent[2] == .pointer(.move, x: 700, y: 414))
        #expect(model.pointerAt == CGPoint(x: 700, y: 414))
        clock.date.addTimeInterval(30)                              // 70 s since it moved: let go where it is
        #expect(await eventually { maker.made[0].sent.last == .pointer(.up, x: 700, y: 414) })
        #expect(maker.made[0].sent.first == .pointer(.down, x: 640, y: 412))
        #expect(model.pointerAt == nil)
        let after = maker.made[0].sent.count
        try? await Task.sleep(for: .milliseconds(250))
        #expect(maker.made[0].sent.count == after)                  // and nothing repeats it
        model.stop()
    }

    @Test func aPressHeldStillSaysSoBeforeTheServerLetsGo() async throws {
        let maker = Maker()
        let clock = Clock()
        // The server lets go after ten seconds of nothing, so a press held still repeats where it is (here, quickly).
        let model = await connectedToAServerThatTakesAPress(maker, clock, keepAlive: .milliseconds(60))
        model.send(.pointer(.down, x: 640, y: 412))
        clock.date.addTimeInterval(1)
        #expect(await eventually { maker.made[0].sent.count >= 2 })
        #expect(maker.made[0].sent[1] == .pointer(.move, x: 640, y: 412))
        model.send(.pointer(.up, x: 640, y: 412))
        let after = maker.made[0].sent.count
        try? await Task.sleep(for: .milliseconds(200))
        #expect(maker.made[0].sent.count <= after + 1)   // nothing more once it is let go (one may already have been on its way)
        model.stop()
    }

    @Test func anOlderServerGetsNoPressAndALongPressStaysATap() async throws {
        let maker = Maker()
        let model = BrowserModel(retryDelay: fast, idleLimit: 120) { try maker.make() }
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Enter the code"))     // no help: an older server
        #expect(await eventually { model.connected })
        #expect(!model.canDrag)
        model.stop()
    }

    @Test func theBannerStaysWhileTheConnectionComesBack() async throws {
        let maker = Maker()
        let model = BrowserModel(retryDelay: fast, idleLimit: 120) { try maker.make() }
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Enter the code"))
        #expect(await eventually { model.connected })
        maker.made[0].end(with: URLError(.networkConnectionLost))
        #expect(await eventually { !model.connected })
        // Nothing jumps while the socket is down, and the button can't be used.
        #expect(model.banner(at: .now)?.note == "Enter the code")
        #expect(!model.canHandBack)
        #expect(model.stateLine == "Reconnecting")
        model.stop()
    }

    @Test func readsPageFramesAndState() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.page(url: "https://example.com", title: "Example"))
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.title == "Example" && model.state == .working })
        #expect(model.url == "https://example.com")
        #expect(model.stateLine == "June is browsing")
        model.stop()
    }

    @Test func reconnectsWhenTheSocketDrops() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.connected })
        maker.made[0].end(with: URLError(.networkConnectionLost))
        #expect(await eventually { maker.made.count == 2 })
        #expect(!model.failed)
        // Sending waits for the new connection to say something.
        model.send(.tap(x: 1, y: 1))
        #expect(maker.made[1].sent.isEmpty)
        maker.made[1].push(.state(.idle, note: nil))
        #expect(await eventually { model.connected })
        model.send(.tap(x: 1, y: 1))
        #expect(await eventually { maker.made[1].sent == [.tap(x: 1, y: 1)] })
        #expect(maker.made[0].sent.isEmpty)
        model.stop()
    }

    @Test func givesUpAfterAFewTries() async {
        let maker = Maker()
        maker.failOnOpen = URLError(.cannotConnectToHost)
        let model = model(maker)
        model.start()
        #expect(await eventually { model.failed })
        #expect(maker.made.count == 4)
        #expect(model.failure == "Could not connect.")
        model.retry()
        #expect(!model.failed)
        #expect(await eventually { model.failed })
        #expect(maker.made.count == 8)
    }

    @Test func doesNotRetryWhenRefused() async {
        let maker = Maker()
        maker.failOnOpen = BrowserError.refused
        let model = model(maker)
        model.start()
        #expect(await eventually { model.failed })
        #expect(maker.made.count == 1)
        #expect(model.failure == "Pair this phone in Settings.")
    }

    @Test func doesNotRetryWhenThePhoneIsNotPaired() async {
        let maker = Maker()
        maker.failWith = JuneAPIError.notPaired
        let model = model(maker)
        model.start()
        #expect(await eventually { model.failed })
        #expect(model.failure == "Pair this phone in Settings.")
    }

    @Test func stopClosesTheConnectionAndStaysStopped() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.yours, note: nil))
        #expect(await eventually { model.connected })
        model.stop()
        #expect(maker.made[0].closed)
        #expect(!model.connected)
        model.send(.tap(x: 1, y: 1))
        try? await Task.sleep(for: .milliseconds(100))
        #expect(maker.made.count == 1)              // no reconnect after stop
        #expect(maker.made[0].sent.isEmpty)
        #expect(!model.failed)
    }

    @Test func startingAgainRightAfterStoppingRunsOneConnection() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        model.stop()
        model.start()
        #expect(await eventually { maker.made.count == 2 })
        try? await Task.sleep(for: .milliseconds(100))
        #expect(maker.made.count == 2)
        #expect(!maker.made[1].closed)              // the old loop left the new connection alone
        maker.made[1].push(.state(.idle, note: nil))
        #expect(await eventually { model.connected })
        model.stop()
    }
}

// MARK: The connection

private final class BrowserStatusProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url,
              url.path.hasSuffix("/v1/browser"),
              request.value(forHTTPHeaderField: "Authorization") == "Bearer sample",
              let pathStatus = url.pathComponents.dropFirst().first,
              let status = Int(pathStatus),
              let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)
        else {
            client?.urlProtocol(self, didFailWithError: URLError(.badURL))
            return
        }
        let body = url.path.contains("/proxy/")
            ? "Access denied"
            : #"{"error":{"code":"unauthorized","message":"Missing or unknown device token"}}"#
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

struct BrowserHandshakeTests {
    @Test func opensTheLiveSocketWithTheDeviceToken() throws {
        let base = try #require(URL(string: "https://june.example.com/v1"))
        let connection = BrowserConnection(apiBase: base, token: "device-token")
        #expect(connection.request.url?.absoluteString == "wss://june.example.com/v1/browser/live")
        #expect(connection.request.value(forHTTPHeaderField: "Authorization") == "Bearer device-token")
        connection.close()
        let plain = BrowserConnection(apiBase: try #require(URL(string: "http://home.example.com:8787/v1")), token: "t")
        #expect(plain.request.url?.absoluteString == "ws://home.example.com:8787/v1/browser/live")
        plain.close()
    }

    @Test func theAPIHandsOutAConnectionOnlyWhenPaired() throws {
        let paired = try HTTPJuneAPI(serverAddress: "https://june.example.com", token: "t")
        #expect(try paired.browserLive() is BrowserConnection)
        let unpaired = try HTTPJuneAPI(serverAddress: "https://june.example.com", token: nil)
        #expect(throws: JuneAPIError.self) { try unpaired.browserLive() }
    }

    @Test func upgradeFailureIsNotProofOfRevocation() {
        #expect(BrowserConnection.needsAuthorizationCheck(closeCode: .invalid, status: 403, errorCode: nil))
        #expect(BrowserConnection.needsAuthorizationCheck(closeCode: .invalid, status: nil, errorCode: .badServerResponse))
        #expect(BrowserConnection.needsAuthorizationCheck(closeCode: .policyViolation, status: nil, errorCode: nil))
        #expect(!BrowserConnection.needsAuthorizationCheck(closeCode: .goingAway, status: nil, errorCode: .networkConnectionLost))
    }

    @Test(arguments: ["403", "404", "401/proxy", "401"])
    func onlyJuneUnauthorizedConfirmsRevocation(path: String) async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [BrowserStatusProtocol.self]
        let api = try HTTPJuneAPI(serverAddress: "https://june.example.com/\(path)", token: "sample",
                                  session: URLSession(configuration: config))
        #expect(await api.browserUnauthorized() == (path == "401"))
    }
}

// MARK: Opening it

@MainActor
struct BrowserRoutingTests {
    private func store(wide: Bool = false) -> AppStore {
        let app = AppStore()
        app.isWide = wide
        return app
    }

    @Test func aTodayCardLinkOpensIt() {
        let app = store()
        app.perform(Action(id: "a1", label: "Take a look", kind: .link, target: "june://browser"))
        #expect(app.browserRoute)
        #expect(app.detail == .browser)
    }

    @Test func theNotificationFromTheServerOpensItWithOneTap() throws {
        let app = store()
        app.showSettings = true
        app.proposalRoute = "prop_waiting"
        // What `server/docs/notifications.md` says is sent when the browser asks for help.
        let payload = try #require(PushPayload(userInfo: ["aps": ["category": "june.needs_you"],
                                                          "june": ["card_id": "card_browser", "link": "june://browser"]]))
        app.open(notification: payload)
        #expect(app.browserRoute)
        #expect(!app.showSettings)
        #expect(app.proposalRoute == nil)
    }

    @Test func theAppLinkOpensItAndClosesSettings() {
        let app = store()
        app.showSettings = true
        app.open(URL(string: "june://browser")!)
        #expect(app.browserRoute)
        #expect(!app.showSettings)
        #expect(app.pairingLink == nil)
    }

    @Test func settingsOpensItAndTheNewestPickWinsOnTheSpread() {
        let app = store(wide: true)
        app.moneyRoute = true
        app.showSettings = true
        app.openBrowser()
        #expect(app.detail == .browser)
        #expect(!app.moneyRoute)
        #expect(!app.showSettings)
        app.closeDetail()
        #expect(!app.browserRoute)
    }

    @Test func aNewConnectionClosesIt() {
        let app = store()
        let originalAddress = app.serverURL
        defer { app.serverURL = originalAddress }
        app.openBrowser()
        app.serverURL = "https://browser-reset.example"
        app.applyServerAddress()
        #expect(!app.browserRoute)
    }

    @Test func openingFromSettingsAppliesTheEditedServerBeforeRouting() {
        let app = store()
        let originalAddress = app.serverURL
        defer { app.serverURL = originalAddress }
        app.showSettings = true
        app.serverURL = "https://browser-settings.example"
        app.openBrowser()
        #expect(app.activeServer == "https://browser-settings.example")
        #expect(!app.showSettings)
        #expect(app.browserRoute)
    }
}
