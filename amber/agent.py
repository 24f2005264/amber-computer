"""Amber Computer: the long-horizon orchestrator loop.

The loop is a manual Messages-API tool loop so that we own every decision point:
- each step is persisted before the next starts (restart-safe),
- irreversible tools turn into approval requests instead of running,
- ask_human / wait_for_events park the job until a person or the clock wakes it,
- every model turn, tool call and specialist call is written to the audit trail.
"""
from __future__ import annotations

import json

from . import config, llm, store, tools
from .world import ToolOutage, World

SYSTEM = """You are Amber Computer, a general-purpose agent for construction project teams. A project manager hands you a job in plain English, the way they would hand it to a project engineer, and you carry it through to the end over many steps and many (simulated) days.

How you work:
1. Understand the job, then gather context with search_project / read_source / query_records / list_mailbox. Sources are scattered and messy: cross-check them, and notice what is missing (e.g. a vendor with no email address, a document nobody has).
2. Call update_plan early with concrete steps, and again whenever something changes. The plan is your persistent record of where the job stands.
3. Use specialists (call_specialist) for steps that need deep expertise. Give them every source id they need. Check what they return against the sources and against each other: if specialists disagree or a result conflicts with a requirement (spec, budget, owner instruction), do not pass it on. Resolve it with evidence or escalate to the human.
4. Act. Drafting, reading and updating records you may do alone (cite the source id that justifies each record update). Anything that cannot be undone (send_email, issue_purchase_order) goes to the human for approval automatically: give a clear reason. Decisions with real money, contractual or safety consequences, or where requirements conflict, go to ask_human with clear options and your recommendation.
5. When you are waiting on other people (vendor replies, approvals), call wait_for_events. When you are woken, read the new events, update records and the plan, and continue.
6. Tools can fail (systems go down). On a failure, note it in the plan and continue with other steps or wait_for_events and retry later. Never repeat an irreversible action: check the outbox and purchase orders before sending or ordering again.
7. Finish with finish_job: a short report for the PM with what was done, what is at risk and why, and source ids for key facts.

Be concise in text between tool calls: one or two sentences on what you are doing and why. Only call tools that exist; never invent ids, emails or prices.

Project context:
{project}
"""


def _system(world: World) -> str:
    p = world.data["project"]
    return SYSTEM.format(project=f"{p['name']}: {p['description']}")


def new_job(goal: str, world: World) -> dict:
    job = store.create_job(goal)
    job["plan"] = {"steps": [], "status_note": "Not started"}
    job["messages"] = [{"role": "user", "content": f"Today is Day {world.day} ({world.today}).\nNew job from the PM:\n{goal}"}]
    store.save_job(job)
    store.log(job["id"], world.day, "job", "created", goal, None)
    return job


def _tool_uses(msg: dict) -> list[dict]:
    if msg["role"] != "assistant" or not isinstance(msg["content"], list):
        return []
    return [b for b in msg["content"] if b.get("type") == "tool_use"]


def _texts(msg: dict) -> str:
    return " ".join(b.get("text", "") for b in msg["content"] if isinstance(b, dict) and b.get("type") == "text").strip()


def _reasoning(msg: dict) -> str:
    """Summarized reasoning from thinking blocks (empty if the API omitted it)."""
    return " ".join(b.get("thinking", "") for b in msg["content"]
                    if isinstance(b, dict) and b.get("type") == "thinking").strip()


class SimulatedCrash(Exception):
    pass


def _process_tool_uses(job: dict, world: World, crash_after_first_tool: bool = False):
    """Execute the tool calls of the last assistant turn. Already-finished ones (from before a
    crash) are skipped; irreversible ones become approval requests; pausing ones park the job."""
    last = job["messages"][-1]
    pending_ids = {p["tool_use_id"] for p in job["pending"]}
    for tu in _tool_uses(last):
        tid, name, inp = tu["id"], tu["name"], tu["input"]
        if tid in job["partial_results"] or tid in pending_ids:
            continue  # done before a restart, never redo
        if name in tools.IRREVERSIBLE:
            prior = tools.already_done(name, inp, world)
            if prior:
                res = json.dumps({"skipped_duplicate": True, "already_done": prior,
                                  "note": "Already performed earlier; not repeated."})
                job["partial_results"][tid] = {"content": res, "is_error": False}
                store.log(job["id"], world.day, "guard", name, inp, "Duplicate blocked by idempotency ledger", "blocked")
                continue
            try:
                detail = tools.describe_for_approval(name, inp, world)
            except KeyError as e:
                job["partial_results"][tid] = {"content": f"Error: {e}", "is_error": True}
                continue
            job["pending"].append({"tool_use_id": tid, "kind": "approval", "tool": name, "input": inp,
                                   "detail": detail, "day": world.day})
            store.log(job["id"], world.day, "approval", name, detail, "Waiting for human approval", "pending")
            continue
        if name in tools.PAUSING:
            kind = tools.PAUSING[name]
            job["pending"].append({"tool_use_id": tid, "kind": kind, "tool": name, "input": inp, "day": world.day})
            store.log(job["id"], world.day, "pause", name, inp, "Job parked", "pending")
            continue
        kind = "specialist" if name == "call_specialist" else "tool"
        try:
            out = tools.execute(name, inp, world, job)
            job["partial_results"][tid] = {"content": out, "is_error": False}
            store.log(job["id"], world.day, kind, inp.get("specialist", name) if kind == "specialist" else name, inp, out)
            if name == "finish_job":
                job["status"] = "done"
        except (ToolOutage, KeyError, ValueError) as e:
            job["partial_results"][tid] = {"content": f"Error: {e}", "is_error": True}
            store.log(job["id"], world.day, kind, name, inp, str(e), "error")
        store.save_job(job)  # commit after every tool so a crash never loses or repeats work
        if crash_after_first_tool:
            raise SimulatedCrash("Simulated crash after a tool call (before results were returned to the model)")


def _flush_results_if_ready(job: dict):
    """When nothing is pending, send all tool results of the last turn back as one user message."""
    if job["pending"]:
        return False
    last = job["messages"][-1]
    uses = _tool_uses(last)
    if not uses:
        return False
    if any(tu["id"] not in job["partial_results"] for tu in uses):
        return False
    results = []
    for tu in uses:
        r = job["partial_results"][tu["id"]]
        block = {"type": "tool_result", "tool_use_id": tu["id"], "content": r["content"]}
        if r.get("is_error"):
            block["is_error"] = True
        results.append(block)
    job["messages"].append({"role": "user", "content": results})
    job["partial_results"] = {}
    return True


def run(job_id: str, world: World, max_steps: int | None = None, crash_after_first_tool: bool = False,
        on_step=None) -> dict:
    """Advance a job until it finishes, parks for a human/events, or hits the step budget."""
    job = store.get_job(job_id)
    if job["status"] in ("done", "failed"):
        return job
    max_steps = max_steps or config.MAX_STEPS_PER_RUN

    # Recovery: if we stopped between the model's tool calls and returning results, finish that turn first.
    if job["messages"] and job["messages"][-1]["role"] == "assistant":
        if _tool_uses(job["messages"][-1]):
            store.log(job["id"], world.day, "recovery", "resume", None,
                      "Resuming an interrupted turn; completed tool calls are not repeated")
            _process_tool_uses(job, world)
            _flush_results_if_ready(job)
            store.save_job(job)
    if job["pending"]:
        job["status"] = _parked_status(job)
        store.save_job(job)
        return job

    for _ in range(max_steps):
        if job["status"] == "done":
            break
        resp = llm.create(
            max_tokens=16000,
            system=_system(world),
            tools=tools.TOOL_DEFS,
            messages=job["messages"],
            output_config={"effort": config.EFFORT},
            thinking={"type": "adaptive", "display": "summarized"},
            cache_control={"type": "ephemeral"},
        )
        assistant = {"role": "assistant", "content": llm.dump_content(resp.content)}
        job["messages"].append(assistant)
        job["steps"] += 1
        reasoning = _reasoning(assistant)
        if reasoning:
            store.log(job["id"], world.day, "reasoning", "amber", None, reasoning)
        note = _texts(assistant)
        if note:
            store.log(job["id"], world.day, "thought", "amber", None, note)
        store.save_job(job)
        if on_step:
            on_step(job)

        if resp.stop_reason == "refusal":
            job["status"] = "failed"
            store.log(job["id"], world.day, "job", "refused", None, "Model declined this request", "error")
            break
        if resp.stop_reason == "pause_turn":
            continue
        if resp.stop_reason != "tool_use":
            # Ended without a tool: treat as a question for the PM, never silently "done".
            job["pending"].append({"tool_use_id": None, "kind": "reply", "tool": "message",
                                   "input": {"question": note or "(no message)"}, "day": world.day})
            break

        _process_tool_uses(job, world, crash_after_first_tool=crash_after_first_tool)
        if job["status"] == "done":
            _flush_results_if_ready(job)
            store.log(job["id"], world.day, "job", "finished", None, job["report"])
            break
        if not _flush_results_if_ready(job):
            break  # something is pending (approval, question or wait)
        store.save_job(job)

    if job["status"] != "done":
        job["status"] = _parked_status(job) if job["pending"] else "running"
    store.save_job(job)
    return job


def _parked_status(job: dict) -> str:
    kinds = {p["kind"] for p in job["pending"]}
    if kinds & {"approval", "question", "reply"}:
        return "needs_human"
    return "waiting_events"


def resolve(job_id: str, tool_use_id: str | None, world: World, approve: bool | None = None, answer: str = "") -> dict:
    """A human answers a pending item: approve/reject an irreversible action, or answer a question."""
    job = store.get_job(job_id)
    item = next(p for p in job["pending"] if p["tool_use_id"] == tool_use_id)
    job["pending"] = [p for p in job["pending"] if p is not item and p["tool_use_id"] != tool_use_id]
    if item["kind"] == "approval":
        if approve:
            try:
                out = tools.execute(item["tool"], item["input"], world, job)
                job["partial_results"][tool_use_id] = {"content": out, "is_error": False}
                store.log(job_id, world.day, "action", item["tool"], item["detail"], out, "approved")
            except (ToolOutage, KeyError, ValueError) as e:
                job["partial_results"][tool_use_id] = {"content": f"Error: {e}", "is_error": True}
                store.log(job_id, world.day, "action", item["tool"], item["detail"], str(e), "error")
        else:
            msg = f"Human REJECTED this action. Reason: {answer or 'none given'}. Do not retry it unchanged."
            job["partial_results"][tool_use_id] = {"content": msg, "is_error": False}
            store.log(job_id, world.day, "action", item["tool"], item["detail"], msg, "rejected")
    elif item["kind"] == "question":
        job["partial_results"][tool_use_id] = {"content": f"PM answered: {answer}", "is_error": False}
        store.log(job_id, world.day, "human", "answer", item["input"], answer)
    elif item["kind"] == "reply":
        job["messages"].append({"role": "user", "content": f"PM: {answer}"})
        store.log(job_id, world.day, "human", "message", item["input"], answer)
    _flush_results_if_ready(job)
    job["status"] = _parked_status(job) if job["pending"] else "running"
    store.save_job(job)
    return job


def wake_waiting(world: World, events: list[str]) -> list[str]:
    """Deliver new events (after the clock advances) to every parked job. Returns woken job ids."""
    woken = []
    for job in store.list_jobs():
        waits = [p for p in job["pending"] if p["kind"] == "wait"]
        if not waits:
            continue
        msg = (f"Woken on Day {world.day} ({world.today}). New events since you parked:\n" +
               ("\n".join(f"- {e}" for e in events) if events else "- (no new events)"))
        for w in waits:
            job["partial_results"][w["tool_use_id"]] = {"content": msg, "is_error": False}
        job["pending"] = [p for p in job["pending"] if p["kind"] != "wait"]
        store.log(job["id"], world.day, "wake", "events", None, msg)
        _flush_results_if_ready(job)
        job["status"] = _parked_status(job) if job["pending"] else "running"
        store.save_job(job)
        woken.append(job["id"])
    return woken
