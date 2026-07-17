"""Special Conditions two-pass LLM drafting pipeline.

Parses the General/Special Conditions templates and a Term Sheet, selects the
relevant GC articles (Pass 1: self-consistency + majority vote) and drafts the
Special Conditions clause for each (Pass 2).

Public API::

    from special_conditions import (
        FunctionLLMClient, RetryingLLMClient, LLMConfig, TreatyDraftingWorkflow,
    )

    workflow = TreatyDraftingWorkflow(RetryingLLMClient(FunctionLLMClient(call)))
    result = workflow.run(gc_document, sc_document, term_sheet)
"""

from __future__ import annotations

from .adapters import (
    parsed_document_to_plain_text,
    parsed_document_to_sc_input,
    render_node_text,
)
from .anchors import (
    AnchorChapter,
    AnchorLibrary,
    AnchorMatch,
    AnchorMatcher,
    AnchorProvider,
    AnchorStore,
    AnchorTreaty,
    chapters_from_parsed_document,
    render_anchor_examples,
)
from .articles import article_sort_key, normalize_article
from .clause_drafting import ClauseDrafter, render_sc_sections
from .drafting import (
    DraftingJobBuilder,
    GeneralConditionsIndex,
    build_drafting_jobs,
    build_gc_outline,
    parse_condition_mappings,
    restrict_outline,
    sc_covered_articles,
)
from .llm import (
    CachingLLMClient,
    CompletionFn,
    FunctionLLMClient,
    LLMClient,
    LLMError,
    RetryingLLMClient,
)
from .llm_prompts import (
    DRAFTING_SYSTEM_PROMPT,
    SELECTION_SYSTEM_PROMPT,
    build_drafting_messages,
    build_selection_messages,
)
from .mapper import ConditionMapper
from .models import (
    ArticleSelection,
    ArticleSelectionRun,
    ChatMessage,
    ChatRole,
    ConditionMapping,
    ContentKind,
    ContentTag,
    DraftingJob,
    DraftingRequest,
    DraftingResult,
    GcOutline,
    GcOutlineEntry,
    GeneralConditionArticle,
    GeneralConditionReference,
    LLMConfig,
    LLMResponse,
    LLMUsage,
    MajorityVoteResult,
    ParsedSection,
    TwoPassResult,
)
from .parser import SpecialConditionsParser, StructuredTextParser
from .selection import ArticleSelector, parse_selection
from .workflow import TreatyDraftingWorkflow

__all__ = [
    "AnchorChapter",
    "AnchorLibrary",
    "AnchorMatch",
    "AnchorMatcher",
    "AnchorProvider",
    "AnchorStore",
    "AnchorTreaty",
    "ArticleSelection",
    "ArticleSelectionRun",
    "ArticleSelector",
    "CachingLLMClient",
    "ChatMessage",
    "ChatRole",
    "ClauseDrafter",
    "CompletionFn",
    "ConditionMapper",
    "ConditionMapping",
    "ContentKind",
    "ContentTag",
    "DRAFTING_SYSTEM_PROMPT",
    "DraftingJob",
    "DraftingJobBuilder",
    "DraftingRequest",
    "DraftingResult",
    "FunctionLLMClient",
    "GcOutline",
    "GcOutlineEntry",
    "GeneralConditionArticle",
    "GeneralConditionReference",
    "GeneralConditionsIndex",
    "LLMClient",
    "LLMConfig",
    "LLMError",
    "LLMResponse",
    "LLMUsage",
    "MajorityVoteResult",
    "ParsedSection",
    "RetryingLLMClient",
    "SELECTION_SYSTEM_PROMPT",
    "SpecialConditionsParser",
    "StructuredTextParser",
    "TreatyDraftingWorkflow",
    "TwoPassResult",
    "article_sort_key",
    "build_drafting_jobs",
    "build_drafting_messages",
    "build_gc_outline",
    "build_selection_messages",
    "chapters_from_parsed_document",
    "normalize_article",
    "parse_condition_mappings",
    "parse_selection",
    "render_anchor_examples",
    "restrict_outline",
    "sc_covered_articles",
    "parsed_document_to_plain_text",
    "parsed_document_to_sc_input",
    "render_node_text",
    "render_sc_sections",
]
