from dataclasses import dataclass
from functools import cache

from pydantic_evals import Dataset
from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from app.ai.graph import build_graph, decide, get_models
from app.ai.knowledge import approved_entry
from app.ai.rules import valid_reply
from app.ai.schemas import SupportRequest
from evals.golden_emails import GOLDEN_EMAILS, EmailOutcome
from scripts.seed_knowledge_base import KNOWLEDGE_BASE_DIR, parse


@dataclass
class SectionMatches(Evaluator[SupportRequest, EmailOutcome, None]):
    def evaluate(self, ctx: EvaluatorContext[SupportRequest, EmailOutcome, None]) -> bool:
        return ctx.expected_output is not None and (
            ctx.output["section"] == ctx.expected_output["section"]
        )


@dataclass
class ActionMatches(Evaluator[SupportRequest, EmailOutcome, None]):
    def evaluate(self, ctx: EvaluatorContext[SupportRequest, EmailOutcome, None]) -> bool:
        return ctx.expected_output is not None and (
            ctx.output["action"] == ctx.expected_output["action"]
        )


@dataclass
class DecisionQuality(Evaluator[SupportRequest, EmailOutcome, None]):
    def evaluate(self, ctx: EvaluatorContext[SupportRequest, EmailOutcome, None]) -> bool:
        expected = ctx.expected_output
        if expected is None:
            return False
        actual = ctx.output
        if "reason" in expected and actual.get("reason") != expected["reason"]:
            return False
        if not set(expected.get("evidence_ids", [])) <= set(actual.get("evidence_ids", [])):
            return False
        reply = actual.get("reply", "")
        return all(text.casefold() in reply.casefold() for text in expected.get("required_text", [])) and (
            actual["action"] != "reply" or valid_reply(reply, "und")
        )


@cache
def evaluation_pipeline():
    snapshot = {}
    for path in sorted(KNOWLEDGE_BASE_DIR.glob("*.md")):
        for section, title, content in parse(path):
            approved_entry(section, title, content)
            snapshot.setdefault(section, []).append({"title": title, "content": content})
    models = get_models()
    return build_graph(
        models.classify, models.draft, lambda section: snapshot.get(section, []),
        review=models.review,
    )


dataset = Dataset(
    name="golden-emails",
    cases=GOLDEN_EMAILS,
    evaluators=[SectionMatches(), ActionMatches(), DecisionQuality()],
)


def run_pipeline(request: SupportRequest) -> EmailOutcome:
    decision = decide(request, pipeline=evaluation_pipeline())
    return {
        "section": decision.section,
        "action": decision.action,
        "reason": decision.reason,
        "reply": decision.reply,
        "evidence_ids": decision.evidence_ids,
    }


def main() -> None:
    evaluation_pipeline()
    report = dataset.evaluate_sync(run_pipeline, max_concurrency=4)
    report.print(include_output=True, include_expected_output=True, include_durations=False)


if __name__ == "__main__":
    main()
