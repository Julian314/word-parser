"""Special Conditions mapping pipeline.

Parses a Special Conditions (SC) document, extracts the referenced General
Conditions (GC) articles, maps them to their SC section content, and renders an
LLM-ready prompt payload alongside a Term Sheet.

Public API::

    from special_conditions import SpecialConditionsPipeline

    pipeline = SpecialConditionsPipeline(term_sheet="...")
    prompt = pipeline.render(raw_sc_text)
"""

from __future__ import annotations

from .adapters import (
    parsed_document_to_plain_text,
    parsed_document_to_sc_input,
    render_node_text,
)
from .drafting import (
    DraftingJobBuilder,
    DraftingPromptGenerator,
    GeneralConditionsIndex,
    TreatyDraftingPipeline,
    normalize_article,
)
from .mapper import ConditionMapper
from .models import (
    ConditionMapping,
    ContentKind,
    ContentTag,
    DraftingJob,
    DraftingPayload,
    GeneralConditionArticle,
    GeneralConditionReference,
    ParsedSection,
    PromptPayload,
)
from .parser import SpecialConditionsParser, StructuredTextParser
from .pipeline import SpecialConditionsPipeline
from .prompt import PromptGenerator

__all__ = [
    "ConditionMapper",
    "ConditionMapping",
    "ContentKind",
    "ContentTag",
    "DraftingJob",
    "DraftingJobBuilder",
    "DraftingPayload",
    "DraftingPromptGenerator",
    "GeneralConditionArticle",
    "GeneralConditionReference",
    "GeneralConditionsIndex",
    "ParsedSection",
    "PromptGenerator",
    "PromptPayload",
    "SpecialConditionsParser",
    "SpecialConditionsPipeline",
    "StructuredTextParser",
    "TreatyDraftingPipeline",
    "normalize_article",
    "parsed_document_to_plain_text",
    "parsed_document_to_sc_input",
    "render_node_text",
]
