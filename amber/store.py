"""Durable job store (SQLite).

- jobs:    each job's goal, status, plan, full conversation, pending human items
- actions: append-only audit trail of every step, tool call and specialist call
- ledger:  idempotency keys for irreversible side effects (never email/order twice)

Every step is committed before the next one starts, so killing the process at any
point loses at most the in-flight model call, never a side effect.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, title TEXT, goal TEXT, status TEXT,
  plan TEXT DEFAULT '[]', messages TEXT DEFAULT '[]', pending TEXT DEFAULT '[]',
  partial_results TEXT DEFAULT '{}', report TEXT DEFAULT '', steps INTEGER DEFAULT 0,
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, ts REAL, sim_day INTEGER,
  kind TEXT, name TEXT, input TEXT, output TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS ledger (
  key TEXT PRIMARY KEY, job_id TEXT, tool TEXT, result TEXT, ts REAL
);
"""

JSON_FIELDS = ("plan", "messages", "pending", "partial_results")


def _conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _conn() as c:
        c.executescript(SCHEMA)


def reset():
    with _conn() as c:
        c.executescript("DROP TABLE IF EXISTS jobs; DROP TABLE IF EXISTS actions; DROP TABLE IF EXISTS ledger;")
        c.executescript(SCHEMA)


def _row_to_job(r) -> dict:
    j = dict(r)
    for f in JSON_FIELDS:
        j[f] = json.loads(j[f])
    return j


def create_job(goal: str, title: str | None = None) -> dict:
    jid = "JOB-" + uuid.uuid4().hex[:6].upper()
    now = time.time()
    with _conn() as c:
        c.execute("INSERT INTO jobs (id,title,goal,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                  (jid, title or goal[:60], goal, "running", now, now))
    return get_job(jid)


def get_job(jid: str) -> dict:
    with _conn() as c:
        r = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not r:
        raise KeyError(jid)
    return _row_to_job(r)


def list_jobs() -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM jobs ORDER BY created_at DESC").fetchall()
    return [_row_to_job(r) for r in rows]


def save_job(job: dict):
    job["updated_at"] = time.time()
    with _conn() as c:
        c.execute(
            "UPDATE jobs SET title=?, status=?, plan=?, messages=?, pending=?, partial_results=?, report=?, steps=?, updated_at=? WHERE id=?",
            (job["title"], job["status"], json.dumps(job["plan"]), json.dumps(job["messages"]),
             json.dumps(job["pending"]), json.dumps(job["partial_results"]), job["report"], job["steps"],
             job["updated_at"], job["id"]))


def log(job_id: str, sim_day: int, kind: str, name: str, inp=None, out=None, status: str = "ok"):
    with _conn() as c:
        c.execute("INSERT INTO actions (job_id,ts,sim_day,kind,name,input,output,status) VALUES (?,?,?,?,?,?,?,?)",
                  (job_id, time.time(), sim_day, kind, name,
                   inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False),
                   out if isinstance(out, str) else json.dumps(out, ensure_ascii=False), status))


def actions(job_id: str | None = None) -> list[dict]:
    with _conn() as c:
        if job_id:
            rows = c.execute("SELECT * FROM actions WHERE job_id=? ORDER BY id", (job_id,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM actions ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def ledger_get(key: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM ledger WHERE key=?", (key,)).fetchone()
    return dict(r) if r else None


def ledger_put(key: str, job_id: str, tool: str, result: dict):
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO ledger (key,job_id,tool,result,ts) VALUES (?,?,?,?,?)",
                  (key, job_id, tool, json.dumps(result), time.time()))


init()
