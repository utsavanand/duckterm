import Foundation

struct DuckyPairingDevice: Decodable, Equatable {
    let id: String
    let name: String
    let expiresAt: Int?
    let capabilities: [String]?
    let rePair: Bool?
    let authorizationRevision: Int?
    /// Account claims: the login the phone signed in with, and the code both screens show.
    let login: String?
    let code: String?
    /// Account claims: what the owner signs with Touch ID to allow this phone.
    let challenge: String?
    init(id: String, name: String, expiresAt: Int?, capabilities: [String]? = nil,
         rePair: Bool? = nil, authorizationRevision: Int? = nil, login: String? = nil, code: String? = nil,
         challenge: String? = nil) {
        self.id = id; self.name = name; self.expiresAt = expiresAt; self.capabilities = capabilities
        self.rePair = rePair; self.authorizationRevision = authorizationRevision; self.login = login; self.code = code
        self.challenge = challenge
    }
    enum CodingKeys: String, CodingKey {
        case id, name, capabilities, login, code, challenge
        case expiresAt = "expires_at", rePair = "re_pair", authorizationRevision = "authorization_revision"
    }
    var grantedCapabilities: Set<String> { Set(capabilities ?? ["status:read"]) }
    var valid: Bool {
        id.range(of: "^[a-f0-9]{32}\\z", options: .regularExpression) != nil &&
            !name.isEmpty && name.count <= 80 && name.unicodeScalars.allSatisfy {
                ![.control, .format, .lineSeparator, .paragraphSeparator].contains($0.properties.generalCategory)
            } && (capabilities == nil || (Set(capabilities!).count == capabilities!.count &&
                grantedCapabilities.isSubset(of: DuckyPairingModel.knownCapabilities))) &&
            (authorizationRevision == nil || (authorizationRevision! >= 0 && authorizationRevision! < Int.max)) &&
            (rePair != true || (capabilities != nil && authorizationRevision != nil)) &&
            (login == nil || DuckyAccount.validLogin(login!)) &&
            (code == nil || code!.range(of: "^[0-9]{4}\\z", options: .regularExpression) != nil) &&
            // The prompt must name the phone and code this window shows, never another.
            (challenge == nil || ApprovalSigner.parseAllow(challenge!) == .init(device: id, name: name, login: login ?? "", code: code ?? ""))
    }
}

struct DuckyPairingAvailability: Equatable {
    let folder: Bool
    let oracle: Bool
    init(edition: DesktopEdition?) {
        folder = ["code", "full"].contains(edition?.id ?? "") && edition?.includes("folder_chat") == true
        oracle = edition?.id == "full" && edition?.includes("oracle") == true
    }
    var showsQuestions: Bool { folder || oracle }
}

struct DuckyPairingInvitation: Equatable {
    let link: String
    let expiresAt: Int
}

enum DuckyPairingEvent: Equatable {
    case invitation(DuckyPairingInvitation), pending(DuckyPairingDevice)
    case approved(DuckyPairingDevice), denied(DuckyPairingDevice)
    case expired(pending: Bool), error(String), cancelled
    case signInCode(String, URL), signInBrowser(URL), signedIn(String)
    case claims(login: String?, devices: [DuckyPairingDevice], pausedUntil: Int? = nil)

    static func decode(_ data: Data) throws -> Self {
        struct Frame: Decodable {
            let version: Int
            let state: String
            var link: String?
            var expires_at: Int?
            var device: DuckyPairingDevice?
            var phase: String?
            var code: String?
            var user_code: String?
            var verification_uri: String?
            var url: String?
            var login: String?
            var devices: [DuckyPairingDevice]?
            var paused_until: Int?
        }
        guard data.count <= 8192 else { throw Failure.invalid }
        let frame = try JSONDecoder().decode(Frame.self, from: data)
        guard frame.version == 1 else { throw Failure.invalid }
        switch frame.state {
        case "invitation":
            guard let link = frame.link, link.utf8.count <= 4096,
                  let url = URLComponents(string: link), url.scheme == "ducky", url.host == "pair",
                  url.user == nil, url.password == nil, url.port == nil, url.path.isEmpty, url.fragment == nil,
                  url.queryItems?.count == 1, let item = url.queryItems?.first, item.name == "invite",
                  let value = item.value, !value.isEmpty,
                  value.range(of: "^[A-Za-z0-9_-]+\\z", options: .regularExpression) != nil,
                  let expiry = frame.expires_at else { throw Failure.invalid }
            return .invitation(.init(link: link, expiresAt: expiry))
        case "pending", "approved", "denied":
            guard let device = frame.device, device.valid else { throw Failure.invalid }
            if frame.state == "pending" {
                guard device.expiresAt != nil else { throw Failure.invalid }
                return .pending(device)
            }
            return frame.state == "approved" ? .approved(device) : .denied(device)
        case "expired":
            guard ["invitation", "pending"].contains(frame.phase) else { throw Failure.invalid }
            return .expired(pending: frame.phase == "pending")
        case "error":
            guard let code = frame.code,
                  ["setup_unavailable", "listener_unavailable", "pairing_busy", "invalid_command", "approval_unavailable", "pairing_failed", "touch_id_required",
                   "signin_unavailable", "signin_expired", "service_unavailable"].contains(code) else { throw Failure.invalid }
            return .error(code)
        case "cancelled": return .cancelled
        case "code":
            // Only GitHub's own device page may be opened in the owner's browser.
            guard let code = frame.user_code, code.range(of: "^[A-Z0-9]{4}-[A-Z0-9]{4}\\z", options: .regularExpression) != nil,
                  frame.verification_uri == "https://github.com/login/device",
                  let url = URL(string: "https://github.com/login/device") else { throw Failure.invalid }
            return .signInCode(code, url)
        case "browser":
            // Only the sign-in service's own start page, carrying nothing but the PKCE challenge.
            guard let text = frame.url, let parts = URLComponents(string: text), parts.scheme == "https",
                  parts.host?.isEmpty == false, parts.user == nil, parts.password == nil, parts.fragment == nil,
                  parts.path == "/v1/auth/apple/start", parts.queryItems?.count == 1,
                  let item = parts.queryItems?.first, item.name == "challenge",
                  item.value?.range(of: "^[A-Za-z0-9_-]{43}\\z", options: .regularExpression) != nil,
                  let url = parts.url else { throw Failure.invalid }
            return .signInBrowser(url)
        case "signed_in":
            guard let login = frame.login, DuckyAccount.validLogin(login) else { throw Failure.invalid }
            return .signedIn(login)
        case "claims":
            guard let devices = frame.devices, devices.count <= 4,
                  devices.allSatisfy({ $0.valid && $0.code != nil && $0.login != nil && $0.expiresAt != nil }),
                  frame.login.map(DuckyAccount.validLogin) ?? true,
                  (frame.paused_until ?? 1) > 0 else { throw Failure.invalid }
            return .claims(login: frame.login, devices: devices, pausedUntil: frame.paused_until)
        default: throw Failure.invalid
        }
    }
    enum Failure: Error { case invalid }
}

/// Bounded JSONL decoding also handles partial pipe reads without logging secrets.
struct DuckyPairingFrames {
    private var buffer = Data()
    private var total = 0
    /// A ceremony is a handful of frames; the account watcher sends one per change for as long as the app runs.
    var limit = 65536
    mutating func append(_ bytes: Data) throws -> [DuckyPairingEvent] {
        total += bytes.count
        guard total <= limit else { throw DuckyPairingEvent.Failure.invalid }
        buffer.append(bytes)
        var events: [DuckyPairingEvent] = []
        while let newline = buffer.firstIndex(of: 10) {
            events.append(try DuckyPairingEvent.decode(Data(buffer[..<newline])))
            buffer.removeSubrange(...newline)
        }
        guard buffer.count <= 8192 else { throw DuckyPairingEvent.Failure.invalid }
        return events
    }
    var complete: Bool { buffer.isEmpty }
}

@MainActor
protocol DuckyPairingTransport: AnyObject {
    var onEvent: ((DuckyPairingEvent) -> Void)? { get set }
    func start() async throws
    func send(action: String, deviceID: String?, capabilities: [String]?, signature: String?) throws
    func cancel()
}

extension DuckyPairingTransport {
    func send(action: String, deviceID: String?) throws {
        try send(action: action, deviceID: deviceID, capabilities: nil, signature: nil)
    }
    func send(action: String, deviceID: String?, capabilities: [String]?) throws {
        try send(action: action, deviceID: deviceID, capabilities: capabilities, signature: nil)
    }
}

@MainActor
final class DuckyPairingModel {
    nonisolated static let conversationCapabilities: Set<String> = ["status:read", "conversation:read", "session:send"]
    nonisolated static let knownCapabilities = conversationCapabilities.union(["analysis:folder", "analysis:oracle"])
    enum State: Equatable {
        case opening, invitation(DuckyPairingInvitation), pending(DuckyPairingDevice)
        case approved(DuckyPairingDevice), denied, expired(pending: Bool), error(String), closed
    }
    private(set) var state: State = .opening
    private(set) var busy = false
    private var selectedCapabilities: Set<String> = ["status:read"]
    var allowsConversations: Bool { !selectedCapabilities.isDisjoint(with: ["conversation:read", "session:send"]) }
    var allowsFolderQuestions: Bool { selectedCapabilities.contains("analysis:folder") }
    var allowsOracleQuestions: Bool { selectedCapabilities.contains("analysis:oracle") }
    var availability: DuckyPairingAvailability { .init(edition: verifiedEdition()) }
    var onChange: (() -> Void)?
    private let makeTransport: () -> DuckyPairingTransport
    private let authenticate: (String) async -> Bool
    /// Signs an account claim's challenge with the Secure Enclave key: nil when the
    /// owner cancels, an error when this Mac can't sign at all.
    private let sign: (String) async throws -> String?
    private let cancelAuthentication: () -> Void
    private let now: () -> Date
    private let verifiedEdition: () -> DesktopEdition?
    /// False for an account claim: the phone is already waiting, so there is no invitation.
    let expectsInvitation: Bool
    private var transport: DuckyPairingTransport?
    private var authentication: Task<Void, Never>?
    private var generation = 0
    private var invitationExpiry: Int?
    private var decision: String?
    private var decisionCapabilities: Set<String>?
    private var startedAt: Date?
    private var decisionSentAt: Date?

    init(makeTransport: @escaping () -> DuckyPairingTransport,
         authenticate: @escaping (String) async -> Bool,
         sign: @escaping (String) async throws -> String? = DuckyPairingModel.enclaveSignature,
         cancelAuthentication: @escaping () -> Void = {}, now: @escaping () -> Date = Date.init,
         verifiedEdition: @escaping () -> DesktopEdition? = { nil }, expectsInvitation: Bool = true) {
        self.makeTransport = makeTransport; self.authenticate = authenticate; self.sign = sign
        self.cancelAuthentication = cancelAuthentication; self.now = now
        self.verifiedEdition = verifiedEdition; self.expectsInvitation = expectsInvitation
    }

    func start() {
        stopTransport()
        generation += 1
        let current = generation
        state = .opening; busy = false; selectedCapabilities = ["status:read"]; decision = nil; decisionCapabilities = nil
        decisionSentAt = nil; invitationExpiry = nil; startedAt = now()
        let next = makeTransport()
        transport = next
        next.onEvent = { [weak self] event in
            guard let self, self.generation == current else { return }
            self.receive(event)
        }
        onChange?()
        Task { [weak self, weak next] in
            do { try await next?.start() }
            catch {
                guard let self, self.generation == current, self.state != .closed else { return }
                self.fail("pairing_failed")
            }
        }
    }

    func receive(_ event: DuckyPairingEvent) {
        guard state != .closed else { return }
        switch event {
        case .signInCode, .signInBrowser, .signedIn, .claims: fail("pairing_failed"); return
        case .invitation(let invitation):
            guard expectsInvitation, state == .opening, invitation.expiresAt <= Int(now().timeIntervalSince1970) + 605 else { fail("pairing_failed"); return }
            invitationExpiry = invitation.expiresAt
            state = .invitation(invitation)
        case .pending(let device):
            if expectsInvitation {
                guard case .invitation = state, device.valid, let expiry = device.expiresAt,
                      let invitationExpiry, expiry <= invitationExpiry else { fail("pairing_failed"); return }
            } else {
                guard state == .opening, device.valid, device.code != nil, let expiry = device.expiresAt,
                      expiry <= Int(now().timeIntervalSince1970) + 605 else { fail("pairing_failed"); return }
            }
            state = .pending(device)
            selectedCapabilities = device.rePair == true ? device.grantedCapabilities : ["status:read"]
            if !availability.folder { selectedCapabilities.remove("analysis:folder") }
            if !availability.oracle { selectedCapabilities.remove("analysis:oracle") }
        case .approved(let device):
            guard case .pending(let expected) = state, decision == "approve", expected.id == device.id,
                  expected.name == device.name, device.valid, device.grantedCapabilities == decisionCapabilities,
                  expected.authorizationRevision == nil || device.authorizationRevision == expected.authorizationRevision! + 1 else { fail("approval_unavailable"); return }
            state = .approved(device); busy = false; stopTransport()
        case .denied(let device):
            guard case .pending(let expected) = state, decision == "deny", expected.id == device.id else { fail("approval_unavailable"); return }
            state = .denied; busy = false; stopTransport()
        case .expired(let pending):
            state = .expired(pending: pending); busy = false; stopTransport()
        case .error(let code): fail(code); return
        case .cancelled:
            // A local expiry already selected its final view before cancelling stdin.
            if case .expired = state { return }
            close(); return
        }
        tick()
        onChange?()
    }

    static func enclaveSignature(_ challenge: String) async throws -> String? {
        guard ApprovalSigner.available else { throw ApprovalSigner.SignerError.unavailable }
        // A cancelled Touch ID prompt is an error here too; the owner can click Allow again.
        return try? await ApprovalSigner.sign(challenge)
    }

    func approve() {
        guard case .pending(let device) = state, !busy, valid(device) else { tick(); return }
        busy = true; onChange?()
        let current = generation
        let edition = verifiedEdition()
        guard (!allowsFolderQuestions || availability.folder), (!allowsOracleQuestions || availability.oracle) else { fail("approval_unavailable"); return }
        let scopes = selectedCapabilities.union(["status:read"])
        var words = ["view status"]
        if allowsConversations { words.append("use conversations") }
        if allowsFolderQuestions { words.append("ask folder questions") }
        if allowsOracleQuestions { words.append("ask Oracle questions") }
        let description = words.count == 1 ? words[0] : words.dropLast().joined(separator: ", ") + " and " + words.last!
        let reason = "allow \(device.name) to \(description)"
        authentication = Task { [weak self] in
            guard let self else { return }
            var signature: String?
            let accepted: Bool
            if device.login != nil {
                // A phone that asked through the account: the Python side allows it
                // only with this signature, so Touch ID is the gate, not this window.
                guard let challenge = device.challenge else { self.fail("touch_id_required"); return }
                do { signature = try await self.sign(ApprovalSigner.allowPayload(challenge, capabilities: Array(scopes))) }
                catch { self.fail("touch_id_required"); return }
                accepted = signature != nil
            } else {
                accepted = await self.authenticate(reason)
            }
            guard self.generation == current, self.state == .pending(device), self.decision == nil else { return }
            self.authentication = nil
            guard self.verifiedEdition() == edition else { self.fail("approval_unavailable"); return }
            guard self.valid(device) else { self.tick(); return }
            guard accepted, !Task.isCancelled else { self.busy = false; self.onChange?(); return }
            self.decision = "approve"; self.decisionCapabilities = scopes; self.decisionSentAt = self.now()
            do {
                guard let transport = self.transport else { throw DuckyPairingEvent.Failure.invalid }
                try transport.send(action: "approve", deviceID: device.id, capabilities: scopes.sorted(), signature: signature)
            }
            catch { self.fail("approval_unavailable") }
        }
    }

    func setAllowsConversations(_ allowed: Bool) {
        guard case .pending = state, !busy, decision == nil else { return }
        selectedCapabilities.subtract(["conversation:read", "session:send"])
        if allowed { selectedCapabilities.formUnion(Self.conversationCapabilities) }
        onChange?()
    }

    func setAllowsFolderQuestions(_ allowed: Bool) {
        setAnalysis("analysis:folder", allowed: allowed, available: availability.folder)
    }
    func setAllowsOracleQuestions(_ allowed: Bool) {
        setAnalysis("analysis:oracle", allowed: allowed, available: availability.oracle)
    }
    private func setAnalysis(_ scope: String, allowed: Bool, available: Bool) {
        guard case .pending = state, !busy, decision == nil, !allowed || available else { return }
        if allowed { selectedCapabilities.insert(scope) } else { selectedCapabilities.remove(scope) }
        onChange?()
    }

    func deny() {
        guard case .pending(let device) = state, decision == nil, valid(device) else { tick(); return }
        cancelAuthentication(); authentication?.cancel(); authentication = nil
        decision = "deny"; decisionSentAt = now(); busy = true; onChange?()
        do {
            guard let transport else { throw DuckyPairingEvent.Failure.invalid }
            try transport.send(action: "deny", deviceID: device.id)
        }
        catch { fail("approval_unavailable") }
    }

    func tick() {
        // Once an explicit decision was sent while valid, await its authoritative
        // result. A committed approval may arrive just after the local countdown.
        if let decisionSentAt, case .pending = state {
            if now().timeIntervalSince(decisionSentAt) > 5 { fail("approval_unavailable") }
            return
        }
        let expiry: Int
        let pending: Bool
        switch state {
        case .opening:
            if let startedAt, now().timeIntervalSince(startedAt) > 45 { fail("listener_unavailable") }
            return
        case .invitation(let invite): expiry = invite.expiresAt; pending = false
        case .pending(let device): expiry = device.expiresAt ?? 0; pending = true
        default: return
        }
        if now().timeIntervalSince1970 >= Double(expiry) {
            state = .expired(pending: pending); busy = false; stopTransport(); onChange?()
        }
    }

    func close() {
        generation += 1; state = .closed; busy = false
        stopTransport(); onChange?()
    }
    private func valid(_ device: DuckyPairingDevice) -> Bool {
        now().timeIntervalSince1970 < Double(device.expiresAt ?? 0)
    }
    private func fail(_ code: String) {
        state = .error(code); busy = false; stopTransport(); onChange?()
    }
    private func stopTransport() {
        cancelAuthentication(); authentication?.cancel(); authentication = nil
        transport?.onEvent = nil; transport?.cancel(); transport = nil
    }
}
