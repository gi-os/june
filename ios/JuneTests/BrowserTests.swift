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
