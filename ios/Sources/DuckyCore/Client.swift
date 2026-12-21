import CryptoKit
import Foundation
import Network
import Security

/// The account relay: an HTTPS CONNECT proxy that joins this iPhone to its Mac away from the LAN.
/// The phone's TLS to the Mac runs inside it, pinned exactly as on the LAN, so the relay sees only ciphertext.
public struct RelayRoute {
    let host: String
    let port: Int
    let deviceID: String
    let token: String
    /// TLS to the relay itself, checked against the system's trusted roots.
    var proxyTLS: NWProtocolTLS.Options? = NWProtocolTLS.Options()

    public init?(cloudURL: URL?, session: AccountSession?) {
        guard let cloudURL, cloudURL.scheme == "https", let host = cloudURL.host, let session else { return nil }
        self.init(host: host, port: cloudURL.port ?? 443, deviceID: session.deviceID, token: session.sessionToken)
    }
    init(host: String, port: Int, deviceID: String, token: String) {
        self.host = host; self.port = port; self.deviceID = deviceID; self.token = token
    }
    /// The name the relay maps to the Mac; it never resolves, the relay reads it from CONNECT.
    static func target(hostID: String) -> String { hostID + ".ducky.invalid" }
}

/// A pinned local host and three fixed protocol routes; no generic command API.
public final class DuckyClient {
    public let host: PairedHost
    private let resolver: LocalEndpoint.Resolver
    private let relay: RelayRoute?
    /// Whichever route answered last; sends and the long poll use it without racing.
    private var preferRelay = false
    private let lock = NSLock()
    private var sessions: [UUID: URLSession] = [:]
    // Reads share one kept-alive connection per address instead of a TLS handshake each.
    // Sends never ride a kept connection, so a stale one can't fail a message mid-delivery.
    private var readSessions: [String: URLSession] = [:]
    private var closed = false
    private var lastAddress: String?
    private struct AnalysisRejection: Decodable { let error: String }

    public convenience init(host: PairedHost, relay: RelayRoute? = nil) throws {
        try self.init(host: host, resolver: LocalEndpoint.resolve, relay: relay)
    }

    init(host: PairedHost, resolver: @escaping LocalEndpoint.Resolver, relay: RelayRoute? = nil) throws {
        guard Invitation.validEndpoint(host.url), LocalEndpoint.validTLSName(host.tlsName, for: host.url),
              host.certificateSHA256.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil,
              host.token.range(of: "^[A-Za-z0-9_-]{43,128}$", options: .regularExpression) != nil else { throw DuckyError.invalidInvitation }
        self.host = host; self.resolver = resolver; self.relay = relay
    }
    public static func newCredential() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        let status = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        guard status == errSecSuccess else { throw DuckyError.credentialStorage(status) }
        return Data(bytes).base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
    public func claim(_ invitation: Invitation, name: String) async throws -> PairStatus {
        guard invitation.hostID == host.hostID, invitation.url == host.url,
              invitation.certificateSHA256 == host.certificateSHA256, invitation.tlsName == host.tlsName,
              Double(invitation.expiresAt) > Date().timeIntervalSince1970 else { throw DuckyError.invalidInvitation }
        let body = try JSONSerialization.data(withJSONObject: ["invite": invitation.invite, "token": host.token, "name": name])
        let status: PairStatus = try await request(path: "/v1/pair", body: body)
        guard status.hostID == host.hostID else { throw DuckyError.invalidResponse }
        return status
    }
    /// Asks a Mac on the signed-in account to list this iPhone as pending; the owner still approves it there.
    /// Commit, learn the Mac's nonce, then reveal: the Mac shows its code only after the reveal.
    public func claimAccount(ticket: String) async throws -> PairStatus {
        guard AccountPairing.validTicket(ticket), let phoneNonce = host.phoneNonce, AccountPairing.validNonce(phoneNonce)
        else { throw DuckyError.invalidResponse }
        var fields: [String: Any] = ["ticket": ticket, "token": host.token, "commit": AccountPairing.commitment(phoneNonce: phoneNonce)]
        // Holding the Mac's nonce means this is a retry: the Mac answers 410 rather than
        // starting a new claim if the old one is gone.
        if host.macNonce != nil { fields["retry"] = true }
        let body = try JSONSerialization.data(withJSONObject: fields)
        let status: PairStatus = try await request(path: "/v1/pair/account", body: body)
        guard status.hostID == host.hostID else { throw DuckyError.invalidResponse }
        if status.status == "pending" {
            guard AccountPairing.validNonce(status.macNonce) else { throw DuckyError.invalidResponse }
            // Checked before the reveal, so the phone nonce never goes out against a new Mac nonce.
            if let saved = host.macNonce, status.macNonce != saved { throw DuckyError.macNonceChanged }
            struct Revealed: Decodable { let status: String }
            let reveal = try JSONSerialization.data(withJSONObject: ["token": host.token, "nonce": phoneNonce])
            let _: Revealed = try await request(path: "/v1/pair/account/reveal", body: reveal)
        }
        return status
    }
    public func pairingStatus() async throws -> PairStatus {
        let status: PairStatus = try await request(path: "/v1/pair/status")
        guard status.hostID == host.hostID else { throw DuckyError.invalidResponse }
        return status
    }
    public func snapshot(cursor: String?) async throws -> HostSnapshot {
        let result: HostSnapshot
        do { result = try await request(path: "/v2/snapshot", query: cursor.map { [URLQueryItem(name: "cursor", value: $0)] } ?? []) }
        catch DuckyError.unavailable(404) {
            result = try await request(path: "/v1/snapshot", query: cursor.map { [URLQueryItem(name: "cursor", value: $0)] } ?? [])
        }
        try result.validate(hostID: host.hostID)
        return result
    }
    /// Waits until the Mac has something newer than `cursor`, or about 25 s.
    public func events(cursor: String) async throws -> EventsResult {
        let result: EventsResult = try await request(path: "/v2/events", query: [URLQueryItem(name: "cursor", value: cursor)],
                                                     deadline: Self.eventsDeadline)
        try result.validate(hostID: host.hostID)
        return result
    }
    static let eventsDeadline: TimeInterval = 35
    public func conversation(sessionID: String) async throws -> ConversationSnapshot {
        let result: ConversationSnapshot = try await request(path: "/v2/conversation", query: [URLQueryItem(name: "session_id", value: sessionID)])
        try result.validate(hostID: host.hostID, sessionID: sessionID)
        return result
    }
    public func send(_ message: OutgoingMessage) async throws -> MessageReceipt {
        guard !OutgoingMessage.startsWithLocalCommand(message.text) else { throw DuckyError.localCommandUnavailable }
        guard OutgoingMessage.validText(message.text), !message.sendContext.isEmpty,
              UUID(uuidString: message.requestID) != nil else { throw DuckyError.invalidResponse }
        let body = try JSONSerialization.data(withJSONObject: ["session_id": message.sessionID,
            "send_context": message.sendContext, "request_id": message.requestID, "text": message.text])
        let result: ReceiptResponse = try await request(path: "/v2/messages", body: body)
        try result.validate(hostID: host.hostID, sessionID: message.sessionID, requestID: message.requestID)
        return result.receipt
    }
    /// Home's waiting agents and recent merges. The Mac reads merges from local clones,
    /// which can take a while the first time, so this waits longer than a status read.
    public func home() async throws -> HomeDigest {
        let result: HomeDigest = try await request(path: "/v2/home", deadline: 30)
        try result.validate(hostID: host.hostID)
        return result
    }
    public func oracleChat() async throws -> OracleChat {
        let result: OracleChat = try await request(path: "/v2/oracle-chat")
        try result.validate(hostID: host.hostID)
        return result
    }
    /// "@agent text" from Ask DuckTerm: into that agent's inbox, kept in the shared chat.
    public func sendOracleChat(sessionID: String, text: String, requestID: String) async throws -> OracleChat {
        let body = try JSONSerialization.data(withJSONObject: ["session_id": sessionID, "text": text, "request_id": requestID])
        let result: OracleChat = try await request(path: "/v2/oracle-chat", body: body)
        try result.validate(hostID: host.hostID)
        return result
    }
    /// The dashboard's Clear: empties the chat history on the Mac.
    public func clearOracleChat() async throws -> OracleChat {
        let result: OracleChat = try await request(path: "/v2/oracle-chat/clear", body: Data("{}".utf8))
        try result.validate(hostID: host.hostID)
        return result
    }
    /// Hands the Mac the key it seals this phone's pushes under, over the pinned connection.
    public func registerPushKey(_ key: String, notify: NotificationSettings?) async throws {
        struct Answer: Decodable { let push: Bool }
        var body: [String: Any] = ["key": key]
        if let notify { body["notify"] = notify.payload }
        let _: Answer = try await request(path: "/v2/push-key", body: JSONSerialization.data(withJSONObject: body))
    }
    public func receipt(requestID: String, sessionID: String) async throws -> MessageReceipt {
        let result: ReceiptResponse = try await request(path: "/v2/messages", query: [URLQueryItem(name: "request_id", value: requestID)])
        try result.validate(hostID: host.hostID, sessionID: sessionID, requestID: requestID)
        return result.receipt
    }
    public func analysisContext(scope: AnalysisScope) async throws -> AnalysisContext {
        try scope.validate()
        struct Body: Encodable { let scope: AnalysisScope }
        let result: AnalysisContext = try await request(path: "/v2/analysis/context", body: JSONEncoder().encode(Body(scope: scope)))
        try result.validate(hostID: host.hostID, scope: scope)
        return result
    }
    public func askAnalysis(_ submission: AnalysisSubmission, scope: AnalysisScope) async throws -> AnalysisReceipt {
        try submission.validate(); try scope.validate()
        let result: AnalysisResponse = try await request(path: "/v2/analysis/questions", body: JSONEncoder().encode(submission))
        try result.validate(hostID: host.hostID, scope: scope, submission: submission)
        return result.receipt
    }
    public func analysisReceipt(requestID: String, scope: AnalysisScope) async throws -> AnalysisReceipt {
        guard AnalysisSubmission.validID(requestID) else { throw DuckyError.invalidResponse }
        let result: AnalysisResponse = try await request(path: "/v2/analysis/questions", query: [URLQueryItem(name: "request_id", value: requestID)])
        try result.validate(hostID: host.hostID, scope: scope, requestID: requestID)
        return result.receipt
    }
    public func close() {
        lock.lock()
        closed = true
        let active = Array(sessions.values) + Array(readSessions.values)
        sessions.removeAll(); readSessions.removeAll()
        lock.unlock()
        active.forEach { $0.invalidateAndCancel() }
    }
    static func messageRejection(_ data: Data) -> DuckyError {
        struct Rejection: Decodable { let error: String }
        if data.count <= 4096,
           let response = try? JSONDecoder().decode(Rejection.self, from: data),
           response.error == "local_command_unavailable" {
            return .localCommandUnavailable
        }
        return .unavailable(400)
    }
    private func register(_ session: URLSession, id: UUID) throws {
        lock.lock(); defer { lock.unlock() }
        guard !closed else { throw CancellationError() }
        sessions[id] = session
    }
    private func readSession(address: String, delegate: PinnedConnection, relay: RelayRoute?) throws -> URLSession {
        lock.lock(); defer { lock.unlock() }
        guard !closed else { throw CancellationError() }
        if let session = readSessions[address] { return session }
        let config = Self.configuration(relay: relay)
        config.timeoutIntervalForRequest = Self.eventsDeadline
        config.timeoutIntervalForResource = Self.eventsDeadline + 5
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        readSessions[address] = session
        return session
    }
    private static func configuration(relay: RelayRoute?) -> URLSessionConfiguration {
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.waitsForConnectivity = false
        if let relay, #available(iOS 17, macOS 14, *) {
            var proxy = ProxyConfiguration(httpCONNECTProxy: .hostPort(host: .init(relay.host), port: .init(integerLiteral: UInt16(relay.port))),
                                           tlsOptions: relay.proxyTLS)
            proxy.applyCredential(username: relay.deviceID, password: relay.token)
            config.proxyConfigurations = [proxy]
        } else {
            // An explicit empty dictionary selects a direct connection. Proxy-disable
            // keys such as HTTPSEnable are macOS-only; nil would instead inherit the
            // device's proxy settings.
            config.connectionProxyDictionary = [:]
        }
        return config
    }
    private func remove(_ id: UUID) {
        lock.lock(); defer { lock.unlock() }
        sessions.removeValue(forKey: id)
    }
    private func request<T: Decodable>(path: String, body: Data? = nil, query: [URLQueryItem] = [],
                                       deadline budget: TimeInterval = 10) async throws -> T {
        guard let relay, #available(iOS 17, macOS 14, *) else {
            return try await local(path: path, body: body, query: query, deadline: budget)
        }
        let started = ProcessInfo.processInfo.systemUptime
        func remaining() throws -> TimeInterval {
            let left = budget - (ProcessInfo.processInfo.systemUptime - started)
            guard left > 0 else { throw URLError(.timedOut) }
            return left
        }
        func via(_ relayed: Bool) async throws -> T {
            let result: T = relayed
                ? try await attempt(path: path, body: body, query: query, address: RelayRoute.target(hostID: host.hostID),
                                    relay: relay, timeout: try remaining())
                : try await local(path: path, body: body, query: query, deadline: try remaining())
            lock.withLock { preferRelay = relayed }
            return result
        }
        // A send must reach the Mac at most once, and a long poll on both routes would
        // double the wait: both use the last route that worked, and try the other only
        // when this one never connected.
        if body != nil || path == "/v2/events" {
            let relayFirst = lock.withLock { preferRelay }
            do { return try await via(relayFirst) }
            catch let error as URLError where Self.neverConnected.contains(error.code) {
                return try await via(!relayFirst)
            }
        }
        // Reads race: the LAN gets a head start so it wins on the same Wi-Fi, and any
        // answer from the Mac itself, even a refusal, settles the race.
        let headStart: UInt64 = lock.withLock { preferRelay } ? 300_000_000 : 1_000_000_000
        return try await withThrowingTaskGroup(of: Result<T, Error>.self) { group in
            group.addTask { await Self.outcome { try await via(false) } }
            group.addTask {
                try await Task.sleep(nanoseconds: headStart)
                return await Self.outcome { try await via(true) }
            }
            var failure: Error?
            for try await outcome in group {
                switch outcome {
                case .success(let value): group.cancelAll(); return value
                case .failure(let error as URLError): failure = failure ?? error
                case .failure(let error): group.cancelAll(); throw error
                }
            }
            throw failure ?? URLError(.cannotConnectToHost)
        }
    }
    private static func outcome<T>(_ body: () async throws -> T) async -> Result<T, Error> {
        do { return .success(try await body()) } catch { return .failure(error) }
    }
    /// Errors raised before any request byte left the phone, so the other route can't deliver twice.
    static let neverConnected: Set<URLError.Code> = [.cannotConnectToHost, .cannotFindHost, .dnsLookupFailed, .notConnectedToInternet]

    private func local<T: Decodable>(path: String, body: Data?, query: [URLQueryItem], deadline budget: TimeInterval) async throws -> T {
        try Task.checkCancellation()
        let addresses: [String]
        do {
            addresses = try await LocalEndpoint.addresses(for: host.url, resolver: resolver)
        } catch let error as URLError where error.code == .cannotFindHost {
            // Bonjour answers go missing on busy Wi-Fi. The name is still resolved first every
            // time; only a miss falls back to the last address that passed the pin.
            guard let last = lock.withLock({ lastAddress }) else { throw error }
            addresses = [last]
        }
        let deadline = ProcessInfo.processInfo.systemUptime + budget
        for (index, address) in addresses.enumerated() {
            try Task.checkCancellation()
            let remaining = deadline - ProcessInfo.processInfo.systemUptime
            guard remaining > 0 else { throw URLError(.timedOut) }
            do {
                let result: T = try await attempt(path: path, body: body, query: query, address: address,
                                                  relay: nil, timeout: remaining)
                lock.withLock { lastAddress = address }
                return result
            } catch let error as URLError where index + 1 < addresses.count &&
                        [.cannotConnectToHost, .notConnectedToInternet].contains(error.code) {
                // Only failures to establish a connection can try another private result.
                // Never replay after TLS failure, timeout, HTTP response or partial delivery.
                continue
            }
        }
        throw URLError(.cannotConnectToHost)
    }
    private func attempt<T: Decodable>(path: String, body: Data?, query: [URLQueryItem], address: String,
                                       relay: RelayRoute?, timeout: TimeInterval) async throws -> T {
        var parts = URLComponents(url: host.url, resolvingAgainstBaseURL: false)!
        parts.host = address.contains(":") ? "[\(address)]" : address
        parts.path = path
        parts.queryItems = query.isEmpty ? nil : query
        guard let url = parts.url,
              relay != nil || LocalEndpoint.privateLiteral(LocalEndpoint.hostname(url)) != nil else { throw DuckyError.invalidInvitation }
        var request = URLRequest(url: url)
        request.httpMethod = body == nil ? "GET" : "POST"
        request.httpBody = body
        request.setValue("Ducky " + host.token, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.timeoutInterval = path == "/v2/events" ? timeout : min(8, timeout)
        let delegate = PinnedConnection(address: address, relayed: relay != nil, port: host.url.port!,
                                        tlsName: host.tlsName ?? LocalEndpoint.hostname(host.url),
                                        certificateSHA256: host.certificateSHA256)
        let session: URLSession
        let id = UUID()
        if body == nil {
            session = try readSession(address: address, delegate: delegate, relay: relay)
        } else {
            let config = Self.configuration(relay: relay)
            config.timeoutIntervalForRequest = min(8, timeout)
            config.timeoutIntervalForResource = timeout
            session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
            try register(session, id: id)
        }
        defer { if body != nil { session.invalidateAndCancel(); remove(id) } }
        let (bytes, response) = try await session.bytes(for: request, delegate: delegate)
        defer { bytes.task.cancel() }
        guard let http = response as? HTTPURLResponse else { throw DuckyError.invalidResponse }
        if http.statusCode == 400, path == "/v2/messages", body != nil {
            var rejection = Data()
            do {
                for try await byte in bytes {
                    guard rejection.count < 4096 else { throw DuckyError.invalidResponse }
                    rejection.append(byte)
                }
            } catch { throw DuckyError.unavailable(400) }
            throw Self.messageRejection(rejection)
        }
        if path.hasPrefix("/v2/analysis/") {
            let expected = path == "/v2/analysis/questions" && body != nil ? 202 : 200
            if http.statusCode != expected {
                var rejection = Data()
                do {
                    for try await byte in bytes {
                        guard rejection.count < 4096 else { throw DuckyError.invalidResponse }
                        rejection.append(byte)
                    }
                } catch { throw AnalysisServiceError(status: http.statusCode, reason: nil) }
                throw AnalysisServiceError(status: http.statusCode,
                    reason: (try? JSONDecoder().decode(AnalysisRejection.self, from: rejection))?.error)
            }
        }
        guard (200..<300).contains(http.statusCode) else { throw DuckyError.unavailable(http.statusCode) }
        var data = Data()
        for try await byte in bytes {
            guard data.count < 2 * 1024 * 1024 else { throw DuckyError.invalidResponse }
            data.append(byte)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}

/// One immutable trust decision per literal connection, even if DNS changes or
/// another refresh runs concurrently. No credential is sent before this succeeds.
private final class PinnedConnection: NSObject, URLSessionDelegate, URLSessionTaskDelegate {
    let address: String
    /// Through the relay the challenge names the relay target, which never resolves to an address.
    let relayed: Bool
    let port: Int
    let tlsName: String
    let certificateSHA256: String
    init(address: String, relayed: Bool, port: Int, tlsName: String, certificateSHA256: String) {
        self.address = address; self.relayed = relayed; self.port = port; self.tlsName = tlsName; self.certificateSHA256 = certificateSHA256
    }
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge, completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        urlSession(session, didReceive: challenge, completionHandler: completionHandler)
    }
    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge, completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let challenged = challenge.protectionSpace.host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              (relayed ? challenged == address : LocalEndpoint.privateLiteral(challenged) == address),
              challenge.protectionSpace.port == port,
              let trust = challenge.protectionSpace.serverTrust,
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let certificate = chain.first else {
            completionHandler(.cancelAuthenticationChallenge, nil); return
        }
        let data = SecCertificateCopyData(certificate) as Data
        let hash = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        guard hash == certificateSHA256 else { completionHandler(.cancelAuthenticationChallenge, nil); return }
        // The leaf pin selects the sole anchor. Expiry and the original invited TLS
        // identity still apply; the current DHCP address is never substituted for it.
        SecTrustSetNetworkFetchAllowed(trust, false)
        SecTrustSetAnchorCertificates(trust, [certificate] as CFArray)
        SecTrustSetAnchorCertificatesOnly(trust, true)
        SecTrustSetPolicies(trust, SecPolicyCreateSSL(true, tlsName as CFString))
        guard SecTrustEvaluateWithError(trust, nil) else { completionHandler(.cancelAuthenticationChallenge, nil); return }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }
}
