"""High-level service for building and persisting the yearly template store.

:class:`TemplateStore` is the object the pipeline talks to.  It parses the
General Conditions (GC) and Special Conditions (SC) Word templates once, holds
them in a :class:`~models.TemplateLibrary`, and reads/writes that library as a
single JSON file.  Because the templates are constant for a treaty year, this is
normally run once per year; :meth:`TemplateStore.is_current` lets callers skip
re-parsing when nothing changed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, Optional

from extractor import DocxTemplateParser
from models import DocumentType, ParsedDocument, TemplateLibrary

logger = logging.getLogger(__name__)


class TemplateStore:
    """Builds, saves and loads the parsed GC/SC template library."""

    def __init__(self, library: Optional[TemplateLibrary] = None) -> None:
        self.library = library if library is not None else TemplateLibrary()

    # -- construction ---------------------------------------------------------

    def add_document(self, filepath: str, document_type: DocumentType) -> ParsedDocument:
        """Parse a single Word template and add it to the library."""
        logger.info("Parsing %s template: %s", document_type.value, filepath)
        parsed = DocxTemplateParser(filepath, document_type).parse()
        self.library.upsert(parsed)
        logger.info(
            "Parsed %s: %d top-level nodes, sha256=%s",
            document_type.value,
            len(parsed.root_nodes),
            parsed.metadata.content_sha256[:12],
        )
        return parsed

    @classmethod
    def build(
        cls,
        gc_path: str,
        sc_path: str,
        year: Optional[int] = None,
    ) -> "TemplateStore":
        """Parse both governing templates into a fresh store."""
        store = cls(TemplateLibrary(year=year))
        store.add_document(gc_path, DocumentType.GENERAL_CONDITIONS)
        store.add_document(sc_path, DocumentType.SPECIAL_CONDITIONS)
        return store

    # -- persistence ----------------------------------------------------------

    def save(self, output_path: str) -> None:
        """Write the library to a pretty-printed JSON file."""
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.library.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Saved template library to %s", path)

    @classmethod
    def load(cls, input_path: str) -> "TemplateStore":
        """Load a previously saved library from JSON."""
        text = Path(input_path).read_text(encoding="utf-8")
        return cls(TemplateLibrary.model_validate_json(text))

    # -- convenience ----------------------------------------------------------

    @property
    def general_conditions(self) -> Optional[ParsedDocument]:
        return self.library.get(DocumentType.GENERAL_CONDITIONS)

    @property
    def special_conditions(self) -> Optional[ParsedDocument]:
        return self.library.get(DocumentType.SPECIAL_CONDITIONS)

    def is_current(self, sources: Dict[DocumentType, str]) -> bool:
        """Return True if every stored document matches the hash of its source file.

        Lets the yearly build be skipped when the input templates are unchanged.
        ``sources`` maps each document type to its current .docx path.
        """
        from hashlib import sha256

        for document_type, filepath in sources.items():
            stored = self.library.get(document_type)
            if stored is None:
                return False
            digest = sha256()
            with open(filepath, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            if digest.hexdigest() != stored.metadata.content_sha256:
                return False
        return True
