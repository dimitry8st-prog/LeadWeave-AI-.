"""Local campaign engine with an SQLite Email simulator."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone

from leadweave import open_db, show_draft


INTERVALS = (0, 5, 10)
STOP_REASONS = (
    "replied", "interested", "not_interested", "do_not_contact", "converted", "manual_stop"
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS outreach_campaigns (
    draft_id INTEGER PRIMARY KEY REFERENCES drafts(id),
    approved_messages TEXT NOT NULL,
    followups TEXT NOT NULL,
    started_at TEXT
);
CREATE TABLE IF NOT EXISTS outreach_stops (
    draft_id INTEGER NOT NULL REFERENCES outreach_campaigns(draft_id),
    crm_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (draft_id, crm_id)
);
CREATE TABLE IF NOT EXISTS outreach_dnc (
    crm_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS outreach_steps (
    draft_id INTEGER NOT NULL REFERENCES outreach_campaigns(draft_id),
    crm_id TEXT NOT NULL,
    step INTEGER NOT NULL CHECK (step BETWEEN 1 AND 3),
    due_at TEXT NOT NULL,
    body TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN
        ('queued', 'dispatching', 'accepted', 'cancelled', 'outcome_unknown')),
    PRIMARY KEY (draft_id, crm_id, step)
);
CREATE TABLE IF NOT EXISTS outreach_events (
    event_id TEXT PRIMARY KEY,
    draft_id INTEGER NOT NULL REFERENCES outreach_campaigns(draft_id),
    crm_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS outreach_local_mail (
    draft_id INTEGER NOT NULL,
    crm_id TEXT NOT NULL,
    step INTEGER NOT NULL,
    body TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    PRIMARY KEY (draft_id, crm_id, step),
    FOREIGN KEY (draft_id, crm_id, step)
        REFERENCES outreach_steps(draft_id, crm_id, step)
);
CREATE INDEX IF NOT EXISTS outreach_due ON outreach_steps (state, due_at);
"""


def open_engine(path):
    db = open_db(path)
    try:
        db.executescript(SCHEMA)
    except sqlite3.Error:
        db.close()
        raise
    return db


@contextmanager
def write_transaction(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Provide a time zone in the timestamp")
    return dt.astimezone(timezone.utc)


def utc_text(dt):
    return dt.isoformat(timespec="microseconds")


def campaign(db, draft_id):
    row = db.execute(
        "SELECT * FROM outreach_campaigns WHERE draft_id=?", (draft_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Approve this draft before starting or recording events")
    return row


def approve(db, draft_id, followups):
    texts = [text.strip() for text in followups]
    if len(texts) != 2 or not all(texts):
        raise ValueError("Approve two non-empty follow-ups explicitly")
    with write_transaction(db):
        draft = show_draft(db, draft_id)
        snapshot = json.dumps(draft["messages"], ensure_ascii=False)
        followup_json = json.dumps(texts, ensure_ascii=False)
        current = db.execute(
            "SELECT approved_messages, followups FROM outreach_campaigns WHERE draft_id=?",
            (draft_id,),
        ).fetchone()
        if current is None:
            db.execute(
                "INSERT INTO outreach_campaigns(draft_id, approved_messages, followups) VALUES (?,?,?)",
                (draft_id, snapshot, followup_json),
            )
        elif (current["approved_messages"], current["followups"]) != (snapshot, followup_json):
            raise ValueError("Changes require a new campaign draft")
    return {"draft_id": draft_id, "approved": True}


def stop_reason(db, draft_id, crm_id):
    if db.execute("SELECT 1 FROM outreach_dnc WHERE crm_id=?", (crm_id,)).fetchone():
        return "do_not_contact"
    row = db.execute(
        "SELECT reason FROM outreach_stops WHERE draft_id=? AND crm_id=?", (draft_id, crm_id)
    ).fetchone()
    return row["reason"] if row else None


def start(db, draft_id, at):
    start_time = timestamp(at)
    normalized = utc_text(start_time)
    with write_transaction(db):
        row = campaign(db, draft_id)
        if row["started_at"] is not None:
            if row["started_at"] != normalized:
                raise ValueError("Campaign already has a start time")
            return {"draft_id": draft_id, "started_at": normalized, "repeated": True}
        db.execute(
            "UPDATE outreach_campaigns SET started_at=? WHERE draft_id=?", (normalized, draft_id)
        )
        followups = json.loads(row["followups"])
        for message in json.loads(row["approved_messages"]):
            crm_id = message["crm_id"]
            state = "cancelled" if stop_reason(db, draft_id, crm_id) else "queued"
            db.executemany(
                "INSERT INTO outreach_steps VALUES (?,?,?,?,?,?)",
                (
                    (draft_id, crm_id, number, utc_text(start_time + timedelta(days=days)),
                     body, state)
                    for number, (days, body) in enumerate(
                        zip(INTERVALS, [message["text"], *followups]), 1
                    )
                ),
            )
    return {"draft_id": draft_id, "started_at": normalized, "repeated": False}


def record_stop(db, draft_id, crm_id, event_id, reason):
    crm_id, event_id = crm_id.strip(), event_id.strip()
    if not crm_id or not event_id or reason not in STOP_REASONS:
        raise ValueError("A valid stop reason, lead ID and event ID are required")
    with write_transaction(db):
        messages = json.loads(campaign(db, draft_id)["approved_messages"])
        if not any(message["crm_id"] == crm_id for message in messages):
            raise ValueError("Lead is outside the approved audience")
        existing = db.execute(
            "SELECT draft_id, crm_id, reason FROM outreach_events WHERE event_id=?", (event_id,)
        ).fetchone()
        if existing:
            if tuple(existing) != (draft_id, crm_id, reason):
                raise ValueError("Event ID is already bound to another event")
            return {"event_id": event_id, "repeated": True}
        db.execute(
            "INSERT INTO outreach_events(event_id,draft_id,crm_id,reason) VALUES (?,?,?,?)",
            (event_id, draft_id, crm_id, reason),
        )
        db.execute(
            "INSERT OR IGNORE INTO outreach_stops VALUES (?,?,?)", (draft_id, crm_id, reason)
        )
        if reason == "do_not_contact":
            db.execute("INSERT OR IGNORE INTO outreach_dnc VALUES (?)", (crm_id,))
            db.execute(
                "UPDATE outreach_steps SET state='cancelled' WHERE crm_id=? AND state='queued'",
                (crm_id,),
            )
        else:
            db.execute(
                """UPDATE outreach_steps SET state='cancelled'
                   WHERE draft_id=? AND crm_id=? AND state='queued'""",
                (draft_id, crm_id),
            )
    return {"event_id": event_id, "repeated": False}


def claim_due(db, now):
    with write_transaction(db):
        selected = db.execute(
            """SELECT s.draft_id,s.crm_id,s.step FROM outreach_steps s
               WHERE s.state='queued' AND s.due_at<=?
               AND NOT EXISTS (
                 SELECT 1 FROM outreach_steps earlier
                 WHERE earlier.draft_id=s.draft_id AND earlier.crm_id=s.crm_id
                 AND earlier.step<s.step AND earlier.state<>'accepted'
               ) ORDER BY s.due_at,s.draft_id,s.crm_id,s.step LIMIT 1""", (now,)
        ).fetchone()
        if selected is None:
            return None
        key = tuple(selected)
        db.execute(
            """UPDATE outreach_steps SET state='dispatching'
               WHERE draft_id=? AND crm_id=? AND step=?""", key
        )
        return key


def simulate_email(db, key, now):
    # The simulator owns the same SQLite transaction as the final STOP check.
    # A real provider needs a separate adapter and reconciliation contract.
    with write_transaction(db):
        step = db.execute(
            "SELECT state,body FROM outreach_steps WHERE draft_id=? AND crm_id=? AND step=?", key
        ).fetchone()
        if step is None or step["state"] != "dispatching":
            raise ValueError("Step is not eligible for simulated submission")
        if stop_reason(db, *key[:2]):
            state = "cancelled"
        else:
            db.execute(
                "INSERT OR IGNORE INTO outreach_local_mail VALUES (?,?,?,?,?)",
                (*key, step["body"], now),
            )
            state = "accepted"
        db.execute(
            "UPDATE outreach_steps SET state=? WHERE draft_id=? AND crm_id=? AND step=?",
            (state, *key),
        )
    return state


def tick(db, at, limit=10):
    if limit < 1:
        raise ValueError("The maximum number of steps must be positive")
    now = utc_text(timestamp(at))
    result = {"accepted_by_simulator": 0, "cancelled": 0}
    for _ in range(limit):
        key = claim_due(db, now)
        if key is None:
            break
        outcome = simulate_email(db, key, now)
        counter = "accepted_by_simulator" if outcome == "accepted" else "cancelled"
        result[counter] += 1
    return result


def reconcile(db, draft_id, crm_id, step_number):
    key = (draft_id, crm_id, step_number)
    # A known simulator acceptance is recoverable. An uncertain attempt never retries blindly.
    with write_transaction(db):
        row = db.execute(
            "SELECT state FROM outreach_steps WHERE draft_id=? AND crm_id=? AND step=?", key
        ).fetchone()
        if row is None or row["state"] not in ("dispatching", "outcome_unknown"):
            raise ValueError("Only interrupted or uncertain attempts can be reconciled")
        accepted = db.execute(
            "SELECT 1 FROM outreach_local_mail WHERE draft_id=? AND crm_id=? AND step=?", key
        ).fetchone()
        state = "accepted" if accepted else "outcome_unknown"
        db.execute(
            "UPDATE outreach_steps SET state=? WHERE draft_id=? AND crm_id=? AND step=?",
            (state, *key),
        )
    return {"state": state}


def status(db, draft_id):
    row = campaign(db, draft_id)
    steps = db.execute(
        """SELECT crm_id,step,due_at,state FROM outreach_steps
           WHERE draft_id=? ORDER BY crm_id,step""", (draft_id,)
    ).fetchall()
    events = db.execute(
        """SELECT event_id,crm_id,reason,recorded_at FROM outreach_events
           WHERE draft_id=? ORDER BY rowid""", (draft_id,)
    ).fetchall()
    return {
        "draft_id": draft_id, "transport": "local_email_simulator",
        "started_at": row["started_at"], "steps": [dict(step) for step in steps],
        "events": [dict(event) for event in events],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="leadweave.local.sqlite3")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("approve", "start", "stop", "reconcile", "status"):
        sub = commands.add_parser(command)
        sub.add_argument("draft_id", type=int)
        match command:
            case "approve":
                sub.add_argument("followups", nargs=2)
            case "start":
                sub.add_argument("--at", required=True)
            case "stop":
                sub.add_argument("crm_id")
                sub.add_argument("event_id")
                sub.add_argument("reason", choices=STOP_REASONS)
            case "reconcile":
                sub.add_argument("crm_id")
                sub.add_argument("step", type=int)
    task = commands.add_parser("tick")
    task.add_argument("--at", required=True)
    task.add_argument("--limit", default=10, type=int)
    args = parser.parse_args()
    try:
        with closing(open_engine(args.db)) as db:
            match args.command:
                case "approve":
                    result = approve(db, args.draft_id, args.followups)
                case "start":
                    result = start(db, args.draft_id, args.at)
                case "stop":
                    result = record_stop(db, args.draft_id, args.crm_id, args.event_id, args.reason)
                case "tick":
                    result = tick(db, args.at, args.limit)
                case "reconcile":
                    result = reconcile(db, args.draft_id, args.crm_id, args.step)
                case "status":
                    result = status(db, args.draft_id)
    except (OSError, sqlite3.Error, ValueError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
