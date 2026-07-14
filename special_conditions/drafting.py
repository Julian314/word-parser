"""General Conditions resolution and GC-centric drafting-job assembly.

This module turns the SC-centric mappings (from :class:`ConditionMapper`) into
the GC-centric bundles an LLM needs: for each referenced General Conditions
article it collects the real GC article text plus every Special Conditions
section that references it, ready to be sent - with the Term Sheet and a drafting
prompt - to an LLM to draft the Special Conditions text.

Pipeline stages (each independently testable and injectable):

    ParsedDocument(GC) ---> GeneralConditionsIndex ----+
                                                       |
    ParsedDocument(SC) -> parser -> ConditionMapper ---+-> DraftingJobBuilder
                                                       |        |
                                                       |        v
    term_sheet (str) --------------------------------> DraftingPayload
                                                                |
                                                                v
                                                    DraftingPromptGenerator
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

# Top-level template models (parsed Word documents).
from models import DocumentNode, ParsedDocument

from .adapters import parsed_document_to_sc_input, render_node_text
from .mapper import ConditionMapper
from .models import (
    ConditionMapping,
    DraftingJob,
    DraftingPayload,
    GcOutline,
    GcOutlineEntry,
    GeneralConditionArticle,
)
from .parser import SpecialConditionsParser, StructuredTextParser

logger = logging.getLogger(__name__)

_ARTICLE_NUM_RE = re.compile(r"\d+(?:\.\d+)*")


def normalize_article(article: str) -> str:
    """Canonicalize an article number, e.g. '2.1.' -> '2.1', 'Article 3' -> '3'."""
    match = _ARTICLE_NUM_RE.search(article or "")
    return match.group(0) if match else (article or "").strip()


def _article_sort_key(article: str) -> Tuple[int, ...]:
    """Natural sort key so '2.1' < '3' < '6.3' rather than lexicographic order."""
    return tuple(int(part) for part in normalize_article(article).split(".") if part.isdigit())


def build_gc_outline(document: ParsedDocument) -> GcOutline:
    """Build the Pass 1 GC outline (article numbers + headings) from a GC template.

    Every numbered node contributes one entry (articles and sub-articles alike),
    de-duplicated on the normalized number so the outline mirrors the same set of
    articles the :class:`GeneralConditionsIndex` can later resolve.
    """
    entries: List[GcOutlineEntry] = []
    seen: set = set()
    for node in document.iter_nodes():
        article = normalize_article(node.list_string)
        if not article or article in seen:
            continue
        seen.add(article)
        entries.append(GcOutlineEntry(article=article, heading=node.heading_text))
    return GcOutline(entries=entries)


class GeneralConditionsIndex:
    """Fast lookup from a GC article number to its resolved template text."""

    def __init__(self, document: ParsedDocument) -> None:
        self._by_article: Dict[str, DocumentNode] = {}
        for node in document.iter_nodes():
            key = normalize_article(node.list_string)
            # Keep the first (outermost) node for a given number.
            if key and key not in self._by_article:
                self._by_article[key] = node

    def resolve(self, article: str) -> GeneralConditionArticle:
        key = normalize_article(article)
        node = self._by_article.get(key)
        if node is None:
            logger.warning("GC article %s not found in the General Conditions template.", article)
            return GeneralConditionArticle(article=key, title="", text="", found=False)
        return GeneralConditionArticle(
            article=key,
            title=node.heading_text,
            text=render_node_text(node),
            found=True,
        )


class DraftingJobBuilder:
    """Inverts SC-centric mappings into GC-centric drafting jobs."""

    def __init__(self, gc_index: GeneralConditionsIndex) -> None:
        self._gc_index = gc_index

    def build(self, mappings: List[ConditionMapping]) -> List[DraftingJob]:
        grouped: Dict[str, List[ConditionMapping]] = {}
        for mapping in mappings:
            for article in mapping.general_condition_articles:
                bucket = grouped.setdefault(normalize_article(article), [])
                if mapping not in bucket:
                    bucket.append(mapping)

        jobs = [
            DraftingJob(
                general_condition=self._gc_index.resolve(article),
                related_special_conditions=grouped[article],
            )
            for article in sorted(grouped, key=_article_sort_key)
        ]
        if not jobs:
            logger.warning("No GC<->SC drafting jobs were produced.")
        return jobs


class DraftingPromptGenerator:
    """Renders a drafting job (+ Term Sheet) into an LLM-ready prompt string."""

    DEFAULT_INSTRUCTION = (
        "You are drafting the Special Conditions (SC) of a life reinsurance treaty.\n"
        "Using (1) the governing General Conditions (GC) article, (2) the Special\n"
        "Conditions drafting instructions below (including any [shape] guidance), and\n"
        "(3) the product Term Sheet, write the final Special Conditions text for the\n"
        "referenced section(s).\n"
        "Rules:\n"
        "- Respect the GC article's structure, numbering and defined terms.\n"
        "- Apply the concrete values from the Term Sheet.\n"
        "- Treat [shape] blocks as authoring instructions, not literal text to copy.\n"
        "- Output only the drafted Special Conditions text."
    )

    def __init__(self, instruction: Optional[str] = None) -> None:
        self.instruction = instruction or self.DEFAULT_INSTRUCTION

    def render_job(self, job: DraftingJob, term_sheet: str) -> str:
        gc = job.general_condition
        lines: List[str] = [
            "=== DRAFTING INSTRUCTION ===",
            self.instruction,
            "",
            f"=== GENERAL CONDITIONS ARTICLE {gc.article} ===",
        ]
        if gc.found:
            # gc.text already leads with the numbered heading, so the title is
            # not repeated here (it remains available on the structured model).
            lines.append(gc.text or "(no body text)")
        else:
            lines.append("[Article not found in the General Conditions template]")

        lines.append("")
        lines.append("=== RELATED SPECIAL CONDITIONS SECTION(S) ===")
        for mapping in job.related_special_conditions:
            heading = f"{mapping.special_condition_ref} {mapping.special_condition_title}".strip()
            lines.append(f"--- SC {heading} ---")
            if mapping.content:
                lines.extend(f"  - {tag.render()}" for tag in mapping.content)
            else:
                lines.append("  (no content)")

        lines.append("")
        lines.append("=== TERM SHEET ===")
        lines.append(term_sheet.strip() or "(none)")
        return "\n".join(lines)

    def render_payload(self, payload: DraftingPayload) -> List[Tuple[str, str]]:
        """Render every job to ``(gc_article, prompt)`` pairs."""
        return [
            (job.general_condition.article, self.render_job(job, payload.term_sheet))
            for job in payload.jobs
        ]


class TreatyDraftingPipeline:
    """End-to-end: parsed GC + SC + Term Sheet -> GC-centric drafting payload.

    Every stage is injectable, so supporting a new SC input format only requires
    passing a different :class:`SpecialConditionsParser`; the rest is unchanged.
    """

    def __init__(
        self,
        sc_parser: Optional[SpecialConditionsParser] = None,
        mapper: Optional[ConditionMapper] = None,
        prompt_generator: Optional[DraftingPromptGenerator] = None,
    ) -> None:
        self._sc_parser = sc_parser or StructuredTextParser()
        self._mapper = mapper or ConditionMapper()
        self.prompt_generator = prompt_generator or DraftingPromptGenerator()

    def build_payload(
        self,
        general_conditions: ParsedDocument,
        special_conditions: ParsedDocument,
        term_sheet: str,
    ) -> DraftingPayload:
        gc_index = GeneralConditionsIndex(general_conditions)
        sc_sections = self._sc_parser.parse(parsed_document_to_sc_input(special_conditions))
        mappings = self._mapper.map(sc_sections)
        jobs = DraftingJobBuilder(gc_index).build(mappings)
        logger.info("Built %d drafting job(s) from %d SC mapping(s).", len(jobs), len(mappings))
        return DraftingPayload(term_sheet=term_sheet, jobs=jobs)
