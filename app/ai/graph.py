from collections.abc import Callable
from functools import cache
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai.knowledge import KnowledgeEntry, retrieve
from app.ai.openai_models import ModelResponseError, OpenAIModels
from app.ai.rules import SIGN_OFF, acknowledgement, valid_reply
from app.ai.schemas import Classification, Decision, ReplyDraft, SupportRequest

MAX_LATEST_MESSAGE_CHARS = 8_000
MAX_SUBJECT_CHARS = 500
MAX_HISTORY_CHARS = 12_000


class SupportState(TypedDict):
    request: SupportRequest
    classification: NotRequired[Classification]
    entries: NotRequired[list[KnowledgeEntry]]
    draft: NotRequired[ReplyDraft]
    escalation_reason: NotRequired[str]
    decision: NotRequired[Decision]


def build_graph(
    classify: Callable[[SupportRequest], Classification],
    draft: Callable[[SupportRequest, Classification, list[KnowledgeEntry]], ReplyDraft],
    get_section: Callable[[str], list[dict[str, str]]],
):
    def classify_email(state: SupportState) -> dict:
        request = state["request"]
        if not request.latest_message.strip():
            return {"escalation_reason": "empty-message"}
        if (
            len(request.latest_message) > MAX_LATEST_MESSAGE_CHARS
            or len(request.subject) > MAX_SUBJECT_CHARS
        ):
            return {"escalation_reason": "oversized-message"}

        try:
            classification = classify(request)
        except ModelResponseError:
            return {"escalation_reason": "classifier-unavailable"}

        updates = {"classification": classification}
        if request.has_attachments:
            updates["escalation_reason"] = "attachments"
        elif classification.escalation_rule:
            updates["escalation_reason"] = classification.escalation_rule
        elif classification.section == "other":
            updates["escalation_reason"] = "out-of-scope"
        return updates

    def retrieve_knowledge(state: SupportState) -> dict:
        entries = retrieve(state["classification"], get_section)
        if not entries:
            return {"escalation_reason": "knowledge-unavailable"}
        return {"entries": entries}

    def draft_reply(state: SupportState) -> dict:
        try:
            return {"draft": draft(state["request"], state["classification"], state["entries"])}
        except ModelResponseError:
            return {"escalation_reason": "drafter-unavailable"}

    def after_classify(state: SupportState) -> Literal["retrieve", "decide"]:
        return "decide" if "escalation_reason" in state else "retrieve"

    def after_retrieve(state: SupportState) -> Literal["draft", "decide"]:
        return "decide" if "escalation_reason" in state else "draft"

    builder = StateGraph(SupportState)
    builder.add_node("classify", classify_email)
    builder.add_node("retrieve", retrieve_knowledge)
    builder.add_node("draft", draft_reply)
    builder.add_node("decide", lambda state: {"decision": decide_reply(state)})
    builder.add_edge(START, "classify")
    builder.add_conditional_edges("classify", after_classify)
    builder.add_conditional_edges("retrieve", after_retrieve)
    builder.add_edge("draft", "decide")
    builder.add_edge("decide", END)
    return builder.compile()


def decide_reply(state: SupportState) -> Decision:
    classification = state.get("classification")
    section = classification.section if classification else "other"
    language = classification.language if classification else "en"

    def escalate(reason: str) -> Decision:
        return Decision(
            action="escalate", section=section, reply=acknowledgement(language),
            reason=reason,
        )

    if reason := state.get("escalation_reason"):
        return escalate(reason)

    draft = state["draft"]
    if draft.action == "escalate":
        return escalate("draft-escalation")
    if draft.promises_an_action:
        return escalate("draft-promises-action")
    reply = draft.reply.strip()
    if not valid_reply(reply, language) or "://" in reply or "www." in reply.lower():
        return escalate("invalid-draft")
    body = reply.removesuffix(SIGN_OFF).rstrip()
    if draft.action == "clarify":
        question_marks = "?？؟"
        if draft.evidence_ids or body[-1] not in question_marks or sum(
            body.count(mark) for mark in question_marks
        ) != 1:
            return escalate("invalid-clarification")
        return Decision(action="reply", section=section, reply=reply, reason="clarification")
    if not draft.enough_information:
        return escalate("insufficient-knowledge")

    evidence = {entry.evidence_id: entry.source for entry in state["entries"] if entry.source}
    cited_ids = sorted(set(draft.evidence_ids))
    if not cited_ids or not set(cited_ids) <= evidence.keys():
        return escalate("invalid-evidence")
    links = "\n".join(dict.fromkeys(evidence[evidence_id] for evidence_id in cited_ids))
    reply = f"{body}\n\n{links}\n\n{SIGN_OFF}"
    if not valid_reply(reply, language):
        return escalate("invalid-draft")
    return Decision(
        action="reply", section=section, reply=reply, reason="grounded-reply",
        evidence_ids=cited_ids,
    )


@cache
def get_models() -> OpenAIModels:
    from app.config import settings

    return OpenAIModels(settings.classifier_model, settings.agent_model)


@cache
def get_pipeline():
    def get_section(section: str) -> list[dict[str, str]]:
        from app import db

        return db.get_section(section)

    return build_graph(
        lambda request: get_models().classify(request),
        lambda request, classification, entries: get_models().draft(request, classification, entries),
        get_section,
    )


def decide(request: SupportRequest) -> Decision:
    bounded = request.model_copy(update={"history": request.history[-MAX_HISTORY_CHARS:]})
    return get_pipeline().invoke({"request": bounded})["decision"]
