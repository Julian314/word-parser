"""Tests for the .docx writer's pure logic (no MS Word / COM needed).

The native Word rendering (:class:`docx_writer.TemplateBackedWriter`) drives the
MS Word COM server and can only run on Windows with Word installed, so it is not
exercised here.  These tests cover the platform-independent pieces: how drafted
articles are turned into styled paragraphs and how the template's paragraph
style names are sampled per heading depth.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docx_writer import (  # noqa: E402
    RenderedBlock,
    build_style_map,
    plan_draft,
    write_drafted_docx,
)
from models import (  # noqa: E402
    DocumentMetadata,
    DocumentNode,
    DocumentType,
    Formatting,
    ParagraphBlock,
    ParsedDocument,
)
from special_conditions.models import (  # noqa: E402
    DraftingRequest,
    DraftingResult,
    GeneralConditionArticle,
    MajorityVoteResult,
    TwoPassResult,
)


def _gc_template() -> ParsedDocument:
    sub = DocumentNode(
        depth=2,
        list_string="1.1",
        heading_text="Business Covered",
        heading_formatting=Formatting(
            style_name="Heading 2", font_name="Calibri", font_size_pt=12.0, bold=True
        ),
    )
    scope = DocumentNode(
        depth=1,
        list_string="1",
        heading_text="Scope of the Agreement",
        heading_formatting=Formatting(
            style_name="Heading 1", font_name="Calibri", font_size_pt=14.0, bold=True
        ),
        content=[
            ParagraphBlock(
                text="Body.",
                formatting=Formatting(style_name="Normal", font_name="Calibri", font_size_pt=11.0),
            )
        ],
        children=[sub],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="deadbeef",
        ),
        root_nodes=[scope],
    )


def _drafted() -> DraftingResult:
    return DraftingResult(
        article="3",
        request=DraftingRequest(
            article="3",
            general_condition=GeneralConditionArticle(article="3", title="Policy Terms"),
        ),
        clause_text=(
            "3. Policy Terms\n\n"
            "The following policy terms apply.\n\n"
            "3.1. Duration\n"
            "Each policy shall have a term of ten to thirty years.\n"
            "{Policy term: 10 to 30 years.}"
        ),
    )


def _skipped() -> DraftingResult:
    return DraftingResult(
        article="6.3",
        request=DraftingRequest(
            article="6.3",
            general_condition=GeneralConditionArticle(article="6.3", title="", found=False),
        ),
        skipped=True,
        error="GC article not found in the General Conditions template",
    )


def test_plan_draft_classifies_headings_and_body():
    blocks = plan_draft(_drafted())
    by_text = {b.text: b for b in blocks}

    # Article and sub-article lines become headings at the right depth.
    assert by_text["3. Policy Terms"].role == "heading"
    assert by_text["3. Policy Terms"].depth == 1
    assert by_text["3.1. Duration"].role == "heading"
    assert by_text["3.1. Duration"].depth == 2
    # Clause text and the {term sheet wording} line are body paragraphs.
    assert by_text["The following policy terms apply."].role == "body"
    assert by_text["{Policy term: 10 to 30 years.}"].role == "body"
    # Blank lines are dropped.
    assert all(b.text.strip() for b in blocks)


def test_plan_draft_skipped_article_keeps_traceable_placeholder():
    blocks = plan_draft(_skipped())

    assert blocks[0].role == "heading"
    assert "6.3" in blocks[0].text
    note = blocks[1]
    assert note.role == "body"
    assert note.italic is True
    assert "No draft produced" in note.text and "not found" in note.text


def test_build_style_map_samples_style_names_per_depth():
    heading_styles, body_style = build_style_map(_gc_template())

    assert heading_styles == {1: "Heading 1", 2: "Heading 2"}
    assert body_style == "Normal"


def test_build_style_map_handles_missing_template():
    heading_styles, body_style = build_style_map(None)

    assert heading_styles == {}
    assert body_style is None


def test_write_drafted_docx_requires_template_path():
    result = TwoPassResult(
        vote=MajorityVoteResult(threshold=2, total_runs=3),
        drafts=[_drafted(), _skipped()],
    )
    try:
        write_drafted_docx(result, "out.docx", template=_gc_template())
    except ValueError as exc:
        assert "template_path is required" in str(exc)
    else:  # pragma: no cover - the call must raise without a template path
        raise AssertionError("write_drafted_docx must require a template_path")


def test_rendered_block_defaults_to_non_italic():
    assert RenderedBlock("body", 1, "text").italic is False


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
