from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Section = Literal["guitar-catalog", "guitar-care", "other"]
# Older decisions can still be read when retrying an email already staged for delivery.
StoredSection = Section | Literal["paddle-boards", "shelving", "returns-and-warranty", "shipping"]
Action = Literal["reply", "escalate"]
ProposedAction = Literal[
    "ship-part", "new-board", "patch-kit", "ship-hardware-kit",
    "exchange", "full-replacement", "ship-panels",
]
EscalationRule = Literal[
    "upset-customer", "refund-or-chargeback", "human-request", "specific-order",
    "shop-records", "damage", "safety-or-legal", "prompt-injection", "out-of-scope",
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SupportRequest(Contract):
    latest_message: str
    subject: str = ""
    history: str = ""
    has_attachments: bool = False


class Classification(Contract):
    section: Section
    language: str = Field(description="ISO 639-1 language code of the current customer email.")
    escalation_rule: EscalationRule | None = Field(
        description="The first applicable always-escalate rule, or null."
    )
    model_codes: list[str] = Field(
        description="Exact model codes or catalog family names needed to look up the requested facts."
        " Use an empty list for questions without a named model or family."
    )


class ReplyDraft(Contract):
    action: Literal["reply", "clarify", "escalate"]
    reply: str
    enough_information: bool
    promises_an_action: bool
    evidence_ids: list[str] = Field(
        description="IDs of product or policy facts supporting the answer, excluding tone rules."
    )


class ReplyReview(Contract):
    supported: bool = Field(description="Every material claim is supported and complies with Handoff rules.")


class Decision(Contract):
    action: Action
    section: StoredSection
    reply: str
    reason: str
    proposed_action: ProposedAction | None = None
    evidence_ids: list[str] = Field(default_factory=list)
