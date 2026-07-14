"""Builds the final LLM prompt payload from GC <-> SC mappings + a Term Sheet."""

from __future__ import annotations

import logging
from typing import List

from .models import ConditionMapping, PromptPayload

logger = logging.getLogger(__name__)


class PromptGenerator:
    """Assembles and renders the LLM-ready payload.

    :meth:`generate` returns the structured :class:`PromptPayload` (usable as
    JSON); :meth:`render` turns that payload into the formatted prompt string.
    """

    def __init__(self, term_sheet: str) -> None:
        self.term_sheet = term_sheet

    def generate(self, mappings: List[ConditionMapping]) -> PromptPayload:
        return PromptPayload(term_sheet=self.term_sheet, mappings=mappings)

    def render(self, payload: PromptPayload) -> str:
        lines: List[str] = [
            "=== TERM SHEET ===",
            payload.term_sheet.strip(),
            "",
            "=== GENERAL <-> SPECIAL CONDITIONS MAPPINGS ===",
        ]

        if not payload.mappings:
            lines.append("(no mappings found)")
            return "\n".join(lines)

        for index, mapping in enumerate(payload.mappings, start=1):
            articles = ", ".join(mapping.general_condition_articles) or "(none)"
            sc_heading = f"{mapping.special_condition_ref} {mapping.special_condition_title}".strip()
            lines.append("")
            lines.append(f"--- Mapping {index} ---")
            lines.append(f"General Conditions Article(s): {articles}")
            lines.append(f"Special Conditions: {sc_heading}")
            if mapping.content:
                lines.append("Special Conditions Content:")
                lines.extend(f"  - {tag.render()}" for tag in mapping.content)
            else:
                lines.append("Special Conditions Content: (none)")

        return "\n".join(lines)
