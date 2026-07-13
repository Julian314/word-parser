"""Pydantic data models for the reinsurance treaty template pipeline.

This module is deliberately **pure data** and has no dependency on Windows,
MS Word or ``pywin32``.  That keeps the schema importable and unit-testable on
any platform, while the Word-specific extraction lives in :mod:`extractor`.

The models describe the parsed *General Conditions* (GC) and *Special
Conditions* (SC) Word templates in a structure that is convenient for the
downstream multi-pass LLM drafting steps:

* the **hierarchy** of numbered articles/clauses (for structure matching),
* the **resolved numbering** exactly as Word renders it (for citation and to
  reproduce the GC article numbers),
* per-paragraph **formatting** (so the generated SC can match GC styling),
* stable **node ids** (anchors for source-citation tracing), and
* document-level **provenance** (hash, timestamps, versions) for auditability.

Bump :data:`SCHEMA_VERSION` whenever the serialized shape changes so that a
JSON file produced by an older version can be detected and re-generated.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Iterator, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import Annotated

# Increment on any breaking change to the serialized JSON layout below.
SCHEMA_VERSION = "1.0.0"


class DocumentType(str, Enum):
    """The role a document plays in the treaty drafting pipeline."""

    GENERAL_CONDITIONS = "GC"
    SPECIAL_CONDITIONS = "SC"
    TERMS_SHEET = "TERMS"
    OTHER = "OTHER"


class Formatting(BaseModel):
    """A snapshot of paragraph-level formatting.

    Values are captured at the paragraph level (the dominant formatting) rather
    than per character/run.  Boolean attributes are **tri-state**: ``True`` /
    ``False`` when uniform across the paragraph and ``None`` when Word reports
    the value as "mixed"/undefined.  This granularity is what a template needs
    to reproduce heading and body styling; inline run-level styling can be added
    later without breaking the schema (see :data:`SCHEMA_VERSION`).
    """

    style_name: Optional[str] = Field(
        default=None, description="Localized Word paragraph style name, e.g. 'Heading 1'."
    )
    font_name: Optional[str] = Field(default=None, description="Font family, e.g. 'Calibri'.")
    font_size_pt: Optional[float] = Field(default=None, description="Font size in points.")
    bold: Optional[bool] = Field(default=None, description="True/False, or None if mixed.")
    italic: Optional[bool] = Field(default=None, description="True/False, or None if mixed.")
    underline: Optional[bool] = Field(default=None, description="True/False, or None if mixed.")
    alignment: Optional[Literal["left", "center", "right", "justify"]] = Field(
        default=None, description="Paragraph alignment, if determinable."
    )


class ParagraphBlock(BaseModel):
    """A run of body text (non-heading) attached to a node."""

    kind: Literal["paragraph"] = "paragraph"
    text: str
    formatting: Formatting = Field(default_factory=Formatting)


class TableBlock(BaseModel):
    """A table captured as a grid of cell texts, preserving row/column shape."""

    kind: Literal["table"] = "table"
    rows: List[List[str]] = Field(default_factory=list)


class ShapeBlock(BaseModel):
    """Wrapped text extracted from a floating shape / text box.

    In these templates, text boxes and auto-shapes carry the drafting
    instructions that describe what must be written into the section they sit
    in.  They live in Word's separate ``Shapes`` collection (not in the normal
    paragraph flow), so they are captured here and attached to the node whose
    paragraph the shape is anchored to.  This text is a critical input to the
    downstream LLM drafting calls.
    """

    kind: Literal["shape"] = "shape"
    name: str = Field(default="", description="Word shape name, e.g. 'Text Box 3'.")
    text: str = Field(description="The wrapped text contained in the shape.")


# Discriminated union so JSON round-trips back to the correct block type.
ContentBlock = Annotated[
    Union[ParagraphBlock, TableBlock, ShapeBlock], Field(discriminator="kind")
]


class DocumentNode(BaseModel):
    """A single hierarchical section (article / clause) of the document.

    A node is created for every *structural* paragraph (a numbered item or a
    heading-styled paragraph).  All non-structural text and tables that follow
    it, until the next structural paragraph, are collected in :attr:`content`.
    """

    node_id: str = Field(
        default="",
        description="Stable dotted path anchor for citation tracing, e.g. 'GC.1.2'. "
        "Assigned after the tree is built; do not rely on ordering of siblings.",
    )
    depth: int = Field(description="1-based structural depth within the tree.")
    list_string: str = Field(
        default="", description="Numbering exactly as Word renders it, e.g. '1.1', 'a.', '(i)'."
    )
    list_level: int = Field(default=0, description="Word list level (0 when not a list item).")
    outline_level: Optional[int] = Field(
        default=None, description="Word outline level 1-9 (10/None = body text)."
    )
    heading_text: str = Field(description="Text of the numbered/heading line itself.")
    heading_formatting: Formatting = Field(default_factory=Formatting)
    content: List[ContentBlock] = Field(default_factory=list)
    children: List["DocumentNode"] = Field(default_factory=list)

    def add_paragraph(self, text: str, formatting: Formatting) -> None:
        """Attach a body-text paragraph to this node."""
        self.content.append(ParagraphBlock(text=text, formatting=formatting))

    def add_table(self, rows: List[List[str]]) -> None:
        """Attach a table to this node."""
        self.content.append(TableBlock(rows=rows))

    def add_shape(self, text: str, name: str = "") -> None:
        """Attach wrapped shape text (a drafting instruction) to this node."""
        self.content.append(ShapeBlock(name=name, text=text))


class DocumentMetadata(BaseModel):
    """Provenance for one parsed document, enabling auditability and change detection."""

    document_type: DocumentType
    source_filename: str = Field(description="Base name of the source .docx file.")
    content_sha256: str = Field(
        description="SHA-256 of the raw source bytes; changes when the template changes."
    )
    parsed_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of when parsing occurred.",
    )
    schema_version: str = Field(default=SCHEMA_VERSION)
    word_version: Optional[str] = Field(
        default=None, description="MS Word version used to parse, e.g. '16.0'."
    )


class ParsedDocument(BaseModel):
    """A fully parsed template: provenance metadata plus its node hierarchy."""

    metadata: DocumentMetadata
    root_nodes: List[DocumentNode] = Field(default_factory=list)

    def iter_nodes(self) -> Iterator[DocumentNode]:
        """Depth-first traversal over every node in the document."""

        def _walk(nodes: List[DocumentNode]) -> Iterator[DocumentNode]:
            for node in nodes:
                yield node
                yield from _walk(node.children)

        yield from _walk(self.root_nodes)

    def assign_node_ids(self, prefix: str = "") -> None:
        """Assign deterministic dotted-path ids to every node for citation tracing.

        Ids are ordinal (position-based), e.g. ``GC.1``, ``GC.1.2``.  They are
        stable for a given document structure and independent of quirks in the
        rendered numbering.
        """

        def _assign(nodes: List[DocumentNode], parent_id: str) -> None:
            for index, node in enumerate(nodes, start=1):
                node.node_id = f"{parent_id}.{index}" if parent_id else str(index)
                _assign(node.children, node.node_id)

        _assign(self.root_nodes, prefix)


class TemplateLibrary(BaseModel):
    """The yearly, versioned store holding the parsed GC and SC templates.

    Because the templates are constant for a treaty year, this whole object is
    produced once and persisted to a single JSON file that every downstream step
    loads.  It can hold more than two documents (e.g. an OTHER reference), keyed
    by :class:`DocumentType`.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=SCHEMA_VERSION)
    year: Optional[int] = Field(default=None, description="Treaty year these templates apply to.")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    documents: List[ParsedDocument] = Field(default_factory=list)

    def get(self, document_type: DocumentType) -> Optional[ParsedDocument]:
        """Return the parsed document of the given type, or ``None``."""
        return next(
            (d for d in self.documents if d.metadata.document_type == document_type), None
        )

    def upsert(self, document: ParsedDocument) -> None:
        """Insert the document, replacing any existing one of the same type."""
        self.documents = [
            d
            for d in self.documents
            if d.metadata.document_type != document.metadata.document_type
        ]
        self.documents.append(document)


# Resolve the forward reference used in ``DocumentNode.children``.
DocumentNode.model_rebuild()