import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from leadweave import create_draft, import_csv, publish_list
from outreach import (
    STOP_REASONS, approve, claim_due, open_engine, reconcile, record_stop,
    simulate_email, start, status, tick, timestamp, utc_text,
)

DAY0 = "2026-12-19T10:00:00+03:00"
BEFORE_DAY5 = "2026-12-24T06:59:59Z"
DAY5 = "2026-12-24T07:00:00Z"
DAY10 = "2026-12-29T07:00:00Z"


class OutreachTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.path = Path(tmp) / "test.sqlite3"
        self.db = self.enterContext(closing(open_engine(self.path)))
        example = Path(__file__).resolve().parents[1] / "examples" / "toy-leads.csv"
        import_csv(self.db, example)
        publish_list(self.db, "toys", ["toy-001"])

    def make_draft(self):
        return create_draft(self.db, "toys", 1, "Демонстрация")["draft_id"]

    def setup_campaign(self):
        draft = self.make_draft()
        approve(self.db, draft, ["Шаг 2", "Шаг 3"])
        start(self.db, draft, DAY0)
        return draft

    def states(self, draft):
        return [s["state"] for s in status(self.db, draft)["steps"]]

    def test_schedule_and_repeat_ticks(self):
        draft = self.setup_campaign()
        self.assertTrue(start(self.db, draft, DAY0)["repeated"])
        self.assertEqual(tick(self.db, DAY0)["accepted_by_simulator"], 1)
        self.assertEqual(tick(self.db, BEFORE_DAY5)["accepted_by_simulator"], 0)
        self.assertEqual(tick(self.db, DAY5)["accepted_by_simulator"], 1)
        self.assertEqual(tick(self.db, DAY10)["accepted_by_simulator"], 1)
        self.assertEqual(tick(self.db, DAY10)["accepted_by_simulator"], 0)
        self.assertEqual(self.states(draft), ["accepted"] * 3)

    def test_approval_is_required_and_frozen(self):
        draft = self.make_draft()
        with self.assertRaises(ValueError):
            start(self.db, draft, DAY0)
        self.assertEqual(tick(self.db, DAY0)["accepted_by_simulator"], 0)
        approve(self.db, draft, ["Шаг 2", "Шаг 3"])
        approve(self.db, draft, ["Шаг 2", "Шаг 3"])
        with self.assertRaises(ValueError):
            approve(self.db, draft, ["Другой шаг 2", "Шаг 3"])
        with self.assertRaises(ValueError):
            start(self.db, draft, "2026-12-19T10:00:00")

    def test_reply_after_first_step_is_idempotent(self):
        draft = self.setup_campaign()
        tick(self.db, DAY0)
        self.assertFalse(record_stop(self.db, draft, "toy-001", "in-1", "replied")["repeated"])
        self.assertTrue(record_stop(self.db, draft, "toy-001", "in-1", "replied")["repeated"])
        with self.assertRaises(ValueError):
            record_stop(self.db, draft, "toy-001", "in-1", "manual_stop")
        self.assertEqual(len(status(self.db, draft)["events"]), 1)
        self.assertEqual(tick(self.db, DAY10)["accepted_by_simulator"], 0)
        self.assertEqual(self.states(draft), ["accepted", "cancelled", "cancelled"])

    def test_stop_after_worker_claim_prevents_simulated_send(self):
        draft = self.setup_campaign()
        now = utc_text(timestamp(DAY0))
        key = claim_due(self.db, now)
        with closing(open_engine(self.path)) as second_worker:
            record_stop(second_worker, draft, "toy-001", "in-2", "replied")
        self.assertEqual(simulate_email(self.db, key, now), "cancelled")
        self.assertEqual(self.states(draft), ["cancelled"] * 3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM outreach_local_mail").fetchone()[0], 0)

    def test_interrupted_attempt_blocks_future_steps_after_restart(self):
        draft = self.setup_campaign()
        claim_due(self.db, utc_text(timestamp(DAY0)))
        with closing(open_engine(self.path)) as restarted:
            self.assertEqual(tick(restarted, DAY10)["accepted_by_simulator"], 0)
            self.assertEqual(reconcile(restarted, draft, "toy-001", 1)["state"], "outcome_unknown")
            self.assertEqual(tick(restarted, DAY10)["accepted_by_simulator"], 0)
        self.assertEqual(self.states(draft), ["outcome_unknown", "queued", "queued"])

    def test_all_stop_reasons_and_dnc_across_campaigns(self):
        for reason in STOP_REASONS:
            with self.subTest(reason=reason):
                draft = self.setup_campaign()
                record_stop(self.db, draft, "toy-001", reason, reason)
                self.assertEqual(self.states(draft), ["cancelled"] * 3)
        another = self.setup_campaign()
        self.assertEqual(self.states(another), ["cancelled"] * 3)

    def test_dnc_cancels_other_active_campaign(self):
        first = self.setup_campaign()
        second = self.setup_campaign()
        self.assertEqual(self.states(second), ["queued"] * 3)
        record_stop(self.db, first, "toy-001", "global-dnc", "do_not_contact")
        self.assertEqual(self.states(first), ["cancelled"] * 3)
        self.assertEqual(self.states(second), ["cancelled"] * 3)
        self.assertEqual(tick(self.db, DAY10)["accepted_by_simulator"], 0)
