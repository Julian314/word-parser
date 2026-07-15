"""Word (.docx) template extraction for the treaty drafting pipeline.

The module is split into three responsibilities so the tricky, non-portable
part is isolated and the rest stays testable:

1. :class:`WordApplication` - a hardened context manager around the MS Word COM
   automation server (Windows-only).
2. :func:`iter_raw_paragraphs` - turns an open Word document into a flat stream
   of :class:`RawParagraph` records (Windows-only, all COM access lives here).
3. :class:`HierarchyBuilder` - a **pure**, platform-independent function that
   turns that flat stream into a :class:`~models.DocumentNode` tree.  It can be
   unit-tested on any OS with synthetic records.

:class:`DocxTemplateParser` wires the three together into a single
``parse()`` -> :class:`~models.ParsedDocument` call.

``pywin32`` is imported lazily so this module can be imported (and the pure
logic tested) on non-Windows machines; a clear error is raised only if Word is
actually needed.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple

from models import (
    DocumentMetadata,
    DocumentNode,
    DocumentType,
    Formatting,
    ParsedDocument,
    ShapeBlock,
    TableBlock,
)

try:  # pragma: no cover - import guard is environment specific
    import win32com.client as _win32com_client
except ImportError:  # pragma: no cover
    _win32com_client = None


# --- MS Word COM constants (defined locally; late-bound COM exposes no enums) ---
_WD_ALERTS_NONE = 0
_MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3  # block macros in opened documents
_WD_INFORMATION_WITH_IN_TABLE = 12  # Range.Information() key: paragraph is in a table
_WD_OUTLINE_LEVEL_BODY_TEXT = 10  # OutlineLevel value meaning "not a heading"
_WD_UNDEFINED = 9999999  # COM sentinel returned for "mixed"/undefined properties
_WD_ALIGNMENT = {0: "left", 1: "center", 2: "right", 3: "justify"}
_MSO_GROUP = 6  # Shape.Type value for a grouped shape (holds child shapes)

# A hierarchical *article* number has at least two dot-separated numeric groups
# (e.g. '8.1', '8.2.3').  A single-level marker ('1.', 'a.', '(i)') does not and,
# inside body text, denotes an ordinary list item rather than an article heading.
_MULTILEVEL_NUMBER_RE = re.compile(r"\d+\.\d+")
_NUMBER_GROUP_RE = re.compile(r"\d+")

# Word control characters: \r paragraph mark, \x07 cell mark, \x0b soft break,
# \f page break.  Stripped so downstream text is clean.
_CONTROL_CHARS = re.compile(r"[\r\x07\x0b\f]")


def _clean_word_text(text: str) -> str:
    """Remove Word's internal control markers and surrounding whitespace."""
    return _CONTROL_CHARS.sub("", text or "").strip()


def _clean_shape_text(text: str) -> str:
    """Clean shape text while preserving its internal line/paragraph breaks.

    Unlike body paragraphs, a text box usually holds several lines that matter
    as a block, so Word paragraph marks (``\\r``) and soft breaks (``\\x0b``)
    are converted to newlines rather than stripped.
    """
    if not text:
        return ""
    text = text.replace("\x07", "").replace("\f", "")
    text = text.replace("\r", "\n").replace("\x0b", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def file_sha256(path: str) -> str:
    """Return the SHA-256 hex digest of a file's raw bytes (streamed in chunks)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class RawParagraph:
    """A flat, COM-free record of one paragraph, table, or shape from Word.

    This is the hand-off boundary between the Windows-specific extraction and
    the pure tree builder.  Exactly one payload is set per record: ``text`` (a
    normal/heading paragraph), ``table`` (a whole table), or ``shape`` (the
    wrapped text of a floating shape / text box), emitted at its position in the
    document flow.
    """

    text: str = ""
    list_string: str = ""
    list_level: int = 0
    outline_level: Optional[int] = None
    formatting: Formatting = field(default_factory=Formatting)
    table: Optional[TableBlock] = None
    shape: Optional[ShapeBlock] = None


class WordApplication:
    """Context manager owning a dedicated, headless MS Word process.

    Uses ``DispatchEx`` to start an isolated Word instance (so we never quit a
    Word window the user already had open) and disables alerts and macros for
    safe, unattended automation.  The process is always terminated on exit, even
    if extraction raises.
    """

    def __init__(self) -> None:
        self._app = None

    def __enter__(self):
        if _win32com_client is None:
            raise RuntimeError(
                "pywin32 is not available. Word extraction requires Windows with "
                "MS Word installed and `pip install pywin32`."
            )
        # DispatchEx starts a separate, dedicated Word process for isolation.
        self._app = _win32com_client.DispatchEx("Word.Application")
        self._app.Visible = False
        self._app.DisplayAlerts = _WD_ALERTS_NONE
        try:
            self._app.AutomationSecurity = _MSO_AUTOMATION_SECURITY_FORCE_DISABLE
        except Exception:  # pragma: no cover - property missing on some builds
            pass
        return self._app

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._app is not None:
            try:
                self._app.Quit(SaveChanges=False)
            except Exception:  # pragma: no cover - best-effort teardown
                pass
            finally:
                self._app = None


def _tri_state(value) -> Optional[bool]:
    """Map a Word boolean-ish property to True / False / None (mixed)."""
    if value == _WD_UNDEFINED:
        return None
    return bool(value)


def _extract_formatting(paragraph) -> Formatting:
    """Read paragraph-level style and font attributes via COM."""
    rng = paragraph.Range
    font = rng.Font

    size = font.Size
    font_size = None if size in (None, _WD_UNDEFINED) else float(size)

    try:
        style_name = str(paragraph.Style.NameLocal)
    except Exception:  # pragma: no cover - defensive against odd styles
        style_name = None

    try:
        alignment = _WD_ALIGNMENT.get(int(paragraph.Alignment))
    except Exception:  # pragma: no cover
        alignment = None

    return Formatting(
        style_name=style_name,
        font_name=(str(font.Name) or None),
        font_size_pt=font_size,
        bold=_tri_state(font.Bold),
        italic=_tri_state(font.Italic),
        # Font.Underline is an enum: 0 = none, 9999999 = mixed, else a style.
        underline=(None if font.Underline == _WD_UNDEFINED else bool(font.Underline)),
        alignment=alignment,
    )


def _extract_table(table) -> TableBlock:
    """Read a Word table into a rectangular grid of cleaned cell texts.

    Merged cells can make row/cell iteration raise; failures are tolerated so a
    problematic table degrades gracefully instead of aborting the whole parse.
    """
    rows: List[List[str]] = []
    try:
        for row in table.Rows:
            cells: List[str] = []
            try:
                for cell in row.Cells:
                    cells.append(_clean_word_text(cell.Range.Text))
            except Exception:  # pragma: no cover - merged/complex cells
                pass
            rows.append(cells)
    except Exception:  # pragma: no cover - merged/complex rows
        pass
    return TableBlock(rows=rows)


def _iter_shape_text_blocks(shape) -> Iterator[ShapeBlock]:
    """Yield a :class:`ShapeBlock` for a shape's wrapped text, recursing groups.

    Grouped shapes hold their text on the child items rather than the group, so
    groups are traversed recursively.  Any shape that raises or has no text is
    skipped so one odd shape never aborts the parse.
    """
    try:
        is_group = int(shape.Type) == _MSO_GROUP
    except Exception:  # pragma: no cover - some shapes expose no Type
        is_group = False

    if is_group:
        try:
            for child in shape.GroupItems:
                yield from _iter_shape_text_blocks(child)
        except Exception:  # pragma: no cover - defensive
            pass
        return

    try:
        frame = shape.TextFrame
        if frame.HasText:
            text = _clean_shape_text(str(frame.TextRange.Text))
            if text:
                try:
                    name = str(shape.Name)
                except Exception:  # pragma: no cover
                    name = ""
                yield ShapeBlock(name=name, text=text)
    except Exception:  # pragma: no cover - shape has no text frame
        pass


def _collect_shapes(doc) -> List[Tuple[int, ShapeBlock]]:
    """Collect all shape text blocks paired with their anchor position.

    The anchor's character offset lets the caller interleave each shape into the
    paragraph stream at the point it is anchored, so its text attaches to the
    correct section.  The list is sorted by that offset.
    """
    records: List[Tuple[int, ShapeBlock]] = []
    try:
        shapes = doc.Shapes
    except Exception:  # pragma: no cover - document exposes no Shapes
        return records

    for shape in shapes:
        try:
            anchor_start = int(shape.Anchor.Start)
        except Exception:  # pragma: no cover - unanchored -> place at start
            anchor_start = 0
        for block in _iter_shape_text_blocks(shape):
            records.append((anchor_start, block))

    records.sort(key=lambda record: record[0])
    return records


def iter_raw_paragraphs(doc) -> Iterator[RawParagraph]:
    """Yield :class:`RawParagraph` records from an open Word document.

    Emits body/heading paragraphs, tables, and the wrapped text of floating
    shapes.  Tables are emitted once at the position of their first paragraph
    (their cell paragraphs are skipped).  Shapes live in a separate Word
    collection; each is interleaved right after the paragraph it is anchored to,
    so its text attaches to the correct section.  All MS Word COM access is
    confined to this function.
    """
    shapes = _collect_shapes(doc)
    shape_index = 0
    shape_count = len(shapes)
    seen_tables: set[int] = set()

    for para in doc.Paragraphs:
        rng = para.Range
        para_end = int(rng.End)

        if rng.Information(_WD_INFORMATION_WITH_IN_TABLE):
            table = rng.Tables(1)
            key = int(table.Range.Start)
            if key not in seen_tables:
                seen_tables.add(key)
                yield RawParagraph(table=_extract_table(table))
        else:
            text = _clean_word_text(rng.Text)
            if text:
                yield RawParagraph(
                    text=text,
                    list_string=str(rng.ListFormat.ListString or ""),
                    list_level=int(rng.ListFormat.ListLevelNumber or 0),
                    outline_level=int(para.OutlineLevel),
                    formatting=_extract_formatting(para),
                )

        # Interleave any shapes anchored within this paragraph so their wrapped
        # text attaches to the section this paragraph belongs to.
        while shape_index < shape_count and shapes[shape_index][0] < para_end:
            yield RawParagraph(shape=shapes[shape_index][1])
            shape_index += 1

    # Flush shapes anchored past the final paragraph (e.g. at the end mark).
    while shape_index < shape_count:
        yield RawParagraph(shape=shapes[shape_index][1])
        shape_index += 1


class HierarchyBuilder:
    """Builds a node tree from a flat :class:`RawParagraph` stream (pure logic).

    A paragraph is treated as *structural* (i.e. it starts a new node) when it
    is a numbered list item, or - when ``treat_heading_styles_as_structural`` is
    enabled - when it uses a heading outline level / style.  Non-structural
    paragraphs and tables are attached to the current node's content.

    The builder has no dependency on Word or Windows and is fully unit-testable.
    """

    def __init__(self, treat_heading_styles_as_structural: bool = True) -> None:
        self.treat_heading_styles_as_structural = treat_heading_styles_as_structural

    @staticmethod
    def _is_heading_style(style_name: Optional[str]) -> bool:
        return bool(style_name) and style_name.strip().lower().startswith("heading")

    def _is_article_heading(self, raw: RawParagraph) -> bool:
        """Whether a *numbered* paragraph belongs to the article numbering.

        Genuine article headings are either marked by Word as headings (a
        heading outline level or a ``Heading`` style) or carry a hierarchical
        dotted number such as ``8.1``.  A single-level body-list marker
        (``1.``, ``a.``, ``(i)``) sitting in body text is an ordinary list item
        and must stay *content*: otherwise it - and every article after it - is
        torn out of the article it belongs to.
        """
        is_heading_outline = (
            raw.outline_level is not None
            and raw.outline_level < _WD_OUTLINE_LEVEL_BODY_TEXT
        )
        if is_heading_outline or self._is_heading_style(raw.formatting.style_name):
            return True
        return bool(_MULTILEVEL_NUMBER_RE.search(raw.list_string))

    def _is_structural(self, raw: RawParagraph) -> bool:
        if raw.list_string:
            return self._is_article_heading(raw)
        if not self.treat_heading_styles_as_structural:
            return False
        is_heading_outline = (
            raw.outline_level is not None
            and raw.outline_level < _WD_OUTLINE_LEVEL_BODY_TEXT
        )
        return is_heading_outline and self._is_heading_style(raw.formatting.style_name)

    @staticmethod
    def _depth(raw: RawParagraph) -> int:
        """Unified 1-based depth: dotted article level, else list/outline level."""
        if raw.list_string:
            groups = _NUMBER_GROUP_RE.findall(raw.list_string)
            # A dotted article number ('8.2.3') encodes its own depth; a plain
            # single-level marker falls back to Word's list level.
            if len(groups) >= 2:
                return len(groups)
            return max(1, raw.list_level)
        if raw.outline_level is not None and raw.outline_level < _WD_OUTLINE_LEVEL_BODY_TEXT:
            return raw.outline_level
        return 1

    def build(self, raw_paragraphs: Iterator[RawParagraph]) -> List[DocumentNode]:
        # A depth-0 sentinel that anchors the stack and collects any pre-heading
        # (orphan) content that appears before the first structural paragraph.
        sentinel = DocumentNode(depth=0, heading_text="__ROOT__")
        stack: List[DocumentNode] = [sentinel]

        for raw in raw_paragraphs:
            if raw.table is not None:
                stack[-1].content.append(raw.table)
                continue

            if raw.shape is not None:
                stack[-1].content.append(raw.shape)
                continue

            if self._is_structural(raw):
                depth = self._depth(raw)
                node = DocumentNode(
                    depth=depth,
                    list_string=raw.list_string,
                    list_level=raw.list_level,
                    outline_level=raw.outline_level,
                    heading_text=raw.text,
                    heading_formatting=raw.formatting,
                )
                # Unwind to the nearest ancestor shallower than this node.
                while len(stack) > 1 and stack[-1].depth >= depth:
                    stack.pop()
                stack[-1].children.append(node)
                stack.append(node)
            else:
                text = raw.text
                if raw.list_string:
                    # A numbered body-list item that is *not* an article heading
                    # keeps its marker so the list survives in the article body.
                    text = f"{raw.list_string} {text}".strip()
                stack[-1].add_paragraph(text, raw.formatting)

        root_nodes = sentinel.children

        # Preserve any content that appeared before the first heading as an
        # explicit intro node so it is never silently dropped.
        if sentinel.content:
            intro = DocumentNode(depth=1, heading_text="Document Introduction")
            intro.content = sentinel.content
            root_nodes.insert(0, intro)

        return root_nodes


class DocxTemplateParser:
    """Parses a single Word template into a :class:`~models.ParsedDocument`."""

    def __init__(
        self,
        filepath: str,
        document_type: DocumentType,
        treat_heading_styles_as_structural: bool = True,
    ) -> None:
        self.filepath = os.path.abspath(filepath)
        self.document_type = document_type
        self._builder = HierarchyBuilder(treat_heading_styles_as_structural)
        if not os.path.exists(self.filepath):
            raise FileNotFoundError(f"Cannot find document at: {self.filepath}")

    def parse(self) -> ParsedDocument:
        """Open the document in Word, extract it, and build the parsed model."""
        with WordApplication() as word_app:
            word_version = str(getattr(word_app, "Version", "") or "") or None
            doc = word_app.Documents.Open(
                FileName=self.filepath,
                ReadOnly=True,
                AddToRecentFiles=False,
                ConfirmConversions=False,
                Visible=False,
            )
            try:
                root_nodes = self._builder.build(iter_raw_paragraphs(doc))
            finally:
                doc.Close(SaveChanges=False)

        metadata = DocumentMetadata(
            document_type=self.document_type,
            source_filename=os.path.basename(self.filepath),
            content_sha256=file_sha256(self.filepath),
            word_version=word_version,
        )
        parsed = ParsedDocument(metadata=metadata, root_nodes=root_nodes)
        parsed.assign_node_ids(prefix=self.document_type.value)
        return parsed