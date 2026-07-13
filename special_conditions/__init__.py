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

from .mapper import ConditionMapper
from .models import (
    ConditionMapping,
    ContentKind,
    ContentTag,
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
    "GeneralConditionReference",
    "ParsedSection",
    "PromptGenerator",
    "PromptPayload",
    "SpecialConditionsParser",
    "SpecialConditionsPipeline",
    "StructuredTextParser",
]
