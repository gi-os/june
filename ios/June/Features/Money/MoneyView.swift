import SwiftUI
import Charts

/// Accounts, a 30-day balance chart and recent transactions. Read-only.
struct MoneyView: View {
    @Environment(MoneyStore.self) private var money
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail

    private var last30: [BalancePoint] { Array(money.series.suffix(30)) }

    private var groups: [(date: String, items: [Transaction])] {
        let sorted = money.recent.sorted { $0.date > $1.date }
        var out: [(String, [Transaction])] = []
        for tx in sorted {
            if let i = out.firstIndex(where: { $0.0 == tx.date }) { out[i].1.append(tx) } else { out.append((tx.date, [tx])) }
        }
        return out
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    if money.money == nil, money.isLoading {
                        ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
                    } else if money.money == nil {
                        VStack(spacing: 12) {
                            Text(money.errorMessage ?? "Could not load your money.")
                                .font(.subheadline).foregroundStyle(Color.ink2).multilineTextAlignment(.center)
                            Button("Try again") { Task { await money.load() } }
                                .buttonStyle(PillButtonStyle(height: 44))
                        }
                        .frame(maxWidth: .infinity).padding(.top, 40)
                    } else {
                        accounts
                        if last30.count > 1 { chart }
                        transactions
                    }
                    Text("Read-only. June never moves money on its own.")
                        .font(.footnote).foregroundStyle(Color.ink2)
                        .frame(maxWidth: .infinity, alignment: .center)
                        .padding(.top, 4)
                }
                .padding(20)
            }
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle("Money")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) { Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } }.frame(minHeight: 44) }
            }
            .task { await money.load() }
            .refreshable { await money.load() }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
    }

    private var accounts: some View {
        VStack(spacing: 10) {
            ForEach(money.accounts) { account in
                PaperCard(radius: 16) {
                    HStack(alignment: .firstTextBaseline) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(account.name).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                            Text("As of \(DayKey.short(String(account.asOf.prefix(10))))")
                                .font(.caption).foregroundStyle(Color.ink2)
                        }
                        Spacer()
                        Text(account.balance.formatted).serif(22, relativeTo: .title3).foregroundStyle(Color.ink)
                    }
                    .padding(14)
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    private var chart: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Last 30 days").font(.footnote.weight(.semibold)).foregroundStyle(Color.ink2)
            let pts: [(Date, Double)] = last30.compactMap { p in
                guard let d = DayKey.date(p.date), let v = p.value else { return nil }
                return (d, NSDecimalNumber(decimal: v).doubleValue)
            }
            Chart {
                ForEach(Array(pts.enumerated()), id: \.offset) { _, p in
                    LineMark(x: .value("Date", p.0), y: .value("Balance", p.1))
                        .interpolationMethod(.monotone).foregroundStyle(Color.sageDeep)
                }
            }
            .chartYScale(domain: .automatic(includesZero: false))
            .chartXAxis { AxisMarks(values: .automatic(desiredCount: 4)) { _ in
                AxisValueLabel(format: .dateTime.month(.abbreviated).day())
            } }
            .frame(height: 180)
            .accessibilityElement()
            .accessibilityLabel(Sparkline.summary(last30))
        }
    }

    private var transactions: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Recent").font(.footnote.weight(.semibold)).foregroundStyle(Color.ink2)
            ForEach(groups, id: \.date) { group in
                VStack(alignment: .leading, spacing: 8) {
                    Text(DayKey.long(group.date)).font(.caption).foregroundStyle(Color.ink2)
                    ForEach(group.items) { TransactionRow(transaction: $0).frame(minHeight: 36) }
                    Divider()
                }
            }
        }
    }
}
