"""Amber Computer: control room UI (Streamlit)."""
import json

import streamlit as st

from amber import agent, llm, store
from amber.world import World

st.set_page_config(page_title="Amber Computer", page_icon="🟧", layout="wide")

EXAMPLES = {
    "Chase late submittals (1.1)": "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk.",
    "Buy the switchgear package (1.2)": "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget X (see the budget record). Compare the bids properly, check them against the spec and the vendors' track record, and bring me a recommendation before anything is committed.",
    "A job it was never built for": "Find out what is blocking the chillers on Project Alpha, beyond the shop drawings, and get it moving.",
}

STATUS_BADGE = {"running": "🟢 running", "needs_human": "🟠 needs you", "waiting_events": "🔵 waiting on events",
                "done": "✅ done", "failed": "🔴 failed"}
KIND_ICON = {"thought": "💭", "reasoning": "🧩", "tool": "🔧", "specialist": "🧠", "approval": "✋", "action": "⚡", "pause": "⏸️",
             "wake": "⏰", "human": "👤", "guard": "🛡️", "recovery": "♻️", "job": "📌"}


def clear_session():
    """Forget UI state (simulates a restart) but keep the API key the user typed."""
    for k in list(st.session_state.keys()):
        if k != "api_key":
            del st.session_state[k]


def world() -> World:
    return World()  # re-read from disk every render: the disk is the source of truth


def run_job(job_id, crash=False):
    w = world()
    with st.spinner(f"Amber is working on {job_id}…"):
        try:
            agent.run(job_id, w, crash_after_first_tool=crash)
        except agent.SimulatedCrash as e:
            st.session_state["flash"] = f"💥 {e}. Click 'Restart agent' to recover."
        except llm.MissingAPIKey as e:
            st.session_state["flash"] = f"🔑 {e} The job is saved and will continue once a key is added."
        except Exception as e:  # surface API/network errors without losing state
            st.session_state["flash"] = f"⚠️ Agent stopped: {type(e).__name__}: {e}. State is saved; press Run to continue."


# ---------------- sidebar: clock & controls ----------------
w = world()
with st.sidebar:
    st.title("🟧 Amber Computer")
    st.caption("Long-horizon agent for construction (Track 01)")
    key_in = st.text_input("Anthropic API key", value="", type="password", placeholder="sk-ant-...", key="api_key",
                           help="Kept only in this browser session. Never saved to disk or sent anywhere except the Anthropic API.")
    llm.set_api_key(key_in)
    if llm.has_api_key():
        st.success("API key ready", icon="🔑")
    else:
        st.warning("Paste an Anthropic API key to let Amber work.", icon="🔑")
    st.metric("Simulated day", f"Day {w.day}", w.today)
    if w.data.get("outages_today"):
        st.warning("Outage today: " + ", ".join(w.data["outages_today"]))
    if st.button("⏭️ Advance to next day", use_container_width=True):
        events = w.advance_day()
        woken = agent.wake_waiting(w, events)
        st.session_state["flash"] = f"Day {w.day}: {len(events)} event(s). Woke {len(woken)} job(s)."
        for jid in woken:
            run_job(jid)
        st.rerun()
    if st.button("♻️ Restart agent (resume all jobs)", use_container_width=True,
                 help="Simulates a process restart: nothing is held in memory, every job resumes from the saved store."):
        clear_session()
        resumed = [j["id"] for j in store.list_jobs() if j["status"] == "running"]
        for jid in resumed:
            run_job(jid)
        st.session_state["flash"] = f"Restarted. Resumed {len(resumed)} running job(s) from saved state."
        st.rerun()
    st.session_state["crash"] = st.toggle("💥 Inject crash after next tool call", value=False)
    with st.expander("Reset demo"):
        if st.button("Reset world and jobs", type="secondary"):
            w.reset()
            store.reset()
            clear_session()
            st.rerun()

if msg := st.session_state.pop("flash", None):
    st.info(msg)

# ---------------- new job ----------------
st.subheader("Give Amber a job")
c1, c2 = st.columns([3, 1])
with c2:
    pick = st.radio("Examples", list(EXAMPLES), index=0, label_visibility="collapsed")
with c1:
    goal = st.text_area("Job in plain English", value=EXAMPLES[pick], height=90, label_visibility="collapsed")
if st.button("▶️ Start job", type="primary", disabled=not llm.has_api_key(),
             help=None if llm.has_api_key() else "Add your API key in the sidebar first"):
    job = agent.new_job(goal, world())
    st.session_state["sel"] = job["id"]
    run_job(job["id"], crash=st.session_state.get("crash", False))
    st.rerun()

jobs = store.list_jobs()
if not jobs:
    st.info("No jobs yet. Pick an example above and press Start.")
    st.stop()

# ---------------- needs-you queue (across all jobs) ----------------
queue = [(j, p) for j in jobs for p in j["pending"] if p["kind"] in ("approval", "question", "reply")]
if queue:
    st.subheader(f"✋ Needs your sign-off ({len(queue)})")
    for j, p in queue:
        key = f"{j['id']}-{p['tool_use_id']}"
        with st.container(border=True):
            st.caption(f"{j['id']} · {j['title']} · Day {p['day']}")
            if p["kind"] == "approval":
                d = p["detail"]
                st.markdown(f"**{d['action']}** (irreversible)")
                if p["tool"] == "send_email":
                    st.markdown(f"**To:** {d['to']}  \n**Subject:** {d['subject']}")
                    st.code(d["body"], language=None)
                else:
                    st.json({k: v for k, v in d.items() if k not in ("action", "reason")})
                st.markdown(f"_Why:_ {d.get('reason', '')}")
                note = st.text_input("Note (optional, sent back if you reject)", key="n" + key)
                a, b, _ = st.columns([1, 1, 4])
                if a.button("✅ Approve", key="a" + key):
                    agent.resolve(j["id"], p["tool_use_id"], world(), approve=True)
                    run_job(j["id"], crash=st.session_state.get("crash", False))
                    st.rerun()
                if b.button("❌ Reject", key="r" + key):
                    agent.resolve(j["id"], p["tool_use_id"], world(), approve=False, answer=note)
                    run_job(j["id"])
                    st.rerun()
            else:
                st.markdown(f"**Amber asks:** {p['input'].get('question')}")
                opts = p["input"].get("options") or []
                if opts:
                    st.markdown("\n".join(f"- {o}" for o in opts))
                ans = st.text_input("Your answer", key="q" + key)
                if st.button("Send answer", key="s" + key) and ans:
                    agent.resolve(j["id"], p["tool_use_id"], world(), answer=ans)
                    run_job(j["id"])
                    st.rerun()

# ---------------- job detail ----------------
st.subheader("Jobs")
ids = [j["id"] for j in jobs]
sel = st.session_state.get("sel", ids[0])
sel = st.selectbox("Job", ids, index=ids.index(sel) if sel in ids else 0,
                   format_func=lambda i: f"{i} · {STATUS_BADGE.get(next(j for j in jobs if j['id']==i)['status'],'')} · {next(j for j in jobs if j['id']==i)['title']}")
st.session_state["sel"] = sel
job = store.get_job(sel)

top = st.columns([2, 1, 1, 1])
top[0].markdown(f"**Goal:** {job['goal']}")
top[1].metric("Status", STATUS_BADGE.get(job["status"], job["status"]))
top[2].metric("Model turns", job["steps"])
if job["status"] == "running" and top[3].button("▶️ Run / continue"):
    run_job(sel, crash=st.session_state.get("crash", False))
    st.rerun()
if job["status"] == "waiting_events":
    top[3].info("Parked: advance the day to deliver new events")

tab_plan, tab_trail, tab_report, tab_world = st.tabs(["🗺️ Plan", "🧾 Audit trail", "📄 Report", "🏗️ Project data"])

with tab_plan:
    plan = job["plan"] if isinstance(job["plan"], dict) else {"steps": [], "status_note": ""}
    if plan.get("status_note"):
        st.markdown(f"**Where it stands:** {plan['status_note']}")
    icons = {"todo": "⬜", "doing": "🔄", "waiting": "⏳", "done": "✅", "blocked": "⛔", "skipped": "➖"}
    for s in plan.get("steps", []):
        owner = f" · _{s['owner']}_" if s.get("owner") else ""
        note = f"  \n  <small>{s['note']}</small>" if s.get("note") else ""
        st.markdown(f"{icons.get(s['status'], '•')} **{s['id']}** {s['title']}{owner}{note}", unsafe_allow_html=True)
    if not plan.get("steps"):
        st.caption("No plan yet.")

with tab_trail:
    acts = store.actions(sel)
    only = st.multiselect("Show", sorted({a["kind"] for a in acts}), default=None, placeholder="All kinds")
    for a in acts:
        if only and a["kind"] not in only:
            continue
        icon = KIND_ICON.get(a["kind"], "•")
        status = "" if a["status"] == "ok" else f" · **{a['status']}**"
        label = f"{icon} Day {a['sim_day']} · {a['kind']} · {a['name']}{status}"
        if a["kind"] == "thought":
            st.markdown(f"{label}: {a['output']}")
            continue
        with st.expander(label):
            if a["input"] and a["input"] != "null":
                st.markdown("**Input**")
                try:
                    st.json(json.loads(a["input"]))
                except Exception:
                    st.code(a["input"])
            if a["output"] and a["output"] != "null":
                st.markdown("**Output**")
                try:
                    st.json(json.loads(a["output"]))
                except Exception:
                    st.code(a["output"], language=None)

with tab_report:
    st.markdown(job["report"] or "_Not finished yet._")

with tab_world:
    w = world()
    t1, t2, t3, t4, t5 = st.tabs(["Submittal log", "Schedule", "Mail", "POs & budget", "Bids"])
    t1.dataframe(w.data["records"]["submittals"], use_container_width=True)
    t2.dataframe(w.data["records"]["schedule"], use_container_width=True)
    with t3:
        st.markdown("**Outbox (sent by Amber)**")
        st.dataframe(w.data["mailbox"]["outbox"], use_container_width=True)
        st.markdown("**Inbox**")
        st.dataframe([m for m in w.data["mailbox"]["inbox"] if m["day"] <= w.day], use_container_width=True)
    with t4:
        st.dataframe(w.data["records"]["purchase_orders"], use_container_width=True)
        st.dataframe(w.data["records"]["budget"], use_container_width=True)
    t5.dataframe(w.data["records"]["bids"], use_container_width=True)
