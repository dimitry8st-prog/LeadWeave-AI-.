import csv
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from leadweave import SCHEMA, create_draft, import_csv, publish_list, review
from outreach import approve, open_engine, start, status, tick


class DossierTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(open_engine(self.temp / "local.sqlite3")))

    def upload(self, facts=None, contacts=None, legacy_fact="", legacy_source=""):
        path = self.temp / "leads.csv"
        header = ["crm_id", "company", "segment", "fact", "source"]
        row = ["demo", "Компания Демо", "toys", legacy_fact, legacy_source]
        for name, value in (("facts_json", facts), ("contacts_json", contacts)):
            if value is not None:
                header.append(name)
                row.append(json.dumps(value, ensure_ascii=False))
        with path.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            writer.writerow(row)
        return import_csv(self.db, path)

    def candidate(self):
        return review(self.db)["candidates"][0]

    def test_multiple_channels_share_one_lead_and_legacy_import_preserves_dossier(self):
        fact = {"key": "catalog", "value": {"categories": ["toys"]}, "source": "fixture:catalog"}
        contacts = [
            {"channel": "email", "identifier": "lead@demo.test"},
            {"channel": "telegram", "identifier": "example-tg-id"},
            {"channel": "whatsapp", "identifier": "example-wa-id"},
        ]
        self.upload([fact, fact], contacts)
        self.upload()
        result = review(self.db)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["with_evidence"], 0)
        self.assertEqual(len(self.candidate()["facts"]), 1)
        self.assertEqual(self.candidate()["facts"][0]["value"], fact["value"])
        self.assertEqual([x["channel"] for x in self.candidate()["contacts"]],
                         ["email", "telegram", "whatsapp"])

    def test_verified_fact_snapshot_survives_new_import(self):
        fact = {"key": "hiring", "value": "Открыта вакансия SDR", "source": "fixture:job",
                "status": "verified", "observed_on": "2026-12-19"}
        self.upload([fact], [{"channel": "email", "identifier": "one@demo.test"}])
        publish_list(self.db, "sample", ["demo"])
        self.upload([dict(fact, value="Опубликована новая вакансия")],
                    [{"channel": "email", "identifier": "two@demo.test"}])
        publish_list(self.db, "sample", ["demo"])
        old = create_draft(self.db, "sample", 1, "Демо")["messages"][0]["evidence"]
        new = create_draft(self.db, "sample", 2, "Демо")["messages"][0]["evidence"]
        self.assertEqual(old["fact"], fact["value"])
        self.assertEqual(old["observed_on"], "2026-12-19")
        self.assertEqual(new["fact"], "Опубликована новая вакансия")
        snapshot = self.db.execute(
            "SELECT snapshot FROM list_versions WHERE list_name='sample' AND version=1"
        ).fetchone()["snapshot"]
        self.assertEqual(json.loads(snapshot)[0]["contacts"][0]["identifier"], "one@demo.test")

    def test_hypothesis_and_conflicting_verified_facts_do_not_enter_draft(self):
        self.upload([
            {"key": "market", "value": "Вероятно, расширяются", "status": "hypothesis"},
            {"key": "region", "value": "Север", "status": "verified", "source": "fixture:a"},
            {"key": "region", "value": "Юг", "status": "verified", "source": "fixture:b"},
        ])
        publish_list(self.db, "sample", ["demo"])
        self.assertIsNone(create_draft(self.db, "sample", 1, "Демо")["messages"][0]["evidence"])

    def test_invalid_dossier_does_not_replace_preexisting_record(self):
        self.upload(legacy_fact="старый факт", legacy_source="fixture:old")
        with self.assertRaisesRegex(ValueError, "Verified facts require a source"):
            self.upload([{"key": "x", "value": "y", "status": "verified"}])
        self.assertEqual(self.candidate()["fact"], "старый факт")

    def test_preexisting_database_and_snapshot_are_compatible(self):
        path = self.temp / "legacy.sqlite3"
        lead = dict(crm_id="old", company="Старая карточка", segment="toys",
                    fact="старый факт", source="fixture:old")
        with closing(sqlite3.connect(path)) as old:
            old.executescript(SCHEMA)
            with old:
                old.execute("INSERT INTO candidates VALUES (?,?,?,?,?)", tuple(lead.values()))
                old.execute("INSERT INTO list_versions VALUES (?,?,?)",
                            ("legacy", 1, json.dumps([lead])))
        with closing(open_engine(path)) as upgraded:
            self.assertEqual(review(upgraded)["candidates"][0]["contacts"], [])
            evidence = create_draft(upgraded, "legacy", 1, "Демо")["messages"][0]["evidence"]
            self.assertEqual(evidence, {"fact": "старый факт", "source": "fixture:old"})

    def test_contact_opt_out_after_approval_blocks_smtp_and_is_sticky(self):
        contact = {"channel": "email", "identifier": "lead@demo.test"}
        self.upload(contacts=[contact])
        publish_list(self.db, "sample", ["demo"])
        draft = create_draft(self.db, "sample", 1, "Демо")["draft_id"]
        cfg = self.temp / "smtp.json"
        cfg.write_text(json.dumps({"host": "127.0.0.1", "port": 2525,
                                   "sender": "team@demo.test",
                                   "recipients": {"demo": "lead@demo.test"}}))
        approve(self.db, draft, ["Шаг 2", "Шаг 3"], cfg)
        start(self.db, draft, "2026-12-19T10:00:00Z")
        self.upload(contacts=[dict(contact, identifier="LEAD@demo.test", do_not_contact=True)])
        self.upload(contacts=[])
        self.upload(contacts=[contact])
        self.assertTrue(self.candidate()["contacts"][0]["do_not_contact"])
        with patch("outreach.submit") as submit:
            tick(self.db, "2026-12-19T10:00:00Z")
            submit.assert_not_called()
        self.assertEqual([s["state"] for s in status(self.db, draft)["steps"]], ["cancelled"] * 3)
