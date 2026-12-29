import AppKit
import XCTest
@testable import Duckterm

@MainActor
final class AboutWindowTests: XCTestCase {
    func testEditionLabelsVersionAndTestIdentityFitWithoutClipping() throws {
        _ = NSApplication.shared
        for edition in ["lite", "code", "full"] {
            for isTest in [false, true] {
                let view = AboutWindowController.content(edition: edition, version: "0.4.249", isTest: isTest,
                    icon: NSImage(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Resources/AppIcon.icns")))
                let window = NSWindow(contentRect: view.frame, styleMask: [.titled], backing: .buffered, defer: false)
                window.contentView = view
                let stack = try XCTUnwrap(view.subviews.first as? NSStackView)
                let labels = stack.arrangedSubviews.compactMap { $0 as? NSTextField }
                XCTAssertEqual(labels.map(\.stringValue), [isTest ? "Fjord Test" : "Fjord", edition == "full" ? "WORKS" : "TEAMS", "Version 0.4.249"])
                for theme in [NSAppearance.Name.aqua, .darkAqua] {
                    window.appearance = NSAppearance(named: theme)
                    view.layoutSubtreeIfNeeded()
                    for label in labels {
                        XCTAssertGreaterThanOrEqual(label.bounds.width + 1, label.intrinsicContentSize.width)
                        XCTAssertTrue(view.bounds.contains(label.convert(label.bounds, to: view)))
                    }
                    if let folder = ProcessInfo.processInfo.environment["DUCKTERM_ABOUT_CAPTURE"] {
                        let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
                        view.cacheDisplay(in: view.bounds, to: bitmap)
                        let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                        try png.write(to: URL(fileURLWithPath: folder).appendingPathComponent("about-\(edition)-\(isTest)-\(theme.rawValue).png"))
                    }
                }
            }
        }
    }
}
