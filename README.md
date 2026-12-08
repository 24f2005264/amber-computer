# Amber Computer: a long-horizon agent for construction

**Kaya AI Grand Challenge, Track 01: Amber General Intelligence (1.1 + 1.2 + 1.3)**

Give Amber a job in plain English, the way you'd hand it to a project engineer. It plans the steps, pulls context from scattered sources, calls specialist agents when a step needs depth, asks a person before anything that can't be undone, and carries the job across simulated days, surviving restarts without ever doing the same thing twice.

## What it does

| Track requirement | How Amber Computer meets it |
|---|---|
| Any job, end to end (1.1) | One generic toolset (search, read, records, mail, specialists, ask, wait). No job-specific code: the same agent chases submittals, buys switchgear, or investigates a blocked chiller. |
| Orchestrating specialists (1.2) | `bid_leveler`, `spec_compliance`, `vendor_risk` and `schedule_impact` agents return structured, cited findings. Amber checks them against each other and against requirements. In the demo, the bid leveler ranks the cheapest bid first, and the spec checker shows that bid fails the 65 kA / UL 891 requirement. Amber catches the conflict instead of passing it on. |
| Work that takes days (1.3) | A simulated clock delivers late vendor replies, schedule slips, price changes and system outages. Jobs park with `wait_for_events` and wake when something changes. |
| Asks before anything irreversible | `send_email` and `issue_purchase_order` never execute directly. They become approval cards showing what will happen and why. Rejections go back to the agent with the reason. |
| Logs every action and specialist call | An append-only audit trail of every model turn, tool call, specialist call, approval, wake-up and recovery, tagged with the sim day. |
| Keeps its own record, resumes after restart | The plan, conversation, pending items and partial tool results are committed to SQLite after every step. A crash between a tool call and its result is recovered on restart. Completed calls are skipped, and an idempotency ledger blocks duplicate emails and POs, even across jobs. |
| Shows where every decision came from | Every record update must cite a source id. Specialist findings carry source ids. Final reports cite emails, specs and records. |

## Architecture

```
PM (plain English job) â”€â”€â–º Amber orchestrator (Claude Opus 5.5, manual tool loop)
                              â”‚  plan Â· context Â· act Â· wait Â· report
          â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¼â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
     Generic tools        Specialists (Claude, JSON + cites)   Gates
  search / read / records  bid_leveler Â· spec_compliance       irreversible â†’ human approval
  mail drafts / update     vendor_risk Â· schedule_impact       ask_human â†’ PM answer
                                                               wait_for_events â†’ sim clock
          â”‚
   Project world (mailbox, specs, bids, minutes, submittal log, schedule, POs, budget)
   + event stream over simulated days (late replies, slips, outages)

   Durable store (SQLite): jobs Â· audit trail Â· idempotency ledger
```

## Run it

```bash
pip install -r requirements.txt
python -m streamlit run app.py
# then paste your Anthropic API key into the sidebar field (kept only for that browser session)
python tests/test_offline.py   # offline tests with a scripted model, no key needed
```

Prefer a file? Put `ANTHROPIC_API_KEY=...` in `.env` (see `.env.example`) and run `python check_setup.py` to confirm it works.

## Demo script (about 3 minutes)

1. **Chase late submittals.** Start the example job. Amber reads the log and schedule, finds four submittals more than a week late, and notices TrayCo has no email in the vendor master. It finds the address in the 2027-01-07 meeting minutes. It drafts the chase emails, and each send waits for your approval.
2. **Advance the day.** Vendor replies arrive. Amber updates the submittal log, citing each reply. It works out schedule risk: chillers (critical, zero float) and switchgear are at risk, while the generator has 25 days of float.
3. **Day 3 outage.** The records system is down. Amber notes it, waits, and retries the next day.
4. **Crash it.** Turn on "Inject crash", run, then press "Restart agent". The audit trail shows â™»ï¸ recovery and no duplicate actions.
5. **Buy the switchgear.** Amber sends the bids to the bid leveler, spec compliance and vendor risk specialists. Bharat is cheapest but non-compliant (50 kA, no UL 891). Northwind is compliant but has a delivery risk. Apex is compliant but over budget after leveling. Amber escalates the trade-off with a recommendation, and only issues the PO after you sign off.
