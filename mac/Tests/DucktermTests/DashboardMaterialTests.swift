import AppKit
import WebKit
import XCTest
@testable import Duckterm

final class DashboardMaterialTests: XCTestCase {
    func testAppearancePayloadValidation() {
        XCTAssertNotNil(DashboardAppearanceRequest(["enabled": true, "theme": "dark"]))
        XCTAssertNotNil(DashboardAppearanceRequest(["enabled": false, "theme": "light"]))
        XCTAssertEqual(DashboardAppearanceRequest(["enabled": true, "theme": "dark", "translucency": 80])?.translucency, 80)
        for invalid: Any in [true, "80", -1, 81, Double.infinity] {
            XCTAssertNil(DashboardAppearanceRequest(["enabled": true, "theme": "dark", "translucency": invalid]))
        }
        XCTAssertNil(DashboardAppearanceRequest(["enabled": 1, "theme": "dark"]))
        XCTAssertNil(DashboardAppearanceRequest(["enabled": "yes", "theme": "dark"]))
        XCTAssertNil(DashboardAppearanceRequest(["enabled": true, "theme": "unknown"]))
        XCTAssertNil(DashboardAppearanceRequest(["enabled": true, "theme": "dark", "url": "https://example.com"]))
    }

    @MainActor func testGlassAndAccessibilityRestoreOpaqueWindow() {
        let web = WKWebView(frame: NSRect(x: 0, y: 0, width: 400, height: 300))
        let material = DashboardMaterial(webView: web)
        let window = NSWindow(contentRect: web.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = material
        material.apply(enabled: true, theme: "dark", reduceTransparency: false)
        XCTAssertTrue(material.glassEnabled)
        XCTAssertFalse(window.isOpaque)
        let effect = material.subviews.compactMap { $0 as? NSVisualEffectView }.first!
        material.apply(enabled: true, theme: "dark", reduceTransparency: false, translucency: 80)
        XCTAssertEqual(effect.alphaValue, 0.2, accuracy: 0.001)
        XCTAssertEqual(effect.blendingMode, .behindWindow)
        XCTAssertEqual(web.value(forKey: "drawsBackground") as? Bool, false)
        material.apply(enabled: true, theme: "light", reduceTransparency: true)
        XCTAssertFalse(material.glassEnabled)
        XCTAssertTrue(window.isOpaque)
        XCTAssertEqual(web.value(forKey: "drawsBackground") as? Bool, true)
        material.apply(enabled: false, theme: "dark", reduceTransparency: false)
        XCTAssertFalse(material.glassEnabled)
        XCTAssertNil(window.appearance)
        window.close()
    }
}
