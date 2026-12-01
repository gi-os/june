import Foundation
import Observation

/// The read-only money view.
@MainActor
@Observable
final class MoneyStore {
    private(set) var money: MoneyResponse?
    private(set) var isLoading = false
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() { money = nil; errorMessage = nil }

    var accounts: [Account] { money?.accounts ?? [] }
    var series: [BalancePoint] { money?.series ?? [] }
    var recent: [Transaction] { money?.recent ?? [] }

    func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            guard let api = app.api else { throw JuneAPIError.notConfigured }
            money = try await api.money()
            errorMessage = nil
        } catch {
            if !(error is CancellationError) { errorMessage = error.localizedDescription }
        }
    }
}
