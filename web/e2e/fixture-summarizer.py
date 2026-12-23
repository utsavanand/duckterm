"""Deterministic model replies; browser checks still exercise real inbox delivery."""

import json
import sys

prompt = sys.stdin.read()
# Only the progress browser check asks for a measurable local inference wait.
if "CHAT_PROGRESS_TIMING_PROBE" in prompt:
    import time

    time.sleep(2)
if prompt.startswith("Classify the latest owner request in a DuckTerm folder chat."):
    data = json.loads(prompt.rsplit("\n", 1)[-1])
    if data["owner_request"] == "Ask ui-dev to report progress.":
        target = next(t for t in data["targets"] if t["kind"] == "session" and t["name"] == "ui-dev")
        response = {"action": "message", "target": {"kind": target["kind"], "id": target["id"]}, "text": "Report your progress."}
    elif data["owner_request"] == "Tell everyone in this folder to report progress.":
        response = {"action": "message", "target": {"kind": "folder", "id": data["folder"]}, "text": "Report your progress."}
    else:
        response = {"action": "answer"}
    print(json.dumps(response))
elif prompt.startswith("Classify the owner's latest message in DuckTerm's Ask DuckTerm chat."):
    data = json.loads(prompt.strip().rsplit("\n", 1)[-1])
    agents, said = data["roster"], data["owner_message"]
    named = lambda name: [a["id"] for a in agents if a["name"] == name]
    agent = lambda words, ids, sure: {"type": "agent", "said": words, "ids": ids, "confidence": sure}
    if said.startswith("Tell release-dev to ") and named("release-dev"):
        response = {"intent": "act.message", "entities": [agent("release-dev", named("release-dev"), 1)], "text": said.removeprefix("Tell release-dev to ")}
    elif said == "get release-dev to hold 470" and named("release-dev"):
        response = {"intent": "act.message", "entities": [agent("release-dev", named("release-dev"), 1)], "text": "Please hold PR #470 until QA passes."}
    elif said.startswith("tell main-dev to "):
        ids = [a["id"] for a in agents if a["name"].startswith("main-dev")]
        response = {"intent": "clarify", "entities": [agent("main-dev", ids, 0.5)], "text": said.removeprefix("tell main-dev to ")}
    else:
        # Answered from the fleet context, through the default reply below.
        response = {"intent": "ask.fleet", "entities": [], "text": None}
    print(json.dumps(response))
elif "ORIGINAL RECORDS WITH ATTRIBUTION AND SOURCE REFERENCES:" in prompt:
    records = json.loads(prompt.split("ORIGINAL RECORDS WITH ATTRIBUTION AND SOURCE REFERENCES:")[1].split("CURRENT CONTEXT AND SESSION/FOLDER/HARNESS IDENTITIES:")[0].strip())
    ref = records[0]["ref"]
    items = [("Search", "Use rg, not grep"), ("Commit style", "No emoji in commit messages")]
    if records[0]["kind"] == "manual":
        draft = json.loads(records[0]["text"])
        items = [(draft["title"], draft["text"])]
    print(json.dumps({"decisions": [{"claim": text, "memory_kind": "procedural", "source_refs": [ref], "action": "create_rule", "reason": "A distinct reusable instruction.", "target": None, "changes": {"rule": {"title": title, "text": text, "scope": "all"}}, "context": None} for title, text in items]}))
else:
    print("- [all] [1] Use rg, not grep\n- [all] [1] No emoji in commit messages")
