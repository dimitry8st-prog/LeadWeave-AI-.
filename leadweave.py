"""Local LeadWeave mini-MVP: review an audience and prepare a campaign draft."""

import argparse
import csv
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from dossier import SCHEMA as DOSSIER_SCHEMA
from dossier import candidate_record, choose_evidence, parse_dossier, save_dossier


FIELDS = ("crm_id", "company", "segment", "fact", "source")
OPTIONAL_FIELDS = {"facts_json", "contacts_json"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
    crm_id TEXT PRIMARY KEY NOT NULL,
    company TEXT NOT NULL,
    segment TEXT NOT NULL,
    fact TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS list_versions (
    list_name TEXT NOT NULL,
    version INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    PRIMARY KEY (list_name, version)
);
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY,
    list_name TEXT NOT NULL,
    list_version INTEGER NOT NULL,
    offer TEXT NOT NULL,
    messages TEXT NOT NULL,
    FOREIGN KEY (list_name, list_version) REFERENCES list_versions (list_name, version)
);
"""


def open_db(path):
    db = sqlite3.connect(path)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA + DOSSIER_SCHEMA)
    except sqlite3.Error:
        db.close()
        raise
    return db


def import_csv(db, path):
    """Replace current rows for known IDs. Existing reviews stay in their snapshots."""
    incoming = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        fields = reader.fieldnames or []
        if (len(fields) != len(set(fields)) or not set(FIELDS) <= set(fields)
                or set(fields) - set(FIELDS) - OPTIONAL_FIELDS):
            raise ValueError(f"CSV requires {', '.join(FIELDS)} and accepts facts_json, contacts_json")
        for raw in reader:
            if None in raw or any(raw[field] is None for field in fields):
                raise ValueError(f"Invalid columns at CSV line {reader.line_num}")
            row = tuple(raw[field].strip() for field in FIELDS)
            lead_id, company, segment, fact, source = row
            if not (lead_id and company and segment):
                raise ValueError(f"crm_id, company and segment are required at line {reader.line_num}")
            try:
                facts, contacts = parse_dossier(raw)
            except ValueError as error:
                raise ValueError(f"Invalid dossier at CSV line {reader.line_num}: {error}") from error
            record = row, facts, contacts
            if lead_id in incoming and incoming[lead_id] != record:
                raise ValueError(f"Conflicting rows for CRM ID {lead_id}")
            incoming[lead_id] = record
    if not incoming:
        raise ValueError("CSV contains no leads")
    with db:
        db.executemany(
            """INSERT INTO candidates (crm_id, company, segment, fact, source)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(crm_id) DO UPDATE SET company=excluded.company,
                 segment=excluded.segment, fact=excluded.fact, source=excluded.source""",
            (row for row, _, _ in incoming.values()),
        )
        for crm_id, (_, facts, contacts) in incoming.items():
            save_dossier(db, crm_id, facts, contacts)
    return {"imported": len(incoming)}


def review(db, segment=None):
    if segment is None:
        rows = db.execute("SELECT * FROM candidates ORDER BY crm_id").fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM candidates WHERE segment=? ORDER BY crm_id", (segment,)
        ).fetchall()
    candidates = [candidate_record(db, row) for row in rows]
    return {
        "total": len(candidates),
        "with_evidence": sum(choose_evidence(candidate) is not None for candidate in candidates),
        "candidates": candidates,
    }


def publish_list(db, name, lead_ids):
    """Create an explicit immutable snapshot for this single-workspace prototype."""
    name = name.strip()
    lead_ids = tuple(lead_id.strip() for lead_id in lead_ids)
    if not name or not lead_ids or not all(lead_ids):
        raise ValueError("A list name and at least one CRM ID are required")
    if len(set(lead_ids)) != len(lead_ids):
        raise ValueError("Duplicate CRM ID in selected list")
    with db:
        db.execute("BEGIN IMMEDIATE")
        snapshot = []
        for lead_id in lead_ids:
            lead = db.execute("SELECT * FROM candidates WHERE crm_id=?", (lead_id,)).fetchone()
            if lead is None:
                raise ValueError(f"Unknown CRM ID {lead_id}")
            snapshot.append(candidate_record(db, lead))
        version = db.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM list_versions WHERE list_name=?",
            (name,),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO list_versions VALUES (?, ?, ?)",
            (name, version, json.dumps(snapshot, ensure_ascii=False)),
        )
    return {"list": name, "version": version, "lead_ids": list(lead_ids)}


def draft_message(lead, offer):
    evidence = choose_evidence(lead)
    if evidence:
        fact = evidence["fact"].rstrip(".!?")
        body = f"Здравствуйте! По данным о вашей компании: {fact}."
    else:
        body = "Здравствуйте!"
    body += f" Хотим предложить: {offer}. Если актуально, можем обсудить детали."
    return {
        "crm_id": lead["crm_id"],
        "company": lead["company"],
        "text": body,
        "evidence": evidence,
    }


def create_draft(db, name, version, offer):
    offer = offer.strip()
    if not offer:
        raise ValueError("Offer is required")
    row = db.execute(
        "SELECT snapshot FROM list_versions WHERE list_name=? AND version=?",
        (name, version),
    ).fetchone()
    if row is None:
        raise ValueError("Select an existing list version before creating a draft")
    messages = [draft_message(lead, offer) for lead in json.loads(row["snapshot"])]
    with db:
        result = db.execute(
            "INSERT INTO drafts (list_name, list_version, offer, messages) VALUES (?, ?, ?, ?)",
            (name, version, offer, json.dumps(messages, ensure_ascii=False)),
        )
    return {"draft_id": result.lastrowid, "list": name, "version": version, "messages": messages}


def show_draft(db, draft_id):
    row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown draft {draft_id}")
    return {
        "draft_id": row["id"], "list": row["list_name"], "version": row["list_version"],
        "offer": row["offer"], "messages": json.loads(row["messages"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="leadweave.local.sqlite3")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("import").add_argument("csv")
    commands.add_parser("review").add_argument("--segment")
    publish = commands.add_parser("publish-list")
    publish.add_argument("name")
    publish.add_argument("lead_ids", nargs="+")
    draft = commands.add_parser("create-draft")
    draft.add_argument("name")
    draft.add_argument("version", type=int)
    draft.add_argument("offer")
    commands.add_parser("show-draft").add_argument("draft_id", type=int)
    args = parser.parse_args()
    try:
        with closing(open_db(args.db)) as db:
            match args.command:
                case "import":
                    result = import_csv(db, args.csv)
                case "review":
                    result = review(db, args.segment)
                case "publish-list":
                    result = publish_list(db, args.name, args.lead_ids)
                case "create-draft":
                    result = create_draft(db, args.name, args.version, args.offer)
                case "show-draft":
                    result = show_draft(db, args.draft_id)
    except (OSError, sqlite3.Error, ValueError, csv.Error) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
