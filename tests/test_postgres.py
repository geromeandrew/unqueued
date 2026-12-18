import os
import json
from base64 import urlsafe_b64decode
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from email import policy
from email.parser import BytesParser
from functools import partial
from io import StringIO
from tempfile import TemporaryDirectory
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4
from typing import Any, cast

import psycopg
import httpx
from alembic import command
from alembic.config import Config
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
    unittest.enterModuleContext(isolated_app_modules())
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["database_url"] = test_dsn
    command.upgrade(config, "head")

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


def fetch_row(query, *params) -> dict[str, Any]:
    with psycopg.connect(test_dsn) as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(query, params).fetchone()
            return cast(dict[str, Any], row)


class EventPersistenceTests(unittest.TestCase):
    def test_dashboard_filters_and_pages_events_by_first_recorded_time(self):
        from fastapi.testclient import TestClient
        from app.dashboard import require_operator
        from app.main import app

        with psycopg.connect(test_dsn) as connection:
            rows = connection.execute(
                """INSERT INTO events (gmail_message_id, status, created_at, attempts, error)
                   SELECT 'dashboard-event-' || n, CASE WHEN n < 103 THEN 'failed' ELSE 'processed' END,
                          CASE WHEN n = 1 THEN '2026-01-01T16:00:00Z'::timestamptz
                               WHEN n = 102 THEN '2026-01-02T16:00:00Z'::timestamptz
                               ELSE '2026-01-02T00:00:00Z'::timestamptz END,
                          2, 'Private worker diagnostic'
                   FROM generate_series(1, 103) AS n
                   RETURNING id, gmail_message_id"""
            ).fetchall()
        ids = {message_id: record_id for record_id, message_id in rows}
        oldest_id = ids["dashboard-event-1"]
        same_time = [ids[f"dashboard-event-{n}"] for n in range(2, 102)]
        app.dependency_overrides[require_operator] = lambda: None
        self.addCleanup(app.dependency_overrides.pop, require_operator)
        with TestClient(app) as client:
            params = {
                "status": "failed", "created_from": "2026-01-02T00:00:00+08:00",
                "created_before": "2026-01-03T00:00:00+08:00",
            }
            seen = []
            for page in range(1, 6):
                response = client.get("/api/dashboard/events", params={**params, "page": page})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                payload = response.json()
                self.assertEqual(payload["has_next"], page < 5)
                seen.extend(payload["items"])
            self.assertEqual([row["id"] for row in seen], [str(id_) for id_ in [*sorted(same_time, reverse=True), oldest_id]])
            self.assertEqual(seen[-1]["attempts"], 2)
            self.assertIsNone(seen[-1]["ticket_id"])
            self.assertEqual(seen[-1]["failure_explanation"], "Unqueued could not process this email.")
            self.assertNotIn("Private worker diagnostic", json.dumps(seen))
            legacy = client.get("/api/dashboard/events", params=params).json()
            self.assertEqual(len(legacy), 100)
            self.assertNotIn(seen[-1]["id"], [row["id"] for row in legacy])
            invalid = client.get("/api/dashboard/events", params={"page": 0})
            self.assertEqual(invalid.status_code, 422)
            self.assertEqual(invalid.headers["cache-control"], "no-store")

    def test_concurrent_claims_have_one_winner(self):
        for prior_failure in (False, True):
            with self.subTest(prior_failure=prior_failure):
                message_id = uuid4().hex
                initial = None
                if prior_failure:
                    initial = db.start_event(message_id)
                    assert initial is not None
                    db.fail_event(initial["id"], "failure before retry")

                barrier = Barrier(6)

                def claim_event():
                    barrier.wait(timeout=10)
                    return db.start_event(message_id)

                with ThreadPoolExecutor(max_workers=6) as executor:
                    claims = list(executor.map(lambda _: claim_event(), range(6)))

                winners = [claim for claim in claims if claim is not None]
                self.assertEqual(len(winners), 1)
                claim = winners[0]
                self.assertEqual(claim["attempts"], 2 if prior_failure else 1)
                if prior_failure:
                    assert initial is not None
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
        claim = db.start_event(message_id)
        assert claim is not None
        event_id = claim["id"]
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
    def test_dashboard_counts_cover_all_matching_pages_and_statuses(self):
        from fastapi.testclient import TestClient
        from app.dashboard import require_operator
        from app.main import app

        subject = uuid4().hex
        ids = [db.upsert_ticket(uuid4().hex, "customer@example.test", subject) for _ in range(28)]
        db.update_ticket(ids[0], "escalated")
        db.update_ticket(ids[1], "answered")
        with psycopg.connect(test_dsn) as connection:
            connection.execute("UPDATE tickets SET updated_at = '2026-01-02T00:00:00Z' WHERE subject = %s", (subject,))
        app.dependency_overrides[require_operator] = lambda: None
        self.addCleanup(app.dependency_overrides.pop, require_operator)
        with TestClient(app) as client:
            params = {
                "q": subject, "status": "open", "include_counts": True, "page": 2,
                "updated_from": "2026-01-02T00:00:00Z", "updated_before": "2026-01-03T00:00:00Z",
            }
            response = client.get("/api/dashboard/tickets", params=params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json()["counts"], {"all": 28, "answered": 1, "escalated": 1})
            self.assertEqual([row["id"] for row in response.json()["items"]], [str(ids[2])])
            params.update(page=1, updated_from="2026-01-01T00:00:00Z", updated_before="2026-01-02T00:00:00Z")
            self.assertEqual(client.get("/api/dashboard/tickets", params=params).json()["items"], [])

    def test_operator_reads_ticket_and_related_event_without_raw_error(self):
        from fastapi.testclient import TestClient

        from app.dashboard import settings
        from app.main import app

        operator = uuid4()
        message_id = f"dashboard-{uuid4()}"
        customer = f"{uuid4()}@example.com"
        ticket_id = db.upsert_ticket(message_id, customer, "Exchange request")
        db.update_ticket(ticket_id, "escalated", proposed_action="exchange")
        db.save_message(ticket_id, message_id, "in", customer, "Can I exchange it?")
        event = db.start_event(message_id)
        db.fail_event(event["id"], "Diagnostic for worker logs")
        handoff_message_id = f"handoff-{uuid4()}"
        db.save_message(ticket_id, handoff_message_id, "in", customer, "I can bring it in.")
        handoff_event = db.start_event(handoff_message_id)
        db.finish_event(handoff_event["id"], "processed", {"action": "escalate", "reason": "exchange-policy"})
        headers = {"Authorization": "Bearer example-token"}

        with (
            patch.object(settings, "supabase_url", "https://auth.example.com"),
            patch.object(settings, "supabase_publishable_key", "publishable"),
            patch(
                "app.dashboard.httpx.get",
                return_value=httpx.Response(
                    200, json={"id": str(operator), "is_anonymous": False}
                ),
            ),
            TestClient(app) as client,
        ):
            listing = client.get("/api/dashboard/tickets", params={"q": customer, "handed_off": True},
                                 headers=headers)
            self.assertEqual(listing.status_code, 200)
            self.assertEqual([ticket["id"] for ticket in listing.json()["items"]], [str(ticket_id)])
            detail = client.get(f"/api/dashboard/tickets/{ticket_id}", headers=headers).json()
            self.assertEqual(detail["proposed_action"], "exchange")
            self.assertEqual(detail["gmail_thread_id"], message_id)
            self.assertEqual(detail["handoff_reason"], "exchange-policy")
            self.assertEqual([message["body"] for message in detail["messages"]],
                             ["Can I exchange it?", "I can bring it in."])
            events = client.get("/api/dashboard/events", params={"status": "failed"}, headers=headers).json()
            linked_event = next(item for item in events if item["id"] == str(event["id"]))
            self.assertEqual(linked_event["ticket_id"], str(ticket_id))
            self.assertNotIn("Diagnostic for worker logs", json.dumps(linked_event))
            response = client.get("/api/dashboard/events", params={"page": 1, "status": "failed"},
                                  headers=headers)
            self.assertEqual(response.headers["cache-control"], "no-store")
            paged_event = next(item for item in response.json()["items"] if item["id"] == str(event["id"]))
            self.assertEqual(paged_event, {
                **linked_event, "failure_explanation": "Unqueued could not process this email.",
            })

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
    address = "support@example.test"

    def __init__(self, thread_id, snippet):
        self.calls = []
        self.users = Mock()
        self.events_at_label = []
        self.messages_at_label = []
        self.message: dict[str, Any] = {
            "threadId": thread_id,
            "payload": {
                "headers": [
                    {"name": "From", "value": "Customer <customer@example.test>"},
                    {"name": "Subject", "value": "Can you help?"},
                    {"name": "Message-ID", "value": "<customer@example.test>"},
                ],
            },
            "snippet": snippet,
        }
        self.thread_messages = [self.message]
        self.fail_after_send = False
        self.fail_before_send = False

    def get_message(self, message_id):
        self.calls.append(("get", message_id))
        self.message["id"] = message_id
        return self.message

    def get_thread(self, thread_id):
        self.calls.append(("thread", thread_id))
        return {"messages": self.thread_messages}

    def is_escalated(self, thread):
        return any("needs-human" in item.get("labelIds", []) for item in thread["messages"])

    def send_reply(self, message, body, *, reply_id, sender_name=None):
        from app.gmail import Gmail

        self.calls.append(("send", message["id"]))
        if self.fail_before_send:
            raise RuntimeError("Gmail send outcome unknown")
        Gmail.send_reply(cast(Any, self), message, body, reply_id=reply_id, sender_name=sender_name)
        submitted = self.users.messages.return_value.send.call_args.kwargs["body"]
        email = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(submitted["raw"]))
        sent = {
            "id": uuid4().hex,
            "threadId": submitted["threadId"],
            "labelIds": ["SENT"],
            "payload": {"headers": [{"name": "Message-ID", "value": email["Message-ID"]}]},
            "snippet": email.get_content().rstrip("\n"),
            "sender_name": email["From"].addresses[0].display_name,
        }
        self.thread_messages.append(sent)
        if self.fail_after_send:
            raise RuntimeError("Response lost after Gmail accepted the reply")
        return sent

    def add_label(self, message_id, name):
        self.calls.append(("label", message_id, name))
        if name == "needs-human":
            self.message.setdefault("labelIds", []).append(name)
        self.events_at_label.append(
            fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
        )
        self.messages_at_label.append(
            fetch_row("SELECT * FROM messages WHERE gmail_message_id = %s", message_id)
        )


class GmailHandlerTests(unittest.TestCase):
    def test_operator_can_replace_setup_and_reject_invalid_replacement(self):
        from scripts.client_setup import main

        setup = {
            "business_name": "North Studio", "sender_name": "North Studio Support",
            "tone": "Be concise.", "sign_off": "North Studio support",
            "acknowledgements": {"en": "A colleague will follow up."},
            "topics": {"hours": "Opening hours"},
            "handoff_rules": {"booking-change": "The customer wants to change a booking."},
            "knowledge": [{"topic": "hours", "title": "Weekdays", "content": "Open at 9am.",
                           "source": "https://example.test/hours"}],
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "setup.json"

            def publish():
                path.write_text(json.dumps(setup), encoding="utf-8")
                main(["publish", str(path)])

            def inspect():
                output = StringIO()
                with redirect_stdout(output):
                    main(["show"])
                return json.loads(output.getvalue())

            publish()
            setup["business_name"] = "South Studio"
            setup["knowledge"][0]["title"] = "New hours"
            publish()
            self.assertEqual(inspect()["business_name"], "South Studio")
            self.assertEqual([entry["title"] for entry in inspect()["knowledge"]], ["New hours"])
            setup["knowledge"][0]["topic"] = "unknown"
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                publish()
            self.assertEqual(inspect()["knowledge"][0]["topic"], "hours")
            setup["knowledge"][0]["topic"] = "hours"
            setup["knowledge"][0]["content"] = "x" * 64_001
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                publish()
            self.assertEqual(inspect()["knowledge"][0]["content"], "Open at 9am.")
            setup["knowledge"][0]["content"] = "Open at 9am."
            setup["sign_off"] = "Thanks!"
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                publish()
            self.assertEqual(inspect()["sign_off"], "North Studio support")

    def test_worker_keeps_one_client_setup_through_reply_and_handoff(self):
        from langchain_openai import ChatOpenAI
        from pydantic import SecretStr

        from app.ai.openai_models import OpenAIModels
        from app.ai.schemas import Classification, ReplyDraft
        from scripts.client_setup import main

        setup = {
            "business_name": "North Studio", "sender_name": "North Studio Support",
            "tone": "Be concise.", "sign_off": "North Studio support",
            "acknowledgements": {"en": "Our booking team will follow up."},
            "topics": {"hours": "Opening hours"},
            "handoff_rules": {"booking-change": "The customer wants to reschedule."},
            "knowledge": [{"topic": "hours", "title": "Weekdays", "content": "Open at 9am.",
                           "source": "HTTPS://example.test/hours"}],
        }
        drafts = iter([
            ReplyDraft(action="clarify", reply="Which day did you have in mind?",
                       enough_information=False, promises_an_action=False, evidence_ids=[]),
            ReplyDraft(action="reply", reply="We open at 9am.",
                       enough_information=True, promises_an_action=False,
                       evidence_ids=["hours/Weekdays"]),
            ReplyDraft(action="reply", reply="We open at 10am.",
                       enough_information=True, promises_an_action=False,
                       evidence_ids=["hours/New weekday hours"]),
        ])
        gmail = FakeGmail(uuid4().hex, "What time do you open?")
        handoff = FakeGmail(uuid4().hex, "Can I reschedule my booking?")
        new_customer = FakeGmail(uuid4().hex, "When do you open on Tuesday?")
        first_id, followup_id, handoff_id = (uuid4().hex for _ in range(3))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "studio.json"

            def publish():
                path.write_text(json.dumps(setup), encoding="utf-8")
                main(["publish", str(path)])

            def respond(request):
                payload = json.loads(request.content)
                prompt, email = [message["content"] for message in payload["messages"]]
                latest_message = json.loads(email)["latest_message"]
                self.assertIn("North Studio", prompt)
                self.assertIn("The customer wants to reschedule.", prompt)
                if prompt.startswith("Triage"):
                    self.assertIn("Opening hours", prompt)
                    rule = "booking-change" if "reschedule" in latest_message else None
                    if latest_message == "Monday.":
                        setup["sign_off"] = "Studio bookings"
                        setup["acknowledgements"]["en"] = "The studio team will follow up."
                        setup["knowledge"][0]["source"] = "https://example.test/new-hours"
                        setup["knowledge"][0]["title"] = "New weekday hours"
                        setup["knowledge"][0]["content"] = "Open at 10am."
                        publish()
                    result = Classification(
                        section="hours", language="en", escalation_rule=rule, model_codes=[],
                    ).model_dump_json()
                elif prompt.startswith("Draft"):
                    self.assertIn("Be concise.", prompt)
                    expected_fact = "New weekday hours" if "Tuesday" in latest_message else "Weekdays"
                    self.assertIn(f"hours/{expected_fact}", prompt)
                    result = next(drafts).model_dump_json()
                else:
                    self.assertIn("cited_facts", prompt)
                    result = '{"supported": true}'
                return httpx.Response(200, json={
                    "id": "chatcmpl-test", "object": "chat.completion", "created": 0,
                    "model": payload["model"],
                    "choices": [{
                        "index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": result},
                    }],
                })

            publish()
            with httpx.Client(transport=httpx.MockTransport(respond)) as client:
                adapter = partial(ChatOpenAI, api_key=SecretStr("fake-for-local-test"), http_client=client)
                with patch("app.ai.openai_models.ChatOpenAI", adapter):
                    models = OpenAIModels("openai:gpt-4.1-mini", "openai:gpt-4.1")
                with patch("app.ai.graph.get_models", return_value=models):
                    handle_message(cast(Any, gmail), first_id)
                    gmail.message = {**gmail.message, "id": followup_id, "snippet": "Monday."}
                    gmail.thread_messages.append(gmail.message)
                    gmail.fail_after_send = True
                    with self.assertRaisesRegex(RuntimeError, "Response lost"):
                        handle_message(cast(Any, gmail), followup_id)
                    handle_message(cast(Any, gmail), followup_id)
                    handle_message(cast(Any, handoff), handoff_id)
                    handle_message(cast(Any, new_customer), uuid4().hex)

        sent = [item for item in gmail.thread_messages if "SENT" in item.get("labelIds", [])]
        self.assertEqual(len(sent), 2)
        self.assertIn("Which day did you have in mind?", sent[0]["snippet"])
        self.assertIn("North Studio support", sent[1]["snippet"])
        self.assertIn("HTTPS://example.test/hours", sent[1]["snippet"])
        self.assertEqual(sent[1]["threadId"], gmail.message["threadId"])
        self.assertEqual(sent[1]["sender_name"], "North Studio Support")
        self.assertIn("The studio team will follow up.\n\nStudio bookings",
                      handoff.thread_messages[-1]["snippet"])
        self.assertIn(("label", handoff_id, "needs-human"), handoff.calls)
        self.assertIn("https://example.test/new-hours", new_customer.thread_messages[-1]["snippet"])
        self.assertNotIn("HTTPS://example.test/hours", new_customer.thread_messages[-1]["snippet"])

    def test_guitar_shop_routes_a_follow_up_answer_and_handoff(self):
        from app.ai.rules import SIGN_OFF
        from app.ai.schemas import Classification, ReplyDraft
        from scripts.seed_knowledge_base import main as seed

        db.replace_knowledge_base([
            ("paddle-boards", "Sizes", "Old board facts"),
            ("guitar-catalog", "OLD", "Removed catalog entry"),
        ])
        seed()
        setup = db.get_client_setup()
        assert setup is not None
        self.assertFalse(any(fact.topic == "paddle-boards" or fact.title == "OLD" for fact in setup.knowledge))

        models = Mock()
        models.review.return_value = True
        models.classify.side_effect = [
            Classification(section="guitar-catalog", language="en", escalation_rule=None, model_codes=[]),
            Classification(section="guitar-catalog", language="en", escalation_rule=None, model_codes=["AZES40"]),
            Classification(section="guitar-care", language="en", escalation_rule="damage", model_codes=["AZES40"]),
        ]
        models.draft.side_effect = [
            ReplyDraft(action="clarify", reply=f"What is your guitar's exact model code?\n\n{SIGN_OFF}",
                       enough_information=False, promises_an_action=False, evidence_ids=[]),
            ReplyDraft(action="reply", reply=f"The AZES40 has a T106 tremolo.\n\n{SIGN_OFF}",
                       enough_information=True, promises_an_action=False, evidence_ids=["guitar-catalog/AZES40"]),
        ]

        thread_id, first_id, followup_id, handoff_id = (uuid4().hex for _ in range(4))
        gmail = FakeGmail(thread_id, "Does my AZ Essentials have a tremolo?")
        damaged = FakeGmail(uuid4().hex, "The neck on my AZES40 is cracked.")
        with patch("app.ai.graph.get_models", return_value=models):
            handle_message(cast(Any, gmail), first_id)
            gmail.message = {**gmail.message, "id": followup_id, "snippet": "The model is AZES40."}
            gmail.thread_messages.append(gmail.message)
            handle_message(cast(Any, gmail), followup_id)
            handle_message(cast(Any, damaged), handoff_id)

        for message_id, reason in (
            (first_id, "clarification"), (followup_id, "grounded-reply"), (handoff_id, "damage"),
        ):
            event = db.get_event_state(message_id)
            assert event is not None
            self.assertEqual(event["status"], "processed")
            self.assertEqual(event["result"]["reason"], reason)
        self.assertIn("exact model code?", models.classify.call_args_list[1].args[0].history)
        self.assertIn("https://www.ibanez.com/asia/products/detail/azes40_1p_01.html",
                      gmail.thread_messages[-1]["snippet"])
        self.assertIn(("label", handoff_id, "needs-human"), damaged.calls)
        self.assertEqual(models.draft.call_count, 2)

    def make_decision(self):
        from app.ai.schemas import Decision

        return Decision(
            action="reply", section="shipping", reply="Find tracking in Your Orders.",
            reason="grounded-reply", evidence_ids=["shipping/Orders"],
        )

    def test_success_labels_after_ticket_and_message_commit_and_completion(self):
        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "Please help")

        with patch("app.pipeline.decide", return_value=self.make_decision()) as decide:
            handle_message(cast(Any, gmail), message_id)

        self.assertEqual(gmail.calls, [
            ("get", message_id), ("thread", thread_id), ("thread", thread_id), ("send", message_id),
            ("label", message_id, "ai-processed"),
        ])
        self.assertEqual(decide.call_args.args[0].latest_message, "Please help")
        event_at_label = gmail.events_at_label[0]
        self.assertEqual(event_at_label["status"], "processed")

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
        self.assertEqual(event["result"], {
            "action": "reply", "section": "shipping",
            "reason": "grounded-reply", "proposed_action": None,
            "evidence_ids": ["shipping/Orders"],
        })
        self.assertIsNotNone(event["processed_at"])

    def test_retry_recovers_sent_reply_without_generating_or_sending_again(self):
        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "How does tracking work?")
        gmail.fail_after_send = True
        with patch("app.pipeline.decide", return_value=self.make_decision()) as decide:
            with self.assertRaisesRegex(RuntimeError, "Response lost"):
                handle_message(cast(Any, gmail), message_id)
            handle_message(cast(Any, gmail), message_id)
            decide.assert_called_once()

        self.assertEqual(gmail.calls.count(("send", message_id)), 1)
        saved = fetch_row(
            "SELECT * FROM messages WHERE gmail_message_id = %s", gmail.thread_messages[-1]["id"]
        )
        self.assertEqual(saved["direction"], "out")
        self.assertEqual(saved["body"], self.make_decision().reply)
        event = fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
        self.assertEqual(event["result"]["action"], "reply")

    def test_recovers_claim_left_processing(self):
        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "How does tracking work?")
        original_claim = db.start_event(message_id)
        assert original_claim is not None
        with patch("app.pipeline.decide", return_value=self.make_decision()):
            handle_message(cast(Any, gmail), message_id)
        event = fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
        self.assertEqual(event["id"], original_claim["id"])
        self.assertEqual(event["attempts"], 2)
        self.assertEqual(event["status"], "processed")
        self.assertEqual(gmail.calls.count(("send", message_id)), 1)

    def test_retry_routes_uncertain_send_to_human_without_resending(self):
        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "How does tracking work?")
        gmail.fail_before_send = True
        with patch("app.pipeline.decide", return_value=self.make_decision()) as decide:
            with self.assertRaisesRegex(RuntimeError, "outcome unknown"):
                handle_message(cast(Any, gmail), message_id)
            handle_message(cast(Any, gmail), message_id)
            decide.assert_called_once()

        self.assertEqual(gmail.calls.count(("send", message_id)), 1)
        self.assertIn(("label", message_id, "needs-human"), gmail.calls)
        event = fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", message_id)
        self.assertEqual(event["result"]["reason"], "delivery-unconfirmed")
        ticket = fetch_row("SELECT * FROM tickets WHERE gmail_thread_id = %s", thread_id)
        self.assertEqual(ticket["status"], "escalated")

    def test_handoff_label_prevents_automation_on_later_email(self):
        from app.ai.schemas import Decision

        thread_id, message_id = uuid4().hex, uuid4().hex
        gmail = FakeGmail(thread_id, "Send me a new shelf")
        decision = Decision(
            action="escalate", section="shelving", reply="A colleague will reply.",
            reason="fulfillment-review", proposed_action="ship-panels",
        )
        with patch("app.pipeline.decide", return_value=decision) as decide:
            handle_message(cast(Any, gmail), message_id)
            later_id = uuid4().hex
            gmail.message = {**gmail.message, "id": later_id, "labelIds": []}
            gmail.thread_messages.append(gmail.message)
            handle_message(cast(Any, gmail), later_id)
            decide.assert_called_once()

        ticket = fetch_row("SELECT * FROM tickets WHERE gmail_thread_id = %s", thread_id)
        self.assertEqual(ticket["proposed_action"], "ship-panels")
        later = fetch_row("SELECT * FROM events WHERE gmail_message_id = %s", later_id)
        self.assertEqual(later["status"], "skipped")
        self.assertEqual(later["result"]["reason"], "thread-is-escalated")

    def test_no_claim_labels_without_fetching_or_processing(self):
        message_id = uuid4().hex
        gmail = FakeGmail(uuid4().hex, "Already handled")
        claim = db.start_event(message_id)
        assert claim is not None
        event_id = claim["id"]
        db.finish_event(event_id, "processed", {"already": "handled"})
        original_event = fetch_row("SELECT * FROM events WHERE id = %s", event_id)

        handle_message(cast(Any, gmail), message_id)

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
                handle_message(cast(Any, gmail), message_id)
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
        self.assertIsNone(db.start_event(message_id))
        self.assertEqual(gmail.events_at_label, [event])
        self.assertEqual(gmail.messages_at_label, [None])
