"""Simulated project environment: mailbox, files, records, schedule and a day clock.

Everything Amber touches lives here, persisted to runtime/world.json so the
whole project survives a restart along with the agent's own job state.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
from datetime import date, timedelta
from pathlib import Path

from .config import RUNTIME_DIR, SEED_PATH

WORLD_PATH = RUNTIME_DIR / "world.json"

TABLES = ("submittals", "schedule", "vendors", "bids", "budget", "purchase_orders")


class ToolOutage(Exception):
    """Raised when a simulated system is down (tests failure recovery)."""


class World:
    def __init__(self, path: Path = WORLD_PATH):
        self.path = path
        if not path.exists():
            self.reset()
        self.data = json.loads(path.read_text(encoding="utf-8"))

    # ---------- persistence ----------
    def reset(self):
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_PATH, self.path)
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self.data.setdefault("scheduled", [])
        self.data.setdefault("counters", {"email": 100, "draft": 0, "po": 2})
        self.data.setdefault("outages_today", [])
        self.save()

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash never leaves a half-written world

    def reload(self):
        self.data = json.loads(self.path.read_text(encoding="utf-8"))

    # ---------- clock ----------
    @property
    def day(self) -> int:
        return self.data["sim"]["day"]

    def date_of(self, day: int) -> str:
        start = date.fromisoformat(self.data["sim"]["start_date"])
        return (start + timedelta(days=day - 1)).isoformat()

    @property
    def today(self) -> str:
        return self.date_of(self.day)

    def advance_day(self) -> list[str]:
        """Move the clock forward one day and apply that day's events. Returns summaries."""
        self.data["sim"]["day"] += 1
        d = self.day
        self.data["outages_today"] = []
        summaries: list[str] = []
        for ev in self.data["events"]:
            if ev["day"] == d:
                summaries.append(self._apply_event(ev))
        remaining = []
        for ev in self.data["scheduled"]:
            if ev["day"] <= d:
                summaries.append(self._apply_event(ev))
            else:
                remaining.append(ev)
        self.data["scheduled"] = remaining
        self.save()
        return summaries

    def _apply_event(self, ev: dict) -> str:
        t = ev["type"]
        if t == "email":
            em = self._deliver(ev["email"])
            return f"New email {em['id']} from {em['from']}: \"{em['subject']}\""
        if t == "schedule_change":
            act = self._find("schedule", ev["activity_id"])
            act.update(ev["fields"])
            return f"Schedule change: {ev['summary']}"
        if t == "outage":
            self.data["outages_today"].append(ev["tool_group"])
            return f"System outage: {ev['summary']}"
        return f"Event: {ev}"

    def _deliver(self, email: dict) -> dict:
        self.data["counters"]["email"] += 1
        em = {"id": f"EM-{self.data['counters']['email']:03d}", "day": self.day, **email}
        self.data["mailbox"]["inbox"].append(em)
        return em

    def check_outage(self, group: str):
        if group in self.data.get("outages_today", []):
            raise ToolOutage(f"The {group} system is unavailable today (Day {self.day}). Try again later.")

    # ---------- records ----------
    def _find(self, table: str, rid: str) -> dict:
        for row in self.data["records"][table]:
            if row["id"] == rid:
                return row
        raise KeyError(f"No record {rid} in {table}")

    def query(self, table: str, filters: dict | None = None) -> list[dict]:
        if table not in TABLES:
            raise KeyError(f"Unknown table {table}. Tables: {', '.join(TABLES)}")
        if table in ("submittals", "schedule"):
            self.check_outage("records")
        rows = self.data["records"][table]
        for k, v in (filters or {}).items():
            rows = [r for r in rows if str(r.get(k, "")).lower() == str(v).lower()]
        return copy.deepcopy(rows)

    def update(self, table: str, rid: str, fields: dict) -> dict:
        if table in ("submittals", "schedule"):
            self.check_outage("records")
        row = self._find(table, rid)
        before = {k: row.get(k) for k in fields}
        row.update(fields)
        self.save()
        return {"id": rid, "before": before, "after": fields}

    # ---------- documents & search ----------
    def all_sources(self) -> list[dict]:
        out = []
        for d in self.data["documents"]:
            out.append({"id": d["id"], "kind": d["type"], "title": d["title"], "text": d["text"]})
        for folder in ("inbox", "outbox"):
            for m in self.data["mailbox"][folder]:
                if m["day"] > self.day:
                    continue
                out.append({"id": m["id"], "kind": f"email/{folder}", "title": m["subject"],
                            "text": f"From: {m['from']} To: {m['to']} Day {m['day']} ({self.date_of(m['day'])}). {m['body']}"})
        for table in TABLES:
            for r in self.data["records"][table]:
                out.append({"id": f"{table}/{r['id']}", "kind": f"record/{table}",
                            "title": r.get("title") or r.get("name") or r.get("package") or r["id"],
                            "text": json.dumps(r)})
        return out

    def search(self, query: str, limit: int = 8) -> list[dict]:
        terms = [t for t in re.findall(r"[a-z0-9@.\-]+", query.lower()) if len(t) > 1]
        scored = []
        for s in self.all_sources():
            hay = (s["title"] + " " + s["text"]).lower()
            score = sum(hay.count(t) for t in terms)
            if score:
                snippet = s["text"][:220] + ("..." if len(s["text"]) > 220 else "")
                scored.append((score, {"id": s["id"], "kind": s["kind"], "title": s["title"], "snippet": snippet}))
        scored.sort(key=lambda x: -x[0])
        return [s for _, s in scored[:limit]]

    def read(self, source_id: str) -> dict:
        for s in self.all_sources():
            if s["id"] == source_id:
                return s
        raise KeyError(f"No source with id {source_id}. Use search_project to find ids.")

    # ---------- mail ----------
    def list_mail(self, folder: str = "inbox", since_day: int | None = None) -> list[dict]:
        msgs = [m for m in self.data["mailbox"].get(folder, []) if m.get("day", 0) <= self.day]
        if since_day is not None:
            msgs = [m for m in msgs if m.get("day", 0) >= since_day]
        return copy.deepcopy(msgs)

    def create_draft(self, to: str, subject: str, body: str) -> dict:
        self.data["counters"]["draft"] += 1
        d = {"id": f"DR-{self.data['counters']['draft']:03d}", "to": to, "subject": subject, "body": body, "day": self.day}
        self.data["mailbox"]["drafts"].append(d)
        self.save()
        return d

    def get_draft(self, draft_id: str) -> dict:
        for d in self.data["mailbox"]["drafts"]:
            if d["id"] == draft_id:
                return d
        raise KeyError(f"No draft {draft_id}")

    def send(self, draft_id: str) -> dict:
        d = self.get_draft(draft_id)
        self.data["counters"]["email"] += 1
        sent = {"id": f"EM-{self.data['counters']['email']:03d}", "day": self.day, "from": self.data["project"]["pm_email"],
                "to": d["to"], "subject": d["subject"], "body": d["body"], "draft_id": draft_id}
        self.data["mailbox"]["outbox"].append(sent)
        self.data["mailbox"]["drafts"] = [x for x in self.data["mailbox"]["drafts"] if x["id"] != draft_id]
        # Simulated counterpart: vendors reply after a delay.
        bank = self.data["reply_bank"]
        reply = bank.get(d["to"].lower()) or (bank["*"] if d["to"].lower() != self.data["project"]["pm_email"] else None)
        if reply:
            self.data["scheduled"].append({"day": self.day + reply["delay_days"], "type": "email",
                                           "email": {"from": d["to"], "to": self.data["project"]["pm_email"],
                                                     "subject": reply["subject"], "body": reply["body"]}})
        self.save()
        return sent

    # ---------- purchase orders ----------
    def issue_po(self, vendor_id: str, package: str, amount_inr: int, terms: str) -> dict:
        self._find("vendors", vendor_id)
        self.data["counters"]["po"] += 1
        po = {"id": f"PO-{self.data['counters']['po']:04d}", "vendor_id": vendor_id, "package": package,
              "amount_inr": amount_inr, "status": "Issued", "terms": terms, "issued_day": self.day}
        self.data["records"]["purchase_orders"].append(po)
        for b in self.data["records"]["budget"]:
            if b["package"].lower() == package.lower():
                b["committed_inr"] += amount_inr
        self.save()
        return po
