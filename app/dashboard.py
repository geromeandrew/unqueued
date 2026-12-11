from collections.abc import Iterator
from typing import Annotated, Literal
from uuid import UUID

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic_settings import BaseSettings
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Event, Message, Ticket

load_dotenv()


class DashboardSettings(BaseSettings):
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    dashboard_operator_ids: frozenset[UUID] = frozenset()


settings = DashboardSettings()
bearer = HTTPBearer(auto_error=False)


def require_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    unauthorized = HTTPException(401, "Sign in required", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise unauthorized
    if not (settings.supabase_url and settings.supabase_publishable_key and settings.dashboard_operator_ids):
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
        user_id = UUID(user["id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(503, "Authentication service returned an invalid response") from None
    if user.get("is_anonymous") or user_id not in settings.dashboard_operator_ids:
        raise HTTPException(403, "Operator access required")


def support_session() -> Iterator[Session]:
    from app.db import support_session as open_session

    with open_session() as session:
        yield session


router = APIRouter(prefix="/api/dashboard", dependencies=[Depends(require_operator)])
SupportSession = Annotated[Session, Depends(support_session)]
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
    session: SupportSession,
    q: Annotated[str, Query(max_length=200)] = "",
    handed_off: bool = False,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    page_size = 25
    statement = select(Ticket)
    if q.strip():
        term = q.strip()
        statement = statement.where(or_(
            Ticket.subject.icontains(term, autoescape=True),
            Ticket.customer_email.icontains(term, autoescape=True),
        ))
    if handed_off:
        statement = statement.where(Ticket.status == "escalated")
    rows = session.scalars(statement.order_by(Ticket.updated_at.desc(), Ticket.id.desc())
                           .offset((page - 1) * page_size).limit(page_size + 1)).all()
    return {"items": [ticket_summary(ticket) for ticket in rows[:page_size]], "has_next": len(rows) > page_size}


@router.get("/tickets/{ticket_id}")
def ticket_detail(ticket_id: TicketId, session: SupportSession):
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Ticket not found")
    messages = session.scalars(select(Message).where(Message.ticket_id == ticket_id)
                               .order_by(Message.created_at, Message.id))
    return {
        **ticket_summary(ticket),
        "proposed_action": ticket.proposed_action,
        "messages": [
            {"id": str(message.id), "direction": message.direction, "from_address": message.from_address,
             "body": message.body, "created_at": message.created_at}
            for message in messages
        ],
    }


@router.get("/events")
def events(session: SupportSession, status: EventStatus | None = None):
    statement = select(Event, Message.ticket_id).outerjoin(
        Message, Message.gmail_message_id == Event.gmail_message_id,
    )
    if status:
        statement = statement.where(Event.status == status)
    return [
        {
            "id": str(event.id),
            "ticket_id": str(ticket_id) if ticket_id is not None else None,
            "status": event.status,
            "attempts": event.attempts,
            "created_at": event.created_at,
            "action": (event.result or {}).get("action"),
            "reason": (event.result or {}).get("reason"),
        }
        for event, ticket_id in session.execute(statement.order_by(Event.created_at.desc(), Event.id.desc()).limit(100))
    ]
