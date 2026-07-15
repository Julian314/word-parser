"""Tests for the Special Conditions parsing/mapping pipeline (pure, any OS)."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from special_conditions import (  # noqa: E402
    ConditionMapper,
    ContentKind,
    ContentTag,
    StructuredTextParser,
)

EXAMPLE = """
1 Scope of the Agreement
1.1 Business Covered
(Article 2.1 General Conditions)
[shape]
[text]
[shape]

1.2 Business Out of Scope
(Article 2.2 General Conditions)
[text]
[shape]

1.3 Conversions
(Article 2.3 General Conditions)
[text]

2 Policy
(Articles 3, 6.3 General Conditions)
"""


def _map(text):
    parser = StructuredTextParser()
    return ConditionMapper().map(parser.parse(text))


def test_shape_content_renders_in_double_curly_braces():
    assert ContentTag(kind=ContentKind.SHAPE, text="Insert cover.").render() == "{{Insert cover.}}"
    # Plain text is untouched; a bare (text-less) shape stays a placeholder tag.
    assert ContentTag(kind=ContentKind.TEXT, text="Body text.").render() == "Body text."
    assert ContentTag(kind=ContentKind.SHAPE).render() == "[shape]"


def test_direct_subheader_mapping_and_content():
    mappings = _map(EXAMPLE)
    by_ref = {m.special_condition_ref: m for m in mappings}

    assert by_ref["1.1"].general_condition_articles == ["2.1"]
    assert by_ref["1.1"].special_condition_title == "Business Covered"
    assert [t.kind.value for t in by_ref["1.1"].content] == ["shape", "text", "shape"]
    assert by_ref["1.2"].general_condition_articles == ["2.2"]
    assert by_ref["1.3"].general_condition_articles == ["2.3"]


def test_multiple_references_are_expanded():
    mappings = _map(EXAMPLE)
    policy = next(m for m in mappings if m.special_condition_ref == "2")
    assert policy.general_condition_articles == ["3", "6.3"]
    assert policy.special_condition_title == "Policy"


def test_inline_reference_in_header_is_rejected():
    text = "2 Policy (Article 5 General Conditions)\n[text]"
    mappings = _map(text)
    # The inline reference must not create a mapping.
    assert mappings == []
    # And the title is cleaned of the inline reference.
    sections = StructuredTextParser().parse(text)
    assert sections[0].title == "Policy"


def test_global_reference_above_header_applies_to_whole_section():
    text = "(Article 9 General Conditions)\n3 Claims\n[text]\n[shape]"
    mappings = _map(text)
    assert len(mappings) == 1
    assert mappings[0].special_condition_ref == "3"
    assert mappings[0].general_condition_articles == ["9"]
    assert [t.kind.value for t in mappings[0].content] == ["text", "shape"]


def test_reference_right_under_main_header_absorbs_unreferenced_children():
    text = (
        "2 Policy\n"
        "(Article 3 General Conditions)\n"
        "2.1 Sub Without Ref\n"
        "[text]\n"
    )
    mappings = _map(text)
    assert len(mappings) == 1
    policy = mappings[0]
    assert policy.special_condition_ref == "2"
    assert policy.general_condition_articles == ["3"]
    # The unreferenced child's heading and content are absorbed, so the
    # sub-heading is preserved for the drafting prompt.
    assert [t.kind.value for t in policy.content] == ["text", "text"]
    assert policy.content[0].text == "2.1 Sub Without Ref"


def test_mappings_cover_all_referenced_sections():
    mappings = _map(EXAMPLE)
    by_ref = {m.special_condition_ref: m for m in mappings}

    # Every SC section that references a GC article becomes a mapping, titles kept.
    assert set(by_ref) == {"1.1", "1.2", "1.3", "2"}
    assert by_ref["1.1"].general_condition_articles == ["2.1"]
    assert by_ref["1.1"].special_condition_title == "Business Covered"
    assert by_ref["2"].general_condition_articles == ["3", "6.3"]


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
