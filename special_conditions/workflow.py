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
from typing import Dict, List, Optional

from models import ParsedDocument

from .adapters import parsed_document_to_sc_input
from .clause_drafting import ClauseDrafter
from .drafting import (
    DraftingJobBuilder,
    GeneralConditionsIndex,
    build_gc_outline,
    normalize_article,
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
    ) -> None:
        self._sc_parser = sc_parser or StructuredTextParser()
        self._mapper = mapper or ConditionMapper()
        self._selector = ArticleSelector(
            client,
            selection_config or LLMConfig(temperature=0.3),
            runs=runs,
            threshold=threshold,
        )
        self._drafter = ClauseDrafter(client, drafting_config or LLMConfig(temperature=0.0))

    def run(
        self,
        general_conditions: ParsedDocument,
        special_conditions: ParsedDocument,
        term_sheet: str,
    ) -> TwoPassResult:
        """Run selection then drafting and return the full auditable result."""
        gc_index = GeneralConditionsIndex(general_conditions)
        outline = build_gc_outline(general_conditions)

        # Pass 1: self-consistent article selection.
        vote = self._selector.select(outline, term_sheet)

        # Resolve GC-centric jobs from the SC template mappings, keyed by article.
        jobs_by_article = self._build_jobs_by_article(special_conditions, gc_index)

        # Pass 2: draft each voted article.
        drafts: List[DraftingResult] = []
        for article in vote.selected_articles:
            job = jobs_by_article.get(article)
            if job is None:
                # Voted by the LLM but no SC section maps to it: still draft from
                # the GC article alone so the selection is honoured (or skipped
                # by the drafter if the GC article cannot be resolved).
                job = DraftingJob(
                    general_condition=gc_index.resolve(article),
                    related_special_conditions=[],
                )
            drafts.append(self._drafter.draft_job(job, term_sheet))

        logger.info(
            "Two-pass workflow complete: %d selected, %d drafted, %d skipped.",
            len(vote.selected_articles),
            sum(1 for draft in drafts if not draft.skipped),
            sum(1 for draft in drafts if draft.skipped),
        )
        return TwoPassResult(vote=vote, drafts=drafts)

    def _build_jobs_by_article(
        self, special_conditions: ParsedDocument, gc_index: GeneralConditionsIndex
    ) -> Dict[str, DraftingJob]:
        sc_sections = self._sc_parser.parse(parsed_document_to_sc_input(special_conditions))
        mappings = self._mapper.map(sc_sections)
        jobs = DraftingJobBuilder(gc_index).build(mappings)
        return {normalize_article(job.general_condition.article): job for job in jobs}
