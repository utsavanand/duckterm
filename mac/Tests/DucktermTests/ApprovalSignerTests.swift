import XCTest
@testable import Duckterm

final class ApprovalSignerTests: XCTestCase {
    private let head = String(repeating: "ab", count: 20)

    private func payload(_ overrides: [String: String] = [:], header: String = "duckterm-approve v1") -> String {
        var values = ["repo": "/Users/me/duckterm", "github": "o/duckterm", "pr": "312", "head": head,
                      "folder": "Team/features", "release": "rel-1", "nonce": "n1", "expires": "1800000000"]
        values.merge(overrides) { _, new in new }
        return ([header] + ApprovalSigner.fields.map { "\($0)=\(values[$0]!)" }).joined(separator: "\n")
    }

    func testPromptReasonComesFromTheSignedPayload() throws {
        let request = try XCTUnwrap(ApprovalSigner.parse(payload()))
        XCTAssertEqual(request.reason, "approve PR #312 in o/duckterm at abababa: merge and release")
        XCTAssertEqual(request.folder, "Team/features")
    }

    func testTheReasonSaysWhatAnAutopilotApprovalDoes() throws {
        let merge = try XCTUnwrap(ApprovalSigner.parse(payload(["folder": "autopilot"])))
        XCTAssertEqual(merge.reason, "merge PR #312 in o/duckterm at abababa for autopilot")
        let handoff = try XCTUnwrap(ApprovalSigner.parse(payload(["folder": "autopilot-handoff:release-dev"])))
        XCTAssertEqual(handoff.reason, "hand PR #312 in o/duckterm at abababa to release-dev to merge")
        let unnamed = try XCTUnwrap(ApprovalSigner.parse(payload(["folder": "autopilot-handoff:"])))
        XCTAssertEqual(unnamed.reason, "hand PR #312 in o/duckterm at abababa to an agent to merge")
        let digest = String(repeating: "cd", count: 32)
        let autoMerge = try XCTUnwrap(ApprovalSigner.parse(payload(["folder": "autopilot", "pr": "auto-merge", "head": digest])))
        XCTAssertEqual(autoMerge.reason, "let autopilot merge low-risk PRs in o/duckterm without asking")
    }

    func testAutoMergeIsOnlyReadAsAnAutopilotSetupDigest() {
        let digest = String(repeating: "cd", count: 32)
        XCTAssertNil(ApprovalSigner.parse(payload(["pr": "auto-merge", "head": digest])))
        XCTAssertNil(ApprovalSigner.parse(payload(["folder": "autopilot", "pr": "auto-merge"])))
        XCTAssertNil(ApprovalSigner.parse(payload(["folder": "autopilot", "head": digest])))
    }

    func testAnythingButAServerChallengeIsRefused() {
        XCTAssertNil(ApprovalSigner.parse(payload(header: "duckterm-approve v2")))
        XCTAssertNil(ApprovalSigner.parse(payload(["pr": "312; rm"])))
        XCTAssertNil(ApprovalSigner.parse(payload(["head": "abc"])))
        XCTAssertNil(ApprovalSigner.parse(payload(["github": "not-a-slug"])))
        XCTAssertNil(ApprovalSigner.parse(payload(["folder": ""])))
        XCTAssertNil(ApprovalSigner.parse(payload() + "\nextra=1"))
        XCTAssertNil(ApprovalSigner.parse(payload().replacingOccurrences(of: "nonce=", with: "once=")))
        XCTAssertNil(ApprovalSigner.parse(String(repeating: "x", count: 5000)))
    }

    func testBoundKeyFollowsDucktermHomeAndPemWrapsAt64() {
        XCTAssertEqual(ApprovalSigner.boundKeyURL(environment: ["DUCKTERM_HOME": "/tmp/dt-home"]).path, "/tmp/dt-home/approval-key.pem")
        let pem = ApprovalSigner.pem(Data(repeating: 7, count: 91))
        let lines = pem.split(separator: "\n")
        XCTAssertEqual(lines.first, "-----BEGIN PUBLIC KEY-----")
        XCTAssertEqual(lines.last, "-----END PUBLIC KEY-----")
        XCTAssertEqual(lines.dropFirst().dropLast().map(\.count), [64, 60])
        XCTAssertEqual(Data(base64Encoded: lines.dropFirst().dropLast().joined()), Data(repeating: 7, count: 91))
    }

    func testAnExistingBindingOrPlantedLinkIsNeverReplaced() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("approval \(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let file = dir.appendingPathComponent("approval-key.pem")
        try "existing".write(to: file, atomically: true, encoding: .utf8)
        XCTAssertNil(try ApprovalSigner.bindIfUnbound(at: file))
        XCTAssertEqual(try String(contentsOf: file, encoding: .utf8), "existing")
        let link = dir.appendingPathComponent("linked.pem")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: dir.appendingPathComponent("nowhere"))
        XCTAssertNil(try ApprovalSigner.bindIfUnbound(at: link))
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.appendingPathComponent("nowhere").path))
    }

    func testExistingApprovalKeysKeepTheirHistoricalStorageAcrossTheRename() throws {
        let support = FileManager.default.temporaryDirectory.appendingPathComponent("approval-paths-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: support) }
        var paths = Set<URL>()
        for (edition, oldName) in [("full", "DuckTerm"), ("lite", "DuckTerm Lite"), ("code", "DuckTerm Code")] {
            for isTest in [false, true] {
                let original = support.appendingPathComponent(oldName + (isTest ? " Test" : ""))
                    .appendingPathComponent("approval-key.se")
                let bytes = Data("existing-\(edition)-\(isTest)".utf8)
                try FileManager.default.createDirectory(at: original.deletingLastPathComponent(), withIntermediateDirectories: true)
                try bytes.write(to: original)
                let resolved = ApprovalSigner.keyURL(support: support, edition: edition, isTest: isTest)
                XCTAssertEqual(resolved, original)
                XCTAssertEqual(try Data(contentsOf: resolved), bytes)
                paths.insert(resolved)
            }
        }
        XCTAssertEqual(paths.count, 6, "Renamed apps and test profiles must not share approval keys")
        XCTAssertEqual(ApprovalSigner.keyURL(support: support, edition: nil, isTest: false),
                       support.appendingPathComponent("DuckTerm/approval-key.se"))
        XCTAssertFalse(FileManager.default.fileExists(atPath: support.appendingPathComponent("DuckTeams").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: support.appendingPathComponent("DuckWorks").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: support.appendingPathComponent("Fjord Teams").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: support.appendingPathComponent("Fjord Works").path))
    }

    func testFingerprintMatchesTheServerFormat() {
        // Python: hashlib.sha256(bytes([7]) * 91).hexdigest()[:16], grouped by four.
        XCTAssertEqual(ApprovalSigner.fingerprint(Data(repeating: 7, count: 91)), "8293 b476 f1dc e10e")
    }
}
