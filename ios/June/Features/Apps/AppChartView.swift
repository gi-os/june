import SwiftUI
import Charts
import Accessibility

/// How a chart's numbers read: "$412", "1.2K", "35%".
enum AppUnit {
    private static let prefixes: Set<String> = ["$", "€", "£", "¥"]

    static func format(_ value: Double, unit: String?, compact: Bool = true) -> String {
        let number = compact
            ? value.formatted(.number.locale(Locale(identifier: "en_US")).notation(.compactName).precision(.fractionLength(0...1)))
            : value.formatted(.number.locale(Locale(identifier: "en_US")).precision(.fractionLength(0...2)))
        guard let unit, !unit.isEmpty else { return number }
        if prefixes.contains(unit) { return unit + number }
        return unit == "%" ? number + unit : number + " " + unit
    }
}

/// A bar or line chart of a few labeled points, with an audio graph for VoiceOver.
struct AppChartView: View {
    let kind: Block.ChartKind
    let points: [Block.Point]
    let unit: String?

    /// Two points with the same label would share one bar, so repeats get invisible marks that keep them apart.
    private var labels: [String] {
        var seen: [String: Int] = [:]
        return points.map { point in
            let n = seen[point.label, default: 0]
            seen[point.label] = n + 1
            return point.label + String(repeating: "\u{200B}", count: n)
        }
    }

    /// Every label when there are few; about six when there are many, so they don't run together.
    private var shownLabels: [String] {
        let all = labels
        let step = max(1, Int((Double(all.count) / 6).rounded(.up)))
        return all.enumerated().filter { $0.offset % step == 0 }.map(\.element)
    }

    var body: some View {
        if points.isEmpty {
            EmptyView()
        } else {
            PaperCard(radius: 16) {
                chart
                    .padding(14)
                    .frame(maxWidth: .infinity)
            }
        }
    }

    private var chart: some View {
        let labels = labels
        return Chart(Array(points.enumerated()), id: \.offset) { index, point in
            if kind == .line {
                LineMark(x: .value("Label", labels[index]), y: .value("Value", point.value))
                    .interpolationMethod(.monotone)
                    .lineStyle(StrokeStyle(lineWidth: 2.5, lineCap: .round, lineJoin: .round))
                    .foregroundStyle(Tone.neutral.fill)
                PointMark(x: .value("Label", labels[index]), y: .value("Value", point.value))
                    .symbolSize(points.count > 14 ? 0 : 36)
                    .foregroundStyle(Tone.neutral.fill)
            } else {
                BarMark(x: .value("Label", labels[index]), y: .value("Value", point.value))
                    .cornerRadius(4)
                    .foregroundStyle(Tone.neutral.fill)
            }
        }
        .chartXAxis {
            AxisMarks(values: shownLabels) { value in
                AxisValueLabel {
                    if let text = value.as(String.self) {
                        Text(text.replacingOccurrences(of: "\u{200B}", with: "")).font(.caption2).foregroundStyle(Color.ink2)
                    }
                }
            }
        }
        .chartYAxis {
            AxisMarks(position: .leading) { value in
                AxisGridLine().foregroundStyle(Color.line)
                AxisValueLabel {
                    if let number = value.as(Double.self) {
                        Text(AppUnit.format(number, unit: unit)).font(.caption2).foregroundStyle(Color.ink2)
                    }
                }
            }
        }
        .frame(height: 190)
        .accessibilityChartDescriptor(AppChartDescriptor(kind: kind, points: points, unit: unit))
        .accessibilityIdentifier("app-chart")
    }
}

/// The audio graph and the spoken summary of a chart.
struct AppChartDescriptor: AXChartDescriptorRepresentable {
    let kind: Block.ChartKind
    let points: [Block.Point]
    let unit: String?

    /// "Bar chart, 4 values, from $38 to $412".
    var summary: String {
        let values = points.map(\.value)
        let name = kind == .line ? "Line chart" : "Bar chart"
        guard let low = values.min(), let high = values.max() else { return name }
        return "\(name), \(points.count) value\(points.count == 1 ? "" : "s"), from "
            + "\(AppUnit.format(low, unit: unit, compact: false)) to \(AppUnit.format(high, unit: unit, compact: false))"
    }

    /// The axes and the one series, from the current points.
    private func parts() -> (x: AXCategoricalDataAxisDescriptor, y: AXNumericDataAxisDescriptor, series: AXDataSeriesDescriptor) {
        // The audio graph needs distinct category names.
        var seen: [String: Int] = [:]
        let names = points.map { point -> String in
            let n = seen[point.label, default: 0]
            seen[point.label] = n + 1
            return n == 0 ? point.label : "\(point.label) (\(n + 1))"
        }
        let values = points.map(\.value)
        let low = min(0, values.min() ?? 0)
        let high = max(values.max() ?? 1, low + 1)
        let x = AXCategoricalDataAxisDescriptor(title: "Label", categoryOrder: names)
        let y = AXNumericDataAxisDescriptor(title: unit.map { $0.isEmpty ? "Value" : "Value in \($0)" } ?? "Value",
                                            range: low...high, gridlinePositions: []) { AppUnit.format($0, unit: unit, compact: false) }
        let series = AXDataSeriesDescriptor(name: "", isContinuous: kind == .line,
                                            dataPoints: zip(names, values).map { AXDataPoint(x: $0, y: $1) })
        return (x, y, series)
    }

    func makeChartDescriptor() -> AXChartDescriptor {
        let p = parts()
        return AXChartDescriptor(title: "Chart", summary: summary, xAxis: p.x, yAxis: p.y, additionalAxes: [], series: [p.series])
    }

    /// The chart changed in place (an action moved a number): the audio graph follows, not just the summary.
    func updateChartDescriptor(_ descriptor: AXChartDescriptor) {
        let p = parts()
        descriptor.summary = summary
        descriptor.xAxis = p.x
        descriptor.yAxis = p.y
        descriptor.series = [p.series]
    }
}
