import DuckyCore
import Foundation
import UserNotifications

/// Opens the Mac's sealed message with this phone's push key and shows which agent and why.
/// Anything it can't open, or one sealed too long ago, shows without actions, so a push is
/// never lost but a relay can't aim a reply. The sealed message stays in the notification:
/// Ducky opens it again when the owner taps or replies (PushDelegate).
final class NotificationService: UNNotificationServiceExtension {
    override func didReceive(_ request: UNNotificationRequest, withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        guard let content = request.content.mutableCopy() as? UNMutableNotificationContent else { contentHandler(request.content); return }
        let key = PushKeyStore().load()
        guard let push = PushContent.trusted(content.userInfo, key: key, now: Date()) else {
            PushContent.distrust(content, kind: PushContent.sealed(content.userInfo, key: key)?.kind)
            contentHandler(content)
            return
        }
        push.apply(to: content)
        guard !push.answers.isEmpty else { contentHandler(content); return }
        // The answer buttons need their category registered before iOS shows the notification;
        // if that didn't take, Reply alone is better than no actions.
        Task {
            if !(await PushCategories.install(adding: PushCategories.choices(push.answers))) {
                content.categoryIdentifier = PushContent.replyCategory
            }
            contentHandler(content)
        }
    }
}
