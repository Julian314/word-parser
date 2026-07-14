"""Typed data models for the Special Conditions mapping pipeline.

These pydantic models are the contracts passed between the parser, mapper and
prompt generator.  Keeping them free of any parsing/formatting behaviour makes
each processing stage independently testable and replaceable.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional, Set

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


# ---------------------------------------------------------------------------
# LLM transport contracts (shared by Pass 1 and Pass 2).
#
# These are deliberately pure data so the whole workflow stays importable and
# unit-testable with no provider SDK installed; the behaviour (calling a model,
# retrying, logging) lives in :mod:`special_conditions.llm`.
# ---------------------------------------------------------------------------


class ChatRole(str, Enum):
    """Role of a single chat message sent to the LLM."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class ChatMessage(BaseModel):
    """One chat message in an LLM prompt."""

    role: ChatRole
    content: str


class LLMUsage(BaseModel):
    """Token accounting for one LLM call (zeros when the provider omits it)."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class LLMResponse(BaseModel):
    """The result of one LLM completion, with metadata for auditing."""

    text: str = Field(description="Raw assistant text returned by the model.")
    model: str = Field(default="", description="Model that produced the response.")
    usage: LLMUsage = Field(default_factory=LLMUsage)
    latency_s: float = Field(default=0.0, description="Wall-clock latency of the call.")
    raw: Optional[Dict[str, Any]] = Field(
        default=None, description="Provider-native payload, retained for traceability."
    )


class LLMConfig(BaseModel):
    """Configurable knobs for an LLM call and its transport-level retries."""

    model: str = Field(default="gpt-4o", description="Provider model name.")
    temperature: float = Field(default=0.3, description="Sampling temperature.")
    max_tokens: int = Field(default=1024, description="Maximum tokens to generate.")
    timeout_s: float = Field(default=60.0, description="Per-call timeout in seconds.")
    max_retries: int = Field(
        default=3, description="Transport retries (network/5xx) before giving up."
    )
    backoff_base_s: float = Field(
        default=0.5, description="Base delay for exponential backoff, in seconds."
    )
    backoff_max_s: float = Field(
        default=8.0, description="Upper bound for a single backoff delay, in seconds."
    )


# ---------------------------------------------------------------------------
# Pass 1: article selection (self-consistency + majority vote).
# ---------------------------------------------------------------------------


class GcOutlineEntry(BaseModel):
    """One line of the GC outline: an article number and its heading."""

    article: str = Field(description="Normalized GC article number, e.g. '2.1'.")
    heading: str = Field(default="", description="Article heading text.")


class GcOutline(BaseModel):
    """The General Conditions outline (numbers + headings) fed to Pass 1."""

    entries: List[GcOutlineEntry] = Field(default_factory=list)

    def render(self) -> str:
        """One ``<number> <heading>`` line per entry, for the selection prompt."""
        return "\n".join(f"{entry.article} {entry.heading}".strip() for entry in self.entries)

    def article_set(self) -> Set[str]:
        """Normalized article numbers, used to validate LLM selections."""
        return {entry.article for entry in self.entries}


class ArticleSelection(BaseModel):
    """The parsed JSON body returned by one Pass 1 selection call."""

    selected_articles: List[str] = Field(default_factory=list)
    rationale_by_article: Dict[str, str] = Field(default_factory=dict)


class ArticleSelectionRun(BaseModel):
    """Full audit record for a single self-consistency run of Pass 1."""

    run_index: int = Field(description="0-based index of this run.")
    prompt: List[ChatMessage] = Field(
        default_factory=list, description="Raw prompt messages sent to the model."
    )
    raw_response: str = Field(default="", description="Raw response text from the model.")
    selection: Optional[ArticleSelection] = Field(
        default=None, description="Parsed selection, or None when parsing failed."
    )
    normalized_articles: List[str] = Field(
        default_factory=list,
        description="Selected articles after normalization and outline validation.",
    )
    valid: bool = Field(default=False, description="True if the run produced a usable selection.")
    error: str = Field(default="", description="Failure reason when ``valid`` is False.")
    latency_s: float = Field(default=0.0)
    usage: LLMUsage = Field(default_factory=LLMUsage)


class MajorityVoteResult(BaseModel):
    """Final voted article set plus the per-run evidence behind it."""

    selected_articles: List[str] = Field(
        default_factory=list, description="Articles chosen by at least ``threshold`` runs."
    )
    vote_counts: Dict[str, int] = Field(
        default_factory=dict,
        description="Normalized article -> number of runs that selected it.",
    )
    threshold: int = Field(description="Minimum votes required to include an article.")
    total_runs: int = Field(description="Total selection runs executed.")
    valid_runs: int = Field(default=0, description="Runs that produced a usable selection.")
    runs: List[ArticleSelectionRun] = Field(
        default_factory=list, description="Per-run audit records."
    )


# ---------------------------------------------------------------------------
# Pass 2: clause drafting.
# ---------------------------------------------------------------------------


class DraftingRequest(BaseModel):
    """Everything sent to the LLM to draft one GC article's Special Conditions."""

    article: str = Field(description="Normalized GC article number being drafted.")
    general_condition: GeneralConditionArticle
    related_special_conditions: List[ConditionMapping] = Field(default_factory=list)
    term_sheet: str = Field(default="")
    messages: List[ChatMessage] = Field(
        default_factory=list, description="Raw prompt messages sent to the model."
    )


class DraftingResult(BaseModel):
    """The drafted Special Conditions text for one article, with audit metadata."""

    article: str
    request: DraftingRequest
    raw_response: str = Field(default="", description="Raw model response.")
    clause_text: str = Field(default="", description="Final drafted article text.")
    skipped: bool = Field(default=False, description="True when drafting was skipped.")
    error: str = Field(default="", description="Reason when skipped or failed.")
    latency_s: float = Field(default=0.0)
    usage: LLMUsage = Field(default_factory=LLMUsage)


class TwoPassResult(BaseModel):
    """The complete, auditable output of the two-pass drafting workflow."""

    vote: MajorityVoteResult
    drafts: List[DraftingResult] = Field(default_factory=list)


# Resolve the forward reference used in ``ParsedSection.children``.
ParsedSection.model_rebuild()
