import XCTest
@testable import Duckterm

final class SessionTransportTests: XCTestCase {
    @MainActor func testRoutesOnlyConfiguredLoopbackSessionOperations() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let request = try SessionTransport.request(base: base, params: ["path": "/sessions/my.session/input", "method": "POST", "body": "{\"text\":\"hello\"}"])
        XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:14300/sessions/my.session/input")
        XCTAssertNil(request.value(forHTTPHeaderField: "X-Duckterm-Token"))
        for path in ["https://example.com/sessions", "//example.com/sessions", "/sessions/../file", "/sessions/%2e%2e/file", "/sessions/x/terminal", "/transfers/clone", "/sessions#fragment", "/sessions\r\nInjected: yes"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": "GET"]), path)
        }
        XCTAssertThrowsError(try SessionTransport.request(base: URL(string: "https://example.com")!, params: ["path": "/sessions", "method": "GET"]))
        for path in ["/sessions/launch", "/sessions/compare", "/sessions/clear-terminated"] {
            for method in ["GET", "POST", "PATCH", "DELETE"] {
                XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
            }
        }
    }

    @MainActor func testQueryStaysDataAndImageBodyIsNotStringified() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let request = try SessionTransport.request(base: base, params: ["path": "/file?path=%2Fhome%2Fproject%2Fa%20b", "method": "GET"])
        XCTAssertEqual(URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?.first?.value, "/home/project/a b")
        let image = try SessionTransport.request(base: base, params: ["path": "/paste-image", "method": "POST", "contentType": "image/png", "base64": Data([1, 2, 3]).base64EncodedString()])
        XCTAssertEqual(image.httpBody, Data([1, 2, 3]))
        XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": "/file", "method": "POST", "contentType": "image/png", "base64": "AQID"]))
    }
}

extension SessionTransportTests {
    @MainActor func testBugReportsUseNarrowRoutesAndBoundedLargeBodies() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let bytes = Data(repeating: 255, count: 5 * 1024 * 1024)
        let attachment: [String: Any] = ["name": "sample.bin", "content_base64": bytes.base64EncodedString()]
        let json = try JSONSerialization.data(withJSONObject: ["summary": "Test", "body": "Exact report", "attachments": [attachment, attachment, attachment]], options: [.withoutEscapingSlashes])
        let params: [String: Any] = ["path": "/bugreport/submit", "method": "POST", "body": String(decoding: json, as: UTF8.self)]
        let request = try SessionTransport.request(base: base, params: params)
        XCTAssertEqual(request.httpBody, json)
        let envelope = try JSONSerialization.data(withJSONObject: params, options: [.withoutEscapingSlashes])
        XCTAssertLessThan(envelope.count, SessionTransport.envelopeLimit(operation: "session-request", params: params))
        XCTAssertEqual(SessionTransport.envelopeLimit(operation: "session-request", params: ["path": "/file", "method": "POST"]), 14 * 1024 * 1024)
        XCTAssertEqual(SessionTransport.envelopeLimit(operation: "launch", params: params), 131072)
        XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": "/file", "method": "POST", "body": params["body"]!]))
        XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": "/bugreport/submit", "method": "POST", "body": String(repeating: "x", count: 21 * 1024 * 1024 + 1)]))
        for (path, method) in [("/bugreport/context", "POST"), ("/bugreport/submit", "GET"), ("/bugreport/submit?extra=true", "POST"), ("/bugreport/bundles/../../secret", "GET"), ("/bugreport/bundles/" + String(repeating: "a", count: 32), "DELETE")] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        let filing = try SessionTransport.request(base: base, params: ["path": "/bugreport/file", "method": "POST", "body": "{}"])
        XCTAssertEqual(filing.timeoutInterval, 90)
        for (path, method) in [("/bugreport/file", "GET"), ("/bugreport/file?extra=true", "POST"), ("/bugreport/file/extra", "POST")] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        let context = try SessionTransport.request(base: base, params: ["path": "/bugreport/context?session_key=remote-session", "method": "GET"])
        XCTAssertEqual(context.url?.query, "session_key=remote-session")
    }

    @MainActor func testReportBundleKeepsBinaryBytesAndErrorsStayJSON() throws {
        let path = "/bugreport/bundles/" + String(repeating: "b", count: 32)
        let url = URL(string: "http://127.0.0.1:14300" + path)!
        let bytes = Data([0x50, 0x4b, 0, 255, 128, 192, 254, 1])
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
        let result = SessionTransport.responsePayload(data: bytes, response: response, path: path)
        XCTAssertEqual(Data(base64Encoded: result["base64"] as! String), bytes)
        XCTAssertEqual(result["contentType"] as? String, "application/zip")
        let error = HTTPURLResponse(url: url, statusCode: 404, httpVersion: nil, headerFields: nil)!
        let failed = SessionTransport.responsePayload(data: Data("{\"error\":\"missing\"}".utf8), response: error, path: path)
        XCTAssertEqual(failed["body"] as? String, "{\"error\":\"missing\"}")
    }
}

extension SessionTransportTests {
    @MainActor func testShellRoutesStayOnSelectedHostAndRejectOtherOperations() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        for method in ["GET", "POST", "DELETE"] {
            let request = try SessionTransport.request(base: base, params: ["path": "/sessions/my.session/shell", "method": method])
            XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:14300/sessions/my.session/shell")
        }
        for (path, method) in [("/sessions/x/shell", "PATCH"), ("/sessions/x/shell?force=true", "DELETE"), ("/sessions/x/shell/terminal", "GET"), ("/sessions/../shell", "POST")] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        XCTAssertEqual(try SessionTransport.terminalPath(key: "same", kind: "shell"), "/sessions/same/shell/terminal")
        for method in ["GET", "PATCH", "DELETE"] {
            let request = try SessionTransport.request(base: base, params: ["path": "/sessions/same/shell/27", "method": method])
            XCTAssertEqual(request.url?.path, "/sessions/same/shell/27")
        }
        for path in ["/sessions/same/shell/@27", "/sessions/same/shell/../27", "/sessions/same/shell/27?host=other"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": "PATCH"]))
        }
        XCTAssertEqual(try SessionTransport.terminalPath(key: "same", kind: "shell", shellID: "27"), "/sessions/same/shell/27/terminal")
        for id: Any in ["../27", "@27", "", 27] {
            XCTAssertThrowsError(try SessionTransport.terminalPath(key: "same", kind: "shell", shellID: id))
        }
        XCTAssertThrowsError(try SessionTransport.terminalPath(key: "same", kind: "agent", shellID: "27"))
        XCTAssertEqual(try SessionTransport.terminalPath(key: "same", kind: nil), "/sessions/same/terminal")
        for kind: Any in ["other", "", 42] { XCTAssertThrowsError(try SessionTransport.terminalPath(key: "same", kind: kind)) }
        for key in ["..", ".", "a/b", "a?token=x"] { XCTAssertThrowsError(try SessionTransport.terminalPath(key: key, kind: "shell")) }
    }
}

extension SessionTransportTests {
    @MainActor func testConversationRecoveryRoutesStayBoundToSelectedHostAndMethod() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        for (suffix, method) in [("recovery", "GET"), ("candidates", "GET"), ("adopt", "POST"), ("hooks", "POST"), ("detach", "POST")] {
            let path = "/sessions/orphan/conversation-" + suffix
            XCTAssertEqual(try SessionTransport.request(base: base, params: ["path": path, "method": method]).url?.absoluteString, "http://127.0.0.1:14300" + path)
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method == "GET" ? "POST" : "GET"]))
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path + "?path=/tmp/secret", "method": method]))
        }
        XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": "/sessions/../conversation-adopt", "method": "POST"]))
    }
}

extension SessionTransportTests {
    @MainActor func testTimelineQueriesStayOnTheSelectedHostAndAreReadOnly() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let path = "/sessions/same.id/timeline?kinds=checkpoint%2Cartifact&before=opaque%2Bcursor"
        let request = try SessionTransport.request(base: base, params: ["path": path, "method": "GET"])
        XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:14300" + path)
        XCTAssertNil(request.value(forHTTPHeaderField: "X-Duckterm-Token"))
        for method in ["POST", "PATCH", "DELETE"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        for badPath in ["/sessions/../timeline", "/sessions/x/timeline/extra", "/sessions/x/timeline#fragment"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": badPath, "method": "GET"]))
        }
    }
}

extension SessionTransportTests {
    @MainActor func testPendingPhoneMessagesAreExactReadOnlySelectedHostRoutes() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let path = "/sessions/same.id/mobile-messages"
        let request = try SessionTransport.request(base: base, params: ["path": path, "method": "GET"])
        XCTAssertEqual(request.url?.absoluteString, base.absoluteString + path)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertNil(request.value(forHTTPHeaderField: "X-Duckterm-Token"))
        for method in ["POST", "PATCH", "DELETE"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        for invalid in [path + "?all=true", path + "?", path + "/extra", path + "#fragment", "/sessions/../mobile-messages", "/sessions/%2e%2e/mobile-messages", "/sessions/x%2Fy/mobile-messages", "/sessions/" + String(repeating: "a", count: 129) + "/mobile-messages"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": invalid, "method": "GET"]), invalid)
        }
    }

    @MainActor func testCheckpointPlanIsAnExactReadOnlySelectedHostRoute() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let path = "/sessions/same.id/checkpoint-plan"
        let request = try SessionTransport.request(base: base, params: ["path": path, "method": "GET"])
        XCTAssertEqual(request.url?.absoluteString, base.absoluteString + path)
        for method in ["POST", "PATCH", "DELETE"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        for invalid in [path + "?all=true", path + "/extra", "/sessions/../checkpoint-plan"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": invalid, "method": "GET"]))
        }
    }

    @MainActor func testCheckpointReceiptsAreExactReadOnlyRemoteRoutes() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        let path = "/sessions/same.id/checkpoint-attempts/attempt-123"
        let request = try SessionTransport.request(base: base, params: ["path": path, "method": "GET"])
        XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:14300" + path)
        for method in ["POST", "PATCH", "DELETE"] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
        for invalid in [path + "?latest=true", path + "/extra", "/sessions/x/checkpoint-attempts/..", "/sessions/x/checkpoint-attempts/" + String(repeating: "a", count: 129)] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": invalid, "method": "GET"]))
        }
    }
}


extension SessionTransportTests {
    @MainActor func testArchiveUndoRoutesStayOnSelectedHost() throws {
        let base = URL(string: "http://127.0.0.1:14300")!
        for (path, method) in [("/archive-requests", "GET"), ("/sessions/stopped.remote/archive-undo", "POST"), ("/sessions/stopped.remote/archive-undo", "DELETE")] {
            let request = try SessionTransport.request(base: base, params: ["path": path, "method": method])
            XCTAssertEqual(request.url?.absoluteString, base.absoluteString + path)
            XCTAssertEqual(request.httpMethod, method)
        }
        for (path, method) in [("/archive-requests", "POST"), ("/archive-requests?host=local", "GET"), ("/sessions/x/archive-undo", "GET"), ("/sessions/x/archive-undo?force=true", "DELETE"), ("/sessions/../archive-undo", "POST")] {
            XCTAssertThrowsError(try SessionTransport.request(base: base, params: ["path": path, "method": method]))
        }
    }
}
