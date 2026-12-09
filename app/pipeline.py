import logging
from email.utils import parseaddr

from app import db
from app.ai.graph import decide
from app.ai.schemas import Decision, SupportRequest
from app.gmail import (
    ESCALATED_LABEL,
    PROCESSED_LABEL,
    Gmail,
    automatic_reply_id,
    find_sent_reply,
    format_history,
    get_body,
    get_headers,
    has_attachments,
    strip_quoted,
)
from app.guards import skip_reason

logger = logging.getLogger(__name__)


def handle_message(gmail: Gmail, message_id: str) -> None:
    event = db.start_event(message_id)
    if event is None:
        existing = db.get_event_state(message_id)
        if existing and (
            existing["status"] in {"processed", "skipped"}
            or (existing["status"] == "failed" and existing["attempts"] >= db.MAX_EVENT_ATTEMPTS)
        ):
            gmail.add_label(message_id, PROCESSED_LABEL)
        return
    try:
        pending = None
        if event["attempts"] > 1:
            existing = db.get_event_state(message_id)
            pending = ((existing or {}).get("result") or {}).get("pending_delivery")
        status, result = process(gmail, message_id, event_id=event["id"], pending=pending)
        db.finish_event(event["id"], status, result)
    except Exception as error:
        db.fail_event(event["id"], str(error))
        if event["attempts"] >= db.MAX_EVENT_ATTEMPTS:
            # Give up, so the message does not loop forever.
            gmail.add_label(message_id, PROCESSED_LABEL)
        raise
    gmail.add_label(message_id, PROCESSED_LABEL)
    logger.info(
        "Email processed id=%s status=%s action=%s reason=%s",
        message_id, status, result.get("action"), result.get("reason"),
    )


def process(
    gmail: Gmail, message_id: str, *, event_id: int, pending: dict | None
) -> tuple[str, dict]:
    message = gmail.get_message(message_id)
    headers = get_headers(message)

    reason = skip_reason(message, headers, gmail.address)
    if reason:
        return "skipped", {"reason": reason}

    sender = parseaddr(headers.get("from", ""))[1]

    ticket_id = db.upsert_ticket(message["threadId"], sender, headers.get("subject", ""))
    body = get_body(message)
    db.save_message(ticket_id, message_id, "in", sender, body)

    thread = gmail.get_thread(message["threadId"])
    reply_id = automatic_reply_id(message_id, gmail.address)
    if pending is not None:
        decision = Decision.model_validate(pending)
        sent = find_sent_reply(thread, reply_id)
    else:
        if gmail.is_escalated(thread):
            return "skipped", {"reason": "thread-is-escalated"}

        prior_messages = []
        for item in thread["messages"]:
            if item.get("id") == message_id:
                break
            prior_messages.append(item)
        else:
            raise RuntimeError("Current message is missing from its Gmail thread")

        if any(
            skip_reason(item, get_headers(item), gmail.address) is None
            for item in thread["messages"][len(prior_messages) + 1:]
        ):
            return "skipped", {"reason": "newer-customer-message"}

        decision = decide(SupportRequest(
            subject=headers.get("subject", ""),
            latest_message=strip_quoted(body),
            history=format_history(prior_messages, gmail.address),
            has_attachments=has_attachments(message),
        ))
        db.stage_delivery(event_id, decision.model_dump(mode="json"))
        sent = gmail.send_reply(message, decision.reply, reply_id=reply_id)

    result = decision.model_dump(mode="json", exclude={"reply"})
    if sent is not None:
        db.save_message(ticket_id, sent["id"], "out", gmail.address, decision.reply)
    else:
        # Gmail may have accepted the original send. Let a colleague check before replying.
        result.update(action="escalate", reason="delivery-unconfirmed")
    if result["action"] == "escalate":
        db.update_ticket(ticket_id, "escalated", decision.section, decision.proposed_action)
        gmail.add_label(message_id, ESCALATED_LABEL)
    else:
        db.update_ticket(ticket_id, "answered", decision.section)
    return "processed", result
