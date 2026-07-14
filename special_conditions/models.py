"""Typed data models for the Special Conditions mapping pipeline.

These pydantic models are the contracts passed between the parser, mapper and
prompt generator.  Keeping them free of any parsing/formatting behaviour makes
each processing stage independently testable and replaceable.
"""

from __future__ import annotations

from enum import Enum
from typing import List

from pydantic import BaseModel, Field


class ContentKind(str, Enum):
    """The type of a content block inside a Special Conditions section."""

    TEXT = "text"
    SHAPE = "shape"


class ContentTag(BaseModel):
    """A single content block (a ``[text]`` or ``[shape]`` element).

    ``text`` carries the actual content when available; for the bare, tagged
    input format it stays empty and the tag renders as ``[text]`` / ``[shape]``.
    """

    kind: ContentKind
    text: str = Field(default="", description="Actual content; empty for a bare placeholder tag.")

    def render(self) -> str:
        """Human/LLM-readable representation of the block."""
        if not self.text:
            return f"[{self.kind.value}]"
        if self.kind is ContentKind.SHAPE:
            return f"[shape] {self.text}"
        return self.text


class GeneralConditionReference(BaseModel):
    """A single reference to a General Conditions article."""

    article: str = Field(description="GC article number, e.g. '2.1', '3', '6.3'.")
    raw: str = Field(default="", description="Original reference text, for traceability.")


class ParsedSection(BaseModel):
    """A node in the Special Conditions hierarchy (a header and its content)."""

    list_string: str = Field(description="Section number, e.g. '1', '1.1', '2'.")
    title: str = Field(description="Section title without any numbering.")
    level: int = Field(description="1-based depth (dots in the number + 1).")
    references: List[GeneralConditionReference] = Field(default_factory=list)
    content: List[ContentTag] = Field(default_factory=list)
    children: List["ParsedSection"] = Field(default_factory=list)

    @property
    def label(self) -> str:
        """Number + title, e.g. '1.1 Business Covered'."""
        return f"{self.list_string} {self.title}".strip()


class ConditionMapping(BaseModel):
    """A resolved link between GC article(s) and one SC section's content."""

    special_condition_ref: str = Field(description="SC section number, e.g. '1.1'.")
    special_condition_title: str = Field(description="SC section title.")
    general_condition_articles: List[str] = Field(
        default_factory=list, description="One or more referenced GC article numbers."
    )
    content: List[ContentTag] = Field(
        default_factory=list, description="The SC text/shape blocks for this section."
    )


class PromptPayload(BaseModel):
    """The final, LLM-ready payload: the mappings plus the Term Sheet."""

    term_sheet: str = Field(description="The product Term Sheet (mocked for now).")
    mappings: List[ConditionMapping] = Field(default_factory=list)


class GeneralConditionArticle(BaseModel):
    """A General Conditions article resolved from the GC template.

    Carries the real article text (including sub-clauses) so it can be handed to
    the LLM as the governing article, not just a bare number.
    """

    article: str = Field(description="Normalized GC article number, e.g. '2.1'.")
    title: str = Field(default="", description="GC article heading text.")
    text: str = Field(default="", description="Full GC article text, including sub-clauses.")
    found: bool = Field(
        default=True, description="False if the article was not found in the GC template."
    )


class DraftingJob(BaseModel):
    """One LLM drafting unit: a GC article plus the SC sections referencing it.

    This is the GC-centric inversion of :class:`ConditionMapping`: everything the
    LLM needs to draft the Special Conditions text for one General Conditions
    article (the Term Sheet is shared and lives on :class:`DraftingPayload`).
    """

    general_condition: GeneralConditionArticle
    related_special_conditions: List[ConditionMapping] = Field(default_factory=list)


class DraftingPayload(BaseModel):
    """The full deliverable: the shared Term Sheet plus one job per GC article."""

    term_sheet: str = Field(default="", description="Product Term Sheet text.")
    jobs: List[DraftingJob] = Field(default_factory=list)


# Resolve the forward reference used in ``ParsedSection.children``.
ParsedSection.model_rebuild()
