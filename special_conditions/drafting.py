"""General Conditions resolution and GC-centric drafting-job assembly.

Turns the SC-centric mappings (from :class:`ConditionMapper`) into the GC-centric
bundles Pass 2 needs: for each referenced General Conditions article, collect the
real GC article text plus every Special Conditions section that references it.

    ParsedDocument(GC) ---> GeneralConditionsIndex ----+
                                                       |
    ParsedDocument(SC) -> parser -> ConditionMapper ---+-> DraftingJobBuilder
                                                                |
                                                                v
                                                         List[DraftingJob]

:func:`build_drafting_jobs` wires these stages into a single call.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, Iterable, List, Optional, Tuple

# Top-level template models (parsed Word documents).
from models import DocumentNode, ParsedDocument

from .adapters import parsed_document_to_sc_input, render_node_text
from .mapper import ConditionMapper
from .models import (
    ConditionMapping,
    DraftingJob,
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


def restrict_outline(outline: GcOutline, articles: Iterable[str]) -> GcOutline:
    """Keep only outline entries whose article has Special Conditions coverage.

    ``articles`` is the set of GC article numbers that a Special Conditions
    template section actually references (i.e. the articles Pass 2 could draft).
    Restricting the Pass 1 outline to these prevents the selector from choosing
    GC articles for which no SC template article exists in the first place.
    """
    allowed = {normalize_article(article) for article in articles}
    return GcOutline(
        entries=[entry for entry in outline.entries if entry.article in allowed]
    )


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


def build_drafting_jobs(
    gc_index: GeneralConditionsIndex,
    special_conditions: ParsedDocument,
    sc_parser: Optional[SpecialConditionsParser] = None,
    mapper: Optional[ConditionMapper] = None,
) -> List[DraftingJob]:
    """Parse the SC template and assemble one GC-centric :class:`DraftingJob` per article.

    Every stage is injectable, so supporting a new SC input format only requires
    passing a different :class:`SpecialConditionsParser`; the rest is unchanged.
    """
    sc_parser = sc_parser or StructuredTextParser()
    mapper = mapper or ConditionMapper()
    sc_sections = sc_parser.parse(parsed_document_to_sc_input(special_conditions))
    mappings = mapper.map(sc_sections)
    jobs = DraftingJobBuilder(gc_index).build(mappings)
    logger.info("Built %d drafting job(s) from %d SC mapping(s).", len(jobs), len(mappings))
    return jobs
