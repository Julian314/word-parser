"""Runnable demo of the two-pass LLM drafting workflow (no network needed).

A deterministic in-process :class:`FunctionLLMClient` stands in for a real
provider, so this shows the full run flow - Pass 1 self-consistent selection,
then Pass 2 clause drafting - end to end.

Run with::

    python -m special_conditions.llm_demo
"""

from __future__ import annotations

import logging

from models import (
    DocumentMetadata,
    DocumentNode,
    DocumentType,
    Formatting,
    ParagraphBlock,
    ParsedDocument,
    ShapeBlock,
)

from .llm import FunctionLLMClient
from .workflow import TreatyDraftingWorkflow

MOCK_TERM_SHEET = """
Product: Term Life Reinsurance 2026
Covered business: individual term life policies issued by the cedent.
Policy term: 10 to 30 years, renewable.
Quota Share: 50%
Currency: EUR
"""


def _para(text: str) -> ParagraphBlock:
    return ParagraphBlock(text=text, formatting=Formatting())


def _general_conditions() -> ParsedDocument:
    business = DocumentNode(
        depth=1,
        list_string="2.1",
        heading_text="Business Covered",
        content=[_para("The Reinsurer covers the business defined in the Schedule.")],
    )
    duration = DocumentNode(
        depth=2,
        list_string="3.1",
        heading_text="Duration",
        content=[_para("The duration of each policy is as stated in the Schedule.")],
    )
    policy = DocumentNode(
        depth=1,
        list_string="3",
        heading_text="Policy Terms",
        content=[_para("The following policy terms apply.")],
        children=[duration],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="demo-gc",
        ),
        root_nodes=[business, policy],
    )


def _special_conditions() -> ParsedDocument:
    business = DocumentNode(
        depth=2,
        list_string="1.1",
        heading_text="Business Covered",
        content=[
            _para("(Article 2.1 General Conditions)"),
            ShapeBlock(name="Text Box 1", text="Insert the covered business from the Term Sheet."),
        ],
    )
    scope = DocumentNode(
        depth=1, list_string="1", heading_text="Scope of the Agreement", children=[business]
    )
    policy = DocumentNode(
        depth=1,
        list_string="2",
        heading_text="Policy",
        content=[_para("(Article 3 General Conditions)")],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename="sc.docx",
            content_sha256="demo-sc",
        ),
        root_nodes=[scope, policy],
    )


def _mock_client() -> FunctionLLMClient:
    """Deterministic stand-in: selects the supported articles, then drafts them."""

    def _complete(messages, config):
        joined = "\n".join(message.content for message in messages)
        if "Select which General Conditions" in joined:
            return (
                '{"selected_articles": ["2.1", "3"], '
                '"rationale_by_article": {'
                '"2.1": "Term Sheet defines the covered business.", '
                '"3": "Term Sheet specifies the policy term."}}'
            )
        if "2.1 Business Covered" in joined:
            return (
                "2.1. Business Covered\n\n"
                "The Reinsurer shall cover the individual term life business "
                "written by the Cedent.\n"
                "{Covered business: individual term life policies issued by the cedent.}"
            )
        return (
            "3. Policy Terms\n\n"
            "3.1. Duration\n"
            "Each policy shall have a term of between ten (10) and thirty (30) years.\n"
            "{Policy term: 10 to 30 years, renewable.}"
        )

    return FunctionLLMClient(_complete)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    workflow = TreatyDraftingWorkflow(_mock_client(), runs=3, threshold=2)
    result = workflow.run(_general_conditions(), _special_conditions(), MOCK_TERM_SHEET)

    print("\n========== PASS 1: ARTICLE SELECTION (MAJORITY VOTE) ==========\n")
    print(f"Selected articles : {result.vote.selected_articles}")
    print(f"Vote counts       : {result.vote.vote_counts}")
    print(f"Valid runs        : {result.vote.valid_runs}/{result.vote.total_runs}")

    print("\n========== PASS 2: DRAFTED SPECIAL CONDITIONS ==========")
    for draft in result.drafts:
        print(f"\n--- Article {draft.article} ---")
        if draft.skipped:
            print(f"(skipped: {draft.error})")
        else:
            print(draft.clause_text)

    print("\n========== AUDIT JSON (truncated) ==========\n")
    print(result.model_dump_json(indent=2)[:800] + "\n...")


if __name__ == "__main__":
    main()
