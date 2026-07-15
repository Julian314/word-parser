"""Render the two-pass drafting result into a Word (.docx) document (Windows-only).

This module drives Microsoft Word directly through the COM automation server
(``pywin32`` / ``win32com.client``) so the generated Special Conditions document
is a **native clone** of the General Conditions template: the exact styles,
theme fonts, headers, footers, page margins and section setup are inherited from
the template file itself rather than reconstructed.  That is only achievable with
a real Word process, which is why this module is Windows-only by design.

Fidelity strategy
-----------------
1. **Clone the template file.** The template ``.docx`` is copied to the output
   path and opened in a dedicated, headless Word process.  Because we start from
   the real file, every style *definition*, header/footer, margin and section
   property already exists in the document exactly as the template author set it.
2. **Empty only the body story.** ``Document.Content.Delete()`` clears the main
   text flow while leaving headers, footers, page setup and style definitions
   untouched -- those live at the section/document level, not in the body runs.
3. **Re-emit the drafted articles using the template's own named styles.** Each
   drafted heading/body line is typed back in and assigned the paragraph *style
   name* sampled from the template (e.g. ``Heading 1``), so Word applies the
   template's exact formatting.  A built-in heading level is used as a fallback
   only if a sampled style name is somehow absent.

The line-classification and style-mapping logic is kept as **pure functions**
(:func:`plan_draft`, :func:`build_style_map`) so it can be unit-tested on any OS;
all COM access is isolated in :class:`TemplateBackedWriter`.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from models import ParsedDocument
from special_conditions.models import DraftingResult

try:  # pragma: no cover - import guard is environment specific
    import win32com.client as _win32com_client
except ImportError:  # pragma: no cover
    _win32com_client = None


# --- MS Word COM constants (defined locally; late-bound COM exposes no enums) ---
_WD_ALERTS_NONE = 0
_MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3  # block macros in opened documents
_WD_FORMAT_DOCX = 16  # wdFormatDocumentDefault -> a plain .docx
_WD_STORY = 6  # Selection.EndKey unit: move to the very end of the document
_WD_UNDERLINE_NONE = 0

# Built-in style IDs are language-independent, unlike style names ("Normal",
# "Title", "Heading 1"), so they are safer as fallbacks on localized Office.
_WD_STYLE_NORMAL = -1
_WD_STYLE_HEADING_1 = -2
_WD_STYLE_TITLE = -63

# A drafted heading line, e.g. "2.1. Business Covered" or "3. Policy Terms".
_HEADING_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)*)\.\s+(?P<title>.+)$")
_MAX_HEADING_DEPTH = 9  # Word ships built-in "Heading 1".."Heading 9".

# Roles a rendered line can play; each maps to a template paragraph style.
_ROLE_TITLE = "title"
_ROLE_HEADING = "heading"
_ROLE_BODY = "body"


@dataclass
class RenderedBlock:
    """One paragraph to emit: its style role, structural depth and text.

    ``italic`` forces direct italic formatting on top of the paragraph style and
    is used for the traceable note left in place of a skipped/empty article.
    """

    role: str
    depth: int
    text: str
    italic: bool = False


def _heading_depth(number: str) -> int:
    """Map a dotted article number ('3', '2.1') to a 1-based heading depth."""
    return min(number.count(".") + 1, _MAX_HEADING_DEPTH)


def plan_draft(draft: DraftingResult) -> List[RenderedBlock]:
    """Turn one drafted article into an ordered list of paragraphs to write.

    Numbered lines ("3. Policy Terms", "3.1. Duration") become headings at the
    matching depth; every other non-empty line becomes body text.  A skipped or
    empty article is preserved as a heading plus an italic, traceable note so no
    article silently disappears from the assembled document.
    """
    blocks: List[RenderedBlock] = []
    if draft.skipped or not draft.clause_text.strip():
        gc = draft.request.general_condition
        heading = f"{gc.article}. {gc.title}".strip().rstrip(".") or f"Article {draft.article}"
        blocks.append(RenderedBlock(_ROLE_HEADING, 1, heading))
        blocks.append(
            RenderedBlock(
                _ROLE_BODY,
                1,
                f"[No draft produced: {draft.error or 'unknown reason'}]",
                italic=True,
            )
        )
        return blocks

    for raw_line in draft.clause_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _HEADING_RE.match(line)
        if match:
            blocks.append(RenderedBlock(_ROLE_HEADING, _heading_depth(match.group("num")), line))
        else:
            blocks.append(RenderedBlock(_ROLE_BODY, 1, line))
    return blocks


def build_style_map(
    template: Optional[ParsedDocument],
) -> "Tuple[Dict[int, str], Optional[str]]":
    """Sample a paragraph *style name* per heading depth and one body style.

    Returns ``(heading_styles, body_style)`` where ``heading_styles`` maps a
    1-based depth to the template's paragraph style name for that level and
    ``body_style`` is the style name of the first body paragraph found.  These
    names are looked up in the cloned template document at write time, so Word
    reproduces the template's exact formatting.
    """
    heading_styles: Dict[int, str] = {}
    body_style: Optional[str] = None
    if template is None:
        return heading_styles, body_style

    for node in template.iter_nodes():
        style_name = node.heading_formatting.style_name
        if node.depth not in heading_styles and style_name:
            heading_styles[node.depth] = style_name
        if body_style is None:
            for block in node.content:
                if block.kind == "paragraph" and block.formatting.style_name:
                    body_style = block.formatting.style_name
                    break
    return heading_styles, body_style


class TemplateBackedWriter:
    """Write drafted articles into a native clone of a Word template (Windows-only).

    All Microsoft Word COM automation is confined to this class.  The template
    ``.docx`` is cloned to the output path and re-populated in place so the
    generated document keeps the template's styles, headers, footers, margins and
    section setup with full fidelity.
    """

    def __init__(
        self,
        template_path: str,
        heading_styles: Optional[Dict[int, str]] = None,
        body_style: Optional[str] = None,
        title: str = "Special Conditions",
    ) -> None:
        self._template_path = template_path
        self._heading_styles = heading_styles or {}
        self._body_style = body_style
        self._title = title

    # -- public API -----------------------------------------------------------

    def write(self, drafts: Iterable[DraftingResult], output_path) -> str:
        """Render ``drafts`` into a .docx at ``output_path`` and return the path."""
        if _win32com_client is None:
            raise RuntimeError(
                "pywin32 is not available. Rendering the drafted document requires "
                "Windows with MS Word installed and `pip install pywin32`."
            )

        template_path = os.path.abspath(self._template_path)
        if not os.path.isfile(template_path):
            raise FileNotFoundError(f"Template .docx not found: {template_path}")
        output_path = os.path.abspath(str(output_path))
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

        # Clone the template so every style, header/footer, margin and section
        # property is inherited natively rather than reconstructed.
        shutil.copyfile(template_path, output_path)

        blocks: List[RenderedBlock] = []
        if self._title:
            blocks.append(RenderedBlock(_ROLE_TITLE, 0, self._title))
        for draft in drafts:
            blocks.extend(plan_draft(draft))

        self._write_with_word(output_path, blocks)
        return output_path

    # -- COM implementation ---------------------------------------------------

    def _write_with_word(self, output_path: str, blocks: List[RenderedBlock]) -> None:
        # DispatchEx starts a separate, dedicated Word process for isolation so
        # we never disturb a Word window the user already had open.
        app = _win32com_client.DispatchEx("Word.Application")
        app.Visible = False
        app.DisplayAlerts = _WD_ALERTS_NONE
        try:
            app.AutomationSecurity = _MSO_AUTOMATION_SECURITY_FORCE_DISABLE
        except Exception:  # pragma: no cover - property missing on some builds
            pass

        document = None
        try:
            document = app.Documents.Open(
                output_path,
                ConfirmConversions=False,
                ReadOnly=False,
                AddToRecentFiles=False,
            )
            # Empty only the body story; headers, footers, page setup and style
            # definitions live at the section/document level and are preserved.
            document.Content.Delete()

            selection = app.Selection
            selection.EndKey(_WD_STORY)  # position the caret at the document end

            for index, block in enumerate(blocks):
                self._emit_block(document, selection, block, first=index == 0)

            document.SaveAs2(output_path, FileFormat=_WD_FORMAT_DOCX)
        finally:
            if document is not None:
                try:
                    document.Close(SaveChanges=False)
                except Exception:  # pragma: no cover - best-effort teardown
                    pass
            try:
                app.Quit(SaveChanges=False)
            except Exception:  # pragma: no cover - best-effort teardown
                pass

    def _emit_block(self, document, selection, block: RenderedBlock, first: bool) -> None:
        """Type one paragraph and apply its template style (+ optional italic)."""
        if not first:
            selection.TypeParagraph()
        self._apply_style(document, selection, block)
        # Clear direct character formatting so no previous run-level overrides
        # leak into this paragraph (e.g. Title formatting carrying into body).
        try:
            selection.Font.Reset()
        except Exception:  # pragma: no cover - depends on Office build
            selection.Font.Bold = False
            selection.Font.Italic = False
            selection.Font.Underline = _WD_UNDERLINE_NONE
        selection.Font.Italic = block.italic
        selection.TypeText(block.text)

    def _apply_style(self, document, selection, block: RenderedBlock) -> None:
        """Apply the template style for ``block``'s role, with a safe fallback."""
        name, fallback_name, fallback_id = self._resolve_style(block)
        for candidate in (name, fallback_name):
            if not candidate:
                continue
            try:
                selection.Style = document.Styles(candidate)
                return
            except Exception:  # style name absent in this document -> try fallback
                continue
        # Final fallback via language-independent built-in style id.
        try:
            selection.Style = document.Styles(fallback_id)
            return
        except Exception as exc:
            raise RuntimeError(
                f"Could not apply any style for block role={block.role!r}, depth={block.depth}."
            ) from exc

    def _resolve_style(self, block: RenderedBlock) -> "Tuple[Optional[str], str, int]":
        """Return ``(preferred_name, fallback_name, fallback_builtin_id)``."""
        if block.role == _ROLE_TITLE:
            return "Title", "Heading 1", _WD_STYLE_TITLE
        if block.role == _ROLE_HEADING:
            depth = min(block.depth, _MAX_HEADING_DEPTH)
            return self._heading_styles.get(depth), f"Heading {depth}", _WD_STYLE_HEADING_1 - (depth - 1)
        return self._body_style, "Normal", _WD_STYLE_NORMAL


def write_drafted_docx(
    result,
    output_path,
    template: Optional[ParsedDocument] = None,
    template_path: Optional[str] = None,
    title: str = "Special Conditions",
) -> str:
    """Write a ``TwoPassResult``'s drafts into a native clone of the GC template.

    ``template_path`` is the General Conditions ``.docx`` whose styling the output
    must mirror exactly; it is required because native fidelity is achieved by
    cloning that file in Word.  ``template`` is the already-parsed version of the
    same document and is used only to map heading depths to the template's
    paragraph style names.
    """
    if template_path is None:
        raise ValueError(
            "template_path is required: native Word rendering clones the General "
            "Conditions .docx to preserve its exact formatting."
        )
    heading_styles, body_style = build_style_map(template)
    return TemplateBackedWriter(
        template_path=template_path,
        heading_styles=heading_styles,
        body_style=body_style,
        title=title,
    ).write(result.drafts, output_path)
