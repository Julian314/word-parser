"""Tests for the .docx writer (pure Python; python-docx, no MS Word needed)."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docx import Document  # noqa: E402

from docx_writer import DraftedDocxWriter, write_drafted_docx  # noqa: E402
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
        heading_formatting=Formatting(style_name="Heading 2", font_name="Calibri", font_size_pt=12.0, bold=True),
    )
    scope = DocumentNode(
        depth=1,
        list_string="1",
        heading_text="Scope of the Agreement",
        heading_formatting=Formatting(style_name="Heading 1", font_name="Calibri", font_size_pt=14.0, bold=True),
        content=[ParagraphBlock(text="Body.", formatting=Formatting(font_name="Calibri", font_size_pt=11.0))],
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


def _write(drafts) -> Document:
    directory = Path(tempfile.mkdtemp())
    out = directory / "drafted.docx"
    DraftedDocxWriter(template=_gc_template()).write(drafts, out)
    assert out.exists()
    return Document(str(out))


def test_headings_and_body_are_written_with_styles():
    document = _write([_drafted()])
    by_text = {p.text: p for p in document.paragraphs if p.text}

    # Article and sub-article lines become Word headings at the right depth.
    assert by_text["3. Policy Terms"].style.name == "Heading 1"
    assert by_text["3.1. Duration"].style.name == "Heading 2"
    # Clause text and the {term sheet wording} line are body paragraphs.
    assert by_text["The following policy terms apply."].style.name == "Normal"
    assert "{Policy term: 10 to 30 years.}" in by_text


def test_heading_formatting_is_taken_from_the_template():
    document = _write([_drafted()])
    article = next(p for p in document.paragraphs if p.text == "3. Policy Terms")
    run = article.runs[0]
    assert run.font.name == "Calibri"
    assert run.font.size.pt == 14.0  # depth-1 heading size from the template
    assert run.font.bold is True


def test_template_heading_style_name_is_used_with_fallback():
    # depth-1 uses a real built-in style; depth-2 uses a style absent from a
    # fresh document, which must fall back to the built-in heading level.
    sub = DocumentNode(
        depth=2,
        list_string="1.1",
        heading_text="Sub",
        heading_formatting=Formatting(style_name="Nonexistent GC Style", font_name="Arial"),
    )
    top = DocumentNode(
        depth=1,
        list_string="1",
        heading_text="Top",
        heading_formatting=Formatting(style_name="Heading 4", font_name="Arial"),
        children=[sub],
    )
    template = ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="c0ffee",
        ),
        root_nodes=[top],
    )

    directory = Path(tempfile.mkdtemp())
    out = directory / "styled.docx"
    DraftedDocxWriter(template=template).write([_drafted()], out)
    by_text = {p.text: p for p in Document(str(out)).paragraphs if p.text}

    assert by_text["3. Policy Terms"].style.name == "Heading 4"  # template style name
    assert by_text["3.1. Duration"].style.name == "Heading 2"  # fallback (style absent)


def test_skipped_article_keeps_a_traceable_placeholder():
    document = _write([_skipped()])
    texts = [p.text for p in document.paragraphs if p.text]
    assert any("6.3" in t for t in texts)
    assert any("No draft produced" in t and "not found" in t for t in texts)


def test_write_drafted_docx_from_result():
    result = TwoPassResult(
        vote=MajorityVoteResult(threshold=2, total_runs=3),
        drafts=[_drafted(), _skipped()],
    )
    directory = Path(tempfile.mkdtemp())
    out = directory / "result.docx"
    returned = write_drafted_docx(result, out, template=_gc_template())

    assert returned == str(out)
    document = Document(str(out))
    texts = [p.text for p in document.paragraphs if p.text]
    assert "Special Conditions" in texts  # title
    assert "3. Policy Terms" in texts
    assert any("No draft produced" in t for t in texts)


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
