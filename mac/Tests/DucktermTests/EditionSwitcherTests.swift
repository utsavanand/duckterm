import XCTest
@testable import Duckterm

@MainActor
final class EditionSwitcherTests: XCTestCase {
    func testSwitchConfirmsAfterRestart() async throws {
        let switcher = EditionSwitcher()
        var steps: [String] = []
        let result = try await switcher.perform("code", preflight: { steps.append("preflight") },
            save: { steps.append("save") }, stop: { steps.append("stop") },
            start: { steps.append("start"); return true }, current: { steps.append("verify"); return "code" })
        XCTAssertEqual(steps, ["preflight", "save", "stop", "start", "verify"])
        XCTAssertEqual(result["confirmed"] as? Bool, true)
        XCTAssertFalse(switcher.isRunning)
    }

    func testPreflightFailureDoesNotSaveOrStop() async {
        let switcher = EditionSwitcher()
        do {
            _ = try await switcher.perform("full", preflight: { throw LaunchDestination.Failure.message("externally owned") },
                save: { XCTFail("saved") }, stop: { XCTFail("stopped") },
                start: { XCTFail("started"); return true }, current: { "full" })
            XCTFail("unexpected success")
        } catch { XCTAssertEqual(error.localizedDescription, "externally owned") }
        XCTAssertFalse(switcher.isRunning)
    }

    func testLostSaveResponseNeverStopsCurrentServer() async {
        do {
            _ = try await EditionSwitcher().perform("full", preflight: {},
                save: { throw URLError(.timedOut) }, stop: { XCTFail("stopped") },
                start: { XCTFail("started"); return true }, current: { "full" })
            XCTFail("unexpected success")
        } catch { XCTAssertTrue(error.localizedDescription.contains("not confirmed")) }
    }

    func testRestartFailureAndWrongEditionAreNotSuccess() async {
        for started in [false, true] {
            do {
                _ = try await EditionSwitcher().perform("full", preflight: {}, save: {}, stop: {},
                    start: { started }, current: { "code" })
                XCTFail("unexpected success")
            } catch { XCTAssertTrue(error.localizedDescription.contains(started ? "not confirmed" : "could not restart")) }
        }
    }

    func testSelectionRequestIsBoundedAndContainsOnlyEdition() throws {
        let base = URL(string: "http://127.0.0.1:4300")!
        let request = try LaunchDestination.request(base: base, operation: "edition-selection", params: ["id": "code"])
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/edition/selection")
        for params: [String: Any] in [["id": "lite"], ["id": "full", "path": "/tmp"], [:]] {
            XCTAssertThrowsError(try LaunchDestination.request(base: base, operation: "edition-selection", params: params))
        }
    }
}
