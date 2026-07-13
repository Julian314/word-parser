"""Platform-independent tests for the pure hierarchy-building logic.

These tests exercise :class:`HierarchyBuilder` and the model layer with
synthetic ``RawParagraph`` records, so they run anywhere (no Windows/Word/COM
required). Run with: ``python -m pytest`` or ``python tests/test_hierarchy.py``.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extractor import HierarchyBuilder, RawParagraph  # noqa: E402
from models import (  # noqa: E402
    DocumentMetadata,
    DocumentType,
    Formatting,
    ParagraphBlock,
    ParsedDocument,
    ShapeBlock,
    TableBlock,
    TemplateLibrary,
)


def _heading(text, list_string, list_level):
    return RawParagraph(
        text=text,
        list_string=list_string,
        list_level=list_level,
        outline_level=list_level,
        formatting=Formatting(style_name=f"Heading {list_level}"),
    )


def _body(text):
    return RawParagraph(text=text, outline_level=10, formatting=Formatting(style_name="Normal"))


def test_nested_numbering_builds_tree():
    raw = [
        _heading("Definitions", "1.", 1),
        _body("In this treaty the following terms apply."),
        _heading("Cedent", "1.1", 2),
        _heading("Reinsurer", "1.2", 2),
        _heading("Scope", "2.", 1),
    ]
    roots = HierarchyBuilder().build(iter(raw))

    assert [n.list_string for n in roots] == ["1.", "2."]
    definitions = roots[0]
    assert [c.heading_text for c in definitions.children] == ["Cedent", "Reinsurer"]
    assert isinstance(definitions.content[0], ParagraphBlock)
    assert definitions.children[0].depth == 2


def test_pre_heading_content_becomes_intro_node():
    raw = [
        _body("Preamble paragraph before any article."),
        _heading("Article One", "1.", 1),
    ]
    roots = HierarchyBuilder().build(iter(raw))

    assert roots[0].heading_text == "Document Introduction"
    assert isinstance(roots[0].content[0], ParagraphBlock)
    assert roots[1].heading_text == "Article One"


def test_table_is_attached_as_block():
    raw = [
        _heading("Rates", "1.", 1),
        RawParagraph(table=TableBlock(rows=[["Band", "Rate"], ["A", "1.5"]])),
    ]
    roots = HierarchyBuilder().build(iter(raw))

    assert isinstance(roots[0].content[0], TableBlock)
    assert roots[0].content[0].rows[1] == ["A", "1.5"]


def test_shape_is_attached_to_current_section():
    raw = [
        _heading("Cover", "1.", 1),
        RawParagraph(shape=ShapeBlock(name="Text Box 1", text="Insert cover amount here.")),
        _heading("Term", "2.", 1),
        RawParagraph(shape=ShapeBlock(name="Text Box 2", text="State the treaty period.")),
    ]
    roots = HierarchyBuilder().build(iter(raw))

    assert isinstance(roots[0].content[0], ShapeBlock)
    assert roots[0].content[0].text == "Insert cover amount here."
    assert roots[1].content[0].text == "State the treaty period."


def test_heading_style_without_numbering_is_structural():
    raw = [
        RawParagraph(
            text="Governing Law", outline_level=1, formatting=Formatting(style_name="Heading 1")
        ),
        _body("This treaty is governed by the laws of X."),
    ]
    roots = HierarchyBuilder().build(iter(raw))

    assert roots[0].heading_text == "Governing Law"
    assert isinstance(roots[0].content[0], ParagraphBlock)


def test_node_ids_and_json_round_trip():
    raw = [_heading("Definitions", "1.", 1), _heading("Cedent", "1.1", 2)]
    roots = HierarchyBuilder().build(iter(raw))

    parsed = ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="deadbeef",
        ),
        root_nodes=roots,
    )
    parsed.assign_node_ids(prefix=DocumentType.GENERAL_CONDITIONS.value)
    assert parsed.root_nodes[0].node_id == "GC.1"
    assert parsed.root_nodes[0].children[0].node_id == "GC.1.1"

    library = TemplateLibrary(year=2026)
    library.upsert(parsed)
    restored = TemplateLibrary.model_validate_json(library.model_dump_json())
    gc = restored.get(DocumentType.GENERAL_CONDITIONS)
    assert gc is not None
    assert gc.root_nodes[0].children[0].node_id == "GC.1.1"
    assert isinstance(next(gc.iter_nodes()), type(parsed.root_nodes[0]))


def test_export_txt_round_trip_includes_shape_text(tmp_path=None):
    import tempfile
    from pathlib import Path

    import export_txt
    from template_store import TemplateStore

    raw = [
        _heading("Cover", "1.", 1),
        RawParagraph(shape=ShapeBlock(name="Text Box 1", text="Insert cover amount here.")),
    ]
    parsed = ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename="sc.docx",
            content_sha256="cafef00d",
        ),
        root_nodes=HierarchyBuilder().build(iter(raw)),
    )
    parsed.assign_node_ids(prefix=DocumentType.SPECIAL_CONDITIONS.value)

    store = TemplateStore()
    store.library.upsert(parsed)

    directory = Path(tmp_path) if tmp_path else Path(tempfile.mkdtemp())
    json_path = directory / "templates.json"
    txt_path = directory / "preview.txt"
    store.save(str(json_path))

    export_txt.main(["--in", str(json_path), "--out", str(txt_path)])
    rendered = txt_path.read_text(encoding="utf-8")
    assert "[SHAPE INSTRUCTION: Text Box 1]" in rendered
    assert "Insert cover amount here." in rendered
    assert "1. Cover" in rendered


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
