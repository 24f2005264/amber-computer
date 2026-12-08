"""Offline tests: drive the agent loop with a scripted fake model (no API key needed).
Checks approval gating, idempotency, crash recovery, waiting on events and outages."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from amber import agent, llm, store  # noqa: E402
from amber.world import World  # noqa: E402


class Block(NS):
    def model_dump(self, **_):
        return {k: v for k, v in vars(self).items()}


def tool(tid, name, inp):
    return Block(type="tool_use", id=tid, name=name, input=inp)


def text(t):
    return Block(type="text", text=t)


SCRIPT = []


def fake_create(**kwargs):
    content, stop = SCRIPT.pop(0)
    return NS(content=content, stop_reason=stop)


llm.create = fake_create


def last_draft_id(w):
    return w.data["mailbox"]["drafts"][-1]["id"]


def main():
    w = World()
    w.reset()
    store.reset()

    job = agent.new_job("Chase late submittals", w)
    SCRIPT[:] = [
        ([text("Planning."), tool("t1", "update_plan", {"steps": [{"id": "1", "title": "Find late", "status": "doing"}], "status_note": "start"}),
          tool("t2", "query_records", {"table": "submittals"})], "tool_use"),
        ([tool("t3", "draft_email", {"to": "rahul@cooltech.example", "subject": "Chiller shop drawings S-001", "body": "Please send."})], "tool_use"),
        ([tool("t4", "send_email", {"draft_id": "DR-001", "reason": "S-001 is 10 days late"})], "tool_use"),
    ]
    job = agent.run(job["id"], w)
    assert job["status"] == "needs_human", job["status"]
    assert job["pending"][0]["tool"] == "send_email"
    assert not w.data["mailbox"]["outbox"], "email must not be sent before approval"
    print("✓ irreversible action gated behind approval")

    # Approve -> sent. Then the model tries to send the same email again -> blocked.
    SCRIPT[:] = [
        ([tool("t5", "draft_email", {"to": "rahul@cooltech.example", "subject": "Chiller shop drawings S-001", "body": "Again"})], "tool_use"),
        ([tool("t6", "send_email", {"draft_id": "DR-002", "reason": "retry"})], "tool_use"),
        ([tool("t7", "wait_for_events", {"waiting_for": "vendor replies"})], "tool_use"),
    ]
    agent.resolve(job["id"], "t4", w, approve=True)
    job = agent.run(job["id"], w)
    w.reload()
    assert len(w.data["mailbox"]["outbox"]) == 1, "duplicate email must be blocked"
    assert job["status"] == "waiting_events", job["status"]
    print("✓ duplicate send blocked by idempotency ledger; job parked waiting for events")

    # Advance a day: vendor reply arrives, job wakes.
    events = w.advance_day()
    assert any("cooltech" in e.lower() for e in events), events
    woken = agent.wake_waiting(w, events)
    assert job["id"] in woken
    job = store.get_job(job["id"])
    assert job["status"] == "running"
    print("✓ clock advanced, vendor reply delivered, job woken:", events)

    # Crash mid-turn, after one of two tool calls ran, then resume without repeating.
    SCRIPT[:] = [
        ([tool("t8", "update_record", {"table": "submittals", "record_id": "S-001", "fields": {"notes": "Promised 2027-01-15"}, "source_id": "EM-102"}),
          tool("t9", "search_project", {"query": "trayco email"})], "tool_use"),
    ]
    try:
        agent.run(job["id"], w, crash_after_first_tool=True)
        raise AssertionError("expected crash")
    except agent.SimulatedCrash:
        pass
    n_updates = sum(1 for a in store.actions(job["id"]) if a["name"] == "update_record")
    SCRIPT[:] = [([tool("t10", "finish_job", {"report": "Done. S-001 promised 2027-01-15 (EM-102)."})], "tool_use")]
    job = agent.run(job["id"], World())  # fresh objects = restarted process
    n_updates_after = sum(1 for a in store.actions(job["id"]) if a["name"] == "update_record")
    assert n_updates == n_updates_after == 1, (n_updates, n_updates_after)
    assert job["status"] == "done", job["status"]
    assert any(a["kind"] == "recovery" for a in store.actions(job["id"]))
    print("✓ crash recovery: resumed interrupted turn, completed tool not repeated, job finished")

    # Outage on day 3: records tool fails gracefully.
    w = World()
    w.advance_day()  # -> day 3
    try:
        w.query("submittals")
        raise AssertionError("expected outage")
    except Exception as e:
        assert "unavailable" in str(e)
    print("✓ day-3 outage raises a recoverable tool error")

    msgs = job["messages"]
    for i, m in enumerate(msgs[1:], 1):
        assert m["role"] != msgs[i - 1]["role"] or m["role"] == "user", "roles must alternate"
    json.dumps(msgs)
    print("ALL OFFLINE TESTS PASSED")


if __name__ == "__main__":
    main()
