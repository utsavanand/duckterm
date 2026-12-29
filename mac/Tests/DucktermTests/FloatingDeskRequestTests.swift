import XCTest
@testable import Duckterm
final class FloatingDeskRequestTests: XCTestCase {
    func testMembershipAndOperationBoundaries() {
        XCTAssertNotNil(FloatingDeskRequest(["operation": "open", "id": "desk-1", "members": ["local-agent", "~remote~686f7374~6167656e74"]]))
        XCTAssertNotNil(FloatingDeskRequest(["operation": "restore", "id": ""]))
        XCTAssertNotNil(FloatingDeskRequest(["operation": "pin", "id": "desk-1", "pinned": true]))
        for id in ["", "../desk", "desk:1", String(repeating: "a", count: 81)] {
            XCTAssertNil(FloatingDeskRequest(["operation": "open", "id": id, "members": ["agent"]]))
        }
        XCTAssertNil(FloatingDeskRequest(["operation": "open", "id": "desk", "members": ["agent", "agent"]]))
        XCTAssertNil(FloatingDeskRequest(["operation": "open", "id": "desk", "members": ["../agent"]]))
        XCTAssertNil(FloatingDeskRequest(["operation": "open", "id": "desk", "members": ["agent"], "url": "https://example.com"]))
        XCTAssertNil(FloatingDeskRequest(["operation": "dock", "id": "desk", "members": ["agent"]]))
        XCTAssertNil(FloatingDeskRequest(["operation": "pin", "id": "desk", "pinned": "yes"]))
        XCTAssertNil(FloatingDeskRequest(["operation": "edit", "id": "desk", "desk": ["id": "other"]]))
    }
    func testBrowserBoundsCannotBeInvalidOrUsedInOtherOperations() {
        XCTAssertNotNil(BrowserPaneRequest(["operation": "embed", "key": "agent", "label": "UI", "rect": ["x": 800.0, "y": 100.0, "width": 400.0, "height": 600.0]]))
        XCTAssertNil(BrowserPaneRequest(["operation": "embed", "key": "agent", "label": "UI", "rect": ["x": -1.0, "y": 100.0, "width": 400.0, "height": 600.0]]))
        XCTAssertNil(BrowserPaneRequest(["operation": "toggle", "key": "agent", "label": "UI", "rect": ["x": 0.0, "y": 0.0, "width": 400.0, "height": 600.0]]))
        XCTAssertNotNil(BrowserPaneRequest(["operation": "unembed", "key": "", "label": ""]))
    }
}
