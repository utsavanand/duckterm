import XCTest
@testable import Duckterm

final class FloatingAgentRequestTests: XCTestCase {
    func testOnlyExplicitNativeOperationsAndBoundedIdentities() {
        for operation in ["open", "focus", "dock", "forget"] {
            XCTAssertNotNil(FloatingAgentRequest(["operation": operation, "key": "agent-123"]))
        }
        XCTAssertNotNil(FloatingAgentRequest(["operation": "restore", "key": ""]))
        XCTAssertNotNil(FloatingAgentRequest(["operation": "pin", "key": "agent-123", "pinned": true]))
        XCTAssertNotNil(FloatingAgentRequest(["operation": "open", "key": "~remote~686f7374~6167656e74"]))
        for key in ["", ".", "..", "../agent", "https://example.com", "agent?token=x", "~remote~xx~01", String(repeating: "a", count: 129)] {
            XCTAssertNil(FloatingAgentRequest(["operation": "open", "key": key]), key)
        }
        XCTAssertEqual(FloatingAgentRequest.identity("~remote~686f7374~6167656e74")?.host, "host")
        XCTAssertEqual(FloatingAgentRequest.identity("~remote~686f7374~6167656e74")?.key, "agent")
        XCTAssertEqual(FloatingAgentRequest.identity("agent")?.host, "local")
        XCTAssertNil(FloatingAgentRequest.identity("~remote~ff~6167656e74"))
        XCTAssertNil(FloatingAgentRequest(["operation": "navigate", "key": "agent"]))
        XCTAssertNil(FloatingAgentRequest(["operation": "open", "key": "agent", "url": "https://example.com"]))
        XCTAssertNil(FloatingAgentRequest(["operation": "pin", "key": "agent"]))
        XCTAssertNil(FloatingAgentRequest(["operation": "pin", "key": "agent", "pinned": "yes"]))
    }
}
