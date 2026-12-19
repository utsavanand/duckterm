import CryptoKit
import Darwin
import Network
import XCTest
@testable import DuckyCore

private final class TLSFixture {
    let process = Process()
    private let scratch = FileManager.default.temporaryDirectory.appendingPathComponent("ducky-tls-fixture-" + UUID().uuidString)
    let input = Pipe(), output = Pipe(), errors = Pipe()
    private(set) var invitation: Invitation!

    /// The account service's src/ (a private repository). Relay mode starts it, so relay tests skip without it.
    static let cloudSource = ProcessInfo.processInfo.environment["DUCKTERM_CLOUD_SRC"]

    init(mode: String = "literal") throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = ["python3", root.appendingPathComponent("tests/fixtures/ducky_bridge.py").path, mode]
        // No inherited owner credentials, provider keys, instance settings or agent homes.
        process.environment = ["PATH": ProcessInfo.processInfo.environment["PATH"] ?? "/usr/bin:/bin", "PYTHONPATH": ([root.appendingPathComponent("src").path] + (Self.cloudSource.map { [$0] } ?? [])).joined(separator: ":"), "PYTHONDONTWRITEBYTECODE": "1", "DUCKTERM_NO_KEYCHAIN": "1", "DUCKTERM_SUMMARIZER": "off", "HOME": scratch.path, "TMPDIR": scratch.path, "DUCKTERM_HOME": scratch.path, "PYTHONNOUSERSITE": "1"]
        process.standardInput = input; process.standardOutput = output; process.standardError = errors
        do {
            try process.run()
            invitation = try Invitation.parse(line())
        } catch {
            if process.processIdentifier > 0 { close() }
            else { try? FileManager.default.removeItem(at: scratch) }
            throw error
        }
    }
    func line() throws -> String {
        var data = Data()
        let deadline = ProcessInfo.processInfo.systemUptime + 15
        while ProcessInfo.processInfo.systemUptime < deadline {
            var descriptor = pollfd(fd: output.fileHandleForReading.fileDescriptor, events: Int16(POLLIN), revents: 0)
            // -1 (EINTR) must not fall through to a read that could block past the deadline.
            if poll(&descriptor, 1, 100) <= 0 { continue }
            guard let byte = try output.fileHandleForReading.read(upToCount: 1), !byte.isEmpty else { throw DuckyError.invalidResponse }
            if byte == Data([10]) { return String(decoding: data, as: UTF8.self) }
            data.append(byte)
            guard data.count < 8192 else { throw DuckyError.invalidResponse }
        }
        throw URLError(.timedOut)
    }
    @discardableResult func command(_ text: String) throws -> String {
        try input.fileHandleForWriting.write(contentsOf: Data((text + "\n").utf8))
        return try line()
    }
    func relayed() throws -> Int {
        let object = try JSONSerialization.jsonObject(with: Data(command("stats -").utf8)) as! [String: Any]
        return object["relayed"] as! Int
    }
    func counts() throws -> (requests: Int, handshakes: Int) {
        let raw = try command("stats -")
        let object = try JSONSerialization.jsonObject(with: Data(raw.utf8)) as! [String: Any]
        XCTAssertEqual(object["ca"] as? Bool, false)
        return (object["requests"] as! Int, object["handshakes"] as! Int)
    }
    func close() {
        try? input.fileHandleForWriting.close()
        if !exited(within: 4) {
            process.terminate()
            if !exited(within: 1) { kill(process.processIdentifier, SIGKILL) }
            XCTFail("TLS fixture needed forced cleanup")
        }
        // Not waitUntilExit: on a Swift concurrency thread it can wait on its run loop forever
        // after the child has already exited (sampled in CI-style hangs of this suite).
        if exited(within: 5) { XCTAssertEqual(process.terminationStatus, 0) }
        else { XCTFail("TLS fixture \(process.processIdentifier) did not exit after SIGKILL") }
        try? FileManager.default.removeItem(at: scratch)
    }
    private func exited(within seconds: TimeInterval) -> Bool {
        let deadline = ProcessInfo.processInfo.systemUptime + seconds
        while process.isRunning && ProcessInfo.processInfo.systemUptime < deadline { Thread.sleep(forTimeInterval: 0.02) }
        return !process.isRunning
    }
}

private actor AddressSequence {
    var values: [String]
    var lookups = 0
    init(_ values: [String]) { self.values = values }
    func resolve(_ name: String) -> [String] { lookups += 1; return values }
    func update(_ values: [String]) { self.values = values }
}

final class TLSIntegrationTests: XCTestCase {
    func testScopedConversationReadsRealFixtureAndDurablyQueuesBusyMessage() async throws {
        let fixture = try TLSFixture(mode: "conversations")
        defer { fixture.close() }
        let host = PairedHost(invitation: fixture.invitation, token: try DuckyClient.newCredential())
        let client = try DuckyClient(host: host)
        defer { client.close() }
        let status = try await client.claim(fixture.invitation, name: "Conversation test iPhone")
        try fixture.command("approve-conversations " + status.id)
        let snapshot = try await client.snapshot(cursor: nil)
        XCTAssertEqual(snapshot.version, 2); XCTAssertTrue(snapshot.allows("session:send"))
        let conversation = try await client.conversation(sessionID: "test-agent")
        XCTAssertEqual(conversation.messages.map(\.text), ["Fixture question", "Fixture reply"])
        XCTAssertTrue(conversation.canSend)
        let message = OutgoingMessage(sessionID: "test-agent", sendContext: conversation.sendContext!, text: "Phone fixture message")
        let queued = try await client.send(message)
        XCTAssertEqual(queued.status, "queued")
        XCTAssertEqual(queued.waitReason, "agent_busy")
        XCTAssertEqual(queued.expiresAt, queued.createdAt + 900_000)
        let repeated = try await client.send(message)
        XCTAssertEqual(repeated.requestID, queued.requestID)
        let found = try await client.receipt(requestID: message.requestID, sessionID: message.sessionID)
        XCTAssertEqual(found.status, "queued")
        XCTAssertEqual(found.waitReason, "agent_busy")
        XCTAssertEqual(found.expiresAt, queued.expiresAt)
        let withReceipt = try await client.conversation(sessionID: "test-agent")
        XCTAssertEqual(withReceipt.receipts.first?.requestID, message.requestID)
        XCTAssertEqual(withReceipt.receipts.first?.waitReason, "agent_busy")
        XCTAssertEqual(withReceipt.receipts.first?.expiresAt, queued.expiresAt)
        try fixture.command("stop-session -")
        let inactive = try await client.conversation(sessionID: "test-agent")
        XCTAssertFalse(inactive.canSend); XCTAssertEqual(inactive.messages.count, 2)
        try fixture.command("remove-history -")
        do { _ = try await client.conversation(sessionID: "test-agent"); XCTFail("Missing source fabricated a reply") }
        catch DuckyError.unavailable(let code) { XCTAssertEqual(code, 503) }
    }

    func testNewClientFallsBackToActualV1OnlyServerWithoutConversationPermissions() async throws {
        let fixture = try TLSFixture(mode: "v1")
        defer { fixture.close() }
        let host = PairedHost(invitation: fixture.invitation, token: try DuckyClient.newCredential())
        let client = try DuckyClient(host: host)
        defer { client.close() }
        let status = try await client.claim(fixture.invitation, name: "Legacy test iPhone")
        try fixture.command("approve " + status.id)
        let result = try await client.snapshot(cursor: nil)
        XCTAssertEqual(result.version, 1)
        XCTAssertFalse(result.supportsConversations)
        XCTAssertFalse(result.allows("session:send"))
        XCTAssertEqual(result.sessions.first?.name, "Native protocol test")
        XCTAssertEqual(try fixture.counts().requests, 3, "Claim, v2 404, v1 success")
    }

    func testNativeClientPairsWithRealTLSHostAndHonorsRevocation() async throws {
        let fixture = try TLSFixture()
        defer { fixture.close() }
        let invitation = fixture.invitation!
        let host = PairedHost(invitation: invitation, token: try DuckyClient.newCredential())
        let client = try DuckyClient(host: host)
        defer { client.close() }
        let pending = try await client.claim(invitation, name: "Test iPhone")
        XCTAssertEqual(pending.status, "pending")
        do { _ = try await client.snapshot(cursor: nil); XCTFail("Unapproved device read status") }
        catch DuckyError.unavailable(let code) { XCTAssertEqual(code, 403) }
        XCTAssertEqual(try fixture.command("approve \(pending.id)"), "ok")
        let snapshot = try await client.snapshot(cursor: nil)
        XCTAssertEqual(snapshot.sessions.first?.name, "Native protocol test")
        XCTAssertEqual(snapshot.folders, ["Test folder"])
        XCTAssertFalse(snapshot.allows("conversation:read"))
        do { _ = try await client.conversation(sessionID: "test-agent"); XCTFail("Status-only grant read conversation") }
        catch DuckyError.unavailable(let code) { XCTAssertEqual(code, 403) }
        XCTAssertEqual(try fixture.command("revoke \(pending.id)"), "ok")
        do { _ = try await client.snapshot(cursor: nil); XCTFail("Revoked device read status") }
        catch DuckyError.unavailable(let code) { XCTAssertEqual(code, 403) }
        _ = try fixture.counts() // Actual self-signed CA:FALSE leaf passed Apple trust evaluation.
    }

    func testLocalHostnameSurvivesAddressChurnAndConnectionOnlyFallback() async throws {
        let fixture = try TLSFixture(mode: "local")
        defer { fixture.close() }
        let invitation = fixture.invitation!
        XCTAssertEqual(invitation.url.host, "ducky-native-fixture.local")
        XCTAssertNil(invitation.tlsName)
        let addresses = AddressSequence(["8.8.8.8", "fe80::1", "127.0.0.1"])
        let host = PairedHost(invitation: invitation, token: try DuckyClient.newCredential())
        let client = try DuckyClient(host: host, resolver: { await addresses.resolve($0) })
        defer { client.close() }
        let pending = try await client.claim(invitation, name: "Test iPhone")
        XCTAssertEqual(try fixture.command("approve \(pending.id)"), "ok")
        await addresses.update(["::1"])
        let snapshot = try await client.snapshot(cursor: nil)
        XCTAssertEqual(snapshot.sessions.first?.name, "Native protocol test")
        let lookups = await addresses.lookups
        XCTAssertEqual(lookups, 2, "Resolve again rather than cache the old DHCP address")
        // IPv4 is now closed. A connection failure may try the other private literal.
        XCTAssertEqual(try fixture.command("stop-v4 -"), "ok")
        await addresses.update(["127.0.0.1", "::1"])
        let current = try await client.pairingStatus()
        XCTAssertEqual(current.status, "active")
        XCTAssertEqual(try fixture.counts().requests, 3)
    }

    @available(macOS 14, *)
    private func relayRoute(_ fixture: TLSFixture) throws -> (RelayRoute, ticket: String) {
        let info = try JSONSerialization.jsonObject(with: Data(fixture.line().utf8)) as! [String: Any]
        var route = RelayRoute(host: "127.0.0.1", port: info["port"] as! Int,
                               deviceID: info["device_id"] as! String, token: info["token"] as! String)
        // The fixture relay's certificate stands in for the public one the system would check.
        let pin = info["pin"] as! String
        let tls = NWProtocolTLS.Options()
        sec_protocol_options_set_verify_block(tls.securityProtocolOptions, { _, trust, done in
            let chain = SecTrustCopyCertificateChain(sec_trust_copy_ref(trust).takeRetainedValue()) as? [SecCertificate]
            let leaf = chain?.first.map { SHA256.hash(data: SecCertificateCopyData($0) as Data).map { String(format: "%02x", $0) }.joined() }
            done(leaf == pin)
        }, DispatchQueue.global())
        route.proxyTLS = tls
        return (route, info["ticket"] as! String)
    }

    func testAwayFromTheLANThePhoneReadsAndPairsThroughTheRelayAndTheMacStillDecides() async throws {
        guard #available(macOS 14, *) else { throw XCTSkip("The relay needs proxyConfigurations") }
        guard TLSFixture.cloudSource != nil else { throw XCTSkip("Set DUCKTERM_CLOUD_SRC to the account service's src/ to run the relay") }
        let fixture = try TLSFixture(mode: "relay")
        defer { fixture.close() }
        let invitation = fixture.invitation!
        let (route, ticket) = try relayRoute(fixture)
        let host = PairedHost(invitation: invitation, token: try DuckyClient.newCredential())
        // On the same network the LAN wins the race and nothing passes through the relay.
        let home = try DuckyClient(host: host, resolver: { _ in [] }, relay: route)
        let paired = try await home.claim(invitation, name: "Test iPhone")
        XCTAssertEqual(try fixture.command("approve \(paired.id)"), "ok")
        _ = try await home.snapshot(cursor: nil)
        home.close()
        XCTAssertEqual(try fixture.relayed(), 0)

        XCTAssertEqual(try fixture.command("stop-v4 -"), "ok")
        let away = try DuckyClient(host: host, resolver: { _ in [] }, relay: route)
        defer { away.close() }
        let snapshot = try await away.snapshot(cursor: nil)
        XCTAssertEqual(snapshot.sessions.first?.name, "Native protocol test")
        XCTAssertGreaterThan(try fixture.relayed(), 0)
        let events = try await away.events(cursor: "stale")
        XCTAssertTrue(events.changed)

        // A second phone on the account pairs from afar: its send finds the LAN refused
        // before any byte left, goes through the relay once, and waits for the owner.
        let mac = AccountMac(id: "mac", name: "Studio Mac", lastSeenAt: 0, hostID: invitation.hostID,
                             certificateSHA256: invitation.certificateSHA256, tlsName: invitation.tlsName, url: invitation.url)
        let second = PairedHost(mac: mac, token: try DuckyClient.newCredential(), login: "octo", phoneNonce: try AccountPairing.newNonce())
        let newcomer = try DuckyClient(host: second, resolver: { _ in [] }, relay: route)
        defer { newcomer.close() }
        let pending = try await newcomer.claimAccount(ticket: ticket)
        XCTAssertEqual(pending.status, "pending")
        // After commit and reveal, the Mac's window and this phone show the same four digits.
        let shown = try XCTUnwrap(second.with(macNonce: try XCTUnwrap(pending.macNonce)).matchingCode)
        XCTAssertEqual(try fixture.command("code \(pending.id)"), shown)
        do { _ = try await newcomer.snapshot(cursor: nil); XCTFail("Unapproved device read status") }
        catch DuckyError.unavailable(let code) { XCTAssertEqual(code, 403) }

        XCTAssertEqual(try fixture.command("revoke \(paired.id)"), "ok")
        do { _ = try await away.snapshot(cursor: nil); XCTFail("Revoked device read status through the relay") }
        catch DuckyError.unavailable(let code) { XCTAssertEqual(code, 403) }
        catch let error as URLError { XCTAssertEqual(error.code, .networkConnectionLost, "Revocation may also cut the open connection") }
    }

    func testMissedLocalNameLookupReusesOnlyTheLastPinnedAddress() async throws {
        let fixture = try TLSFixture(mode: "local")
        defer { fixture.close() }
        let invitation = fixture.invitation!
        let lookup = AddressSequence(["127.0.0.1"])
        let resolver: LocalEndpoint.Resolver = { name in
            let found = await lookup.resolve(name)
            if found.isEmpty { throw URLError(.cannotFindHost) }
            return found
        }
        let fresh = try DuckyClient(host: PairedHost(invitation: invitation, token: try DuckyClient.newCredential()), resolver: { _ in throw URLError(.cannotFindHost) })
        defer { fresh.close() }
        do { _ = try await fresh.claim(invitation, name: "Test iPhone"); XCTFail("No address was ever known") }
        catch { XCTAssertEqual((error as? URLError)?.code, .cannotFindHost) }
        let client = try DuckyClient(host: PairedHost(invitation: invitation, token: try DuckyClient.newCredential()), resolver: resolver)
        defer { client.close() }
        let pending = try await client.claim(invitation, name: "Test iPhone")
        XCTAssertEqual(try fixture.command("approve \(pending.id)"), "ok")
        await lookup.update([])
        let snapshot = try await client.snapshot(cursor: nil)
        XCTAssertEqual(snapshot.sessions.first?.name, "Native protocol test")
        let lookups = await lookup.lookups
        XCTAssertEqual(lookups, 2, "The name is still looked up before the remembered address is used")
    }

    func testPinAndOriginalNameFailuresNeverSendCredentialsOrTryAnotherAddress() async throws {
        let fixture = try TLSFixture(mode: "local")
        defer { fixture.close() }
        let original = fixture.invitation!
        let token = try DuckyClient.newCredential()
        let wrongPin = Invitation(version: original.version, hostID: original.hostID, invite: original.invite,
            expiresAt: original.expiresAt, url: original.url, certificateSHA256: String(repeating: "0", count: 64))
        let wrongName = Invitation(version: original.version, hostID: original.hostID, invite: original.invite,
            expiresAt: original.expiresAt, url: URL(string: "https://other-fixture.local:\(original.url.port!)")!, certificateSHA256: original.certificateSHA256)
        for invitation in [wrongPin, wrongName] {
            let before = try fixture.counts()
            let client = try DuckyClient(host: PairedHost(invitation: invitation, token: token), resolver: { _ in ["127.0.0.1", "::1"] })
            defer { client.close() }
            do { _ = try await client.claim(invitation, name: "Test iPhone"); XCTFail("Invalid TLS identity accepted") }
            catch { XCTAssertTrue(error is URLError) }
            let after = try fixture.counts()
            XCTAssertEqual(after.requests, before.requests, "No HTTP credential/body may reach a rejected TLS host")
            XCTAssertEqual(after.handshakes, before.handshakes + 1, "TLS rejection must not retry another address")
        }
    }

    func testReadsShareOneKeptConnectionAndEventsAnswerAStaleCursor() async throws {
        let fixture = try TLSFixture(mode: "local")
        defer { fixture.close() }
        let invitation = fixture.invitation!
        let client = try DuckyClient(host: PairedHost(invitation: invitation, token: try DuckyClient.newCredential()),
                                     resolver: { _ in ["127.0.0.1"] })
        defer { client.close() }
        let pending = try await client.claim(invitation, name: "Test iPhone")
        XCTAssertEqual(try fixture.command("approve \(pending.id)"), "ok")
        let before = try fixture.counts()
        let first = try await client.snapshot(cursor: nil)
        _ = try await client.snapshot(cursor: first.cursor)
        let events = try await client.events(cursor: "stale0cursor")
        XCTAssertTrue(events.changed)
        let after = try fixture.counts()
        XCTAssertEqual(after.requests, before.requests + 3)
        XCTAssertEqual(after.handshakes, before.handshakes + 1, "Reads reuse one kept-alive TLS connection")
    }

    func testRedirectNeverForwardsTheDeviceCredential() async throws {
        let fixture = try TLSFixture(mode: "local")
        defer { fixture.close() }
        let invitation = fixture.invitation!
        let client = try DuckyClient(host: PairedHost(invitation: invitation, token: try DuckyClient.newCredential()), resolver: { _ in ["127.0.0.1"] })
        defer { client.close() }
        XCTAssertEqual(try fixture.command("redirect -"), "ok")
        do { _ = try await client.snapshot(cursor: nil); XCTFail("Redirect was followed") }
        catch DuckyError.unavailable(let status) { XCTAssertEqual(status, 302) }
        XCTAssertEqual(try fixture.counts().requests, 1)
    }

    func testLegacyIPCertificateCanBeReusedByStableNameWithoutChangingPin() async throws {
        let fixture = try TLSFixture(mode: "legacy-local")
        defer { fixture.close() }
        let invitation = fixture.invitation!
        XCTAssertEqual(invitation.tlsName, "127.0.0.1")
        let host = PairedHost(invitation: invitation, token: try DuckyClient.newCredential())
        // Connect to a DIFFERENT private address; verify the old certificate identity and pin.
        let client = try DuckyClient(host: host, resolver: { _ in ["::1"] })
        defer { client.close() }
        let pending = try await client.claim(invitation, name: "Test iPhone")
        XCTAssertEqual(try fixture.command("approve \(pending.id)"), "ok")
        let snapshot = try await client.snapshot(cursor: nil)
        XCTAssertEqual(snapshot.hostID, invitation.hostID)
        let before = try fixture.counts()
        let altered = Invitation(version: invitation.version, hostID: invitation.hostID, invite: invitation.invite,
            expiresAt: invitation.expiresAt, url: invitation.url, certificateSHA256: invitation.certificateSHA256, tlsName: "::1")
        do { _ = try await client.claim(altered, name: "Test iPhone"); XCTFail("Claim changed stored TLS identity") }
        catch DuckyError.invalidInvitation { }
        XCTAssertEqual(try fixture.counts().requests, before.requests)
        let wrong = try DuckyClient(host: PairedHost(invitation: altered, token: host.token), resolver: { _ in ["::1"] })
        defer { wrong.close() }
        do { _ = try await wrong.snapshot(cursor: nil); XCTFail("Connection IP substituted for pinned TLS identity") }
        catch { XCTAssertTrue(error is URLError) }
        XCTAssertEqual(try fixture.counts().requests, before.requests)
    }
}
