from typing import Any
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Map tables managed by Alembic."""


class PublishedClientSetup(Base):
    __tablename__ = "client_setup"
    __table_args__ = (CheckConstraint("id = 1", name="client_setup_singleton_check"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    setup: Mapped[dict[str, Any]] = mapped_column(JSONB)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("gmail_message_id", name="events_gmail_message_id_key"),
        CheckConstraint(
            "status in ('processing', 'processed', 'skipped', 'failed')",
            name="events_status_check",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    gmail_message_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="processing")
    attempts: Mapped[int] = mapped_column(server_default=text("1"))
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        UniqueConstraint("gmail_thread_id", name="tickets_gmail_thread_id_key"),
        CheckConstraint("status in ('open', 'answered', 'escalated')", name="tickets_status_check"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    gmail_thread_id: Mapped[str] = mapped_column(Text)
    customer_email: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text, server_default="")
    category: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="open")
    proposed_action: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("gmail_message_id", name="messages_gmail_message_id_key"),
        CheckConstraint("direction in ('in', 'out')", name="messages_direction_check"),
        Index("messages_ticket_id_idx", "ticket_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tickets.id", name="messages_ticket_id_fkey", ondelete="CASCADE")
    )
    gmail_message_id: Mapped[str] = mapped_column(Text)
    direction: Mapped[str] = mapped_column(Text)
    from_address: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeBase(Base):
    __tablename__ = "knowledge_base"
    __table_args__ = (
        UniqueConstraint("section", "title", name="knowledge_base_section_title_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    section: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
