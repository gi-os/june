import UserNotifications

/// Fills in a private notification's words (contract 0.10, Private notifications). The push says only "June has
/// something for you"; this asks the home server for the title and body. If it can't in time, the plain alert stays.
final class NotificationService: UNNotificationServiceExtension, @unchecked Sendable {
    /// What has to be shared between `didReceive`, the task it starts and the timeout. Handed to the system once.
    private final class Pending: @unchecked Sendable {
        private let lock = NSLock()
        private var handler: ((UNNotificationContent) -> Void)?
        let content: UNMutableNotificationContent
        var task: Task<Void, Never>?

        init(content: UNMutableNotificationContent, handler: @escaping (UNNotificationContent) -> Void) {
            self.content = content; self.handler = handler
        }

        /// Gives the system the content, the first time only.
        func deliver() {
            lock.lock()
            let send = handler
            handler = nil
            lock.unlock()
            send?(content)
        }
    }

    private let lock = NSLock()
    private var pending: Pending?

    override func didReceive(_ request: UNNotificationRequest, withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        let content = (request.content.mutableCopy() as? UNMutableNotificationContent) ?? UNMutableNotificationContent()
        let work = Pending(content: content, handler: contentHandler)
        lock.lock(); pending = work; lock.unlock()
        guard let id = PrivatePush.notificationID(in: request.content.userInfo) else {
            work.deliver()      // a plain push: nothing to fetch
            return
        }
        work.task = Task {
            if let fetched = try? await PrivatePush.fetch(id: id, connection: KeychainSharedConnectionStore().load()) {
                PrivatePush.apply(fetched, to: work.content)
            }
            work.deliver()
        }
    }

    /// Out of time: show what there is (the plain alert, not marked as fetched).
    override func serviceExtensionTimeWillExpire() {
        lock.lock(); let work = pending; lock.unlock()
        work?.task?.cancel()
        work?.deliver()
    }
}
