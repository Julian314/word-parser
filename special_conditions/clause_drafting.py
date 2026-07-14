"""Pass 2: draft the Special Conditions clause for each selected GC article.

Given a :class:`~special_conditions.models.DraftingJob` (a resolved GC article
plus the SC template sections that map to it) and the shared Term Sheet, this
builds the drafting prompt, calls the LLM and returns the final clause text.
Jobs whose GC article could not be resolved are skipped with a warning.
"""

from __future__ import annotations

import logging
from typing import Callable, List, Optional, Sequence

from .drafting import normalize_article
from .llm import LLMClient, LLMError
from .llm_prompts import build_drafting_messages
from .models import (
    ChatMessage,
    ConditionMapping,
    DraftingJob,
    DraftingRequest,
    DraftingResult,
    LLMConfig,
)

logger = logging.getLogger(__name__)

# (gc_article_text, sc_template_sections, term_sheet) -> messages.
PromptBuilder = Callable[[str, str, str], List[ChatMessage]]


def render_sc_sections(mappings: Sequence[ConditionMapping]) -> str:
    """Render the mapped SC template sections into the drafting-prompt block."""
    if not mappings:
        return "(no related Special Conditions sections)"
    lines: List[str] = []
    for mapping in mappings:
        heading = f"{mapping.special_condition_ref} {mapping.special_condition_title}".strip()
        lines.append(f"--- SC {heading} ---")
        if mapping.content:
            lines.extend(f"  - {tag.render()}" for tag in mapping.content)
        else:
            lines.append("  (no content)")
    return "\n".join(lines)


class ClauseDrafter:
    """Builds one drafting prompt per GC article and calls the LLM."""

    def __init__(
        self,
        client: LLMClient,
        config: Optional[LLMConfig] = None,
        *,
        prompt_builder: PromptBuilder = build_drafting_messages,
    ) -> None:
        self._client = client
        # Drafting is deterministic by default (temperature 0.0).
        self._config = config or LLMConfig(temperature=0.0)
        self._prompt_builder = prompt_builder

    def draft_job(self, job: DraftingJob, term_sheet: str) -> DraftingResult:
        """Draft the Special Conditions text for one GC-centric job."""
        gc = job.general_condition
        article = normalize_article(gc.article)

        # Validation: skip drafting for unresolved/missing GC articles.
        if not gc.found:
            logger.warning("Skipping drafting for unresolved GC article %s.", article)
            request = DraftingRequest(
                article=article,
                general_condition=gc,
                related_special_conditions=job.related_special_conditions,
                term_sheet=term_sheet,
                messages=[],
            )
            return DraftingResult(
                article=article,
                request=request,
                skipped=True,
                error="GC article not found in the General Conditions template",
            )

        messages = self._prompt_builder(
            gc.text,
            render_sc_sections(job.related_special_conditions),
            term_sheet,
        )
        request = DraftingRequest(
            article=article,
            general_condition=gc,
            related_special_conditions=job.related_special_conditions,
            term_sheet=term_sheet,
            messages=messages,
        )

        try:
            response = self._client.complete(messages, self._config)
        except LLMError as exc:
            logger.error("Drafting failed for GC article %s: %s", article, exc)
            return DraftingResult(
                article=article,
                request=request,
                skipped=False,
                error=f"llm error: {exc}",
            )

        return DraftingResult(
            article=article,
            request=request,
            raw_response=response.text,
            clause_text=response.text.strip(),
            latency_s=response.latency_s,
            usage=response.usage,
        )
