import CryptoKit
import Foundation
import LocalAuthentication
import Security

/// The owner's Approve key. A P-256 key in the Secure Enclave whose every
/// signature needs user presence (Touch ID, or the login password where there
/// is no sensor). The server holds the public key and accepts an approval only
/// with a signature over the exact challenge it issued, so a session holding
/// the install token still cannot approve.
///
/// The key's blob is only usable by this Mac's Secure Enclave and still asks
/// for Touch ID when used, so it can live in a plain file.
///
/// Binding is the security boundary, so it never goes over HTTP, where every
/// session's install token would reach it. The app writes the public key into
/// the server's home once, at launch, when no key is bound yet.
enum ApprovalSigner {
    static let header = "duckterm-approve v1"
    static let fields = ["repo", "github", "pr", "head", "folder", "release", "nonce", "expires"]

    struct Request: Equatable {
        let pr: String
        let github: String
        let head: String
        let folder: String

        /// Shown in the system prompt as "DuckTerm is trying to …". Built
        /// here from the signed payload, never from text the page supplies.
        /// The folder says what the approval is for: a workspace folder for a
        /// release, `autopilot` for an autopilot merge (or, with pr=auto-merge,
        /// for turning on auto-approve), `autopilot-handoff:<agent>` for a
        /// hand-off to an agent.
        var reason: String {
            let at = "PR #\(pr) in \(github) at \(head.prefix(7))"
            if folder == "autopilot", pr == Self.autoMerge {
                return "let autopilot merge low-risk PRs in \(github) without asking"
            }
            if folder == "autopilot" { return "merge \(at) for autopilot" }
            if folder.hasPrefix(Self.handoff) {
                let agent = String(folder.dropFirst(Self.handoff.count))
                let named = agent.range(of: "^[A-Za-z0-9 ._-]{1,40}\\z", options: .regularExpression) != nil
                return "hand \(at) to \(named ? agent : "an agent") to merge"
            }
            return "approve \(at): merge and release"
        }

        static let autoMerge = "auto-merge"
        static let handoff = "autopilot-handoff:"
    }

    /// Allowing a phone that asked through the account (`ducky claim --json`). The
    /// Python side refuses the approval without this signature, so an agent that
    /// drives the same command can't allow a phone without the owner.
    static let allowHeader = "duckterm-allow-phone v1"
    static let allowFields = ["device", "name", "login", "code", "nonce", "expires"]

    struct Allow: Equatable {
        let device: String
        let name: String
        let login: String
        let code: String
        /// Present in what the owner signs: the permissions chosen in the window.
        var capabilities: [String]? = nil

        var reason: String {
            guard let capabilities else { return "allow \(name) to use your agents (code \(code))" }
            var words = ["view status"]
            if !Set(capabilities).isDisjoint(with: ["conversation:read", "session:send"]) { words.append("use conversations") }
            if capabilities.contains("analysis:folder") { words.append("ask folder questions") }
            if capabilities.contains("analysis:oracle") { words.append("ask Oracle questions") }
            let list = words.count == 1 ? words[0] : words.dropLast().joined(separator: ", ") + " and " + words.last!
            return "allow \(name) to \(list) (code \(code))"
        }
    }

    /// The challenge from `ducky claim --json` plus the chosen permissions, which is what Approve signs.
    static func allowPayload(_ challenge: String, capabilities: [String]) -> String {
        challenge + "\ncapabilities=" + capabilities.sorted().joined(separator: ",")
    }

    enum SignerError: LocalizedError {
        case unavailable, malformed
        var errorDescription: String? {
            switch self {
            case .unavailable: return "This Mac has no Secure Enclave for Touch ID approval"
            case .malformed: return "That is not an approval challenge from this DuckTerm"
            }
        }
    }

    /// Parses a challenge exactly as the server writes it; anything else is refused.
    static func parse(_ payload: String) -> Request? {
        guard payload.utf8.count <= 4096 else { return nil }
        let lines = payload.components(separatedBy: "\n")
        guard lines.count == fields.count + 1, lines[0] == header else { return nil }
        var values: [String: String] = [:]
        for (name, line) in zip(fields, lines.dropFirst()) {
            guard line.hasPrefix(name + "=") else { return nil }
            let value = String(line.dropFirst(name.count + 1))
            guard !value.isEmpty else { return nil }
            values[name] = value
        }
        // turning on auto-approve signs the setup's sha256, not a pull request's commit
        guard let pr = values["pr"], let folder = values["folder"] else { return nil }
        let autoMerge = pr == Request.autoMerge && folder == "autopilot"
        guard autoMerge || (!pr.isEmpty && pr.allSatisfy(\.isNumber)),
              let head = values["head"], head.count == (autoMerge ? 64 : 40), head.allSatisfy(\.isHexDigit),
              let github = values["github"], github.split(separator: "/").count == 2 else { return nil }
        return Request(pr: pr, github: github, head: head, folder: folder)
    }

    static func parseAllow(_ payload: String) -> Allow? {
        guard payload.utf8.count <= 4096 else { return nil }
        var lines = payload.components(separatedBy: "\n")
        var scopes: [String]?
        if lines.count == allowFields.count + 2, let last = lines.last, last.hasPrefix("capabilities=") {
            let listed = last.dropFirst("capabilities=".count).split(separator: ",").map(String.init)
            guard !listed.isEmpty, Set(listed).count == listed.count,
                  Set(listed).isSubset(of: DuckyPairingModel.knownCapabilities) else { return nil }
            scopes = listed; lines.removeLast()
        }
        guard lines.count == allowFields.count + 1, lines[0] == allowHeader else { return nil }
        var values: [String: String] = [:]
        for (name, line) in zip(allowFields, lines.dropFirst()) {
            guard line.hasPrefix(name + "=") else { return nil }
            let value = String(line.dropFirst(name.count + 1))
            guard !value.isEmpty else { return nil }
            values[name] = value
        }
        guard let device = values["device"], device.range(of: "^[a-f0-9]{32}\\z", options: .regularExpression) != nil,
              let code = values["code"], code.range(of: "^[0-9]{4}\\z", options: .regularExpression) != nil,
              let name = values["name"], let login = values["login"],
              values["nonce"]?.range(of: "^[a-f0-9]{32}\\z", options: .regularExpression) != nil,
              values["expires"]?.allSatisfy(\.isNumber) == true else { return nil }
        return Allow(device: device, name: name, login: login, code: code, capabilities: scopes)
    }

    static var available: Bool { SecureEnclave.isAvailable }

    static var keyURL: URL {
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return keyURL(support: support, edition: AppIdentity.edition, isTest: AppIdentity.isTest)
    }

    /// Storage identities predate the public names. Keep the original directory
    /// for both existing and fresh installs: no key migration, copying or rebinding.
    /// Lite and Code must remain distinct even though both display Fjord Teams.
    static func keyURL(support: URL, edition: String?, isTest: Bool) -> URL {
        let directory: String
        switch edition {
        case "lite": directory = "DuckTerm Lite"
        case "code": directory = "DuckTerm Code"
        default: directory = "DuckTerm"
        }
        return support.appendingPathComponent(directory + (isTest ? " Test" : ""))
            .appendingPathComponent("approval-key.se")
    }

    private static func loadOrCreate(context: LAContext? = nil) throws -> SecureEnclave.P256.Signing.PrivateKey {
        guard SecureEnclave.isAvailable else { throw SignerError.unavailable }
        if let blob = try? Data(contentsOf: keyURL) {
            return try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: blob, authenticationContext: context)
        }
        var error: Unmanaged<CFError>?
        guard let access = SecAccessControlCreateWithFlags(
            nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, [.privateKeyUsage, .userPresence], &error
        ) else { throw error!.takeRetainedValue() as Error }
        let key = try SecureEnclave.P256.Signing.PrivateKey(accessControl: access, authenticationContext: context)
        try FileManager.default.createDirectory(at: keyURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        try key.dataRepresentation.write(to: keyURL, options: [.atomic])
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: keyURL.path)
        return key
    }

    /// The file the server reads the bound key from.
    static func boundKeyURL(environment: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        let home = environment["DUCKTERM_HOME"] ?? (NSHomeDirectory() + "/.duckterm")
        return URL(fileURLWithPath: home).appendingPathComponent("approval-key.pem")
    }

    static func pem(_ der: Data) -> String {
        let body = der.base64EncodedString()
        let lines = stride(from: 0, to: body.count, by: 64).map { start -> String in
            let from = body.index(body.startIndex, offsetBy: start)
            return String(body[from..<(body.index(from, offsetBy: 64, limitedBy: body.endIndex) ?? body.endIndex)])
        }
        return (["-----BEGIN PUBLIC KEY-----"] + lines + ["-----END PUBLIC KEY-----", ""]).joined(separator: "\n")
    }

    /// The server's fingerprint format: the first 16 hex digits of SHA-256 over
    /// the DER key, in groups of four.
    static func fingerprint(_ der: Data) -> String {
        let hex = SHA256.hash(data: der).map { String(format: "%02x", $0) }.joined().prefix(16)
        return stride(from: 0, to: 16, by: 4).map { start in
            String(hex.dropFirst(start).prefix(4))
        }.joined(separator: " ")
    }

    /// Writes this Mac's public key as the bound key unless one is already
    /// bound. An existing file is never replaced: rebinding means deleting it
    /// by hand, and a key that isn't this Mac's shows as a mismatch in the
    /// Approve dialog.
    /// Returns the fingerprint it bound, or nil when it left an existing file
    /// alone; the caller logs it so "was this always the key?" is answerable.
    @discardableResult
    static func bindIfUnbound(at file: URL = boundKeyURL()) throws -> String? {
        guard available else { return nil }
        // attributesOfItem does not follow a final symlink, so a planted link
        // counts as bound and is never written through.
        if (try? FileManager.default.attributesOfItem(atPath: file.path)) != nil { return nil }
        let der = try loadOrCreate().publicKey.derRepresentation
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        guard FileManager.default.createFile(atPath: file.path, contents: Data(pem(der).utf8),
                                             attributes: [.posixPermissions: 0o600]) else { throw SignerError.unavailable }
        return fingerprint(der)
    }

    /// Base64 DER SubjectPublicKeyInfo, created on first use. Reading the
    /// public half never prompts.
    static func publicKey() throws -> String {
        try loadOrCreate().publicKey.derRepresentation.base64EncodedString()
    }

    /// Base64 DER ECDSA signature over the payload. Blocks on the Touch ID
    /// prompt, so it runs off the main thread.
    static func sign(_ payload: String) async throws -> String {
        guard let reason = parse(payload)?.reason ?? parseAllow(payload)?.reason else { throw SignerError.malformed }
        return try await Task.detached(priority: .userInitiated) {
            let context = LAContext()
            context.localizedReason = reason
            let key = try loadOrCreate(context: context)
            return try key.signature(for: Data(payload.utf8)).derRepresentation.base64EncodedString()
        }.value
    }
}
