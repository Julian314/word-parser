"""Tests for the Anchor Treaties feature (pure; no MS Word / network needed).

Covers the JSON store round-trip, chapter extraction from a parsed document, the
difflib fuzzy matcher (formatting-insensitive matching, thresholding, cross-anchor
aggregation and the max-3 cap), the few-shot renderer, the extended drafting
prompt builder and the end-to-end injection of anchors into the ClauseDrafter
prompt that drives the raw LLM call.
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import (  # noqa: E402
    DocumentMetadata,
    DocumentNode,
    DocumentType,
    Formatting,
    ParagraphBlock,
    ParsedDocument,
)
from special_conditions import (  # noqa: E402
    AnchorChapter,
    AnchorLibrary,
    AnchorMatcher,
    AnchorStore,
    AnchorTreaty,
    ChatRole,
    ClauseDrafter,
    DraftingJob,
    GeneralConditionArticle,
    LLMClient,
    LLMConfig,
    LLMResponse,
    build_drafting_messages,
    chapters_from_parsed_document,
    render_anchor_examples,
)

TERM_SHEET = "Quota Share: 50%\nCurrency: EUR"


# ---------------------------------------------------------------------------
# Test doubles / fixtures.
# ---------------------------------------------------------------------------


class CapturingClient(LLMClient):
    """Records the messages it is asked to complete, for prompt assertions."""

    def __init__(self, response_text: str = "DRAFTED") -> None:
        self.messages = None
        self._text = response_text

    def complete(self, messages, config):
        self.messages = list(messages)
        return LLMResponse(text=self._text, model=config.model)


def _para(text: str) -> ParagraphBlock:
    return ParagraphBlock(text=text, formatting=Formatting())


def _signed_sc_document(filename: str = "2024_signed_sc.docx") -> ParsedDocument:
    """A small signed Special Conditions document with two top-level chapters."""
    business = DocumentNode(
        depth=2,
        list_string="1.1",
        heading_text="Business Covered",
        content=[_para("The Reinsurer covers individual term life policies.")],
    )
    scope = DocumentNode(
        depth=1,
        list_string="1",
        heading_text="Scope of the Agreement",
        content=[_para("This agreement governs the reinsurance of the cedent.")],
        children=[business],
    )
    premium = DocumentNode(
        depth=1,
        list_string="2",
        heading_text="Reinsurance Premium",
        content=[_para("The premium is 50% of the original gross premium.")],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename=filename,
            content_sha256="signed-1",
        ),
        root_nodes=[scope, premium],
    )


def _library_with_titles(*titles: str) -> AnchorLibrary:
    """Build an anchor library where each title becomes a one-chapter treaty."""
    treaties = [
        AnchorTreaty(
            source_filename=f"anchor_{index}.docx",
            chapters=[
                AnchorChapter(
                    number=str(index + 1),
                    title=title,
                    text=f"{title}\nBody of {title}.",
                    source=f"anchor_{index}.docx",
                )
            ],
        )
        for index, title in enumerate(titles)
    ]
    return AnchorLibrary(treaties=treaties)


# ---------------------------------------------------------------------------
# Chapter extraction + JSON store.
# ---------------------------------------------------------------------------


def test_chapters_from_parsed_document_extracts_top_level_chapters():
    chapters = chapters_from_parsed_document(_signed_sc_document(), source="sc.docx")

    assert [c.title for c in chapters] == ["Scope of the Agreement", "Reinsurance Premium"]
    assert [c.number for c in chapters] == ["1", "2"]
    # A chapter's text is the whole subtree (heading + content + subheaders).
    scope_text = chapters[0].text
    assert "Scope of the Agreement" in scope_text
    assert "1.1 Business Covered" in scope_text
    assert "individual term life policies" in scope_text
    assert all(c.source == "sc.docx" for c in chapters)


def test_anchor_store_add_and_json_roundtrip():
    store = AnchorStore()
    store.add_parsed_document(_signed_sc_document())

    assert len(store.library.treaties) == 1
    assert len(store.library.all_chapters()) == 2

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "anchors.json")
        store.save(path)
        reloaded = AnchorStore.load(path)

    assert reloaded.library.treaties[0].source_filename == "2024_signed_sc.docx"
    assert [c.title for c in reloaded.library.all_chapters()] == [
        "Scope of the Agreement",
        "Reinsurance Premium",
    ]


def test_anchor_store_add_treaty_replaces_same_source():
    store = AnchorStore()
    store.add_parsed_document(_signed_sc_document("dup.docx"))
    store.add_parsed_document(_signed_sc_document("dup.docx"))

    # Re-adding the same source name replaces rather than duplicates.
    assert len(store.library.treaties) == 1


# ---------------------------------------------------------------------------
# Fuzzy matching.
# ---------------------------------------------------------------------------


def test_matcher_ignores_case_numbering_and_punctuation():
    matcher = AnchorMatcher(
        _library_with_titles("Scope of the Agreement", "Reinsurance Premium")
    )

    # Same chapter, cosmetically different (leading number, upper case, trailing
    # space/punctuation) must still align to the right anchor.
    chapters = matcher.find_matching_chapters("1. SCOPE OF THE AGREEMENT ")

    assert chapters
    assert chapters[0].title == "Scope of the Agreement"


def test_matcher_thresholds_out_unrelated_titles():
    matcher = AnchorMatcher(_library_with_titles("Business Covered"))

    assert matcher.find_matching_chapters("Xylophone Appendix") == []


def test_matcher_aggregates_across_anchors_and_caps_at_three():
    # Five separate anchors all carry the same chapter; the spec caps the payload.
    matcher = AnchorMatcher(_library_with_titles(*(["Business Covered"] * 5)), limit=3)

    matches = matcher.match("Business Covered")

    assert len(matches) == 3
    # Ranked by descending similarity score.
    assert matches[0].score >= matches[-1].score
    assert all(m.chapter.title == "Business Covered" for m in matches)


def test_matcher_ranks_best_match_first():
    matcher = AnchorMatcher(
        _library_with_titles(
            "Reinsurance Premium",
            "Business Covered",
            "Business Covered and Excluded",
        )
    )

    chapters = matcher.find_matching_chapters("Business Covered")

    assert chapters[0].title == "Business Covered"


def test_store_matcher_helper_uses_threshold_and_limit():
    store = AnchorStore(_library_with_titles("Scope of the Agreement"))
    matcher = store.matcher(threshold=0.5, limit=1)

    assert isinstance(matcher, AnchorMatcher)
    assert matcher.find_matching_chapters("Scope of the Agreement")[0].title == (
        "Scope of the Agreement"
    )


# ---------------------------------------------------------------------------
# Few-shot rendering + prompt building.
# ---------------------------------------------------------------------------


def test_render_anchor_examples_is_empty_for_no_chapters():
    assert render_anchor_examples([]) == ""


def test_render_anchor_examples_labels_each_example():
    chapters = [
        AnchorChapter(number="1", title="Scope", text="Scope body.", source="a.docx"),
        AnchorChapter(number="2", title="Premium", text="Premium body.", source="b.docx"),
    ]

    rendered = render_anchor_examples(chapters)

    assert "--- ANCHOR EXAMPLE 1: 1 Scope (source: a.docx) ---" in rendered
    assert "Scope body." in rendered
    assert "--- ANCHOR EXAMPLE 2: 2 Premium (source: b.docx) ---" in rendered


def test_drafting_prompt_without_anchors_is_unchanged():
    messages = build_drafting_messages(
        "2.1. Business Covered\nBody text.",
        "--- SC 1.1 Business Covered ---",
        "Quota Share: 50%",
    )

    # No anchors -> byte-identical to the original prompt (system untouched, no
    # anchor section appended).
    assert messages[0].content == "You are an expert life reinsurance treaty drafter."
    assert "ANCHOR EXAMPLES:" not in messages[1].content


def test_drafting_prompt_injects_anchor_examples():
    messages = build_drafting_messages(
        "2.1. Business Covered\nBody text.",
        "--- SC 1.1 Business Covered ---",
        "Quota Share: 50%",
        "--- ANCHOR EXAMPLE 1: 1 Business Covered ---\nPrior signed wording.",
    )

    system, user = messages[0].content, messages[1].content
    # System prompt is augmented to explain anchor usage.
    assert "mirror their legal style" in system
    # The original inputs still survive intact.
    assert "TERM SHEET:\nQuota Share: 50%" in user
    assert "{EXACT TERM SHEET WORDING}" in user
    # The few-shot anchor block is appended under its instructional header.
    assert "ANCHOR EXAMPLES:" in user
    assert "Prior signed wording." in user


# ---------------------------------------------------------------------------
# End-to-end injection into the drafter that drives the raw LLM call.
# ---------------------------------------------------------------------------


def test_clause_drafter_injects_matching_anchor_into_prompt():
    gc = GeneralConditionArticle(
        article="1",
        title="Scope of the Agreement",
        text="1 Scope of the Agreement\nThe reinsurer covers the schedule business.",
        found=True,
    )
    job = DraftingJob(general_condition=gc, related_special_conditions=[])
    matcher = AnchorStore(
        _library_with_titles("Scope of the Agreement", "Reinsurance Premium")
    ).matcher()
    client = CapturingClient()

    drafter = ClauseDrafter(client, anchor_matcher=matcher)
    result = drafter.draft_job(job, TERM_SHEET)

    # The anchor matching the GC chapter title was injected into the raw prompt...
    user = client.messages[1].content
    assert "ANCHOR EXAMPLES:" in user
    assert "Body of Scope of the Agreement." in user
    # ...the unrelated anchor was not.
    assert "Reinsurance Premium" not in user
    # ...and the prompt is persisted on the auditable request.
    assert "ANCHOR EXAMPLES:" in result.request.messages[1].content


def test_clause_drafter_without_matcher_has_no_anchor_section():
    gc = GeneralConditionArticle(
        article="1",
        title="Scope of the Agreement",
        text="1 Scope of the Agreement\nBody.",
        found=True,
    )
    job = DraftingJob(general_condition=gc, related_special_conditions=[])
    client = CapturingClient()

    ClauseDrafter(client).draft_job(job, TERM_SHEET)

    assert "ANCHOR EXAMPLES:" not in client.messages[1].content
    assert client.messages[0].role == ChatRole.SYSTEM
