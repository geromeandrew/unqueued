from typing import Annotated, Literal
from uuid import UUID

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime
from pydantic_settings import BaseSettings
from app.models import Ticket

load_dotenv()


class DashboardSettings(BaseSettings):
    supabase_url: str = ""
    supabase_publishable_key: str = ""


settings = DashboardSettings()
bearer = HTTPBearer(auto_error=False)


def require_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    unauthorized = HTTPException(401, "Sign in required", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise unauthorized
    if not (settings.supabase_url and settings.supabase_publishable_key):
        raise HTTPException(503, "Dashboard authentication is not configured")
    try:
        response = httpx.get(
            f"{settings.supabase_url.rstrip('/')}/auth/v1/user",
            headers={
                "apikey": settings.supabase_publishable_key,
                "Authorization": f"Bearer {credentials.credentials}",
            },
            timeout=5.0,
        )
    except httpx.RequestError:
        raise HTTPException(503, "Authentication service unavailable") from None
    if response.status_code in (400, 401, 403):
        raise unauthorized
    if response.status_code != 200:
        raise HTTPException(503, "Authentication service unavailable")
    try:
        user = response.json()
        UUID(user["id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(503, "Authentication service returned an invalid response") from None
    if user.get("is_anonymous"):
        raise HTTPException(403, "Operator access required")


router = APIRouter(prefix="/api/dashboard", dependencies=[Depends(require_operator)])
TicketId = Annotated[int, Path(gt=0, le=2**63 - 1)]
EventStatus = Literal["processing", "processed", "skipped", "failed"]


def ticket_summary(ticket: Ticket) -> dict:
    return {
        "id": str(ticket.id),
        "customer_email": ticket.customer_email,
        "subject": ticket.subject,
        "status": ticket.status,
        "updated_at": ticket.updated_at,
    }


@router.get("/tickets")
def tickets(
    q: Annotated[str, Query(max_length=200)] = "",
    handed_off: bool = False,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    status: Literal["open", "answered", "escalated"] | None = None,
    updated_from: AwareDatetime | None = None,
    updated_before: AwareDatetime | None = None,
    include_counts: bool = False,
):
    from app.db import list_dashboard_tickets, query_dashboard_tickets

    if include_counts or status or updated_from or updated_before:
        rows, has_next, counts = query_dashboard_tickets(
            q, page, status="escalated" if handed_off else status,
            updated_from=updated_from, updated_before=updated_before, include_counts=include_counts,
        )
    else:
        rows, has_next = list_dashboard_tickets(q, handed_off, page)
    result = {"items": [ticket_summary(ticket) for ticket in rows], "has_next": has_next}
    if include_counts:
        result["counts"] = counts
    return result


@router.get("/tickets/{ticket_id}")
def ticket_detail(ticket_id: TicketId):
    from app.db import get_dashboard_ticket

    detail = get_dashboard_ticket(ticket_id)
    if detail is None:
        raise HTTPException(404, "Ticket not found")
    ticket, messages, handoff_reason = detail
    return {
        **ticket_summary(ticket),
        "gmail_thread_id": ticket.gmail_thread_id,
        "handoff_reason": handoff_reason,
        "proposed_action": ticket.proposed_action,
        "messages": [
            {"id": str(message.id), "direction": message.direction, "from_address": message.from_address,
             "body": message.body, "created_at": message.created_at}
            for message in messages
        ],
    }


@router.get("/events")
def events(
    status: EventStatus | None = None,
    page: Annotated[int, Query(ge=1, le=2**53 - 1)] | None = None,
    created_from: AwareDatetime | None = None,
    created_before: AwareDatetime | None = None,
):
    from app.db import list_dashboard_events

    rows, has_next = list_dashboard_events(
        status, page=page, created_from=created_from, created_before=created_before,
    )
    items = [
        {
            "id": str(event.id),
            "ticket_id": str(ticket_id) if ticket_id is not None else None,
            "status": event.status,
            "attempts": event.attempts,
            "created_at": event.created_at,
            "action": (event.result or {}).get("action"),
            "reason": (event.result or {}).get("reason"),
        }
        for event, ticket_id in rows
    ]
    if page is None:
        return items
    for item in items:
        if item["status"] == "failed":
            item["failure_explanation"] = "Unqueued could not process this email."
    return {"items": items, "has_next": has_next}
