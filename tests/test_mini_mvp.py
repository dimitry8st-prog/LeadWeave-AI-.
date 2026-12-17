import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from leadweave import create_draft, import_csv, open_db, publish_list, review, show_draft


class MiniMvpTest(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(open_db(Path(self.temp) / "test.sqlite3")))
        self.example = Path(__file__).resolve().parents[1] / "examples" / "toy-leads.csv"
        import_csv(self.db, self.example)

    def test_import_repeat_and_segment_review(self):
        import_csv(self.db, self.example)
        result = review(self.db, "toys")
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["with_evidence"], 1)
        self.assertEqual(review(self.db)["total"], 3)

    def test_conflicting_import_leaves_database_unchanged(self):
        path = Path(self.temp) / "conflict.csv"
        path.write_text(
            "crm_id,company,segment,fact,source\n"
            "new,one,toys,,\nnew,two,toys,,\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            import_csv(self.db, path)
        self.assertEqual(review(self.db)["total"], 3)

    def test_list_versions_and_draft_remain_frozen_after_reimport(self):
        self.assertEqual(publish_list(self.db, "toys", ["toy-001"])["version"], 1)
        first = create_draft(self.db, "toys", 1, "демонстрация")
        path = Path(self.temp) / "update.csv"
        path.write_text(
            "crm_id,company,segment,fact,source\n"
            "toy-001,Маяк Демо,toys,новый факт,synthetic:second\n",
            encoding="utf-8",
        )
        import_csv(self.db, path)
        self.assertEqual(publish_list(self.db, "toys", ["toy-001", "toy-002"])["version"], 2)
        second = create_draft(self.db, "toys", 2, "демонстрация")
        replay = create_draft(self.db, "toys", 1, "демонстрация")
        self.assertEqual(show_draft(self.db, first["draft_id"])["messages"], first["messages"])
        self.assertEqual(replay["messages"], first["messages"])
        self.assertEqual(len(second["messages"]), 2)
        self.assertEqual(second["messages"][0]["evidence"]["fact"], "новый факт")

    def test_missing_source_yields_neutral_draft(self):
        publish_list(self.db, "toys", ["toy-002"])
        message = create_draft(self.db, "toys", 1, "демонстрация")["messages"][0]
        self.assertIsNone(message["evidence"])
        self.assertNotIn("ассортимент", message["text"])

    def test_campaign_requires_existing_version_and_valid_selection(self):
        with self.assertRaises(ValueError):
            create_draft(self.db, "toys", 1, "демонстрация")
        with self.assertRaises(ValueError):
            publish_list(self.db, "toys", ["toy-001", "missing"])
        with self.assertRaises(ValueError):
            publish_list(self.db, "toys", ["toy-001", "toy-001"])
        self.assertEqual(publish_list(self.db, "toys", ["toy-001"])["version"], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.db:
                self.db.execute(
                    "INSERT INTO drafts(list_name,list_version,offer,messages) VALUES ('x',1,'x','[]')"
                )
