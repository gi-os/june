import SwiftUI

/// Rounded blob built from CSS-style elliptical corner radii (fractions of width/height).
struct BlobRadii: Equatable, Sendable {
    var h: [Double]   // top-left, top-right, bottom-right, bottom-left (of width)
    var v: [Double]   // same order (of height)

    static let rest = BlobRadii(h: [0.56, 0.44, 0.52, 0.48], v: [0.60, 0.55, 0.45, 0.40])
    static let wide = BlobRadii(h: [0.48, 0.52, 0.58, 0.42], v: [0.52, 0.60, 0.40, 0.48])
    static let tall = BlobRadii(h: [0.60, 0.40, 0.46, 0.54], v: [0.56, 0.46, 0.54, 0.44])

    func mixed(with other: BlobRadii, _ t: Double) -> BlobRadii {
        BlobRadii(h: zip(h, other.h).map { $0 + ($1 - $0) * t },
                  v: zip(v, other.v).map { $0 + ($1 - $0) * t })
    }
}

struct BlobShape: Shape {
    var radii: BlobRadii = .rest

    func path(in rect: CGRect) -> Path {
        let w = rect.width, h = rect.height
        let k = 0.5523
        let tl = CGSize(width: radii.h[0] * w, height: radii.v[0] * h)
        let tr = CGSize(width: radii.h[1] * w, height: radii.v[1] * h)
        let br = CGSize(width: radii.h[2] * w, height: radii.v[2] * h)
        let bl = CGSize(width: radii.h[3] * w, height: radii.v[3] * h)
        var p = Path()
        p.move(to: CGPoint(x: rect.minX + tl.width, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX - tr.width, y: rect.minY))
        p.addCurve(to: CGPoint(x: rect.maxX, y: rect.minY + tr.height),
                   control1: CGPoint(x: rect.maxX - tr.width * (1 - k), y: rect.minY),
                   control2: CGPoint(x: rect.maxX, y: rect.minY + tr.height * (1 - k)))
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - br.height))
        p.addCurve(to: CGPoint(x: rect.maxX - br.width, y: rect.maxY),
                   control1: CGPoint(x: rect.maxX, y: rect.maxY - br.height * (1 - k)),
                   control2: CGPoint(x: rect.maxX - br.width * (1 - k), y: rect.maxY))
        p.addLine(to: CGPoint(x: rect.minX + bl.width, y: rect.maxY))
        p.addCurve(to: CGPoint(x: rect.minX, y: rect.maxY - bl.height),
                   control1: CGPoint(x: rect.minX + bl.width * (1 - k), y: rect.maxY),
                   control2: CGPoint(x: rect.minX, y: rect.maxY - bl.height * (1 - k)))
        p.addLine(to: CGPoint(x: rect.minX, y: rect.minY + tl.height))
        p.addCurve(to: CGPoint(x: rect.minX + tl.width, y: rect.minY),
                   control1: CGPoint(x: rect.minX, y: rect.minY + tl.height * (1 - k)),
                   control2: CGPoint(x: rect.minX + tl.width * (1 - k), y: rect.minY))
        p.closeSubpath()
        return p
    }
}

/// Matte clay pebble: radial light at top left, inner shadow bottom right, soft drop shadow.
struct PebbleView: View {
    var pebble: Pebble = .clay
    var width: CGFloat = 40
    var height: CGFloat? = nil
    var radii: BlobRadii = .rest
    var dropShadow: Bool = true

    var body: some View {
        let h = height ?? width * 0.88
        let s = min(width, h)
        let shape = BlobShape(radii: radii)
        shape
            .fill(RadialGradient(stops: pebble.stops, center: UnitPoint(x: 0.34, y: 0.28),
                                 startRadius: 0, endRadius: max(width, h) * 0.78))
            .overlay {
                shape.stroke(pebble.shadowTint.opacity(0.34), lineWidth: s * 0.32)
                    .blur(radius: s * 0.13)
                    .offset(x: -s * 0.09, y: -s * 0.11)
                    .mask(shape)
            }
            .overlay {
                shape.stroke(Color(hex: 0xFFECDE).opacity(0.55), lineWidth: s * 0.2)
                    .blur(radius: s * 0.09)
                    .offset(x: s * 0.06, y: s * 0.06)
                    .mask(shape)
            }
            .frame(width: width, height: h)
            .shadow(color: dropShadow ? pebble.shadowTint.opacity(0.3) : .clear, radius: s * 0.22, x: 0, y: s * 0.14)
            .accessibilityHidden(true)
    }
}

/// A pebble that slowly changes shape. Static when Reduce Motion is on.
struct BreathingPebble: View {
    var pebble: Pebble = .clay
    var width: CGFloat = 170
    var height: CGFloat = 150
    var active: Bool = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if active && !reduceMotion {
            TimelineView(.animation) { context in
                let t = context.date.timeIntervalSinceReferenceDate
                let phase = (t / 2.6).truncatingRemainder(dividingBy: 1)
                let (radii, scale) = Self.frame(at: phase)
                PebbleView(pebble: pebble, width: width, height: height, radii: radii)
                    .scaleEffect(scale)
            }
        } else {
            PebbleView(pebble: pebble, width: width, height: height)
        }
    }

    // Keyframes from the mockup: rest, wide (1.05), tall (0.97), rest.
    private static func frame(at p: Double) -> (BlobRadii, CGFloat) {
        let keys: [(BlobRadii, Double)] = [(.rest, 1), (.wide, 1.05), (.tall, 0.97), (.rest, 1)]
        let pos = p * 3
        let i = min(Int(pos), 2)
        let f = pos - Double(i)
        let e = (1 - cos(f * .pi)) / 2   // ease in-out
        return (keys[i].0.mixed(with: keys[i + 1].0, e), keys[i].1 + (keys[i + 1].1 - keys[i].1) * e)
    }
}

/// Small round-ish clay button (send, search).
struct PebbleButton: View {
    let systemName: String
    let label: String
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            ZStack {
                PebbleView(pebble: .clay, width: 40, height: 40, dropShadow: false)
                Image(systemName: systemName)
                    .font(.system(size: 16, weight: .bold))
                    .foregroundStyle(Color.card)
            }
            .frame(width: 44, height: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }
}
