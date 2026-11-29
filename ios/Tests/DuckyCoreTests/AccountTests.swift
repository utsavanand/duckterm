import XCTest
@testable import DuckyCore

private let studio = AccountMac(id: "d1", name: "Studio Mac", lastSeenAt: 1_795_000_000,
    hostID: String(repeating: "a", count: 32), certificateSHA256: String(repeating: "c", count: 64),
    tlsName: nil, url: URL(string: "https://192.168.1.24:4430")!)
private let air = AccountMac(id: "d2", name: "MacBook Air", lastSeenAt: 1_795_000_000,
    hostID: String(repeating: "b", count: 32), certificateSHA256: String(repeating: "d", count: 64),
    tlsName: nil, url: URL(string: "https://192.168.1.25:4430")!)
private let signedIn = AccountSession(accountID: String(repeating: "e", count: 32), login: "octo",
    deviceID: String(repeating: "f", count: 32), sessionToken: String(repeating: "s", count: 43))
private let issuedTicket = "eyJob3N0X2lkIjoiYSJ9.c2lnbmF0dXJl"

final class FakeCloud: AccountTransport {
    var macs: Result<[AccountMac], Error> = .success([studio])
    var redeemed: (code: String, verifier: String, name: String)?
    var ticketsFor: [String] = []
    var signOuts = 0
    var signOutError: Error?
    var pushes: [(deviceToken: String, environment: String, token: String)] = []
    var appleCodes: [String] = []
    var deletions = 0
    var deleteError: Error?
    func redeem(code: String, verifier: String, name: String) async throws -> AccountSession {
        redeemed = (code, verifier, name)
        return signedIn
    }
    func signInWithApple(code: String, name: String) async throws -> AccountSession {
        appleCodes.append(code)
        return signedIn
    }
    func deleteAccount(token: String) async throws {
        XCTAssertEqual(token, signedIn.sessionToken)
        deletions += 1
        if let deleteError { throw deleteError }
    }
    func macs(token: String) async throws -> [AccountMac] {
        XCTAssertEqual(token, signedIn.sessionToken)
        return try macs.get()
    }
    func ticket(hostID: String, token: String) async throws -> String {
        ticketsFor.append(hostID)
        return issuedTicket
    }
    func registerPush(deviceToken: String, environment: String, token: String) async throws {
        pushes.append((deviceToken, environment, token))
    }
    func signOut(token: String) async throws {
        signOuts += 1
        if let signOutError { throw signOutError }
    }
}

final class FakeAccountStore: AccountStoring {
    var saved: AccountSession?
    init(_ saved: AccountSession? = nil) { self.saved = saved }
    func save(_ session: AccountSession) throws { saved = session }
    func load() throws -> AccountSession? { saved }
    func forget() throws { saved = nil }
}

@MainActor
final class AccountTests: XCTestCase {
    private var transports: [FakeTransport] = []
    private var credentials = FakeStore()
    private var cloud = FakeCloud()
    private var accountStore = FakeAccountStore()
    private var macNonceReply = String(repeating: "2", count: 32)
    /// Claim errors for the next transports, one each, before claimError applies.
    private var claimErrorsByAttempt: [Error] = []

    private func models(claimError: Error? = nil) -> (AccountModel, SessionModel) {
        let devices = SessionModel(credentials: credentials, makeTransport: { [unowned self] host in
            let next = FakeTransport(host: host)
            next.claimError = self.claimErrorsByAttempt.isEmpty ? claimError : self.claimErrorsByAttempt.removeFirst()
            next.macNonce = self.macNonceReply
            self.transports.append(next)
            return next
        }, onLocalNetwork: { true })
        let account = AccountModel(cloudURL: URL(string: "https://relay.example"), devices: devices,
                                   store: accountStore, makeTransport: { [unowned self] _ in self.cloud })
        account.restore()
        return (account, devices)
    }

    private func signIn(_ account: AccountModel) async throws {
        let start = try account.signInURL()
        let challenge = URLComponents(url: start, resolvingAgainstBaseURL: false)?.queryItems?.first?.value
        XCTAssertEqual(start.path, "/v1/auth/github/start")
        await account.finishSignIn(URL(string: "ducky://signed-in?code=one-time")!, name: "Utsav's iPhone")
        // The service only ever saw the challenge; the redeem proves the verifier behind it.
        XCTAssertEqual(challenge, AccountPairing.PKCE(verifier: cloud.redeemed!.verifier).challenge)
    }

    func testMatchingCodeEqualsTheMacsPythonFunction() {
        // Vectors from duckterm.mobile.account.matching_code.
        XCTAssertEqual(AccountPairing.matchingCode(token: String(repeating: "t", count: 43), certificateSHA256: String(repeating: "a", count: 64),
                                                   phoneNonce: String(repeating: "1", count: 32), macNonce: String(repeating: "2", count: 32)), "1504")
        XCTAssertEqual(AccountPairing.matchingCode(token: String(repeating: "AbC_-", count: 9), certificateSHA256: String(repeating: "0123456789abcdef", count: 4),
                                                   phoneNonce: String(repeating: "ab", count: 16), macNonce: String(repeating: "cd", count: 16)), "1284")
        // duckterm.mobile.account.commitment
        XCTAssertEqual(AccountPairing.commitment(phoneNonce: String(repeating: "1", count: 32)),
                       "3e7c684e7245337659bca4aaca3697babfd29ff60a88632880d6e27d9afff67d")
        let nonce = try? AccountPairing.newNonce()
        XCTAssertTrue(AccountPairing.validNonce(nonce)); XCTAssertNotEqual(nonce, try? AccountPairing.newNonce())
    }

    func testPKCEUsesS256AndAVerifierTheServiceAccepts() throws {
        // The RFC 7636 appendix B verifier, through duckterm.cloud.store.challenge_for.
        XCTAssertEqual(AccountPairing.PKCE(verifier: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk").challenge, "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        let made = try AccountPairing.PKCE.make()
        XCTAssertNotNil(made.verifier.range(of: "^[A-Za-z0-9._~-]{43,128}$", options: .regularExpression))
        XCTAssertNotEqual(made, try AccountPairing.PKCE.make())
    }

    func testCloudURLMustBeAnHTTPSOrigin() {
        XCTAssertEqual(AccountPairing.cloudURL("https://relay.duckterm.dev/")?.absoluteString, "https://relay.duckterm.dev")
        for value in ["", "http://relay.example", "$(DUCKY_CLOUD_URL)", "https://relay.example/v1", "https://u:p@relay.example"] {
            XCTAssertNil(AccountPairing.cloudURL(value), value)
        }
        XCTAssertNil(AccountPairing.cloudURL(nil))
        let devices = SessionModel(credentials: FakeStore())
        XCTAssertEqual(AccountModel(cloudURL: nil, devices: devices).phase, .unavailable)
    }

    func testSigningInWithOneMacAsksItAndWaitsWithTheMatchingCode() async throws {
        let (account, devices) = models()
        try await signIn(account)
        XCTAssertEqual(accountStore.saved, signedIn)
        XCTAssertEqual(account.phase, .signedIn)
        XCTAssertEqual(cloud.redeemed?.name, "Utsav's iPhone")
        XCTAssertEqual(cloud.ticketsFor, [studio.hostID])
        XCTAssertEqual(transports.map(\.tickets), [[issuedTicket]])
        XCTAssertEqual(devices.phase, .awaitingApproval)
        let host = try XCTUnwrap(devices.host)
        XCTAssertEqual(host.macName, "Studio Mac")
        XCTAssertEqual(host.accountLogin, "octo")
        XCTAssertEqual(credentials.saved, host)
        // The code exists only with the Mac's nonce, which answered this phone's commitment.
        XCTAssertEqual(host.macNonce, String(repeating: "2", count: 32))
        XCTAssertEqual(host.matchingCode, AccountPairing.matchingCode(token: host.token, certificateSHA256: studio.certificateSHA256,
                                                                      phoneNonce: try XCTUnwrap(host.phoneNonce), macNonce: String(repeating: "2", count: 32)))

        // The owner allows it on the Mac: the next poll sees it active and reads status.
        transports[0].status = "active"
        await devices.refresh()
        XCTAssertEqual(devices.phase, .live)
        XCTAssertEqual(transports[0].snapshotReads, 1)
    }

    func testAppleSignInSendsOnlyTheSheetsCodeAndAsksTheOnlyMac() async {
        let (account, devices) = models()
        account.beginAppleSignIn()
        XCTAssertEqual(account.phase, .signingIn)
        await account.finishAppleSignIn(code: Data("apple-code".utf8), name: "Utsav's iPhone")
        XCTAssertEqual(cloud.appleCodes, ["apple-code"])
        XCTAssertNil(cloud.redeemed, "Not GitHub's redeem")
        XCTAssertEqual(accountStore.saved, signedIn)
        XCTAssertEqual(cloud.ticketsFor, [studio.hostID])
        XCTAssertEqual(devices.phase, .awaitingApproval)

        // A sheet that returned no code signs nobody in.
        let other = FakeCloud()
        cloud = other; accountStore = FakeAccountStore()
        let (fresh, _) = models()
        fresh.beginAppleSignIn()
        await fresh.finishAppleSignIn(code: nil, name: "Utsav's iPhone")
        XCTAssertEqual(fresh.phase, .signedOut)
        XCTAssertEqual(fresh.error, "Sign in with Apple didn’t finish. Try again.")
        XCTAssertTrue(other.appleCodes.isEmpty); XCTAssertNil(accountStore.saved)
    }

    func testSignedInLabelNamesTheProvider() {
        XCTAssertEqual(signedIn.signedInAs, "Signed in with GitHub as octo")
        let apple = AccountSession(accountID: signedIn.accountID, login: AccountSession.appleLogin,
                                   deviceID: signedIn.deviceID, sessionToken: signedIn.sessionToken)
        XCTAssertEqual(apple.signedInAs, "Signed in with Apple")
    }

    func testDeletingTheAccountForgetsItOnlyOnceTheServiceHasDeletedIt() async throws {
        accountStore.saved = signedIn
        cloud.deleteError = AccountError.service
        let (account, _) = models()
        let deleted = await account.deleteAccount()
        XCTAssertFalse(deleted)
        // Unreachable: still signed in, so the owner can try again rather than think it's gone.
        XCTAssertEqual(accountStore.saved, signedIn); XCTAssertEqual(account.phase, .signedIn)
        XCTAssertEqual(account.error, AccountError.service.errorDescription)

        cloud.deleteError = nil
        let retried = await account.deleteAccount()
        XCTAssertTrue(retried)
        XCTAssertEqual(cloud.deletions, 2)
        XCTAssertNil(accountStore.saved); XCTAssertEqual(account.phase, .signedOut); XCTAssertNil(account.error)
        XCTAssertEqual(cloud.signOuts, 0, "Deleting is not signing out")

        // A session the service no longer knows proves nothing about the account.
        accountStore.saved = signedIn
        cloud.deleteError = AccountError.signedOut
        let (expired, _) = models()
        let gone = await expired.deleteAccount()
        XCTAssertFalse(gone)
        XCTAssertNil(accountStore.saved)
        XCTAssertEqual(expired.error, AccountError.signedOut.errorDescription)
    }

    func testDeletingTheAccountForgetsAMacFoundThroughItButNotAnInvitedOne() async throws {
        // Before, the account-found Mac stayed paired after deletion: its last agent list
        // stayed on screen, reconnecting through a relay the account no longer had.
        let (account, devices) = models()
        try await signIn(account)
        XCTAssertNotNil(devices.host?.accountLogin)
        let deleted = await account.deleteAccount()
        XCTAssertTrue(deleted)
        XCTAssertNil(devices.host); XCTAssertNil(credentials.saved)
        XCTAssertEqual(devices.phase, .unpaired)

        // An expired session can't tell a deleted account from a live one: the Mac stays.
        let found = PairedHost(mac: studio, token: String(repeating: "t", count: 43), login: signedIn.login,
                               phoneNonce: String(repeating: "1", count: 32))
        credentials = FakeStore(found); accountStore.saved = signedIn
        cloud.deleteError = AccountError.signedOut
        let (expired, stillPaired) = models()
        await stillPaired.restore()
        let gone = await expired.deleteAccount()
        XCTAssertFalse(gone); XCTAssertNil(accountStore.saved)
        XCTAssertEqual(expired.error, AccountError.signedOut.errorDescription)
        XCTAssertEqual(stillPaired.host, found)
        cloud.deleteError = nil

        // Every Apple account shows "Apple ID": a Mac paired through another one, not on
        // the deleted account's list, stays.
        let other = PairedHost(mac: studio, token: String(repeating: "t", count: 43), login: AccountSession.appleLogin,
                               phoneNonce: String(repeating: "1", count: 32))
        credentials = FakeStore(other)
        accountStore.saved = AccountSession(accountID: String(repeating: "b", count: 32), login: AccountSession.appleLogin,
                                            deviceID: signedIn.deviceID, sessionToken: signedIn.sessionToken)
        cloud.macs = .success([air])
        let (third, otherPaired) = models()
        await otherPaired.restore()
        let removedThird = await third.deleteAccount()
        XCTAssertTrue(removedThird)
        XCTAssertEqual(otherPaired.host, other); XCTAssertEqual(credentials.saved, other)

        // Unknown whether the Mac is on the account: it stays.
        credentials = FakeStore(found); accountStore.saved = signedIn
        cloud.macs = .failure(AccountError.service)
        let (fourth, unknown) = models()
        await unknown.restore()
        let removedFourth = await fourth.deleteAccount()
        XCTAssertTrue(removedFourth); XCTAssertNil(accountStore.saved)
        XCTAssertEqual(unknown.host, found)
        cloud.macs = .success([studio])

        let invitation = Invitation(version: 1, hostID: studio.hostID, invite: String(repeating: "x", count: 43),
            expiresAt: 4_102_444_800, url: studio.url, certificateSHA256: studio.certificateSHA256)
        let invited = PairedHost(invitation: invitation, token: String(repeating: "t", count: 43))
        credentials = FakeStore(invited); accountStore.saved = signedIn
        let (second, kept) = models()
        await kept.restore()
        XCTAssertEqual(kept.host, invited)
        let removed = await second.deleteAccount()
        XCTAssertTrue(removed)
        XCTAssertEqual(kept.host, invited); XCTAssertEqual(credentials.saved, invited)
    }

    func testTheRelayCarriesOnlyHTTPSToTheMac() {
        // Info.plist exempts ducky.invalid from ATS for the Mac's certificate name only; the
        // relayed URL takes its scheme from the Mac's address, which must be https.
        let plain = AccountMac(id: "d3", name: "Plain Mac", lastSeenAt: 1_795_000_000, hostID: studio.hostID,
                               certificateSHA256: studio.certificateSHA256, tlsName: nil, url: URL(string: "http://192.168.1.24:4430")!)
        XCTAssertTrue(studio.valid); XCTAssertFalse(plain.valid)
        let host = PairedHost(mac: plain, token: String(repeating: "t", count: 43), login: "octo", phoneNonce: String(repeating: "1", count: 32))
        XCTAssertThrowsError(try DuckyClient(host: host, relay: RelayRoute(cloudURL: URL(string: "https://relay.example"), session: signedIn)))
    }

    func testSeveralMacsWaitForAChoice() async throws {
        cloud.macs = .success([air, studio])
        let (account, devices) = models()
        try await signIn(account)
        XCTAssertEqual(account.macs, [air, studio])
        XCTAssertTrue(cloud.ticketsFor.isEmpty)
        XCTAssertEqual(devices.phase, .unpaired)

        await account.ask(air, name: "Utsav's iPhone")
        XCTAssertEqual(devices.host?.hostID, air.hostID)
        XCTAssertEqual(devices.phase, .awaitingApproval)
    }

    func testAMacOutsideThePrivateNetworkIsNeverListed() async throws {
        let public_ = AccountMac(id: "d3", name: "Cloud Mac", lastSeenAt: 1, hostID: String(repeating: "9", count: 32),
            certificateSHA256: String(repeating: "c", count: 64), tlsName: nil, url: URL(string: "https://8.8.8.8:4430")!)
        cloud.macs = .success([public_])
        let (account, devices) = models()
        try await signIn(account)
        XCTAssertEqual(account.macs, [])
        XCTAssertNil(devices.host)
        XCTAssertTrue(cloud.ticketsFor.isEmpty)
    }

    func testAnUnreachableMacSaysToCheckItAndSavesNothing() async throws {
        let (account, devices) = models(claimError: URLError(.cannotConnectToHost))
        try await signIn(account)
        XCTAssertEqual(account.error, "Can’t reach Studio Mac. Check that it’s awake and DuckTerm is open.")
        XCTAssertEqual(devices.phase, .unpaired)
        XCTAssertNil(credentials.saved)
        XCTAssertTrue(transports[0].closed)
    }

    func testAMacWithoutAccountSignInPointsToTheInvitation() async throws {
        let (account, _) = models(claimError: DuckyError.unavailable(404))
        try await signIn(account)
        XCTAssertEqual(account.error, AccountError.macUnsupported("Studio Mac").errorDescription)
    }

    func testCancelledGitHubSignInShowsNoErrorAndSavesNothing() async throws {
        let (account, _) = models()
        _ = try account.signInURL()
        await account.finishSignIn(URL(string: "ducky://signed-in?error=cancelled")!, name: "iPhone")
        XCTAssertEqual(account.phase, .signedOut)
        XCTAssertNil(account.error)
        XCTAssertNil(cloud.redeemed)
        XCTAssertNil(accountStore.saved)
        // A callback with no sign-in in progress is ignored, not redeemed.
        await account.finishSignIn(URL(string: "ducky://signed-in?code=replayed")!, name: "iPhone")
        XCTAssertNil(cloud.redeemed)
        XCTAssertEqual(account.error, AccountError.github.errorDescription)
    }

    func testAnExpiredServiceSessionSignsOutLocally() async {
        accountStore.saved = signedIn
        cloud.macs = .failure(AccountError.signedOut)
        let (account, _) = models()
        XCTAssertEqual(account.phase, .signedIn)
        await account.loadMacs(name: "iPhone")
        XCTAssertEqual(account.phase, .signedOut)
        XCTAssertNil(accountStore.saved)
        XCTAssertEqual(account.error, AccountError.signedOut.errorDescription)
    }

    func testPushRegistrationSendsTheHexTokenOnlyWhileSignedIn() async {
        let (account, _) = models()
        account.restore()
        await account.registerPush(deviceToken: Data([0x0a, 0xff]), environment: "production")
        XCTAssertTrue(cloud.pushes.isEmpty, "Signed out: nothing to attach the token to")
        accountStore.saved = signedIn
        account.restore()
        await account.registerPush(deviceToken: Data([0x0a, 0xff]), environment: "development")
        await account.registerPush(deviceToken: Data([0x0a, 0xff]), environment: "staging")
        XCTAssertEqual(cloud.pushes.map(\.deviceToken), ["0aff"])
        XCTAssertEqual(cloud.pushes.map(\.environment), ["development"])
        XCTAssertEqual(cloud.pushes.map(\.token), [signedIn.sessionToken])
    }

    func testSignOutForgetsTheSessionEvenWhenTheServiceIsUnreachable() async {
        accountStore.saved = signedIn
        cloud.signOutError = AccountError.service
        let (account, _) = models()
        await account.signOut()
        XCTAssertEqual(cloud.signOuts, 1)
        XCTAssertNil(accountStore.saved)
        XCTAssertEqual(account.phase, .signedOut)
        XCTAssertNil(account.error)
    }

    func testAskingTheSameMacAgainAcceptsOnlyTheMacNonceItAlreadyGot() async throws {
        let (account, devices) = models()
        try await signIn(account)
        let first = try XCTUnwrap(devices.host)
        XCTAssertEqual(first.macNonce, String(repeating: "2", count: 32))
        // The real Mac answers a retry with its original nonce: same credential, same code.
        await account.ask(studio, name: "Utsav's iPhone")
        XCTAssertEqual(devices.host?.token, first.token)
        XCTAssertEqual(devices.host?.matchingCode, first.matchingCode)
        XCTAssertNil(account.error)
        // A new Mac nonce for an already revealed phone nonce could have been ground
        // offline to match another claim's code, so it is refused and nothing changes.
        macNonceReply = String(repeating: "3", count: 32)
        await account.ask(studio, name: "Utsav's iPhone")
        XCTAssertEqual(devices.host, first)
        XCTAssertNotNil(account.error)
    }

    func testAPhoneWhoseRequestExpiredOnTheMacStartsOverWithANewCredentialAndNonce() async throws {
        let (account, devices) = models()
        try await signIn(account)
        let first = try XCTUnwrap(devices.host)
        // The Mac answers the retry with 410: the old request is gone.
        claimErrorsByAttempt = [DuckyError.unavailable(410)]
        await account.ask(studio, name: "Utsav's iPhone")
        let fresh = try XCTUnwrap(devices.host)
        XCTAssertNil(account.error)
        XCTAssertNotEqual(fresh.token, first.token)
        XCTAssertNotEqual(fresh.phoneNonce, first.phoneNonce, "A revealed nonce is never used again")
        XCTAssertEqual(devices.phase, .awaitingApproval)
        XCTAssertEqual(cloud.ticketsFor, [studio.hostID, studio.hostID, studio.hostID])
    }

    func testCancellingTheWaitForgetsThePendingMacAndShowsTheList() async throws {
        let (account, devices) = models()
        try await signIn(account)
        devices.forget()
        XCTAssertNil(credentials.saved)
        XCTAssertEqual(devices.phase, .unpaired)
        // Back on the list, the only Mac is not asked again without a tap.
        await account.loadMacs(name: "iPhone")
        XCTAssertEqual(cloud.ticketsFor.count, 1)
        XCTAssertEqual(account.macs, [studio])
    }

    func testADeniedPhoneAsksTheSameMacAgainWithANewCredential() async throws {
        let (account, devices) = models()
        try await signIn(account)
        let refused = try XCTUnwrap(devices.host)
        transports[0].statusError = DuckyError.unavailable(403)
        await devices.refresh()
        XCTAssertEqual(devices.phase, .denied)

        await account.askAgain(name: "Utsav's iPhone")
        XCTAssertEqual(cloud.ticketsFor, [studio.hostID, studio.hostID])
        XCTAssertEqual(transports.count, 2)
        XCTAssertEqual(devices.phase, .awaitingApproval)
        let asked = try XCTUnwrap(devices.host)
        XCTAssertEqual(asked.hostID, refused.hostID)
        // The Mac revoked the old token, so reusing it could never be allowed.
        XCTAssertNotEqual(asked.token, refused.token)
        XCTAssertEqual(credentials.saved, asked)
    }
}
