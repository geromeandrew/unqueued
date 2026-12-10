from collections.abc import Callable
from functools import cache
from typing import Literal, NotRequired, TypedDict, cast

from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.graph.state import CompiledStateGraph  # pyright: ignore[reportMissingTypeStubs]

from app.ai.knowledge import KnowledgeEntry, KnowledgeError, retrieve
from app.ai.openai_models import ModelResponseError, OpenAIModels
from app.ai.approval import supported_catalog_reply
from app.ai.rules import SIGN_OFF, acknowledgement, valid_reply
from app.ai.schemas import Classification, Decision, ReplyDraft, SupportRequest
from app.client_setup import ClientSetup
from app.handoff import customer_message_handoff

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


class StateUpdate(TypedDict, total=False):
    classification: Classification
    entries: list[KnowledgeEntry]
    draft: ReplyDraft
    escalation_reason: str
    decision: Decision


def build_graph(
    classify: Callable[[SupportRequest], Classification],
    draft: Callable[[SupportRequest, Classification, list[KnowledgeEntry]], ReplyDraft],
    get_section: Callable[[str], list[dict[str, str]]],
    *,
    get_sections: Callable[[tuple[str, ...]], dict[str, list[dict[str, str]]]] | None = None,
    review: Callable[[SupportRequest, str, list[KnowledgeEntry]], bool] | None = None,
    setup: ClientSetup | None = None,
):
    def classify_email(state: SupportState) -> StateUpdate:
        request = state["request"]
        if reason := customer_message_handoff(request.has_attachments):
            return {"escalation_reason": reason}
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

        updates: StateUpdate = {"classification": classification}
        if classification.escalation_rule:
            updates["escalation_reason"] = classification.escalation_rule
        elif classification.section == "other" or (
            setup is not None and classification.section not in setup.topics
        ):
            updates["escalation_reason"] = "out-of-scope"
        return updates

    def retrieve_knowledge(state: SupportState) -> StateUpdate:
        classification = state.get("classification")
        if classification is None:
            raise ValueError("Classification is required before knowledge retrieval")
        try:
            entries = retrieve(classification, get_section, get_sections=get_sections, setup=setup)
        except KnowledgeError as error:
            return {"escalation_reason": str(error)}
        return {"entries": entries}

    def draft_reply(state: SupportState) -> StateUpdate:
        classification = state.get("classification")
        entries = state.get("entries")
        if classification is None or entries is None:
            raise ValueError("Classification and knowledge are required before drafting")
        try:
            return {"draft": draft(state["request"], classification, entries)}
        except ModelResponseError:
            return {"escalation_reason": "drafter-unavailable"}

    def after_classify(state: SupportState) -> Literal["retrieve", "decide"]:
        return "decide" if "escalation_reason" in state else "retrieve"

    def after_retrieve(state: SupportState) -> Literal["draft", "decide"]:
        return "decide" if "escalation_reason" in state else "draft"

    def make_decision(state: SupportState) -> StateUpdate:
        decision = decide_reply(state, review=review, setup=setup)
        if setup is not None:
            decision = decision.model_copy(update={"sender_name": setup.sender_name})
        return {"decision": decision}

    builder = StateGraph(SupportState)
    _ = builder.add_node("classify", classify_email)  # pyright: ignore[reportUnknownMemberType]
    _ = builder.add_node("retrieve", retrieve_knowledge)  # pyright: ignore[reportUnknownMemberType]
    _ = builder.add_node("draft", draft_reply)  # pyright: ignore[reportUnknownMemberType]
    _ = builder.add_node("decide", make_decision)  # pyright: ignore[reportUnknownMemberType]
    _ = builder.add_edge(START, "classify")
    _ = builder.add_conditional_edges("classify", after_classify)
    _ = builder.add_conditional_edges("retrieve", after_retrieve)
    _ = builder.add_edge("draft", "decide")
    _ = builder.add_edge("decide", END)
    return builder.compile()  # pyright: ignore[reportUnknownMemberType]


def decide_reply(
    state: SupportState,
    *,
    review: Callable[[SupportRequest, str, list[KnowledgeEntry]], bool] | None = None,
    setup: ClientSetup | None = None,
) -> Decision:
    classification = state.get("classification")
    section = classification.section if classification else "other"
    language = classification.language if classification else "en"
    sign_off = setup.sign_off if setup is not None else SIGN_OFF

    def escalate(reason: str) -> Decision:
        return Decision(
            action="escalate", section=section,
            reply=acknowledgement(language, setup.acknowledgements if setup else None, sign_off),
            reason=reason,
        )

    if reason := state.get("escalation_reason"):
        return escalate(reason)

    draft = state.get("draft")
    if draft is None or classification is None:
        raise ValueError("Classification and draft are required for a reply decision")
    if draft.action == "escalate":
        return escalate("draft-escalation")
    if draft.promises_an_action:
        return escalate("draft-promises-action")
    body = draft.reply.strip()
    # Older drafts and cached prompts may still include a sign-off.
    rest, _, last_line = body.rpartition("\n")
    sign_offs = {sign_off}
    if setup is None or setup.guitar_catalog_compatibility:
        sign_offs.update({SIGN_OFF, "Unqueued Guitar Shop support"})
    if last_line.strip().removesuffix(".") in sign_offs:
        body = rest.rstrip()
    reply = f"{body}\n\n{sign_off}"
    if not valid_reply(reply, language, sign_off) or "://" in body or "www." in body.lower():
        return escalate("invalid-draft")
    if draft.action == "clarify":
        question_marks = "?？؟"
        if draft.evidence_ids or not body or body[-1] not in question_marks or sum(
            body.count(mark) for mark in question_marks
        ) != 1:
            return escalate("invalid-clarification")
        return Decision(action="reply", section=section, reply=reply, reason="clarification")
    if not draft.enough_information:
        return escalate("insufficient-knowledge")

    entries = state.get("entries")
    if entries is None:
        raise ValueError("Knowledge is required for a factual reply")
    evidence = {entry.evidence_id: entry.source for entry in entries if entry.source}
    cited_ids = sorted(set(draft.evidence_ids))
    if not cited_ids or not set(cited_ids) <= evidence.keys():
        return escalate("invalid-evidence")
    if (setup is None or setup.guitar_catalog_compatibility) and not supported_catalog_reply(
        body, classification.model_codes, entries, cited_ids
    ):
        return escalate("unsupported-catalog-claim")
    if review is not None:
        cited_entries = [entry for entry in entries if entry.evidence_id in cited_ids]
        try:
            supported = review(state["request"], body, cited_entries)
        except ModelResponseError:
            return escalate("reviewer-unavailable")
        if not supported:
            return escalate("unsupported-reply")
    links = "\n".join(dict.fromkeys(evidence[evidence_id] for evidence_id in cited_ids))
    reply = f"{body}\n\n{links}\n\n{sign_off}"
    if not valid_reply(reply, language, sign_off):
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

    def get_sections(sections: tuple[str, ...]) -> dict[str, list[dict[str, str]]]:
        from app import db

        return db.get_sections(sections)

    return build_graph(
        lambda request: get_models().classify(request),
        lambda request, classification, entries: get_models().draft(request, classification, entries),
        get_section,
        get_sections=get_sections,
        review=lambda request, body, entries: get_models().review(request, body, entries),
    )


def build_client_pipeline(setup: ClientSetup):
    return build_graph(
        lambda request: get_models().classify(request, setup=setup),
        lambda request, classification, entries: get_models().draft(
            request, classification, entries, setup=setup,
        ),
        lambda _: [],
        review=lambda request, body, entries: get_models().review(
            request, body, entries, setup=setup,
        ),
        setup=setup,
    )


def decide(
    request: SupportRequest,
    *,
    pipeline: CompiledStateGraph[SupportState, None, SupportState, SupportState] | None = None,
) -> Decision:
    bounded = request.model_copy(update={"history": request.history[-MAX_HISTORY_CHARS:]})
    if pipeline is None:
        from app import db

        setup = db.get_client_setup()
        if setup is None:
            raise RuntimeError("Publish a Client setup before processing support email")
        pipeline = build_client_pipeline(setup)
    result = pipeline.invoke({"request": bounded})  # pyright: ignore[reportUnknownMemberType]
    return cast(Decision, result["decision"])
