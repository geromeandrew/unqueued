from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.ai.schemas import Decision
    from app.gmail import Gmail


def customer_message_handoff(has_attachments: bool) -> str | None:
    return "attachments" if has_attachments else None


def human_owns_thread(gmail: Gmail, thread: dict[str, Any]) -> bool:
    return gmail.is_escalated(thread)


def record_handoff(gmail: Gmail, message_id: str, ticket_id: int, decision: Decision) -> None:
    from app import db
    from app.gmail import ESCALATED_LABEL

    db.update_ticket(ticket_id, "escalated", decision.section, decision.proposed_action)
    gmail.add_label(message_id, ESCALATED_LABEL)


def reconcile_human_ownership(gmail: Gmail, thread: dict[str, Any], ticket_id: int) -> bool:
    if not human_owns_thread(gmail, thread):
        return False
    from app import db

    db.mark_ticket_human_owned(ticket_id)
    return True
