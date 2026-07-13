"""End-to-end tests for the GC-centric drafting pipeline (pure, no Word needed)."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import (  # noqa: E402
    DocumentMetadata,
    DocumentNode,
    DocumentType,
    Formatting,
    ParagraphBlock,
    ParsedDocument,
    ShapeBlock,
)
from special_conditions.drafting import (  # noqa: E402
    GeneralConditionsIndex,
    TreatyDraftingPipeline,
    normalize_article,
)


def _para(text: str) -> ParagraphBlock:
    return ParagraphBlock(text=text, formatting=Formatting())


def _gc_document() -> ParsedDocument:
    art_21 = DocumentNode(
        depth=1,
        list_string="2.1",
        heading_text="Business Covered",
        content=[_para("The reinsurer covers the business defined in the schedule.")],
    )
    duration = DocumentNode(
        depth=2,
        list_string="3.1",
        heading_text="Duration",
        content=[_para("The duration is as stated in the schedule.")],
    )
    art_3 = DocumentNode(
        depth=1,
        list_string="3",
        heading_text="Policy Terms",
        content=[_para("Policy terms apply as follows.")],
        children=[duration],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="a1",
        ),
        root_nodes=[art_21, art_3],
    )


def _sc_document() -> ParsedDocument:
    business = DocumentNode(
        depth=2,
        list_string="1.1",
        heading_text="Business Covered",
        content=[
            _para("(Article 2.1 General Conditions)"),
            ShapeBlock(name="Text Box 1", text="Insert covered business from the term sheet."),
        ],
    )
    scope = DocumentNode(
        depth=1, list_string="1", heading_text="Scope of the Agreement", children=[business]
    )
    policy = DocumentNode(
        depth=1,
        list_string="2",
        heading_text="Policy",
        content=[_para("(Articles 3, 6.3 General Conditions)")],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename="sc.docx",
            content_sha256="b2",
        ),
        root_nodes=[scope, policy],
    )


TERM_SHEET = "Product: Term Life 2026\nQuota Share: 50%\nCurrency: EUR"


def test_normalize_article():
    assert normalize_article("2.1.") == "2.1"
    assert normalize_article("Article 3") == "3"
    assert normalize_article("6.3") == "6.3"


def test_gc_index_resolves_article_with_subclauses():
    index = GeneralConditionsIndex(_gc_document())
    art3 = index.resolve("3")
    assert art3.found is True
    assert art3.title == "Policy Terms"
    assert "Policy terms apply" in art3.text
    # Sub-clause 3.1 is included in the article body.
    assert "Duration" in art3.text and "duration is as stated" in art3.text

    missing = index.resolve("6.3")
    assert missing.found is False
    assert missing.text == ""


def test_pipeline_builds_gc_centric_jobs():
    payload = TreatyDraftingPipeline().build_payload(_gc_document(), _sc_document(), TERM_SHEET)

    articles = [job.general_condition.article for job in payload.jobs]
    assert articles == ["2.1", "3", "6.3"]

    job_21 = payload.jobs[0]
    assert job_21.general_condition.found is True
    assert "reinsurer covers" in job_21.general_condition.text
    assert [m.special_condition_ref for m in job_21.related_special_conditions] == ["1.1"]

    # SC 2 references both 3 and 6.3, so it appears under each of those GC jobs.
    job_3 = payload.jobs[1]
    job_63 = payload.jobs[2]
    assert [m.special_condition_ref for m in job_3.related_special_conditions] == ["2"]
    assert [m.special_condition_ref for m in job_63.related_special_conditions] == ["2"]
    assert job_63.general_condition.found is False


def test_rendered_prompt_has_all_three_inputs():
    pipeline = TreatyDraftingPipeline()
    payload = pipeline.build_payload(_gc_document(), _sc_document(), TERM_SHEET)
    prompts = dict(pipeline.prompt_generator.render_payload(payload))

    prompt_21 = prompts["2.1"]
    assert "GENERAL CONDITIONS ARTICLE 2.1" in prompt_21
    assert "The reinsurer covers" in prompt_21  # GC article text
    assert "[shape] Insert covered business from the term sheet." in prompt_21  # SC instruction
    assert "Quota Share: 50%" in prompt_21  # Term Sheet

    assert "[Article not found in the General Conditions template]" in prompts["6.3"]


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
