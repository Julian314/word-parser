"""Tests for adapters converting parsed DOCX models into SC pipeline input."""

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
    TableBlock,
)
from special_conditions.adapters import (  # noqa: E402
    parsed_document_to_plain_text,
    parsed_document_to_sc_input,
)


def _sample_document() -> ParsedDocument:
    node = DocumentNode(
        depth=1,
        list_string="1.1",
        heading_text="Business Covered",
        heading_formatting=Formatting(),
        content=[
            ParagraphBlock(text="(Article 2.1 General Conditions)", formatting=Formatting()),
            ShapeBlock(name="Text Box 1", text="Use term sheet limits."),
            TableBlock(rows=[["Band", "Rate"], ["A", "1.5"]]),
        ],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename="sc.docx",
            content_sha256="deadbeef",
        ),
        root_nodes=[node],
    )


def test_parsed_document_to_sc_input_preserves_reference_shape_and_table():
    text = parsed_document_to_sc_input(_sample_document())

    assert "1.1 Business Covered" in text
    assert "(Article 2.1 General Conditions)" in text
    assert "[shape] Use term sheet limits." in text
    assert "[text] Band | Rate" in text
    assert "[text] A | 1.5" in text


def test_parsed_document_to_plain_text_is_readable():
    text = parsed_document_to_plain_text(_sample_document())

    assert "1.1 Business Covered" in text
    assert "(Article 2.1 General Conditions)" in text
    assert "[shape] Use term sheet limits." in text
    assert "Band | Rate" in text


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
