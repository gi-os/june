import SwiftUI
import CoreImage
import CoreImage.CIFilterBuiltins
import Charts

/// A QR code or Code 128 barcode drawn with CoreImage.
enum CodeImage {
    static func make(_ payload: String, kind: CardView.Ticket.CodeKind) -> UIImage? {
        let output: CIImage?
        switch kind {
        case .qr:
            let filter = CIFilter.qrCodeGenerator()
            filter.message = Data(payload.utf8)
            filter.correctionLevel = "M"
            output = filter.outputImage
        case .barcode:
            let filter = CIFilter.code128BarcodeGenerator()
            filter.message = Data(payload.utf8)
            filter.quietSpace = 4
            output = filter.outputImage
        }
        guard let image = output else { return nil }
        let scaled = image.transformed(by: CGAffineTransform(scaleX: 8, y: 8))
        guard let cg = CIContext().createCGImage(scaled, from: scaled.extent) else { return nil }
        return UIImage(cgImage: cg)
    }
}

/// A small balance line without axes.
struct Sparkline: View {
    let series: [BalancePoint]

    private var points: [(Date, Double)] {
        series.compactMap { p in
            guard let d = DayKey.date(p.date), let v = p.value else { return nil }
            return (d, NSDecimalNumber(decimal: v).doubleValue)
        }
    }

    var body: some View {
        let pts = points
        Chart {
            ForEach(Array(pts.enumerated()), id: \.offset) { _, p in
                LineMark(x: .value("Date", p.0), y: .value("Balance", p.1))
                    .interpolationMethod(.monotone)
                    .foregroundStyle(Color.sageDeep)
                AreaMark(x: .value("Date", p.0), yStart: .value("Low", pts.map(\.1).min() ?? 0), yEnd: .value("Balance", p.1))
                    .interpolationMethod(.monotone)
                    .foregroundStyle(Color.sage.opacity(0.25))
            }
        }
        .chartXAxis(.hidden)
        .chartYAxis(.hidden)
        .chartYScale(domain: .automatic(includesZero: false))
        .accessibilityElement()
        .accessibilityLabel(Self.summary(series))
    }

    static func summary(_ series: [BalancePoint]) -> String {
        guard let first = series.first, let last = series.last, let a = first.value, let b = last.value else {
            return "Balance chart"
        }
        let up = b >= a
        return "Balance chart. \(up ? "Up" : "Down") from \(Money(amount: first.balance).formatted) on \(DayKey.short(first.date)) to \(Money(amount: last.balance).formatted) on \(DayKey.short(last.date))."
    }
}

/// One transaction line, used by the money card and the money view.
struct TransactionRow: View {
    let transaction: Transaction

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(transaction.name).font(.subheadline).foregroundStyle(Color.ink)
                if let category = transaction.category {
                    Text(category).font(.caption).foregroundStyle(Color.ink2)
                }
            }
            Spacer(minLength: 8)
            Text(transaction.amount.formatted)
                .font(.subheadline.monospacedDigit())
                .foregroundStyle(transaction.amount.decimal.map { $0 > 0 } ?? false ? Color.sageText : Color.ink)
        }
        .accessibilityElement(children: .combine)
    }
}
