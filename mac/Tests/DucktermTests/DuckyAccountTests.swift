import AppKit
import XCTest
@testable import Duckterm

final class DuckyAccountTests: XCTestCase {
    private let deviceID = String(repeating: "b", count: 32)
    private let now = Date(timeIntervalSince1970: 1000)
    private func challenge(code: String = "4821", name: String = "Utsav’s iPhone") -> String {
        ["duckterm-allow-phone v1", "device=" + deviceID, "name=" + name, "login=octo", "code=" + code,
         "nonce=" + String(repeating: "c", count: 32), "expires=1500"].joined(separator: "\n")
    }
    private var claim: DuckyPairingDevice {
        .init(id: deviceID, name: "Utsav’s iPhone", expiresAt: 1500, login: "octo", code: "4821", challenge: challenge())
    }

    func testAccountFramesAcceptOnlyGitHubsDevicePageAndExactCodes() throws {
        func decode(_ object: [String: Any]) throws -> DuckyPairingEvent {
            try DuckyPairingEvent.decode(JSONSerialization.data(withJSONObject: ["version": 1].merging(object) { $1 }))
        }
        XCTAssertEqual(try decode(["state": "code", "user_code": "WDJB-MJHT", "verification_uri": "https://github.com/login/device"]),
                       .signInCode("WDJB-MJHT", URL(string: "https://github.com/login/device")!))
        XCTAssertEqual(try decode(["state": "signed_in", "login": "octo-cat"]), .signedIn("octo-cat"))
        XCTAssertEqual(try decode(["state": "signed_in", "login": "Apple ID"]), .signedIn("Apple ID"))
        let start = "https://relay.example/v1/auth/apple/start?challenge=" + String(repeating: "A", count: 43)
        XCTAssertEqual(try decode(["state": "browser", "url": start]), .signInBrowser(URL(string: start)!))
        let device: [String: Any] = ["id": deviceID, "name": "Utsav’s iPhone", "expires_at": 1500, "login": "octo", "code": "4821"]
        XCTAssertEqual(try decode(["state": "claims", "login": "octo", "devices": [device]]),
                       .claims(login: "octo", devices: [.init(id: deviceID, name: "Utsav’s iPhone", expiresAt: 1500, login: "octo", code: "4821")]))
        XCTAssertEqual(try decode(["state": "claims", "login": NSNull(), "devices": []]), .claims(login: nil, devices: []))
        for bad: [String: Any] in [
            ["state": "code", "user_code": "WDJB-MJHT", "verification_uri": "https://evil.example/login/device"],
            ["state": "code", "user_code": "WDJB-MJHT", "verification_uri": "https://github.com/login/device?next=x"],
            ["state": "code", "user_code": "wdjb mjht", "verification_uri": "https://github.com/login/device"],
            ["state": "signed_in", "login": "-octo"],
            ["state": "signed_in", "login": "octo\nApprove"],
            ["state": "signed_in", "login": "Apple IDs"],
            ["state": "browser", "url": start.replacingOccurrences(of: "https:", with: "http:")],
            ["state": "browser", "url": start.replacingOccurrences(of: "/v1/auth/apple/start", with: "/phish")],
            ["state": "browser", "url": start + "&next=https://evil.example"],
            ["state": "browser", "url": start + "A"],
            ["state": "browser", "url": "https://user:pw@relay.example/v1/auth/apple/start?challenge=" + String(repeating: "A", count: 43)],
            ["state": "claims", "login": "octo", "devices": [device.merging(["code": "48210"]) { $1 }]],
            ["state": "claims", "login": "octo", "devices": [device.merging(["code": NSNull()]) { $1 }]],
            ["state": "claims", "login": "octo", "devices": Array(repeating: device, count: 5)],
            ["state": "error", "code": "Sign-in service refused the request (secret)"],
        ] {
            XCTAssertThrowsError(try decode(bad), "\(bad)")
        }
    }

    @MainActor func testClaimWindowOffersTheWaitingPhoneWithoutAnInvitation() async {
        let transport = FakeAccountTransport()
        var signed: [String] = []
        // The password check alone never allows an account phone: only the enclave signature does.
        let model = DuckyPairingModel(makeTransport: { transport }, authenticate: { _ in XCTFail("not the gate"); return true },
                                      sign: { signed.append($0); return "SIG" }, now: { self.now }, expectsInvitation: false)
        model.start(); transport.onEvent?(.pending(claim))
        XCTAssertEqual(model.state, .pending(claim))
        model.approve()
        await settle { transport.commands == ["approve:\(self.deviceID):signed:SIG"] }
        // What Touch ID signs covers the permissions chosen in the window, not just the phone.
        XCTAssertEqual(signed, [challenge() + "\ncapabilities=status:read"])
        transport.onEvent?(.approved(.init(id: deviceID, name: claim.name, expiresAt: nil, capabilities: ["status:read"])))
        XCTAssertEqual(model.state, .approved(.init(id: deviceID, name: claim.name, expiresAt: nil, capabilities: ["status:read"])))

        for event: DuckyPairingEvent in [
            .invitation(.init(link: "ducky://pair?invite=PREVIEW_ONLY", expiresAt: 1100)),
            .pending(.init(id: deviceID, name: "QR phone", expiresAt: 1500)),
            .pending(.init(id: deviceID, name: "Late phone", expiresAt: 9999, login: "octo", code: "4821")),
        ] {
            let other = FakeAccountTransport()
            let rejecting = DuckyPairingModel(makeTransport: { other }, authenticate: { _ in true }, now: { self.now },
                                              expectsInvitation: false)
            rejecting.start(); other.onEvent?(event)
            XCTAssertEqual(rejecting.state, .error("pairing_failed"), "\(event)")
            XCTAssertTrue(other.cancelled)
        }
    }

    @MainActor func testAllowingAnAccountPhoneNeedsTheEnclaveSignatureOverThisWindowsChallenge() async {
        // Cancelled at the Touch ID prompt: nothing is sent and Allow works again.
        let cancelled = FakeAccountTransport()
        let waiting = DuckyPairingModel(makeTransport: { cancelled }, authenticate: { _ in true }, sign: { _ in nil },
                                        now: { self.now }, expectsInvitation: false)
        waiting.start(); cancelled.onEvent?(.pending(claim))
        waiting.approve()
        await settle { !waiting.busy }
        XCTAssertEqual(cancelled.commands, []); XCTAssertEqual(waiting.state, .pending(claim))

        // A Mac that can't sign, or a claim frame without a challenge, says Touch ID is needed.
        for (device, sign) in [(claim, { (_: String) async throws -> String? in throw ApprovalSigner.SignerError.unavailable }),
                               (DuckyPairingDevice(id: deviceID, name: claim.name, expiresAt: 1500, login: "octo", code: "4821"),
                                { (_: String) async throws -> String? in "SIG" })] {
            let transport = FakeAccountTransport()
            let model = DuckyPairingModel(makeTransport: { transport }, authenticate: { _ in true }, sign: sign,
                                          now: { self.now }, expectsInvitation: false)
            model.start(); transport.onEvent?(.pending(device))
            model.approve()
            await settle { model.state == .error("touch_id_required") }
            XCTAssertEqual(transport.commands, [])
        }

        // The prompt can only ever name the phone and code this window shows.
        XCTAssertTrue(claim.valid)
        for wrong in [challenge(code: "1111"), challenge(name: "Someone else"), "duckterm-approve v1\nrepo=x", ""] {
            let device = DuckyPairingDevice(id: deviceID, name: claim.name, expiresAt: 1500, login: "octo", code: "4821", challenge: wrong)
            XCTAssertFalse(device.valid, wrong)
        }
        XCTAssertEqual(ApprovalSigner.parseAllow(challenge())?.reason, "allow Utsav’s iPhone to use your agents (code 4821)")
        XCTAssertEqual(ApprovalSigner.parseAllow(ApprovalSigner.allowPayload(challenge(), capabilities: ["status:read", "conversation:read"]))?.capabilities,
                       ["conversation:read", "status:read"])
        // The Touch ID prompt names what is being allowed.
        XCTAssertEqual(ApprovalSigner.parseAllow(ApprovalSigner.allowPayload(challenge(), capabilities: ["status:read", "conversation:read", "session:send"]))?.reason,
                       "allow Utsav’s iPhone to view status and use conversations (code 4821)")
        XCTAssertNil(ApprovalSigner.parseAllow(challenge() + "\ncapabilities=root"))
        XCTAssertNil(ApprovalSigner.parseAllow(challenge() + "\ncapabilities="))
    }

    @MainActor func testSignInOpensGitHubOnceAndEndsTheProcessWhenSignedIn() {
        let transport = FakeAccountTransport()
        let model = DuckySignInModel(makeTransport: { transport })
        var opened: [URL] = []
        model.onCode = { opened.append($0) }
        model.start()
        let page = URL(string: "https://github.com/login/device")!
        model.receive(.signInCode("WDJB-MJHT", page))
        XCTAssertEqual(model.state, .code("WDJB-MJHT", page)); XCTAssertEqual(opened, [page])
        // A second code from a confused process is not a second browser tab.
        model.receive(.signInCode("AAAA-BBBB", page))
        XCTAssertEqual(model.state, .error("service_unavailable")); XCTAssertEqual(opened, [page])
        XCTAssertTrue(transport.cancelled)

        let next = FakeAccountTransport()
        let signedIn = DuckySignInModel(makeTransport: { next })
        signedIn.start(); signedIn.receive(.signInCode("WDJB-MJHT", page)); signedIn.receive(.signedIn("octo"))
        XCTAssertEqual(signedIn.state, .signedIn("octo")); XCTAssertTrue(next.cancelled)
        // Signed in without ever showing a code means the process skipped GitHub.
        let skipped = DuckySignInModel(makeTransport: { FakeAccountTransport() })
        skipped.start(); skipped.receive(.signedIn("octo"))
        XCTAssertEqual(skipped.state, .error("service_unavailable"))
    }

    @MainActor func testAppleSignInOpensTheServicesPageOnceAndRefusesAGitHubCode() {
        let page = URL(string: "https://relay.example/v1/auth/apple/start?challenge=" + String(repeating: "A", count: 43))!
        let transport = FakeAccountTransport()
        let model = DuckySignInModel(apple: true, makeTransport: { transport })
        var opened: [URL] = []
        model.onCode = { opened.append($0) }
        model.start(); model.receive(.signInBrowser(page))
        XCTAssertEqual(model.state, .browser(page)); XCTAssertEqual(opened, [page])
        model.receive(.signedIn("Apple ID"))
        XCTAssertEqual(model.state, .signedIn("Apple ID")); XCTAssertTrue(transport.cancelled)
        // Each sign-in only follows its own kind of page.
        let github = DuckySignInModel(makeTransport: { FakeAccountTransport() })
        github.start(); github.receive(.signInBrowser(page))
        XCTAssertEqual(github.state, .error("service_unavailable"))
        let apple = DuckySignInModel(apple: true, makeTransport: { FakeAccountTransport() })
        apple.start(); apple.receive(.signInCode("WDJB-MJHT", URL(string: "https://github.com/login/device")!))
        XCTAssertEqual(apple.state, .error("service_unavailable")); XCTAssertEqual(opened, [page])

        func texts(_ view: NSView) -> [String] { view.subviews.compactMap { ($0 as? NSTextField)?.stringValue } }
        let waiting = DuckyPairingView(signIn: .browser(page), apple: true, icon: nil)
        XCTAssertEqual(texts(waiting).first, "Sign in with Apple")
        XCTAssertEqual((waiting.subviews.first { $0.identifier?.rawValue == "open" } as? NSButton)?.title, "Open page again")
        XCTAssertEqual(texts(DuckyPairingView(signIn: .signedIn("Apple ID"), apple: true, icon: nil)).first, "Signed in with Apple")
    }

    @MainActor func testPairWindowSaysWhenUnfinishedRequestsPausedAccountPairing() throws {
        let invitation = DuckyPairingInvitation(link: "ducky://pair?invite=PREVIEW_ONLY", expiresAt: 1100)
        func texts(_ view: NSView) -> [String] { view.subviews.compactMap { ($0 as? NSTextField)?.stringValue } }
        // The watcher frame carries the time; the account status keeps it.
        XCTAssertEqual(try DuckyPairingEvent.decode(JSONSerialization.data(withJSONObject: [
            "version": 1, "state": "claims", "login": "octo", "devices": [], "paused_until": 1_800_086_400,
        ])), .claims(login: "octo", devices: [], pausedUntil: 1_800_086_400))
        let watcher = DuckyAccountWatcher(makeTransport: { FakeAccountTransport() })
        watcher.receive(.claims(login: "octo", devices: [], pausedUntil: 1_800_086_400))
        XCTAssertEqual(watcher.status, .signedIn("octo", pausedUntil: 1_800_086_400))

        // A pause runs up to a day, so the time says which day.
        let evening = Date(timeIntervalSince1970: 1_800_000_000)
        let later = Int(evening.timeIntervalSince1970) + 3600, nextDay = Int(evening.timeIntervalSince1970) + 86400
        let clock = { (time: Int) in Date(timeIntervalSince1970: TimeInterval(time)).formatted(date: .omitted, time: .shortened) }
        XCTAssertEqual(DuckyAccount.resumes(later, now: evening), Calendar.current.isDate(Date(timeIntervalSince1970: TimeInterval(later)), inSameDayAs: evening) ? clock(later) : "tomorrow at " + clock(later))
        XCTAssertEqual(DuckyAccount.resumes(nextDay, now: evening), "tomorrow at " + clock(nextDay))
        let paused = DuckyPairingView(state: .invitation(.init(link: invitation.link, expiresAt: Int(evening.timeIntervalSince1970) + 100)),
                                      account: .signedIn("octo", pausedUntil: nextDay - 1800), icon: nil, now: evening)
        XCTAssertTrue(texts(paused).contains { $0.hasPrefix("Account pairing is paused until") && $0.contains("in the last day") })
        let normal = DuckyPairingView(state: .invitation(invitation), account: .signedIn("octo"), icon: nil, now: now)
        XCTAssertFalse(texts(normal).contains { $0.contains("paused") })
        XCTAssertGreaterThan(paused.frame.height, normal.frame.height)

        // DUCKY_PREVIEW_DIR=<dir> writes both views in light and dark for review.
        if let directory = ProcessInfo.processInfo.environment["DUCKY_PREVIEW_DIR"] {
            for (name, view) in [("paused", paused), ("normal", normal)] {
                for (look, appearance) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
                    view.appearance = NSAppearance(named: appearance)
                    let backing = NSView(frame: view.frame)
                    backing.wantsLayer = true
                    backing.layer?.backgroundColor = (look == "dark" ? NSColor(white: 0.12, alpha: 1) : NSColor.white).cgColor
                    backing.appearance = view.appearance
                    backing.addSubview(view)
                    let bitmap = try XCTUnwrap(backing.bitmapImageRepForCachingDisplay(in: backing.bounds))
                    backing.cacheDisplay(in: backing.bounds, to: bitmap)
                    try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                        .write(to: URL(fileURLWithPath: directory).appendingPathComponent("pair-\(name)-\(look).png"))
                    view.removeFromSuperview()
                }
            }
        }
    }

    @MainActor func testWatcherReportsTheAccountAndForgetsItWhenTheProcessFails() {
        var transports: [FakeAccountTransport] = []
        let watcher = DuckyAccountWatcher(makeTransport: { let next = FakeAccountTransport(); transports.append(next); return next })
        watcher.start(); watcher.start()
        XCTAssertEqual(transports.count, 1, "One watcher process at a time")
        transports[0].onEvent?(.claims(login: "octo", devices: [claim]))
        XCTAssertEqual(watcher.status, .signedIn("octo")); XCTAssertEqual(watcher.waiting, [claim])
        transports[0].onEvent?(.error("pairing_failed"))
        XCTAssertNil(watcher.status); XCTAssertEqual(watcher.waiting, [])
        XCTAssertTrue(transports[0].cancelled); XCTAssertTrue(watcher.running, "Retries later")
        watcher.stop()
        XCTAssertFalse(watcher.running)
    }

    @MainActor func testPairWindowOffersSignInAndClaimWindowShowsTheCodeNotTheDeviceID() {
        let invitation = DuckyPairingInvitation(link: "ducky://pair?invite=PREVIEW_ONLY", expiresAt: 1100)
        func texts(_ view: NSView) -> [String] { view.subviews.compactMap { ($0 as? NSTextField)?.stringValue } }
        func button(_ view: NSView, _ id: String) -> NSButton? {
            view.subviews.first { $0.identifier?.rawValue == id } as? NSButton
        }
        XCTAssertNil(button(DuckyPairingView(state: .invitation(invitation), icon: nil, now: now), "signIn"),
                     "Without the flag the window is unchanged")
        let signedOut = DuckyPairingView(state: .invitation(invitation), account: .signedOut, icon: nil, now: now)
        var actions: [DuckyPairingView.Action] = []
        signedOut.onAction = { actions.append($0) }
        let signIn = button(signedOut, "signIn")
        XCTAssertEqual(signIn?.title, "Sign in with GitHub")
        if let signIn, let action = signIn.action { signedOut.perform(action, with: signIn) }
        let apple = button(signedOut, "signInApple")
        XCTAssertEqual(apple?.title, "Sign in with Apple")
        if let apple, let action = apple.action { signedOut.perform(action, with: apple) }
        XCTAssertEqual(actions, [.signIn, .signInApple])
        XCTAssertEqual(signIn?.frame.minY, apple?.frame.minY, "Side by side, equally prominent")
        let signedIn = DuckyPairingView(state: .invitation(invitation), account: .signedIn("octo"), icon: nil, now: now)
        XCTAssertNil(button(signedIn, "signIn"))
        XCTAssertTrue(texts(signedIn).contains { $0.hasPrefix("Signed in to GitHub as octo.") })
        let appleSignedIn = DuckyPairingView(state: .invitation(invitation), account: .signedIn("Apple ID"), icon: nil, now: now)
        XCTAssertTrue(texts(appleSignedIn).contains { $0.hasPrefix("Signed in with Apple.") })

        let pending = DuckyPairingView(state: .pending(claim), claim: true, icon: nil, now: now)
        XCTAssertTrue(texts(pending).contains("4821")); XCTAssertFalse(texts(pending).contains(deviceID))
        XCTAssertTrue(texts(pending).contains("Signed in to GitHub as octo. View your folders and session status."))
        XCTAssertEqual(button(pending, "deny")?.keyEquivalent, "\r"); XCTAssertEqual(button(pending, "approve")?.keyEquivalent, "")
        let denied = DuckyPairingView(state: .denied, claim: true, icon: nil, now: now)
        XCTAssertNil(button(denied, "restart"), "A claim can't make a new invitation")

        let code = DuckyPairingView(signIn: .code("WDJB-MJHT", URL(string: "https://github.com/login/device")!), icon: nil)
        XCTAssertTrue(texts(code).contains("WDJB-MJHT"))
        XCTAssertEqual(button(code, "copy")?.title, "Copy code")
        for view in [signedOut, signedIn, pending, denied, code] {
            XCTAssertEqual(view.frame.width, 406)
            XCTAssertTrue(view.subviews.allSatisfy { view.bounds.contains($0.frame) })
        }
    }

    @MainActor private func settle(_ condition: () -> Bool, file: StaticString = #filePath, line: UInt = #line) async {
        for _ in 0..<200 {
            if condition() { return }
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
        XCTFail("Timed out awaiting fixture state", file: file, line: line)
    }
}

@MainActor private final class FakeAccountTransport: DuckyPairingTransport {
    var onEvent: ((DuckyPairingEvent) -> Void)?
    var commands: [String] = []
    var cancelled = false
    func start() async throws {}
    func send(action: String, deviceID: String?, capabilities: [String]?, signature: String?) throws {
        commands.append("\(action):\(deviceID ?? "")" + (signature.map { ":signed:" + $0 } ?? ""))
    }
    func cancel() { cancelled = true }
}
