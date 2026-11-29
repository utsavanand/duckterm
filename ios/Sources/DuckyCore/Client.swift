import CryptoKit
import Foundation
import Security

/// A pinned local host and three fixed protocol routes; no generic command API.
public final class DuckyClient {
    public let host: PairedHost
    private let resolver: LocalEndpoint.Resolver
    private let lock = NSLock()
    private var sessions: [UUID: URLSession] = [:]
    // Reads share one kept-alive connection per address instead of a TLS handshake each.
    // Sends never ride a kept connection, so a stale one can't fail a message mid-delivery.
    private var readSessions: [String: URLSession] = [:]
    private var closed = false
    private var lastAddress: String?
    private struct AnalysisRejection: Decodable { let error: String }

    public convenience init(host: PairedHost) throws {
        try self.init(host: host, resolver: LocalEndpoint.resolve)
    }

    init(host: PairedHost, resolver: @escaping LocalEndpoint.Resolver) throws {
        guard Invitation.validEndpoint(host.url), LocalEndpoint.validTLSName(host.tlsName, for: host.url),
              host.certificateSHA256.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil,
              host.token.range(of: "^[A-Za-z0-9_-]{43,128}$", options: .regularExpression) != nil else { throw DuckyError.invalidInvitation }
        self.host = host; self.resolver = resolver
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
    private func readSession(address: String, delegate: PinnedConnection) throws -> URLSession {
        lock.lock(); defer { lock.unlock() }
        guard !closed else { throw CancellationError() }
        if let session = readSessions[address] { return session }
        let config = Self.configuration()
        config.timeoutIntervalForRequest = Self.eventsDeadline
        config.timeoutIntervalForResource = Self.eventsDeadline + 5
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        readSessions[address] = session
        return session
    }
    private static func configuration() -> URLSessionConfiguration {
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.waitsForConnectivity = false
        // An explicit empty dictionary selects a direct connection. Proxy-disable
        // keys such as HTTPSEnable are macOS-only; nil would instead inherit the
        // device's proxy settings.
        config.connectionProxyDictionary = [:]
        return config
    }
    private func remove(_ id: UUID) {
        lock.lock(); defer { lock.unlock() }
        sessions.removeValue(forKey: id)
    }
    private func request<T: Decodable>(path: String, body: Data? = nil, query: [URLQueryItem] = [],
                                       deadline budget: TimeInterval = 10) async throws -> T {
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
                                                  timeout: remaining)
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
    private func attempt<T: Decodable>(path: String, body: Data?, query: [URLQueryItem], address: String, timeout: TimeInterval) async throws -> T {
        var parts = URLComponents(url: host.url, resolvingAgainstBaseURL: false)!
        parts.host = address.contains(":") ? "[\(address)]" : address
        parts.path = path
        parts.queryItems = query.isEmpty ? nil : query
        guard let url = parts.url, LocalEndpoint.privateLiteral(LocalEndpoint.hostname(url)) != nil else { throw DuckyError.invalidInvitation }
        var request = URLRequest(url: url)
        request.httpMethod = body == nil ? "GET" : "POST"
        request.httpBody = body
        request.setValue("Ducky " + host.token, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.timeoutInterval = path == "/v2/events" ? timeout : min(8, timeout)
        let delegate = PinnedConnection(address: address, port: host.url.port!,
                                        tlsName: host.tlsName ?? LocalEndpoint.hostname(host.url),
                                        certificateSHA256: host.certificateSHA256)
        let session: URLSession
        let id = UUID()
        if body == nil {
            session = try readSession(address: address, delegate: delegate)
        } else {
            let config = Self.configuration()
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
    let port: Int
    let tlsName: String
    let certificateSHA256: String
    init(address: String, port: Int, tlsName: String, certificateSHA256: String) {
        self.address = address; self.port = port; self.tlsName = tlsName; self.certificateSHA256 = certificateSHA256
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
              LocalEndpoint.privateLiteral(challenged) == address, challenge.protectionSpace.port == port,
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
