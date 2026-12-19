import json
import socketserver
import threading
import unittest
from contextlib import closing, contextmanager
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory

from leadweave import create_draft, import_csv, publish_list
from outreach import approve, import_reply, open_engine, start, status, tick

DAY0 = "2026-12-19T10:00:00+03:00"
DAY5 = "2026-12-24T10:00:00+03:00"
DAY10 = "2026-12-29T10:00:00+03:00"


class TestMailbox(socketserver.StreamRequestHandler):
    def respond(self, line):
        self.wfile.write(line + b"\r\n")

    def handle(self):
        self.respond(b"220 loopback SMTP fixture")
        for line in self.rfile:
            command = line.strip().upper()
            if command.startswith((b"EHLO", b"HELO", b"MAIL FROM:")):
                self.respond(b"250 OK")
            elif command.startswith(b"RCPT TO:"):
                self.respond(b"550 Rejected" if self.server.mode == "reject" else b"250 OK")
            elif command == b"DATA":
                self.respond(b"354 Proceed")
                lines = []
                for item in self.rfile:
                    if item == b".\r\n":
                        self.server.messages.append(BytesParser(policy=policy.default).parsebytes(b"".join(lines)))
                        if self.server.mode == "disconnect":
                            return
                        self.respond(b"250 Captured")
                        break
                    lines.append(item)
            elif command == b"QUIT":
                self.respond(b"221 Bye")
                return
            else:
                self.respond(b"500 Unrecognized command")


@contextmanager
def local_server(mode="accept"):
    with socketserver.TCPServer(("127.0.0.1", 0), TestMailbox) as server:
        server.mode = mode
        server.messages = []
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


class SmtpIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(open_engine(self.temp / "test.sqlite3")))
        example = Path(__file__).resolve().parents[1] / "examples" / "toy-leads.csv"
        import_csv(self.db, example)
        publish_list(self.db, "toys", ["toy-001"])
        self.draft = create_draft(self.db, "toys", 1, "Демонстрация")["draft_id"]

    def config(self, port, host="127.0.0.1", address="lead@demo.test"):
        f = self.temp / "smtp.json"
        f.write_text(json.dumps({
            "host": host, "port": port, "sender": "team@demo.test",
            "recipients": {"toy-001": address},
        }))
        return f

    def start(self, server):
        approve(self.db, self.draft, ["Шаг 2", "Шаг 3"], self.config(server.server_address[1]))
        start(self.db, self.draft, DAY0)

    def test_smtp_roundtrip_and_duplicate_reply_stop_future_steps(self):
        with local_server() as server:
            self.start(server)
            self.assertEqual(tick(self.db, DAY0)["accepted_by_smtp"], 1)
            captured, = server.messages
            self.assertEqual(captured["To"], "lead@demo.test")
            self.assertIn("Демонстрация", captured.get_content())

            reply = EmailMessage()
            reply["From"] = "stranger@demo.test"
            reply["To"] = "team@demo.test"
            reply["Message-ID"] = "<reply-1@demo.test>"
            reply["In-Reply-To"] = str(captured["Message-ID"])
            reply.set_content("Test reply")
            path = self.temp / "reply.eml"
            path.write_bytes(reply.as_bytes())
            with self.assertRaisesRegex(ValueError, "outside"):
                import_reply(self.db, path)
            reply.replace_header("From", "lead@demo.test")
            path.write_bytes(reply.as_bytes())
            self.assertFalse(import_reply(self.db, path)["repeated"])
            self.assertTrue(import_reply(self.db, path)["repeated"])
            tick(self.db, DAY10)
            state = status(self.db, self.draft)
            self.assertEqual([s["state"] for s in state["steps"]], ["accepted", "cancelled", "cancelled"])
            self.assertEqual(len(state["events"]), 1)
            self.assertEqual(len(server.messages), 1)

    def test_second_message_uses_original_thread(self):
        with local_server() as server:
            self.start(server)
            tick(self.db, DAY0)
            tick(self.db, DAY5)
            first, second = server.messages
            self.assertEqual(str(second["In-Reply-To"]), str(first["Message-ID"]))
            self.assertEqual(str(second["References"]), str(first["Message-ID"]))
            self.assertNotEqual(str(second["Message-ID"]), str(first["Message-ID"]))

    def test_explicit_rejection_closes_queue(self):
        with local_server("reject") as server:
            self.start(server)
            self.assertEqual(tick(self.db, DAY0)["rejected_by_smtp"], 1)
            state = status(self.db, self.draft)
            self.assertEqual(state["smtp_attempts"][0]["detail"], "recipient_refused")
            self.assertEqual([s["state"] for s in state["steps"]], ["cancelled"] * 3)
            self.assertEqual(server.messages, [])

    def test_disconnect_after_data_holds_queue_without_sending_again(self):
        with local_server("disconnect") as server:
            self.start(server)
            self.assertEqual(tick(self.db, DAY0)["outcome_unknown"], 1)
            self.assertEqual(tick(self.db, DAY10)["accepted_by_simulator"], 0)
            self.assertEqual(len(server.messages), 1)
            self.assertEqual(status(self.db, self.draft)["steps"][0]["state"], "outcome_unknown")

    def test_profile_is_restricted_and_bound_to_approval(self):
        with self.assertRaises(ValueError):
            approve(self.db, self.draft, ["2", "3"], self.config(2500, host="192.0.2.5"))
        with self.assertRaises(ValueError):
            approve(self.db, self.draft, ["2", "3"], self.config(2500, address="lead@example.com"))
        approve(self.db, self.draft, ["2", "3"], self.config(2500))
        with self.assertRaisesRegex(ValueError, "new campaign draft"):
            approve(self.db, self.draft, ["2", "3"], self.config(2501))
