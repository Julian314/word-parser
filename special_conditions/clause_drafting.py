"""Pass 2: draft the Special Conditions clause for each selected GC article.

Given a :class:`~special_conditions.models.DraftingJob` (a resolved GC article
plus the SC template sections that map to it) and the shared Term Sheet, this
builds the drafting prompt, calls the LLM and returns the final clause text.
Jobs whose GC article could not be resolved are skipped with a warning.
"""

from __future__ import annotations

import logging
from typing import Callable, List, Optional, Sequence

from .anchors import AnchorProvider, render_anchor_examples
from .articles import normalize_article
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

# (gc_article_text, sc_template_sections, term_sheet, anchor_examples) -> messages.
# The fourth argument is optional in the default builder so anchor-free callers
# (and tests) keep working with three positional inputs.
PromptBuilder = Callable[..., List[ChatMessage]]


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
        anchor_matcher: Optional[AnchorProvider] = None,
    ) -> None:
        self._client = client
        # Drafting is deterministic by default (temperature 0.0).
        self._config = config or LLMConfig(temperature=0.0)
        self._prompt_builder = prompt_builder
        # Optional: retrieves previously signed anchor chapters to inject as
        # few-shot style guides. When None, drafting behaves exactly as before.
        self._anchor_matcher = anchor_matcher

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

        # Retrieve up to N previously signed anchor chapters whose title matches
        # this GC chapter, and fold them into the prompt as few-shot examples.
        anchor_examples = self._resolve_anchor_examples(gc.title, article)
        messages = self._prompt_builder(
            gc.text,
            render_sc_sections(job.related_special_conditions),
            term_sheet,
            anchor_examples,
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

    def _resolve_anchor_examples(self, gc_title: str, article: str) -> str:
        """Fetch and render the few-shot anchor examples for this GC chapter.

        The mapping key is the GC chapter *title* (the spec's alignment key),
        falling back to the article number only when the chapter has no heading
        text. Returns an empty string when no matcher is configured or nothing
        matches, which leaves the prompt anchor-free.
        """
        if self._anchor_matcher is None:
            return ""
        key = (gc_title or "").strip() or article
        chapters = self._anchor_matcher.find_matching_chapters(key)
        if chapters:
            logger.info(
                "Injecting %d anchor example(s) for GC chapter %s (%r).",
                len(chapters),
                article,
                gc_title,
            )
        return render_anchor_examples(chapters)
