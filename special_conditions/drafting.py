"""General Conditions resolution and GC-centric drafting-job assembly.

Turns the SC-centric mappings (from :class:`ConditionMapper`) into the GC-centric
bundles Pass 2 needs.  The unit of drafting is a **chapter**: a top-level General
Conditions article.  For each chapter the job carries the whole chapter (its
heading plus every subheader/subclause) together with every Special Conditions
section that maps to any article inside it, so Pass 2 drafts exactly one article
per chapter.

    ParsedDocument(GC) ---> GeneralConditionsIndex ----+
                                                       |
    ParsedDocument(SC) -> parser -> ConditionMapper ---+-> DraftingJobBuilder
                                                                |
                                                                v
                                                 List[DraftingJob]  (one per chapter)

:func:`build_drafting_jobs` wires these stages into a single call.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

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


def _iter_subtree(node: DocumentNode) -> Iterator[DocumentNode]:
    """Yield ``node`` and all of its descendants, depth-first."""
    yield node
    for child in node.children:
        yield from _iter_subtree(child)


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
    """Fast lookup from a GC article number to its resolved template text.

    Alongside the per-article lookup, the index records the **chapter** (the
    top-level article) every article belongs to, so drafting can pull a whole
    chapter - its heading plus all subheaders - as a single unit.
    """

    def __init__(self, document: ParsedDocument) -> None:
        self._by_article: Dict[str, DocumentNode] = {}
        self._chapter_of: Dict[str, str] = {}
        self._chapter_nodes: Dict[str, DocumentNode] = {}
        for root in document.root_nodes:
            chapter = normalize_article(root.list_string)
            if chapter and chapter not in self._chapter_nodes:
                self._chapter_nodes[chapter] = root
            for node in _iter_subtree(root):
                key = normalize_article(node.list_string)
                if not key:
                    continue
                # Keep the first (outermost) node for a given number.
                if key not in self._by_article:
                    self._by_article[key] = node
                # Every article maps to its top-level chapter (itself if it has none).
                self._chapter_of.setdefault(key, chapter or key)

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

    def chapter_of(self, article: str) -> str:
        """Return the top-level chapter number the given article belongs to."""
        key = normalize_article(article)
        return self._chapter_of.get(key, key)

    def resolve_chapter(self, chapter: str) -> GeneralConditionArticle:
        """Resolve a whole chapter: the top-level article incl. all subheaders.

        Falls back to :meth:`resolve` when ``chapter`` is not a known top-level
        article (e.g. an SC template references an article absent from the GC).
        """
        key = normalize_article(chapter)
        node = self._chapter_nodes.get(key)
        if node is None:
            return self.resolve(chapter)
        return GeneralConditionArticle(
            article=key,
            title=node.heading_text,
            text=render_node_text(node),
            found=True,
        )


class DraftingJobBuilder:
    """Groups SC-centric mappings into one GC-centric drafting job per chapter."""

    def __init__(self, gc_index: GeneralConditionsIndex) -> None:
        self._gc_index = gc_index

    def build(self, mappings: List[ConditionMapping]) -> List[DraftingJob]:
        grouped: Dict[str, List[ConditionMapping]] = {}
        for mapping in mappings:
            # Attach the mapping to the chapter of every GC article it references.
            for chapter in self._mapping_chapters(mapping):
                bucket = grouped.setdefault(chapter, [])
                if mapping not in bucket:
                    bucket.append(mapping)

        jobs = [
            DraftingJob(
                general_condition=self._gc_index.resolve_chapter(chapter),
                related_special_conditions=grouped[chapter],
            )
            for chapter in sorted(grouped, key=_article_sort_key)
        ]
        if not jobs:
            logger.warning("No GC<->SC drafting jobs were produced.")
        return jobs

    def _mapping_chapters(self, mapping: ConditionMapping) -> List[str]:
        """The distinct chapters referenced by a mapping, in first-seen order."""
        chapters = (self._gc_index.chapter_of(a) for a in mapping.general_condition_articles)
        return list(dict.fromkeys(chapters))


def parse_condition_mappings(
    special_conditions: ParsedDocument,
    sc_parser: Optional[SpecialConditionsParser] = None,
    mapper: Optional[ConditionMapper] = None,
) -> List[ConditionMapping]:
    """Parse the SC template into flat GC<->SC :class:`ConditionMapping` records.

    Injectable stages keep the pipeline open for new SC input formats: only a
    different :class:`SpecialConditionsParser` is needed.
    """
    sc_parser = sc_parser or StructuredTextParser()
    mapper = mapper or ConditionMapper()
    sc_sections = sc_parser.parse(parsed_document_to_sc_input(special_conditions))
    return mapper.map(sc_sections)


def sc_covered_articles(mappings: Iterable[ConditionMapping]) -> Set[str]:
    """The set of GC article numbers referenced by any SC template section."""
    return {
        normalize_article(article)
        for mapping in mappings
        for article in mapping.general_condition_articles
    }


def build_drafting_jobs(
    gc_index: GeneralConditionsIndex,
    special_conditions: ParsedDocument,
    sc_parser: Optional[SpecialConditionsParser] = None,
    mapper: Optional[ConditionMapper] = None,
) -> List[DraftingJob]:
    """Parse the SC template and assemble one :class:`DraftingJob` per chapter.

    A chapter is a top-level GC article; each job carries the whole chapter
    (heading plus all subheaders) and every SC template section that maps to any
    article inside it, so Pass 2 drafts one article per chapter.
    """
    mappings = parse_condition_mappings(special_conditions, sc_parser, mapper)
    jobs = DraftingJobBuilder(gc_index).build(mappings)
    logger.info(
        "Built %d chapter drafting job(s) from %d SC mapping(s).", len(jobs), len(mappings)
    )
    return jobs
