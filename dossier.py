"""Flexible source facts and reusable channel contacts for a lead dossier."""

import json
import re
from datetime import date


SCHEMA = """
CREATE TABLE IF NOT EXISTS candidate_facts (
    crm_id TEXT PRIMARY KEY REFERENCES candidates(crm_id),
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_contacts (
    crm_id TEXT NOT NULL REFERENCES candidates(crm_id),
    channel TEXT NOT NULL,
    identifier TEXT NOT NULL,
    identifier_key TEXT NOT NULL,
    source TEXT NOT NULL,
    observed_on TEXT,
    status TEXT NOT NULL,
    do_not_contact INTEGER NOT NULL CHECK (do_not_contact IN (0, 1)),
    PRIMARY KEY (crm_id, channel, identifier_key)
);
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def parse_array(raw, parse_item):
    if not raw or not raw.strip():
        return None
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise ValueError("Expected a JSON array")
    return [parse_item(item) for item in payload]


def required_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def metadata(item, fields):
    if not isinstance(item, dict) or set(item) - fields - {"source", "observed_on", "status"}:
        raise ValueError("Unexpected dossier fields or JSON shape")
    source = item.get("source", "")
    if not isinstance(source, str):
        raise ValueError("Source must be a string")
    day = item.get("observed_on")
    if day is not None:
        day = date.fromisoformat(required_text(day, "observed_on")).isoformat()
    result = {"source": source.strip()}
    if day is not None:
        result["observed_on"] = day
    return result


def parse_fact(item):
    result = metadata(item, {"key", "value"})
    if "value" not in item:
        raise ValueError("Fact requires a value")
    status = item.get("status", "unverified")
    if status not in ("verified", "unverified", "hypothesis"):
        raise ValueError("Invalid fact status")
    if status == "verified" and not result["source"]:
        raise ValueError("Verified facts require a source")
    return {**result, "key": required_text(item.get("key"), "key"),
            "value": item["value"], "status": status}


def identity_key(channel, identifier):
    return identifier.casefold() if channel == "email" else identifier


def parse_contact(item):
    result = metadata(item, {"channel", "identifier", "do_not_contact"})
    channel = required_text(item.get("channel"), "channel").casefold()
    identifier = required_text(item.get("identifier"), "identifier")
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", channel) or any(
        ord(char) < 32 or ord(char) == 127 for char in identifier
    ):
        raise ValueError("Invalid channel or contact identifier")
    status = item.get("status", "unverified")
    blocked = item.get("do_not_contact", False)
    if status not in ("verified", "unverified") or type(blocked) is not bool:
        raise ValueError("Invalid contact status or do_not_contact")
    if status == "verified" and not result["source"]:
        raise ValueError("Verified contacts require a source")
    return {**result, "channel": channel, "identifier": identifier,
            "status": status, "do_not_contact": blocked}


def parse_dossier(raw):
    facts = parse_array(raw.get("facts_json"), parse_fact)
    contacts = parse_array(raw.get("contacts_json"), parse_contact)
    if facts is not None:
        facts = list({dump(item): item for item in facts}.values())
    if contacts is not None:
        unique = {}
        for item in contacts:
            channel, identifier = item["channel"], item["identifier"]
            key = channel, identity_key(channel, identifier)
            if key in unique and unique[key] != item:
                raise ValueError(f"Conflicting duplicate contact in channel {channel}")
            unique[key] = item
        contacts = list(unique.values())
    return facts, contacts


def save_dossier(db, crm_id, facts, contacts):
    if facts is not None:
        db.execute(
            """INSERT INTO candidate_facts VALUES (?,?)
               ON CONFLICT(crm_id) DO UPDATE SET payload=excluded.payload""",
            (crm_id, dump(facts)),
        )
    if contacts is not None:
        db.execute(
            "DELETE FROM candidate_contacts WHERE crm_id=? AND do_not_contact=0", (crm_id,)
        )
        db.executemany(
            """INSERT INTO candidate_contacts VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(crm_id,channel,identifier_key) DO UPDATE SET
                 identifier=excluded.identifier, source=excluded.source,
                 observed_on=excluded.observed_on, status=excluded.status,
                 do_not_contact=MAX(candidate_contacts.do_not_contact,excluded.do_not_contact)""",
            (
                (crm_id, item["channel"], item["identifier"],
                 identity_key(item["channel"], item["identifier"]), item["source"],
                 item.get("observed_on"), item["status"], item["do_not_contact"])
                for item in contacts
            ),
        )


def candidate_record(db, lead):
    record = dict(lead)
    crm_id = record["crm_id"]
    row = db.execute("SELECT payload FROM candidate_facts WHERE crm_id=?", (crm_id,)).fetchone()
    record["facts"] = json.loads(row["payload"]) if row else []
    contacts = db.execute(
        """SELECT channel,identifier,source,observed_on,status,do_not_contact
           FROM candidate_contacts WHERE crm_id=? ORDER BY channel,identifier_key""", (crm_id,)
    )
    record["contacts"] = [
        {**dict(item), "do_not_contact": bool(item["do_not_contact"])} for item in contacts
    ]
    return record


def contact_is_blocked(db, crm_id, channel, identifier):
    return db.execute(
        """SELECT 1 FROM candidate_contacts
           WHERE crm_id=? AND channel=? AND identifier_key=? AND do_not_contact=1""",
        (crm_id, channel, identity_key(channel, identifier)),
    ).fetchone() is not None


def choose_evidence(lead):
    verified = [item for item in lead.get("facts", []) if item["status"] == "verified"]
    values = {}
    for item in verified:
        values.setdefault(item["key"], set()).add(dump(item["value"]))
    for item in verified:
        if (len(values[item["key"]]) == 1 and isinstance(item["value"], str)
                and item["value"].strip()):
            evidence = {"fact": item["value"].strip(), "source": item["source"], "key": item["key"]}
            if item.get("observed_on"):
                evidence["observed_on"] = item["observed_on"]
            return evidence
    if lead["fact"] and lead["source"]:
        return {"fact": lead["fact"], "source": lead["source"]}
    return None
