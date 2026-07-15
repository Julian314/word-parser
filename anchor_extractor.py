"""Windows-only extraction of Anchor Treaties from signed Special Conditions .docx.

This is the ``pywin32`` half of the Anchor Treaties feature and the **only**
anchor module that touches MS Word / COM.  It deliberately *reuses* the existing
:class:`~extractor.DocxTemplateParser` - the same hardened, headless COM
automation already used for the GC/SC templates - rather than opening Word a
second, different way.  Two architectural reasons:

* **One COM entry point.** ``DocxTemplateParser`` already owns a dedicated,
  isolated Word process (``DispatchEx``), disables alerts/macros and always
  tears the process down, even on error (see :class:`~extractor.WordApplication`).
  Re-using it means anchors get that same safety and are parsed with identical
  heading / shape / table handling - a signed treaty and the SC template yield
  structurally identical chapters.
* **Clean layering.** All COM access stays behind this boundary; the parsed,
  Windows-free :class:`~models.ParsedDocument` is then handed to the pure
  :class:`~special_conditions.anchors.AnchorStore` for chapter extraction and
  JSON serialization, so nothing downstream depends on Windows.

``pywin32`` is imported lazily *inside* :mod:`extractor`, so importing this
module is safe on any OS; a clear error is raised only if Word is actually
driven (i.e. when :meth:`AnchorTreatyExtractor.extract` runs off-Windows).
"""

from __future__ import annotations

import logging
from typing import Iterable, List, Optional

from extractor import DocxTemplateParser, file_sha256
from models import DocumentType
from special_conditions.anchors import AnchorStore

logger = logging.getLogger(__name__)


class AnchorTreatyExtractor:
    """Parses signed SC ``.docx`` anchors via ``pywin32`` into a serializable store."""

    def __init__(self, *, treat_heading_styles_as_structural: bool = True) -> None:
        # Mirror the template parser's structural heuristic so anchors chapterise
        # exactly like the SC template they are meant to exemplify.
        self._treat_heading_styles_as_structural = treat_heading_styles_as_structural

    def extract_document(self, filepath: str, store: AnchorStore) -> None:
        """Parse one signed SC treaty (COM) and add its chapters to ``store``."""
        logger.info("Parsing anchor treaty: %s", filepath)
        # A signed *final* treaty is itself a Special Conditions document, so it
        # is parsed with the SC document type and the identical COM parser used
        # for the SC template - guaranteeing structurally comparable chapters.
        parsed = DocxTemplateParser(
            filepath,
            DocumentType.SPECIAL_CONDITIONS,
            self._treat_heading_styles_as_structural,
        ).parse()
        # Hash the raw bytes for provenance / future change detection.
        store.add_parsed_document(parsed, content_sha256=file_sha256(filepath))

    def extract(
        self, filepaths: Iterable[str], store: Optional[AnchorStore] = None
    ) -> AnchorStore:
        """Parse every anchor path into an :class:`AnchorStore` (any number)."""
        store = store or AnchorStore()
        paths: List[str] = list(filepaths)
        for filepath in paths:
            self.extract_document(filepath, store)
        logger.info("Extracted %d anchor treaty(ies).", len(paths))
        return store


def build_anchor_store(
    filepaths: Iterable[str], output_json: Optional[str] = None
) -> AnchorStore:
    """Parse anchor ``.docx`` files (pywin32) and optionally persist them to JSON.

    Convenience one-liner for the common "parse these signed treaties and cache
    them" flow::

        build_anchor_store(["2023 SC.docx", "2024 SC.docx"], "anchors.json")
    """
    store = AnchorTreatyExtractor().extract(filepaths)
    if output_json:
        store.save(output_json)
    return store
