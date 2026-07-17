"""Two-pass treaty drafting workflow: article selection then clause drafting.

Ties the pieces together end to end:

    Pass 1 (selection.ArticleSelector)      -> MajorityVoteResult (voted articles)
    Pass 2 (clause_drafting.ClauseDrafter)  -> one DraftingResult per voted article

The GC article text and the SC template sections for Pass 2 are resolved with the
existing GC-centric machinery (:class:`GeneralConditionsIndex`,
:class:`DraftingJobBuilder`).  The returned :class:`TwoPassResult` is fully
serializable and carries the complete audit trail (per-run prompts/responses,
normalized selections and the final voted set).
"""

from __future__ import annotations

import logging
from typing import List, Optional

from models import ParsedDocument

from .anchors import AnchorProvider
from .articles import normalize_article
from .clause_drafting import ClauseDrafter
from .drafting import (
    DraftingJobBuilder,
    GeneralConditionsIndex,
    build_gc_outline,
    parse_condition_mappings,
    restrict_outline,
    sc_covered_articles,
)
from .llm import LLMClient
from .mapper import ConditionMapper
from .models import (
    DraftingJob,
    DraftingResult,
    LLMConfig,
    TwoPassResult,
)
from .parser import SpecialConditionsParser, StructuredTextParser
from .selection import ArticleSelector

logger = logging.getLogger(__name__)


class TreatyDraftingWorkflow:
    """Orchestrates Pass 1 (selection) and Pass 2 (drafting) end to end.

    A single :class:`LLMClient` backs both passes; each pass has its own
    :class:`LLMConfig` so the model, temperature and token budget can differ
    (selection samples at 0.3 for self-consistency, drafting is deterministic).
    """

    def __init__(
        self,
        client: LLMClient,
        *,
        selection_config: Optional[LLMConfig] = None,
        drafting_config: Optional[LLMConfig] = None,
        sc_parser: Optional[SpecialConditionsParser] = None,
        mapper: Optional[ConditionMapper] = None,
        runs: int = 3,
        threshold: int = 2,
        anchor_matcher: Optional[AnchorProvider] = None,
    ) -> None:
        self._sc_parser = sc_parser or StructuredTextParser()
        self._mapper = mapper or ConditionMapper()
        self._selector = ArticleSelector(
            client,
            selection_config or LLMConfig(temperature=0.3),
            runs=runs,
            threshold=threshold,
        )
        # Anchor examples (if any) are injected by the drafter as it builds each
        # chapter's raw LLM prompt; passing None keeps Pass 2 anchor-free.
        self._drafter = ClauseDrafter(
            client,
            drafting_config or LLMConfig(temperature=0.0),
            anchor_matcher=anchor_matcher,
        )

    def run(
        self,
        general_conditions: ParsedDocument,
        special_conditions: ParsedDocument,
        term_sheet: str,
    ) -> TwoPassResult:
        """Run selection then drafting and return the full auditable result."""
        gc_index = GeneralConditionsIndex(general_conditions)
        outline = build_gc_outline(general_conditions)

        # Parse the SC template once into flat GC<->SC mappings; both the Pass 1
        # outline restriction and the Pass 2 chapter jobs are derived from these.
        mappings = parse_condition_mappings(
            special_conditions, self._sc_parser, self._mapper
        )

        # Restrict the Pass 1 outline to GC articles an SC template section
        # actually references, so the selector never picks an article that has no
        # SC template article to draft from.
        covered_outline = restrict_outline(outline, sc_covered_articles(mappings))
        logger.info(
            "Restricted Pass 1 outline to %d of %d GC article(s) with SC coverage.",
            len(covered_outline.entries),
            len(outline.entries),
        )

        # Pass 1: granular, self-consistent article selection over the covered outline.
        vote = self._selector.select(covered_outline, term_sheet)

        # Assemble one drafting job per *chapter* (top-level GC article): the whole
        # chapter plus every SC template section mapping to any article inside it.
        jobs = DraftingJobBuilder(gc_index).build(mappings)
        jobs_by_chapter = {
            normalize_article(job.general_condition.article): job for job in jobs
        }

        # Pass 2: draft each selected chapter exactly once. Selected sub-articles
        # collapse onto their chapter so one article is drafted per chapter.
        drafts: List[DraftingResult] = []
        drafted_chapters: set = set()
        for article in vote.selected_articles:
            chapter = gc_index.chapter_of(article)
            if chapter in drafted_chapters:
                continue
            drafted_chapters.add(chapter)
            job = jobs_by_chapter.get(chapter)
            if job is None:
                # Selected but no SC section maps to the chapter: still draft the
                # whole chapter (or skip if the GC chapter cannot be resolved).
                job = DraftingJob(
                    general_condition=gc_index.resolve_chapter(chapter),
                    related_special_conditions=[],
                )
            drafts.append(self._drafter.draft_job(job, term_sheet))

        logger.info(
            "Two-pass workflow complete: %d article(s) selected across %d chapter(s), "
            "%d drafted, %d skipped.",
            len(vote.selected_articles),
            len(drafted_chapters),
            sum(1 for draft in drafts if not draft.skipped),
            sum(1 for draft in drafts if draft.skipped),
        )
        return TwoPassResult(vote=vote, drafts=drafts)
