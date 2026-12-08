import UserNotifications
import XCTest
@testable import DuckyCore

/// The same bytes duckterm/mobile/sealed.py makes (tests/unit/test_push_seal.py); change both or neither.
private let key = Data(0..<32)
private let nonce = Data(100..<116)
private let plaintext = Data(#"{"kind":"attention","name":"main-qa-2","reason":"Asked: Run the full journey again on build 12, or only the chat tests?"}"#.utf8)
private let vector = "AWRlZmdoaWprbG1ub3BxcnM3vrmk0XCGb4CCD5Pm66b3P62PfsPGJJOMIZbquiKKu33kjRKn8mtW2iQJbBnF"
    + "IRCb6w5vKXPmwr9s4IEIKfCwlJDdX7MQs_0rleym4JkplDfg0MecM3sd7OFqNjhBBx4nWjxeLup_pCPV6ZrK"
    + "7ll8tt14F7U8fZXPTTJC441tIsd1x01t7RlOfxzQCCKKsVH83ZKFGynqOnc"

@MainActor
final class PushSealTests: XCTestCase {
    func testTheMacsSealedBytesOpenHereAndSealTheSameWay() throws {
        XCTAssertEqual(PushSeal.seal(plaintext, key: key, nonce: nonce), vector)
        XCTAssertEqual(try PushSeal.unseal(vector, key: key), plaintext)
        XCTAssertEqual(PushSeal.thread("5bf30df4142c40f1b72873a988c28260", key: key, day: "2026-11-29"), "895259a0fd55507a")
        XCTAssertEqual(PushSeal.thread("5bf30df4142c40f1b72873a988c28260", key: key, day: "2026-11-30"), "e422ba83c3435710")
        XCTAssertEqual(PushSeal.encode(key), "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    }

    func testAChangedByteOrAnotherKeyOpensNothing() {
        var raw = PushSeal.decode(vector)!
        for index in [0, 5, 40, raw.count - 1] {
            raw[index] ^= 1
            XCTAssertThrowsError(try PushSeal.unseal(PushSeal.encode(raw), key: key), "byte \(index)")
            raw[index] ^= 1
        }
        XCTAssertThrowsError(try PushSeal.unseal(vector, key: Data(count: 32)))
        XCTAssertThrowsError(try PushSeal.unseal("short", key: key))
    }

    private let sealedAt: Int64 = 1_795_982_400
    private func sealed(session: String = "agent", reply: Bool = false, at: Int64? = nil) -> String {
        PushSeal.seal(Data(#"{"kind":"attention","session":"\#(session)","name":"release-dev","reason":"Wants to run: git push origin main\nApprove on your Mac","reply":\#(reply),"at":\#(at ?? sealedAt)}"#.utf8),
                      key: key, nonce: nonce)
    }
    private var arrived: Date { Date(timeIntervalSince1970: TimeInterval(sealedAt) + 5) }

    func testTheAgentsNameAndReasonReplaceTheFixedWords() throws {
        let content = UNMutableNotificationContent()
        content.title = "Ducky"; content.body = "An agent needs you"
        let push = try XCTUnwrap(PushContent.trusted(["sealed": sealed()], key: key, now: arrived))
        push.apply(to: content)
        XCTAssertEqual(content.title, "release-dev")
        XCTAssertEqual(content.body, "Wants to run: git push origin main\nApprove on your Mac")
        XCTAssertEqual(content.threadIdentifier, "agent")
        // A permission wait is answered on the Mac: Open only, no Reply.
        XCTAssertEqual(content.categoryIdentifier, PushContent.openCategory)
    }

    func testAHostileRelaysPlainFieldsNeverChooseTheAgent() throws {
        // The relay controls every unsealed field: its own category, alert and a plain "session".
        let hostile: [AnyHashable: Any] = ["session": "relay-chosen", "name": "release-dev",
                                           "aps": ["category": PushContent.replyCategory]]
        XCTAssertNil(PushContent.trusted(hostile, key: key, now: arrived))
        XCTAssertNil(PushContent.trusted(hostile.merging(["sealed": "not-sealed"]) { $1 }, key: key, now: arrived))
        XCTAssertNil(PushContent.trusted(hostile.merging(["sealed": sealed()]) { $1 }, key: Data(count: 32), now: arrived))
        // With a genuine sealed message, it alone decides, whatever the plain fields say.
        let push = try XCTUnwrap(PushContent.trusted(hostile.merging(["sealed": sealed(reply: true)]) { $1 }, key: key, now: arrived))
        XCTAssertEqual(push.session, "agent")

        let content = UNMutableNotificationContent()
        content.title = "relay-chosen-agent"; content.body = "relay-chosen-instruction"
        content.categoryIdentifier = PushContent.replyCategory
        content.userInfo = hostile
        PushContent.distrust(content)
        // The relay's own words go too: an untrusted push says only what the fixed words say.
        XCTAssertEqual(content.title, "Ducky")
        XCTAssertEqual(content.body, "An agent needs you")
        XCTAssertEqual(content.categoryIdentifier, "")
        XCTAssertNil(content.userInfo["session"])
        XCTAssertNil(content.userInfo["name"])
    }

    func testAnOldSealedPushIsTreatedAsAReplay() {
        let message: [AnyHashable: Any] = ["sealed": sealed()]
        // Shown with the fixed words for its kind, not the relay's text.
        let old = UNMutableNotificationContent()
        old.title = "relay-chosen-agent"; old.body = "relay-chosen-instruction"
        PushContent.distrust(old, kind: PushContent.sealed(message, key: key)?.kind)
        XCTAssertEqual([old.title, old.body], ["Ducky", "An agent needs you"])
        let finished = UNMutableNotificationContent()
        PushContent.distrust(finished, kind: "finished")
        XCTAssertEqual(finished.body, "An agent finished its turn")
        XCTAssertNotNil(PushContent.trusted(message, key: key, now: Date(timeIntervalSince1970: TimeInterval(sealedAt) + 599)))
        XCTAssertNil(PushContent.trusted(message, key: key, now: Date(timeIntervalSince1970: TimeInterval(sealedAt) + 601)))
        XCTAssertNil(PushContent.trusted(message, key: key, now: Date(timeIntervalSince1970: TimeInterval(sealedAt) - 120)))
    }

    func testOnlyAnAccountPhoneHandsItsMacThePushKeyOncePerConnection() async {
        let mac = AccountMac(id: "d1", name: "Studio Mac", lastSeenAt: 1, hostID: String(repeating: "a", count: 32),
                             certificateSHA256: String(repeating: "c", count: 64), tlsName: nil, url: URL(string: "https://192.168.1.24:4430")!)
        let invited = Invitation(version: 1, hostID: mac.hostID, invite: String(repeating: "i", count: 43),
                                 expiresAt: Int(Date().timeIntervalSince1970) + 600, url: mac.url, certificateSHA256: mac.certificateSHA256)
        let token = String(repeating: "t", count: 43)
        for (host, expected) in [(PairedHost(mac: mac, token: token, login: "octo", phoneNonce: String(repeating: "1", count: 32)), ["the-key"]),
                                 (PairedHost(invitation: invited, token: token), [])] {
            var transports: [FakeTransport] = []
            let model = SessionModel(credentials: FakeStore(host), makeTransport: { host in
                let next = FakeTransport(host: host); transports.append(next); return next
            }, onLocalNetwork: { true }, pushKey: { "the-key" })
            await model.restore()
            await model.refresh()
            for _ in 0..<20 { await Task.yield() }
            XCTAssertEqual(model.phase, .live)
            XCTAssertEqual(transports.map(\.pushKeys), [expected])
        }
    }
}
