import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row


def setUpModule():
    database_url = os.environ.get("UNQUEUED_TEST_DATABASE_URL")
    if not database_url:
        raise unittest.SkipTest("Set UNQUEUED_TEST_DATABASE_URL to a disposable PostgreSQL database.")

    schema = f"unqueued_test_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    unittest.addModuleCleanup(drop_schema, database_url, schema)

    global test_dsn, db, handle_message
    test_dsn = make_conninfo(database_url, options=f"-c search_path={schema}")
    migrations = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    with psycopg.connect(test_dsn) as connection:
        for migration in sorted(migrations.glob("*.sql")):
            connection.execute(migration.read_text(encoding="utf-8"))

    unittest.enterModuleContext(isolated_app_modules())
    with patch.dict(
        os.environ,
        DATABASE_URL=test_dsn,
        GOOGLE_CLIENT_ID="fake",
        GOOGLE_CLIENT_SECRET="fake",
        GOOGLE_REFRESH_TOKEN="fake",
    ):
        from app import db
        from app.pipeline import handle_message


def unload_app_modules():
    return {
        name: sys.modules.pop(name)
        for name in tuple(sys.modules)
        if name == "app" or name.startswith("app.")
    }


@contextmanager
def isolated_app_modules():
    # app.config creates its settings during import.
    previous_modules = unload_app_modules()
    try:
        yield
    finally:
        unload_app_modules()
        sys.modules.update(previous_modules)


def drop_schema(database_url, schema):
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def fetch_row(query, *params):
    with psycopg.connect(test_dsn, row_factory=dict_row) as connection:
        return connection.execute(query, params).fetchone()


class EventPersistenceTests(unittest.TestCase):
    def test_concurrent_claims_have_one_winner(self):
        for prior_failure in (False, True):
            with self.subTest(prior_failure=prior_failure):
                message_id = uuid4().hex
                if prior_failure:
                    initial = db.start_event(message_id)
                    db.fail_event(initial["id"], "failure before retry")

                barrier = Barrier(6)

                def claim():
                    barrier.wait(timeout=10)
                    return db.start_event(message_id)

                with ThreadPoolExecutor(max_workers=6) as executor:
                    claims = list(executor.map(lambda _: claim(), range(6)))

                winners = [claim for claim in claims if claim is not None]
                self.assertEqual(len(winners), 1)
                claim = winners[0]
                self.assertEqual(claim["attempts"], 2 if prior_failure else 1)
                if prior_failure:
                    self.assertEqual(claim["id"], initial["id"])
                self.assertEqual(
                    fetch_row(
                        "SELECT id, attempts, status, error FROM events WHERE gmail_message_id = %s",
                        message_id,
                    ),
                    {**claim, "status": "processing", "error": None},
                )

    def test_completion_and_failure_preserve_event_fields(self):
        message_id = uuid4().hex
        event_id = db.start_event(message_id)["id"]
        result = {"values": ["héllo", {"number": 4, "empty": None}]}
        db.fail_event(event_id, "first error")
        db.finish_event(event_id, "skipped", result)
        finished = fetch_row("SELECT * FROM events WHERE id = %s", event_id)
        self.assertEqual(finished["status"], "skipped")
        self.assertEqual(finished["result"], result)
        self.assertIsNotNone(finished["processed_at"].utcoffset())
        self.assertGreaterEqual(finished["processed_at"], finished["created_at"])
        self.assertEqual(finished["error"], "first error")
        self.assertIsNone(db.start_event(message_id))

        db.fail_event(event_id, "later error")
        failed = fetch_row("SELECT * FROM events WHERE id = %s", event_id)
        self.assertEqual(failed, {**finished, "status": "failed", "error": "later error"})

        self.assertEqual(db.start_event(message_id), {"id": event_id, "attempts": 2})
        retried = fetch_row("SELECT * FROM events WHERE id = %s", event_id)
        self.assertEqual(
            retried,
            {**finished, "status": "processing", "attempts": 2, "error": None},
        )


class TicketPersistenceTests(unittest.TestCase):
    def test_thread_conflict_preserves_sender_and_subject_and_refreshes_timestamp(self):
        thread_id = uuid4().hex
        ticket_id = db.upsert_ticket(thread_id, "first@example.test", "Original subject")
        original = fetch_row("SELECT * FROM tickets WHERE id = %s", ticket_id)
        self.assertEqual(original["status"], "open")
        self.assertEqual(original["created_at"], original["updated_at"])

        self.assertEqual(
            db.upsert_ticket(thread_id, "later@example.test", "Another subject"), ticket_id
        )
        updated = fetch_row("SELECT * FROM tickets WHERE id = %s", ticket_id)
        self.assertGreater(updated.pop("updated_at"), original.pop("updated_at"))
        self.assertEqual(updated, original)
        self.assertEqual(updated["customer_email"], "first@example.test")
        self.assertEqual(updated["subject"], "Original subject")

    def test_omission_keeps_category_and_clears_proposed_action(self):
        ticket_id = db.upsert_ticket(uuid4().hex, "customer@example.test", "Help")
        db.update_ticket(ticket_id, "answered", "shipping", "Send delivery details")
        answered = fetch_row("SELECT * FROM tickets WHERE id = %s", ticket_id)
        self.assertEqual(answered["status"], "answered")
        self.assertEqual(answered["category"], "shipping")
        self.assertEqual(answered["proposed_action"], "Send delivery details")

        db.update_ticket(ticket_id, "escalated")
        escalated = fetch_row("SELECT * FROM tickets WHERE id = %s", ticket_id)
        self.assertGreater(escalated.pop("updated_at"), answered.pop("updated_at"))
        self.assertEqual(escalated, {**answered, "status": "escalated", "proposed_action": None})

    def test_duplicate_gmail_message_preserves_the_saved_message(self):
        ticket_id = db.upsert_ticket(uuid4().hex, "first@example.test", "First ticket")
        other_ticket = db.upsert_ticket(uuid4().hex, "other@example.test", "Other ticket")
        message_id = uuid4().hex
        db.save_message(ticket_id, message_id, "in", "first@example.test", "Original message")
        original = fetch_row("SELECT * FROM messages WHERE gmail_message_id = %s", message_id)

        db.save_message(other_ticket, message_id, "out", "other@example.test", "Changed message")

        self.assertEqual(
            fetch_row("SELECT * FROM messages WHERE gmail_message_id = %s", message_id),
            original,
        )
        self.assertEqual(original["ticket_id"], ticket_id)
        self.assertEqual(original["direction"], "in")
        self.assertEqual(original["from_address"], "first@example.test")
        self.assertEqual(original["body"], "Original message")


    def test_invalid_message_write_rolls_back_without_removing_the_ticket(self):
        ticket_id = db.upsert_ticket(uuid4().hex, "customer@example.test", "Help")
        message_id = uuid4().hex

        with self.assertRaises(psycopg.errors.CheckViolation):
            db.save_message(ticket_id, message_id, "unknown", "customer@example.test", "Hello")

        self.assertIsNone(
            fetch_row("SELECT id FROM messages WHERE gmail_message_id = %s", message_id)
        )
        self.assertIsNotNone(fetch_row("SELECT id FROM tickets WHERE id = %s", ticket_id))
        db.save_message(ticket_id, message_id, "in", "customer@example.test", "Hello")
        self.assertEqual(
            fetch_row("SELECT ticket_id FROM messages WHERE gmail_message_id = %s", message_id),
            {"ticket_id": ticket_id},
        )


class FakeGmail:
    def __init__(self, thread_id, snippet):
        self.calls = []
        self.events_at_label = []
        self.messages_at_label = []
        self.message = {
            "threadId": thread_id,
            "payload": {
                "headers": [
                    {"name": "From", "value": "Customer <customer@example.test>"},
                    {"name": "Subject", "value": "Can you help?"},
                ],
            },
            "snippet": snippet,
        }

    def get_message(self, message_id):
        self.calls.append(("get", message_id))
        return self.message

    def add_label(self, message_id, name):
        self.calls.append(("label", message_id, name))
        self.events_at_label.append(
            fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
        )
        self.messages_at_label.append(
            fetch_row("SELECT * FROM messages WHERE gmail_message_id = %s", message_id)
        )


class GmailHandlerTests(unittest.TestCase):
    def test_success_labels_after_ticket_and_message_commit_and_before_completion(self):
        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "Please help")

        handle_message(gmail, message_id)

        self.assertEqual(gmail.calls, [("get", message_id), ("label", message_id, "ai-processed")])
        event_at_label = gmail.events_at_label[0]
        self.assertEqual(event_at_label["status"], "processing")
        self.assertIsNone(event_at_label["processed_at"])

        ticket = fetch_row("SELECT * FROM tickets WHERE gmail_thread_id = %s", thread_id)
        message = gmail.messages_at_label[0]
        self.assertEqual(message["ticket_id"], ticket["id"])
        self.assertEqual(ticket["customer_email"], "customer@example.test")
        self.assertEqual(ticket["subject"], "Can you help?")
        self.assertEqual(message["body"], "Please help")
        self.assertEqual(message["direction"], "in")
        self.assertEqual(message["from_address"], "customer@example.test")

        event = fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
        self.assertEqual(event["id"], event_at_label["id"])
        self.assertEqual(event["status"], "processed")
        self.assertEqual(event["result"], {"action": "saved"})
        self.assertIsNotNone(event["processed_at"])

    def test_no_claim_labels_without_fetching_or_processing(self):
        message_id = uuid4().hex
        gmail = FakeGmail(uuid4().hex, "Already handled")
        event_id = db.start_event(message_id)["id"]
        db.finish_event(event_id, "processed", {"already": "handled"})
        original_event = fetch_row("SELECT * FROM events WHERE id = %s", event_id)

        handle_message(gmail, message_id)

        self.assertEqual(gmail.calls, [("label", message_id, "ai-processed")])
        self.assertEqual(gmail.events_at_label, [original_event])
        self.assertEqual(gmail.messages_at_label, [None])
        self.assertEqual(fetch_row("SELECT * FROM events WHERE id = %s", event_id), original_event)

    def test_message_write_failure_keeps_ticket_and_labels_on_third_failure(self):
        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "Invalid PostgreSQL text: \0")

        ticket_ids = []
        event_ids = []
        for expected_attempt in (1, 2, 3):
            with self.assertRaises(psycopg.DataError) as failure:
                handle_message(gmail, message_id)
            event = fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
            ticket = fetch_row("SELECT * FROM tickets WHERE gmail_thread_id = %s", thread_id)
            event_ids.append(event["id"])
            ticket_ids.append(ticket["id"])
            self.assertEqual(event["status"], "failed")
            self.assertEqual(event["error"], str(failure.exception))
            self.assertEqual(event["attempts"], expected_attempt)
            self.assertIsNone(event["processed_at"])
            self.assertIsNone(event["result"])
            self.assertEqual(
                gmail.calls,
                [("get", message_id)] * expected_attempt
                + ([("label", message_id, "ai-processed")] if expected_attempt == 3 else []),
            )

        self.assertEqual(len(set(ticket_ids)), 1)
        self.assertEqual(len(set(event_ids)), 1)
        self.assertEqual(gmail.events_at_label, [event])
        self.assertEqual(gmail.messages_at_label, [None])
