import argparse

from app.ai.graph import build_client_pipeline, decide
from app.ai.schemas import SupportRequest
from scripts.seed_knowledge_base import guitar_shop_setup


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the support graph without sending email.")
    parser.add_argument("message", nargs="?", help="Current customer email text")
    parser.add_argument("--subject", default="")
    parser.add_argument("--history", default="")
    parser.add_argument("--attachments", action="store_true")
    parser.add_argument("--graph", action="store_true", help="Print the compiled Mermaid graph.")
    args = parser.parse_args()
    if args.graph:
        print(build_client_pipeline(guitar_shop_setup()).get_graph().draw_mermaid())
        return
    if args.message is None:
        parser.error("provide a message or use --graph")
    decision = decide(SupportRequest(
        latest_message=args.message, subject=args.subject,
        history=args.history, has_attachments=args.attachments,
    ))
    print(decision.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
