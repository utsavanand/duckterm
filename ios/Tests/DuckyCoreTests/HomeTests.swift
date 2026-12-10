import XCTest
@testable import DuckyCore

final class HomeTests: XCTestCase {
    private let hostID = String(repeating: "6", count: 32)

    func testHomeDecodesTheMacsAnswerAndListsOnlyTodaysMerges() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/Los_Angeles")!
        let now = calendar.date(from: DateComponents(year: 2026, month: 11, day: 29, hour: 21, minute: 30))!
        let morning = Int64(calendar.date(from: DateComponents(year: 2026, month: 11, day: 29, hour: 9))!.timeIntervalSince1970 * 1000)
        let afternoon = morning + 7 * 3_600_000
        let yesterday = morning - 12 * 3_600_000
        let json = """
        {"version": 1, "host_id": "\(hostID)",
         "needs": [{"id": "n-1", "session_id": "a", "name": "main-qa-2", "folder": "Duckterm/leadership",
                    "kind": "approval", "text": null, "created_at": \(afternoon)}],
         "merged": [{"number": 593, "title": "Ducky acceptance run", "repo": "duckterm", "at": \(morning)},
                    {"number": null, "title": "Merge branch", "repo": "duckterm", "at": \(yesterday)},
                    {"number": 599, "title": "Release 0.4.229", "repo": "duckterm", "at": \(afternoon)}]}
        """
        let home = try JSONDecoder().decode(HomeDigest.self, from: Data(json.utf8))
        try home.validate(hostID: hostID)
        XCTAssertThrowsError(try home.validate(hostID: String(repeating: "7", count: 32)))

        XCTAssertEqual(home.mergedToday(now: now, calendar: calendar).map(\.number), [599, 593])
        let card = try XCTUnwrap(home.needs.first)
        XCTAssertNil(card.text)
        XCTAssertEqual(card.kindLabel, "Wants to run")
        XCTAssertEqual(card.folderLabel, "leadership")
        XCTAssertEqual(card.age(now: Date(timeIntervalSince1970: Double(afternoon) / 1000 + 540)), "9m")
    }
}
