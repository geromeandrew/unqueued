from typing import Any
from datetime import datetime
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, delete, event, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.client_setup import ClientSetup
from app.models import Event, KnowledgeBase, Message, PublishedClientSetup, Ticket

MAX_EVENT_ATTEMPTS = 3


_engine = create_engine("postgresql+psycopg://", poolclass=NullPool)
_sessions = sessionmaker(_engine)


@event.listens_for(_engine, "do_connect")
def _use_database_url(dialect, connection_record, connection_args, connection_options):
    # Let psycopg interpret DATABASE_URL with the same libpq rules as before.
    connection_args[:] = [settings.database_url]


@contextmanager
def _write_session() -> Iterator[Session]:
    try:
        with _sessions.begin() as session:
            yield session
    except DBAPIError as error:
        # The Gmail handler persists str(error) for failed events.
        if isinstance(error.orig, BaseException):
            raise error.orig from None
        raise


def get_client_setup() -> ClientSetup | None:
    with _sessions() as session:
        data = session.scalar(select(PublishedClientSetup.setup).where(PublishedClientSetup.id == 1))
    return ClientSetup.model_validate(data) if data is not None else None


def publish_client_setup(setup: ClientSetup) -> None:
    statement = insert(PublishedClientSetup).values(id=1, setup=setup.model_dump(mode="json"))
    with _write_session() as session:
        session.execute(statement.on_conflict_do_update(
            index_elements=[PublishedClientSetup.id], set_={"setup": statement.excluded.setup},
        ))


@contextmanager
def delivery_lock(message_id: str) -> Iterator[bool]:
    """The database releases this session lock when a worker disconnects."""
    with _engine.connect() as connection:
        acquired = connection.scalar(
            select(func.pg_try_advisory_lock(func.hashtextextended(message_id, 0)))
        )
        yield bool(acquired)


def start_event(gmail_message_id: str, *, recover: bool = False) -> dict[str, Any] | None:
    """Claim a message if it is new or has a retry remaining."""
    claim = (
        insert(Event)
        .values(gmail_message_id=gmail_message_id)
        .on_conflict_do_update(
            index_elements=[Event.gmail_message_id],
            set_={"attempts": Event.attempts + 1, "status": "processing", "error": None},
            where=(
                ((Event.status == "failed") & (Event.attempts < MAX_EVENT_ATTEMPTS))
                | ((Event.status == "processing") if recover else False)
            ),
        )
        .returning(Event.id, Event.attempts)
    )
    with _write_session() as session:
        row = session.execute(claim).mappings().one_or_none()
        return dict(row) if row is not None else None


def finish_event(event_id: int, status: str, result: dict[str, Any]) -> None:
    with _write_session() as session:
        session.execute(
            update(Event)
            .where(Event.id == event_id)
            .values(status=status, result=result, processed_at=func.now())
        )


def get_event_state(gmail_message_id: str) -> dict[str, Any] | None:
    query = select(Event.status, Event.result, Event.attempts).where(
        Event.gmail_message_id == gmail_message_id
    )
    with _sessions() as session:
        row = session.execute(query).mappings().one_or_none()
        return dict(row) if row is not None else None


def stage_delivery(event_id: int, decision: dict[str, Any]) -> None:
    """Record the decision before the first Gmail send attempt."""
    with _write_session() as session:
        session.execute(
            update(Event).where(Event.id == event_id).values(result={"pending_delivery": decision})
        )


def fail_event(event_id: int, error: str) -> None:
    with _write_session() as session:
        session.execute(
            update(Event).where(Event.id == event_id).values(status="failed", error=error)
        )


def upsert_ticket(gmail_thread_id: str, customer_email: str, subject: str) -> int:
    upsert = (
        insert(Ticket)
        .values(gmail_thread_id=gmail_thread_id, customer_email=customer_email, subject=subject)
        .on_conflict_do_update(
            index_elements=[Ticket.gmail_thread_id],
            set_={"updated_at": func.now()},
        )
        .returning(Ticket.id)
    )
    with _write_session() as session:
        return session.execute(upsert).scalar_one()


def mark_ticket_human_owned(ticket_id: int) -> None:
    with _write_session() as session:
        session.execute(
            update(Ticket)
            .where(Ticket.id == ticket_id, Ticket.status != "escalated")
            .values(status="escalated", updated_at=func.now())
        )


def update_ticket(
    ticket_id: int, status: str, category: str | None = None, proposed_action: str | None = None
) -> None:
    with _write_session() as session:
        session.execute(
            update(Ticket)
            .where(Ticket.id == ticket_id)
            .values(
                status=status,
                category=func.coalesce(category, Ticket.category),
                proposed_action=proposed_action,
                updated_at=func.now(),
            )
        )


def save_message(
    ticket_id: int, gmail_message_id: str, direction: str, from_address: str, body: str
) -> None:
    message = (
        insert(Message)
        .inline()
        .values(
            ticket_id=ticket_id,
            gmail_message_id=gmail_message_id,
            direction=direction,
            from_address=from_address,
            body=body,
        )
        .on_conflict_do_nothing(index_elements=[Message.gmail_message_id])
    )
    with _write_session() as session:
        session.execute(message)


def list_sections() -> list[str]:
    query = select(KnowledgeBase.section).distinct().order_by(KnowledgeBase.section)
    with _sessions() as session:
        return list(session.scalars(query))


def get_sections(sections: tuple[str, ...]) -> dict[str, list[dict[str, str]]]:
    query = (
        select(KnowledgeBase.section, KnowledgeBase.title, KnowledgeBase.content)
        .where(KnowledgeBase.section.in_(sections))
        .order_by(KnowledgeBase.id)
    )
    result: dict[str, list[dict[str, str]]] = {section: [] for section in sections}
    with _sessions() as session:
        for section, title, content in session.execute(query):
            result[section].append({"title": title, "content": content})
    return result


def get_section(section: str) -> list[dict[str, str]]:
    query = (
        select(KnowledgeBase.title, KnowledgeBase.content)
        .where(KnowledgeBase.section == section)
        .order_by(KnowledgeBase.id)
    )
    with _sessions() as session:
        return [dict(row) for row in session.execute(query).mappings()]


def replace_knowledge_base(
    entries: list[tuple[str, str, str]], *, retired_sections: tuple[str, ...] = ()
) -> None:
    """Publish the snapshot and remove obsolete entries from its managed sections."""
    if not entries:
        return

    rows = [
        {"section": section, "title": title, "content": content}
        for section, title, content in entries
    ]
    statement = insert(KnowledgeBase).values(rows)
    upsert = statement.on_conflict_do_update(
        index_elements=[KnowledgeBase.section, KnowledgeBase.title],
        set_={"content": statement.excluded.content, "updated_at": func.now()},
    )
    with _write_session() as session:
        session.execute(upsert)
        managed_sections = {entry[0] for entry in entries} | set(retired_sections)
        keys = [(section, title) for section, title, _ in entries]
        session.execute(delete(KnowledgeBase).where(
            KnowledgeBase.section.in_(managed_sections),
            tuple_(KnowledgeBase.section, KnowledgeBase.title).not_in(keys),
        ))


def list_dashboard_tickets(q: str, handed_off: bool, page: int) -> tuple[list[Ticket], bool]:
    rows, has_next, _ = query_dashboard_tickets(q, page, status="escalated" if handed_off else None)
    return rows, has_next


def query_dashboard_tickets(
    q: str, page: int, *, status: str | None = None, updated_from: datetime | None = None,
    updated_before: datetime | None = None, include_counts: bool = False,
) -> tuple[list[Ticket], bool, dict[str, int]]:
    page_size = 25
    statement = select(Ticket)
    if q.strip():
        term = q.strip()
        statement = statement.where(or_(
            Ticket.subject.icontains(term, autoescape=True),
            Ticket.customer_email.icontains(term, autoescape=True),
        ))
    if updated_from is not None:
        statement = statement.where(Ticket.updated_at >= updated_from)
    if updated_before is not None:
        statement = statement.where(Ticket.updated_at < updated_before)
    counts_query = statement.with_only_columns(Ticket.status, func.count()).group_by(Ticket.status)
    if status:
        statement = statement.where(Ticket.status == status)
    statement = statement.order_by(Ticket.updated_at.desc(), Ticket.id.desc())
    with _sessions() as session:
        if include_counts:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        rows = list(session.scalars(statement.offset((page - 1) * page_size).limit(page_size + 1)))
        counts = {status: count for status, count in session.execute(counts_query)} if include_counts else {}
    return rows[:page_size], len(rows) > page_size, {
        "all": sum(counts.values()), "answered": counts.get("answered", 0), "escalated": counts.get("escalated", 0),
    }


def get_dashboard_ticket(ticket_id: int) -> tuple[Ticket, list[Message], str | None] | None:
    reason = Event.result["reason"].as_string()
    handoff_reason = (
        select(reason)
        .join(Message, Message.gmail_message_id == Event.gmail_message_id)
        .where(
            Message.ticket_id == Ticket.id, Ticket.status == "escalated",
            Event.result["action"].as_string() == "escalate", reason.is_not(None),
        )
        .order_by(Event.created_at.desc(), Event.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    with _sessions() as session:
        row = session.execute(select(Ticket, handoff_reason).where(Ticket.id == ticket_id)).one_or_none()
        if row is None:
            return None
        ticket, recorded_reason = row
        messages = list(session.scalars(
            select(Message).where(Message.ticket_id == ticket_id).order_by(Message.created_at, Message.id)
        ))
    return ticket, messages, recorded_reason


def list_dashboard_events(
    status: str | None, *, page: int | None = None, created_from: datetime | None = None,
    created_before: datetime | None = None,
) -> tuple[list[tuple[Event, int | None]], bool]:
    statement = select(Event, Message.ticket_id).outerjoin(
        Message, Message.gmail_message_id == Event.gmail_message_id,
    )
    if status:
        statement = statement.where(Event.status == status)
    if created_from is not None:
        statement = statement.where(Event.created_at >= created_from)
    if created_before is not None:
        statement = statement.where(Event.created_at < created_before)
    statement = statement.order_by(Event.created_at.desc(), Event.id.desc())
    page_size = 100
    if page is None:
        statement = statement.limit(page_size)
    else:
        page_size = 25
        statement = statement.offset((page - 1) * page_size).limit(page_size + 1)
    with _sessions() as session:
        rows = [(event, ticket_id) for event, ticket_id in session.execute(statement)]
    return rows[:page_size], len(rows) > page_size
