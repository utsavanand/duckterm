import DuckyCore
import UserNotifications

/// Opens the Mac's sealed message with this phone's push key and shows which agent and why.
/// Anything it can't open keeps the relay's fixed words, so a push is never lost.
final class NotificationService: UNNotificationServiceExtension {
    override func didReceive(_ request: UNNotificationRequest, withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        guard let content = request.content.mutableCopy() as? UNMutableNotificationContent else { contentHandler(request.content); return }
        if let sealed = content.userInfo["sealed"] as? String, let key = PushKeyStore().load(),
           let push = try? PushContent.open(sealed, key: key) {
            push.apply(to: content)
        }
        content.userInfo["sealed"] = nil
        contentHandler(content)
    }
}
