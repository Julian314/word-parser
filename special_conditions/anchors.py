"""Anchor Treaties: reuse previously signed Special Conditions as few-shot guides.

This module is the **pure, cross-platform** half of the Anchor Treaties feature
and owns two of the three deliberately separated concerns:

* **JSON serialization** - the pydantic data models (:class:`AnchorChapter`,
  :class:`AnchorTreaty`, :class:`AnchorLibrary`) plus :class:`AnchorStore`, which
  read/write the whole anchor collection as one JSON file.
* **Fuzzy matching** - :class:`AnchorMatcher`, which aligns a General Conditions
  chapter title with the (slightly differently formatted) chapter titles of the
  signed anchors and returns the best few matches, capped for context safety.

The Windows-only ``pywin32`` extraction that *produces* an :class:`AnchorLibrary`
from ``.docx`` files lives in the top-level :mod:`anchor_extractor`; the raw LLM
prompt wiring lives in :mod:`special_conditions.llm_prompts` /
:mod:`special_conditions.clause_drafting`.  Keeping this module free of both COM
and any provider SDK is exactly what lets the store and matcher be unit-tested on
any OS with no MS Word and no network.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import List, Optional, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, Field

# Reuse the top-level, Windows-free template models and the shared node renderer
# so an anchor chapter is extracted with exactly the same logic as every other
# parsed node - one definition of "what a chapter's text is".
from models import SCHEMA_VERSION, ParsedDocument

from .adapters import render_node_text
from .drafting import normalize_article

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data models (the JSON contract).
# ---------------------------------------------------------------------------


class AnchorChapter(BaseModel):
    """One top-level chapter lifted from a signed Special Conditions treaty."""

    number: str = Field(default="", description="Chapter number as Word rendered it, e.g. '1'.")
    title: str = Field(description="Chapter heading text, without numbering.")
    text: str = Field(
        description="Full rendered chapter text (heading + content + subheaders)."
    )
    source: str = Field(default="", description="Filename of the signed treaty it came from.")

    @property
    def label(self) -> str:
        """Number + title, e.g. '1 Scope of the Agreement'."""
        return f"{self.number} {self.title}".strip()


class AnchorTreaty(BaseModel):
    """Every chapter extracted from a single signed Special Conditions document."""

    source_filename: str = Field(description="Base name of the signed .docx file.")
    content_sha256: str = Field(
        default="", description="SHA-256 of the source bytes, for provenance/change detection."
    )
    chapters: List[AnchorChapter] = Field(default_factory=list)


class AnchorLibrary(BaseModel):
    """The persisted collection of every parsed anchor treaty.

    Deliberately a **flat list** of treaties (not keyed by document type like
    :class:`~models.TemplateLibrary`) so it scales to an arbitrary number of
    anchors - the feature's "handle any number of anchors" requirement.
    """

    schema_version: str = Field(default=SCHEMA_VERSION)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    treaties: List[AnchorTreaty] = Field(default_factory=list)

    def all_chapters(self) -> List[AnchorChapter]:
        """Flatten every chapter across every treaty, in insertion order."""
        return [chapter for treaty in self.treaties for chapter in treaty.chapters]


# ---------------------------------------------------------------------------
# Pure extraction transform (parsed document -> anchor chapters).
# ---------------------------------------------------------------------------


def chapters_from_parsed_document(
    document: ParsedDocument, *, source: str
) -> List[AnchorChapter]:
    """Lift the top-level nodes of a parsed SC document into anchor chapters.

    A *chapter* is a top-level node - the very same unit Pass 2 drafts - so its
    heading plus every subheader/clause is rendered to plain text with the shared
    :func:`render_node_text`.  That guarantees an anchor reads exactly like the
    drafted output the LLM is asked to imitate.
    """
    chapters: List[AnchorChapter] = []
    for root in document.root_nodes:
        title = (root.heading_text or "").strip()
        text = render_node_text(root)
        # Skip structurally empty roots (e.g. a stray blank heading) so they
        # never pollute the fuzzy index with un-matchable noise.
        if not title and not text:
            continue
        chapters.append(
            AnchorChapter(
                number=normalize_article(root.list_string),
                title=title,
                text=text,
                source=source,
            )
        )
    return chapters


# ---------------------------------------------------------------------------
# JSON store (build / persist / load), COM-free.
# ---------------------------------------------------------------------------


class AnchorStore:
    """Builds, persists and loads the anchor library as a single JSON file.

    Mirrors :class:`~template_store.TemplateStore` but is intentionally free of
    any ``pywin32`` dependency: it consumes already-parsed
    :class:`~models.ParsedDocument` objects, so the Windows-only extraction stays
    isolated in :mod:`anchor_extractor`.
    """

    def __init__(self, library: Optional[AnchorLibrary] = None) -> None:
        self.library = library if library is not None else AnchorLibrary()

    # -- construction ---------------------------------------------------------

    def add_treaty(self, treaty: AnchorTreaty) -> None:
        """Append one extracted treaty, replacing any earlier one of the same name."""
        self.library.treaties = [
            t for t in self.library.treaties if t.source_filename != treaty.source_filename
        ]
        self.library.treaties.append(treaty)

    def add_parsed_document(
        self, document: ParsedDocument, *, content_sha256: str = ""
    ) -> AnchorTreaty:
        """Extract chapters from a parsed SC document and add them as a treaty."""
        source = document.metadata.source_filename
        treaty = AnchorTreaty(
            source_filename=source,
            content_sha256=content_sha256 or document.metadata.content_sha256,
            chapters=chapters_from_parsed_document(document, source=source),
        )
        self.add_treaty(treaty)
        logger.info("Added anchor treaty %s with %d chapter(s).", source, len(treaty.chapters))
        return treaty

    # -- persistence ----------------------------------------------------------

    def save(self, output_path: str) -> None:
        """Write the library to a pretty-printed JSON file."""
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.library.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Saved %d anchor treaty(ies) to %s", len(self.library.treaties), path)

    @classmethod
    def load(cls, input_path: str) -> "AnchorStore":
        """Load a previously saved anchor library from JSON."""
        text = Path(input_path).read_text(encoding="utf-8")
        return cls(AnchorLibrary.model_validate_json(text))

    # -- convenience ----------------------------------------------------------

    def matcher(self, *, threshold: float = 0.6, limit: int = 3) -> "AnchorMatcher":
        """Build a fuzzy :class:`AnchorMatcher` over this store's chapters."""
        return AnchorMatcher(self.library, threshold=threshold, limit=limit)


# ---------------------------------------------------------------------------
# Fuzzy matching.
# ---------------------------------------------------------------------------

# Split on any run of non-alphanumerics; used to normalise titles before scoring.
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _normalize_title(title: str) -> str:
    """Fold cosmetic Word differences out of a title before comparison.

    The same chapter, coming from different signed files, can differ only in
    casing, punctuation or a leading number ('1. Scope of the Agreement' vs
    'SCOPE OF THE AGREEMENT '). Lower-casing, dropping punctuation and stripping
    any leading pure-numeric tokens makes the similarity score reflect *wording*
    rather than formatting.
    """
    lowered = (title or "").lower()
    tokens = [token for token in _NON_ALNUM_RE.split(lowered) if token]
    # Drop leading chapter numbering that leaked into the heading text.
    while tokens and tokens[0].isdigit():
        tokens.pop(0)
    return " ".join(tokens)


class AnchorMatch(BaseModel):
    """One fuzzy hit: the matched chapter and its similarity score (for auditing)."""

    chapter: AnchorChapter
    score: float = Field(description="difflib similarity ratio in [0, 1].")


class AnchorMatcher:
    """Fuzzy-aligns a GC chapter title to signed anchor chapter titles.

    Architectural choice: ``difflib.SequenceMatcher`` (Python stdlib) is used
    instead of ``fuzzywuzzy``/``RapidFuzz``.  A single normalized-title ratio is
    all that is needed to absorb the "minor Word formatting differences" the spec
    calls out, so pulling in a third-party fuzzy library (and its C extension)
    would be unjustified weight for this pure, dependency-light module.  Titles
    are normalised once up front and cached, so matching is O(number of anchor
    chapters) per drafted chapter.
    """

    def __init__(
        self, library: AnchorLibrary, *, threshold: float = 0.6, limit: int = 3
    ) -> None:
        self._threshold = threshold
        self._limit = limit
        # Pre-normalise every anchor title once so each lookup is a cheap scan.
        self._indexed: List[tuple[str, AnchorChapter]] = [
            (_normalize_title(chapter.title), chapter) for chapter in library.all_chapters()
        ]

    @staticmethod
    def _score(a: str, b: str) -> float:
        """Similarity ratio in [0, 1] between two already-normalised titles."""
        return SequenceMatcher(None, a, b).ratio()

    def match(self, title: str, *, limit: Optional[int] = None) -> List[AnchorMatch]:
        """Return the best anchor chapters for ``title``, ranked by score.

        All anchors whose normalised title scores at or above the threshold are
        considered, then the ranked list is capped: the spec mandates injecting
        *all* matching chapters from *all* anchors but never more than the limit
        (default 3), to keep the few-shot payload inside the model's context.
        """
        target = _normalize_title(title)
        if not target:
            return []

        matches: List[AnchorMatch] = []
        for normalized, chapter in self._indexed:
            if not normalized:
                continue
            score = self._score(target, normalized)
            # Substring safety net: after normalisation, identical wording or one
            # title fully containing the other is always a strong match, even when
            # a length gap would otherwise drag the raw ratio below threshold.
            if normalized == target or target in normalized or normalized in target:
                score = max(score, 0.95)
            if score >= self._threshold:
                matches.append(AnchorMatch(chapter=chapter, score=score))

        # Highest score first; the cap then trims to the context budget.
        matches.sort(key=lambda match: match.score, reverse=True)
        cap = self._limit if limit is None else limit
        top = matches[: max(0, cap)]
        logger.info(
            "Anchor match for %r: kept %d of %d chapter(s) (threshold=%.2f, cap=%d).",
            title,
            len(top),
            len(self._indexed),
            self._threshold,
            cap,
        )
        return top

    def find_matching_chapters(
        self, title: str, *, limit: Optional[int] = None
    ) -> List[AnchorChapter]:
        """Convenience wrapper returning just the ranked, capped chapters."""
        return [match.chapter for match in self.match(title, limit=limit)]


# ---------------------------------------------------------------------------
# Few-shot rendering + the seam ClauseDrafter depends on.
# ---------------------------------------------------------------------------


@runtime_checkable
class AnchorProvider(Protocol):
    """Structural type the drafter depends on, decoupling it from :mod:`difflib`.

    Anything exposing ``find_matching_chapters(title) -> list[AnchorChapter]``
    (the real :class:`AnchorMatcher`, or a test double) can be injected.
    """

    def find_matching_chapters(self, title: str) -> List[AnchorChapter]:
        ...


def render_anchor_examples(chapters: Sequence[AnchorChapter]) -> str:
    """Render retrieved anchor chapters into the few-shot block for the prompt.

    Each chapter becomes a clearly delimited, labelled example so the model can
    tell the reference precedents apart from the live drafting inputs.  Returns
    an empty string when there are no chapters, which keeps the no-anchor prompt
    byte-identical to the original.
    """
    if not chapters:
        return ""
    blocks: List[str] = []
    for index, chapter in enumerate(chapters, start=1):
        provenance = f" (source: {chapter.source})" if chapter.source else ""
        header = f"--- ANCHOR EXAMPLE {index}: {chapter.label}{provenance} ---"
        blocks.append(f"{header}\n{chapter.text}".strip())
    return "\n\n".join(blocks)
