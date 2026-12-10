from dataclasses import dataclass

from pydantic_evals import Dataset
from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from app.ai.graph import decide
from app.ai.schemas import SupportRequest
from evals.golden_emails import GOLDEN_EMAILS, EmailOutcome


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


dataset = Dataset(
    name="golden-emails",
    cases=GOLDEN_EMAILS,
    evaluators=[SectionMatches(), ActionMatches()],
)


def run_pipeline(request: SupportRequest) -> EmailOutcome:
    decision = decide(request)
    return {
        "section": decision.section,
        "action": decision.action,
        "reason": decision.reason,
        "reply": decision.reply,
    }


def main() -> None:
    report = dataset.evaluate_sync(run_pipeline, max_concurrency=4)
    report.print(include_output=True, include_expected_output=True, include_durations=False)


if __name__ == "__main__":
    main()
