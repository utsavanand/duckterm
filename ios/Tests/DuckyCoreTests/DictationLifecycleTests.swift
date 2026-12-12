import XCTest
@testable import DuckyCore

@MainActor
private final class FakeAudio: DictationAudio {
    var calls: [String] = []
    var engineFailure: Error?
    var permissions: [CheckedContinuation<Bool, Never>] = []
    var result: ((String?, Bool, Bool) -> Void)?
    func authorize() async -> Bool { await withCheckedContinuation { permissions.append($0) } }
    func grant(_ allowed: Bool = true) { if !permissions.isEmpty { permissions.removeFirst().resume(returning: allowed) } }
    func activateSession() throws { calls.append("activate") }
    func deactivateSession() { calls.append("deactivate") }
    func installTap() { calls.append("tap") }
    func removeTap() { calls.append("untap") }
    func startEngine() throws {
        if let engineFailure { throw engineFailure }
        calls.append("start")
    }
    func stopEngine() { calls.append("stop") }
    func recognize(_ result: @escaping (String?, Bool, Bool) -> Void) { calls.append("recognize"); self.result = result }
    func endRecognition() { calls.append("end") }
}

@MainActor
final class DictationLifecycleTests: XCTestCase {
    private func settle() async { for _ in 0..<20 { await Task.yield() } }

    func testPermissionGrantedAfterStopNeverStartsRecording() async {
        let audio = FakeAudio()
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: "", update: { _ in })
        await settle()
        dictation.stop() // the owner left the chat while the permission sheet was up
        audio.grant()
        await settle()
        XCTAssertFalse(dictation.listening)
        XCTAssertEqual(audio.calls, [], "No session, tap or engine after the start was abandoned")
    }

    func testSecondTapWhilePermissionIsPendingCancelsTheStart() async {
        let audio = FakeAudio()
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: "", update: { _ in })
        await settle()
        dictation.toggle(draft: "", update: { _ in })
        audio.grant()
        await settle()
        XCTAssertFalse(dictation.listening)
        XCTAssertEqual(audio.calls, [])
    }

    func testEngineFailureReleasesTheTapAndSession() async {
        let audio = FakeAudio()
        audio.engineFailure = NSError(domain: "audio", code: 1)
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: "", update: { _ in })
        await settle()
        audio.grant()
        await settle()
        XCTAssertFalse(dictation.listening)
        XCTAssertEqual(audio.calls, ["activate", "tap", "untap", "deactivate"])
    }

    func testTranscriptAppendsToTheDraftAndStaleResultsAreIgnored() async {
        let audio = FakeAudio()
        var draft = "Check"
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: draft, update: { draft = $0 })
        await settle()
        audio.grant()
        await settle()
        XCTAssertTrue(dictation.listening)
        audio.result?("the release notes", false, false)
        XCTAssertEqual(draft, "Check the release notes")
        let late = audio.result
        dictation.stop()
        XCTAssertEqual(audio.calls, ["activate", "tap", "start", "recognize", "stop", "untap", "end", "deactivate"])
        late?("after stop", false, true)
        XCTAssertEqual(draft, "Check the release notes", "A result arriving after stop changes nothing")
    }

    func testDeniedPermissionIsReportedAndUnavailableDoesNothing() async {
        let audio = FakeAudio()
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: "", update: { _ in })
        await settle()
        audio.grant(false)
        await settle()
        XCTAssertTrue(dictation.denied)
        XCTAssertFalse(dictation.listening)
        let off = DictationLifecycle(audio: FakeAudio(), available: false)
        off.toggle(draft: "", update: { _ in })
        await settle()
        XCTAssertFalse(off.listening)
    }

    // From main-qa's independent review of the lifecycle.
    func testFailedStartCanBeRetriedAndStopIsIdempotent() async {
        let audio = FakeAudio()
        audio.engineFailure = NSError(domain: "audio", code: 1)
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: "", update: { _ in }); await settle()
        audio.grant(); await settle()
        audio.engineFailure = nil; audio.calls = []
        dictation.toggle(draft: "", update: { _ in }); await settle()
        audio.grant(); await settle()
        XCTAssertTrue(dictation.listening)
        dictation.stop(); dictation.stop()
        XCTAssertEqual(audio.calls, ["activate", "tap", "start", "recognize", "stop", "untap", "end", "deactivate"])
    }

    func testAnOldDenialCannotOverrideANewerStart() async {
        let audio = FakeAudio()
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: "", update: { _ in }); await settle()
        dictation.stop()
        dictation.toggle(draft: "", update: { _ in }); await settle()
        audio.permissions.removeLast().resume(returning: true); await settle()
        audio.grant(false); await settle()
        XCTAssertTrue(dictation.listening)
        XCTAssertFalse(dictation.denied)
        dictation.stop()
    }

    func testAnOldTranscriptCannotChangeTheNextDraft() async {
        let audio = FakeAudio()
        var draft = "First"
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: draft, update: { draft = $0 }); await settle()
        audio.grant(); await settle()
        let late = audio.result
        dictation.stop()
        draft = "Second "
        dictation.toggle(draft: draft, update: { draft = $0 }); await settle()
        audio.grant(); await settle()
        late?("old words", false, true)
        XCTAssertTrue(dictation.listening)
        XCTAssertEqual(draft, "Second ")
        audio.result?("new words", false, true)
        XCTAssertEqual(draft, "Second new words")
        XCTAssertFalse(dictation.listening)
    }

    func testAPauseKeepsWhatWasSaidBeforeIt() async {
        // Before, the phrase after a pause replaced everything said earlier.
        let audio = FakeAudio()
        var draft = "Note:"
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: draft, update: { draft = $0 }); await settle()
        audio.grant(); await settle()
        audio.result?("fix the", false, false)
        audio.result?("Fix the build", false, false)
        audio.result?("Fix the build", true, false)
        audio.result?("then ship", false, false)
        XCTAssertEqual(draft, "Note: Fix the build then ship", "A marked phrase end keeps the phrase")

        audio.result?("then ship it today", true, false)
        audio.result?("thanks", false, false)
        XCTAssertEqual(draft, "Note: Fix the build then ship it today thanks")
        audio.result?("thanks a lot", false, true)
        XCTAssertEqual(draft, "Note: Fix the build then ship it today thanks a lot")
        XCTAssertFalse(dictation.listening)
    }

    func testAPhraseReportedWithTheEarlierWordsInFrontIsNotDoubled() async {
        let audio = FakeAudio()
        var draft = ""
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: draft, update: { draft = $0 }); await settle()
        audio.grant(); await settle()
        audio.result?("Fix the build", true, false)
        audio.result?("Fix the build then", false, false)
        XCTAssertEqual(draft, "Fix the build then")
        audio.result?("Fix the build then ship", true, false)
        XCTAssertEqual(draft, "Fix the build then ship", "QA's case: the earlier phrase must not appear twice")
        audio.result?("Fix the build then ship", false, true)
        XCTAssertEqual(draft, "Fix the build then ship Fix the build then ship",
                       "Saying the same words again is kept: only a longer result can carry a repeat")
    }

    func testQAOpeningWordCorrectionReplacesPartialResult() async {
        let audio = FakeAudio()
        var draft = "Note:"
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: draft, update: { draft = $0 }); await settle()
        audio.grant(); await settle()
        audio.result?("recognize the speech", false, false)
        audio.result?("Recognise the speech", false, true)
        XCTAssertEqual(draft, "Note: Recognise the speech", "A revised partial result is not a separate phrase")
    }
    func testQAWholePhraseRevisionWithoutBoundaryReplacesPartial() async {
        let audio = FakeAudio()
        var draft = "Note:"
        let dictation = DictationLifecycle(audio: audio, available: true)
        dictation.toggle(draft: draft, update: { draft = $0 }); await settle()
        audio.grant(); await settle()
        audio.result?("a nice cream", false, false)
        audio.result?("icecream", false, true)
        XCTAssertEqual(draft, "Note: icecream", "Without a phrase boundary, recognizer revisions replace the partial")
    }

}
