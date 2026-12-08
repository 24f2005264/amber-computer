"""Amber's tools. Generic building blocks (search, read, records, mail, specialists)
so the same agent can take on jobs it was never specifically built for.

Gates:
- IRREVERSIBLE tools never run without a human approval.
- ask_human pauses the job for an answer.
- wait_for_events parks the job until the simulated clock moves.
"""
from __future__ import annotations

import hashlib
import json

from . import specialists, store
from .world import TABLES, World

IRREVERSIBLE = {"send_email", "issue_purchase_order"}
PAUSING = {"ask_human": "question", "wait_for_events": "wait"}


def _t(name, description, props, required):
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}


TOOL_DEFS = [
    _t("update_plan", "Write or revise your plan for this job. Call it at the start, and whenever the situation changes. "
       "This is your persistent record of where the job stands; after a restart you resume from it.",
       {"steps": {"type": "array", "items": {"type": "object", "properties": {
           "id": {"type": "string"}, "title": {"type": "string"},
           "status": {"type": "string", "enum": ["todo", "doing", "waiting", "done", "blocked", "skipped"]},
           "owner": {"type": "string", "description": "amber, a specialist name, a vendor, or human"},
           "note": {"type": "string"}}, "required": ["id", "title", "status"], "additionalProperties": False}},
        "status_note": {"type": "string", "description": "One-line summary of where the job stands"}},
       ["steps", "status_note"]),
    _t("search_project", "Keyword search across every project source: specs, bids, meeting minutes, RFIs, emails and records. "
       "Returns ids you can read and cite.", {"query": {"type": "string"}}, ["query"]),
    _t("read_source", "Read the full text of a source by id (e.g. DOC-SPEC-262413, EM-002, submittals/S-003).",
       {"source_id": {"type": "string"}}, ["source_id"]),
    _t("query_records", f"Read rows from a project table. Tables: {', '.join(TABLES)}. Optional exact-match filters.",
       {"table": {"type": "string", "enum": list(TABLES)}, "filters": {"type": "object", "additionalProperties": {"type": "string"}}},
       ["table"]),
    _t("update_record", "Update fields on a record (submittal log, schedule, vendor master, ...). Reversible; always cite the source "
       "that justifies the change.",
       {"table": {"type": "string", "enum": list(TABLES)}, "record_id": {"type": "string"},
        "fields": {"type": "object"}, "source_id": {"type": "string", "description": "Id of the email/document justifying the change"}},
       ["table", "record_id", "fields", "source_id"]),
    _t("list_mailbox", "List emails in the project mailbox.",
       {"folder": {"type": "string", "enum": ["inbox", "outbox", "drafts"]},
        "since_day": {"type": "integer", "description": "Only emails on/after this sim day"}}, ["folder"]),
    _t("draft_email", "Create an email draft (does not send). Returns a draft id.",
       {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}, ["to", "subject", "body"]),
    _t("send_email", "Send a draft. IRREVERSIBLE: a human must approve, so give a clear reason. Duplicate sends are blocked.",
       {"draft_id": {"type": "string"}, "reason": {"type": "string"}}, ["draft_id", "reason"]),
    _t("issue_purchase_order", "Issue a purchase order to a vendor. IRREVERSIBLE and commits budget: needs human approval.",
       {"vendor_id": {"type": "string"}, "package": {"type": "string"}, "amount_inr": {"type": "integer"},
        "terms": {"type": "string"}, "reason": {"type": "string", "description": "Why this vendor, with evidence"}},
       ["vendor_id", "package", "amount_inr", "terms", "reason"]),
    _t("call_specialist", "Hand a step to a specialist agent. Available specialists:\n" + specialists.describe() +
       "\nPass the ids of every source it needs; it only sees what you give it. Check its output before relying on it.",
       {"specialist": {"type": "string", "enum": list(specialists.SPECIALISTS)}, "task": {"type": "string"},
        "source_ids": {"type": "array", "items": {"type": "string"}}}, ["specialist", "task", "source_ids"]),
    _t("ask_human", "Ask the project manager a question or for a decision you should not make alone. Pauses the job until answered.",
       {"question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}}, ["question"]),
    _t("wait_for_events", "Park the job until something changes (new emails, schedule updates, the next day). Use when you are "
       "waiting on vendors or other people. You will be woken with the list of new events.",
       {"waiting_for": {"type": "string"}}, ["waiting_for"]),
    _t("finish_job", "Finish the job with a short report for the project manager. Cite source ids for key facts.",
       {"report": {"type": "string"}}, ["report"]),
]


def idempotency_key(name: str, inp: dict, world: World) -> str:
    if name == "send_email":
        d = world.get_draft(inp["draft_id"]) if _draft_exists(world, inp["draft_id"]) else {"to": inp["draft_id"], "subject": ""}
        basis = f"send_email|{d['to'].lower()}|{d['subject'].strip().lower()}"
    elif name == "issue_purchase_order":
        basis = f"po|{inp['vendor_id']}|{inp['package'].strip().lower()}"
    else:
        basis = name + json.dumps(inp, sort_keys=True)
    return hashlib.sha256(basis.encode()).hexdigest()[:16]


def _draft_exists(world: World, draft_id: str) -> bool:
    return any(d["id"] == draft_id for d in world.data["mailbox"]["drafts"])


def already_done(name: str, inp: dict, world: World) -> dict | None:
    """Return the prior result if this irreversible action already happened (any job)."""
    if name not in IRREVERSIBLE:
        return None
    hit = store.ledger_get(idempotency_key(name, inp, world))
    return json.loads(hit["result"]) if hit else None


def describe_for_approval(name: str, inp: dict, world: World) -> dict:
    if name == "send_email":
        d = world.get_draft(inp["draft_id"])
        return {"action": "Send email", "to": d["to"], "subject": d["subject"], "body": d["body"], "reason": inp.get("reason", "")}
    if name == "issue_purchase_order":
        return {"action": "Issue purchase order", **inp}
    return {"action": name, **inp}


def execute(name: str, inp: dict, world: World, job: dict) -> str:
    """Run a non-pausing tool (or an approved irreversible one). Returns a JSON string."""
    if name == "update_plan":
        job["plan"] = {"steps": inp["steps"], "status_note": inp.get("status_note", ""), "day": world.day}
        return json.dumps({"ok": True, "saved_steps": len(inp["steps"])})
    if name == "search_project":
        return json.dumps(world.search(inp["query"]))
    if name == "read_source":
        return json.dumps(world.read(inp["source_id"]))
    if name == "query_records":
        return json.dumps(world.query(inp["table"], inp.get("filters")))
    if name == "update_record":
        return json.dumps(world.update(inp["table"], inp["record_id"], inp["fields"]) | {"source_id": inp["source_id"]})
    if name == "list_mailbox":
        return json.dumps(world.list_mail(inp["folder"], inp.get("since_day")))
    if name == "draft_email":
        if not inp["to"].strip() or "@" not in inp["to"]:
            raise ValueError("Recipient email missing or invalid. Find the right address (search_project) or ask_human.")
        return json.dumps(world.create_draft(inp["to"], inp["subject"], inp["body"]))
    if name == "call_specialist":
        out = specialists.run(world, inp["specialist"], inp["task"], inp["source_ids"])
        return json.dumps(out)
    if name in IRREVERSIBLE:
        prior = already_done(name, inp, world)
        if prior:
            return json.dumps({"skipped_duplicate": True, "already_done": prior,
                               "note": "This exact action was already performed; it was NOT repeated."})
        key = idempotency_key(name, inp, world)
        if name == "send_email":
            res = world.send(inp["draft_id"])
        else:
            res = world.issue_po(inp["vendor_id"], inp["package"], inp["amount_inr"], inp["terms"])
        store.ledger_put(key, job["id"], name, res)
        return json.dumps({"ok": True, "result": res})
    if name == "finish_job":
        job["report"] = inp["report"]
        return json.dumps({"ok": True})
    raise KeyError(f"Unknown tool {name}")
