import json
from typing import Any
import unittest
from functools import partial
from unittest.mock import Mock, patch

from pydantic import SecretStr

import httpx
from langchain_openai import ChatOpenAI

from app.ai.graph import build_graph, decide
from app.ai.openai_models import ModelResponseError, OpenAIModels
from app.ai.rules import SIGN_OFF
from app.ai.schemas import Classification, ReplyDraft, SupportRequest
from scripts.seed_knowledge_base import KNOWLEDGE_BASE_DIR, parse

AZES31 = "https://www.ibanez.com/asia/products/detail/azes31_1p_01.html"
AZES40 = "https://www.ibanez.com/asia/products/detail/azes40_1p_01.html"


def lookup(section):
    return [
        {"title": title, "content": content}
        for _, title, content in parse(KNOWLEDGE_BASE_DIR / f"{section}.md")
    ]


class ReplyWorkflowTests(unittest.TestCase):
    classify: Mock  # pyright: ignore[reportUninitializedInstanceVariable]
    get_section: Mock  # pyright: ignore[reportUninitializedInstanceVariable]
    draft: Mock  # pyright: ignore[reportUninitializedInstanceVariable]
    graph: Any  # pyright: ignore[reportUninitializedInstanceVariable]

    def setUp(self):
        self.classify = Mock(return_value=Classification(
            section="guitar-catalog", language="en", escalation_rule=None,
            model_codes=["AZES31", "AZES40"],
        ))
        self.get_section = Mock(side_effect=lookup)
        self.draft = Mock(return_value=ReplyDraft(
            action="reply",
            reply=f"The AZES31 has a fixed bridge. The AZES40 has a tremolo.\n\n{SIGN_OFF}",
            enough_information=True, promises_an_action=False,
            evidence_ids=["guitar-catalog/AZES31", "guitar-catalog/AZES40"],
        ))
        self.graph = build_graph(self.classify, self.draft, self.get_section)

    def run_graph(self, latest_message="Compare the AZES31 and AZES40 bridges.", **request_updates):
        request = SupportRequest(latest_message=latest_message, **request_updates)
        return decide(request, pipeline=self.graph)

    def test_grounded_reply_retrieves_topic_and_both_policies(self):
        result = self.run_graph()
        self.assertEqual(result.action, "reply")
        self.assertEqual(result.evidence_ids, ["guitar-catalog/AZES31", "guitar-catalog/AZES40"])
        self.assertIn(AZES31, result.reply)
        self.assertIn(AZES40, result.reply)
        self.assertTrue(result.reply.endswith(SIGN_OFF))
        self.assertEqual(
            [call.args[0] for call in self.get_section.call_args_list],
            ["brand-and-tone", "escalation-rules", "guitar-catalog"],
        )
        catalog = [e for e in self.draft.call_args.args[2] if e.section == "guitar-catalog"]
        self.assertEqual([e.evidence_id for e in catalog], result.evidence_ids)
        self.assertIn("Bridge: F106", catalog[0].content)
        self.assertIn("Bridge: T106", catalog[1].content)

    def test_broad_question_can_retrieve_the_agreed_catalog(self):
        self.classify.return_value = self.classify.return_value.model_copy(update={"model_codes": []})
        self.assertEqual(self.run_graph().reason, "grounded-reply")
        catalog = [entry for entry in self.draft.call_args.args[2] if entry.section == "guitar-catalog"]
        self.assertEqual(len(catalog), 73)
        families = {entry.content.split(" | ")[0] for entry in catalog}
        self.assertEqual(families, {"Family: " + family for family in ("AZ", "AZES", "AZS", "Artcore", "Q", "S")})

    def test_comparison_can_cite_models_across_families(self):
        self.classify.return_value = self.classify.return_value.model_copy(update={
            "model_codes": ["AZES40L", "Q54"],
        })
        self.draft.return_value = ReplyDraft(
            action="reply", reply=f"The AZES40L is left-handed. The Q54 is headless.\n\n{SIGN_OFF}",
            enough_information=True, promises_an_action=False,
            evidence_ids=["guitar-catalog/AZES40L", "guitar-catalog/Q54"],
        )
        result = self.run_graph("How do the AZES40L and Q54 differ?")
        self.assertEqual(result.action, "reply")
        self.assertIn("/detail/azes40l_", result.reply)
        self.assertIn("/detail/q54_", result.reply)

    def test_care_can_cite_a_manual_and_specific_model(self):
        self.classify.return_value = Classification(
            section="guitar-care", language="en", escalation_rule=None, model_codes=["AZES40"],
        )
        self.draft.return_value = ReplyDraft(
            action="reply", reply=f"Use the manual for the installed tremolo.\n\n{SIGN_OFF}",
            enough_information=True, promises_an_action=False,
            evidence_ids=["guitar-care/Setup and restringing", "guitar-catalog/AZES40"],
        )
        result = self.run_graph("How do I restring my AZES40?")
        self.assertEqual(result.reason, "grounded-reply")
        self.assertIn("www.ibanez.com/world/support/manual/", result.reply)
        self.assertIn(AZES40, result.reply)

    def test_clarification_can_ask_one_question_without_citing_a_fact(self):
        self.classify.return_value = self.classify.return_value.model_copy(update={"model_codes": []})
        self.draft.return_value = ReplyDraft(
            action="clarify", reply=f"What is the exact model code on your guitar?\n\n{SIGN_OFF}",
            enough_information=False, promises_an_action=False, evidence_ids=[],
        )
        result = self.run_graph("Does my AZ Essentials have a tremolo?")
        self.assertEqual((result.action, result.reason), ("reply", "clarification"))
        self.assertEqual(result.evidence_ids, [])

    def test_attachments_bypass_models_and_use_default_template(self):
        self.classify.return_value = self.classify.return_value.model_copy(update={"language": "es"})
        result = self.run_graph(has_attachments=True)
        self.assertEqual(result.reason, "attachments")
        self.assertTrue(result.reply.startswith("Hi"))
        self.classify.assert_not_called()
        self.get_section.assert_not_called()
        self.draft.assert_not_called()

    def test_policy_and_model_failures_bypass_drafting(self):
        for rule in ("refund-or-chargeback", "specific-order", "shop-records", "damage"):
            self.classify.return_value = self.classify.return_value.model_copy(update={"escalation_rule": rule})
            self.assertEqual(self.run_graph().reason, rule)
        self.classify.side_effect = ModelResponseError
        self.assertEqual(self.run_graph().reason, "classifier-unavailable")
        self.get_section.assert_not_called()
        self.draft.assert_not_called()

    def test_missing_knowledge_escalates_before_drafting(self):
        self.get_section.side_effect = None
        self.get_section.return_value = []
        self.assertEqual(self.run_graph().reason, "knowledge-unavailable")
        self.draft.assert_not_called()

    def test_draft_gates_reject_unsupported_evidence_promises_and_links(self):
        base = self.draft.return_value
        cases = [
            ({"evidence_ids": ["brand-and-tone/Voice"]}, "invalid-evidence"),
            ({"evidence_ids": ["guitar-catalog/Q54"]}, "invalid-evidence"),
            ({"enough_information": False}, "insufficient-knowledge"),
            ({"promises_an_action": True}, "draft-promises-action"),
            ({"reply": f"We will ship a replacement.\n\n{SIGN_OFF}"}, "invalid-draft"),
            ({"reply": f"Go to https://example.test.\n\n{SIGN_OFF}"}, "invalid-draft"),
            ({"action": "clarify", "evidence_ids": [], "reply": f"Which model? What year?\n\n{SIGN_OFF}"},
             "invalid-clarification"),
        ]
        for updates, reason in cases:
            with self.subTest(reason=reason):
                self.draft.return_value = base.model_copy(update=updates)
                self.assertEqual(self.run_graph().reason, reason)

    def test_swapped_bridge_facts_and_missing_comparison_source_are_rejected(self):
        original = self.draft.return_value
        self.draft.return_value = original.model_copy(update={
            "reply": f"The AZES31 has a tremolo. The AZES40 has a fixed bridge.\n\n{SIGN_OFF}",
        })
        self.assertEqual(self.run_graph().reason, "unsupported-catalog-claim")
        self.draft.return_value = original.model_copy(update={
            "evidence_ids": ["guitar-catalog/AZES31"],
        })
        self.assertEqual(self.run_graph().reason, "unsupported-catalog-claim")

    def test_unknown_exact_code_does_not_expand_catalog(self):
        self.classify.return_value = self.classify.return_value.model_copy(update={
            "model_codes": ["AZES31", "AZES999"],
        })
        self.assertEqual(self.run_graph().reason, "unknown-model-code")
        self.draft.assert_not_called()

    def test_az_essentials_alias_can_ask_for_the_specific_model(self):
        self.classify.return_value = Classification(
            section="guitar-catalog", language="en", escalation_rule=None,
            model_codes=["AZ Essentials"],
        )
        self.draft.return_value = ReplyDraft(
            action="clarify", reply="Which AZ Essentials model do you have?",
            enough_information=False, promises_an_action=False, evidence_ids=[],
        )
        result = self.run_graph("Does my AZ Essentials have a tremolo?")
        self.assertEqual((result.action, result.reason), ("reply", "clarification"))

    def test_family_name_is_not_rejected_as_an_unknown_model(self):
        self.classify.return_value = Classification(
            section="guitar-catalog", language="en", escalation_rule=None, model_codes=["AZES"],
        )
        self.draft.return_value = ReplyDraft(
            action="reply", reply="The AZES40L comes in Purist Blue.",
            enough_information=True, promises_an_action=False,
            evidence_ids=["guitar-catalog/AZES40L"],
        )
        result = self.run_graph("What colors are available for Ibanez AZES guitars?")
        self.assertEqual((result.action, result.reason), ("reply", "grounded-reply"))
        self.assertTrue(result.reply.endswith(SIGN_OFF))
        catalog = [e for e in self.draft.call_args.args[2] if e.section == "guitar-catalog"]
        self.assertEqual(
            [e.evidence_id for e in catalog],
            [f"guitar-catalog/{model}" for model in ("AZES31", "AZES40", "AZES40B", "AZES40L")],
        )

    def test_model_review_can_reject_a_draft_with_valid_citations(self):
        review = Mock(return_value=False)
        self.graph = build_graph(self.classify, self.draft, self.get_section, review=review)
        self.assertEqual(self.run_graph().reason, "unsupported-reply")
        self.assertEqual(
            [entry.evidence_id for entry in review.call_args.args[2]],
            ["guitar-catalog/AZES31", "guitar-catalog/AZES40"],
        )
        review.side_effect = ModelResponseError
        self.assertEqual(self.run_graph().reason, "reviewer-unavailable")

    def test_writer_unavailable_escalates(self):
        self.draft.side_effect = ModelResponseError
        self.assertEqual(self.run_graph().reason, "drafter-unavailable")


class OpenAIContractTests(unittest.TestCase):
    def test_native_schema_payload_is_strict_and_parses_into_pydantic(self):
        captured = []

        def respond(request):
            captured.append(json.loads(request.content))
            classification = {
                "section": "guitar-catalog", "language": "en", "escalation_rule": None,
                "model_codes": ["AZES31"],
            }
            draft = {
                "action": "reply", "reply": f"The AZES31 has a fixed bridge.\n\n{SIGN_OFF}",
                "enough_information": True, "promises_an_action": False,
                "evidence_ids": ["guitar-catalog/AZES31"],
            }
            is_classifier = captured[-1]["model"] == "gpt-4.1-mini"
            return httpx.Response(200, json={
                "id": "chatcmpl-test", "object": "chat.completion", "created": 0,
                "model": captured[-1]["model"],
                "choices": [{
                    "index": 0, "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(classification if is_classifier else draft),
                    },
                }],
            })

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            adapter = partial(ChatOpenAI, api_key=SecretStr("fake-for-local-test"), http_client=client)
            with patch("app.ai.openai_models.ChatOpenAI", adapter):
                models = OpenAIModels("openai:gpt-4.1-mini", "openai:gpt-4.1")
                graph = build_graph(
                    models.classify, models.draft,
                    lookup,
                )
                outcome = graph.invoke({
                    "request": SupportRequest(latest_message="Which bridge does the AZES31 have?")
                })

        self.assertEqual(outcome["decision"].action, "reply")
        for payload in captured:
            self.assertFalse(payload["store"])
            self.assertEqual(payload["response_format"]["type"], "json_schema")
            self.assertTrue(payload["response_format"]["json_schema"]["strict"])
            self.assertEqual([item["role"] for item in payload["messages"]], ["system", "user"])
        self.assertIn("guitar-catalog/AZES31", captured[1]["messages"][0]["content"])
