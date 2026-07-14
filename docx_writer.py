"""Render the two-pass drafting result into a Word (.docx) document.

The drafted articles are written with the same heading/body structure as the
parsed treaty templates: each article number + heading becomes a Word heading
and the clause text becomes body paragraphs.  Heading and body styling (paragraph
style, font, size, weight, alignment) is taken from the General Conditions
template the articles were drafted from, so the output mirrors that template.

Uses :mod:`python-docx`, so it can *write* the document on any OS without MS Word
installed (the Word/COM dependency only applies to *reading* .docx templates).
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, Optional

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from models import Formatting, ParsedDocument
from special_conditions.models import DraftingResult

# A drafted heading line, e.g. "2.1. Business Covered" or "3. Policy Terms".
_HEADING_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)*)\.\s+(?P<title>.+)$")
_MAX_HEADING_DEPTH = 9  # Word ships built-in "Heading 1".."Heading 9".

_ALIGNMENT = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}


def _is_meaningful(formatting: Formatting) -> bool:
    """True if a Formatting carries any style/font we can reproduce."""
    return bool(formatting.style_name or formatting.font_name or formatting.font_size_pt)


def _collect_template_formatting(
    template: Optional[ParsedDocument],
) -> "tuple[Dict[int, Formatting], Optional[Formatting]]":
    """Sample a heading Formatting per depth and one body Formatting from a template."""
    headings: Dict[int, Formatting] = {}
    body: Optional[Formatting] = None
    if template is None:
        return headings, body

    for node in template.iter_nodes():
        if node.depth not in headings and _is_meaningful(node.heading_formatting):
            headings[node.depth] = node.heading_formatting
        if body is None:
            for block in node.content:
                if block.kind == "paragraph" and _is_meaningful(block.formatting):
                    body = block.formatting
                    break
    return headings, body


def _apply_formatting(paragraph, run, formatting: Optional[Formatting]) -> None:
    """Apply a captured template Formatting to a python-docx paragraph/run."""
    if formatting is None:
        return
    if formatting.font_name:
        run.font.name = formatting.font_name
    if formatting.font_size_pt:
        run.font.size = Pt(formatting.font_size_pt)
    if formatting.bold is not None:
        run.font.bold = formatting.bold
    if formatting.italic is not None:
        run.font.italic = formatting.italic
    if formatting.underline is not None:
        run.font.underline = formatting.underline
    alignment = _ALIGNMENT.get(formatting.alignment or "")
    if alignment is not None:
        paragraph.alignment = alignment


class DraftedDocxWriter:
    """Writes drafted articles into a styled Word document mirroring a template."""

    def __init__(
        self,
        template: Optional[ParsedDocument] = None,
        title: str = "Special Conditions",
    ) -> None:
        self._headings, self._body = _collect_template_formatting(template)
        self._title = title

    def write(self, drafts: Iterable[DraftingResult], output_path) -> str:
        """Render ``drafts`` into a .docx at ``output_path`` and return the path."""
        document = Document()
        document.add_heading(self._title, level=0)
        for draft in drafts:
            self._write_draft(document, draft)
        document.save(str(output_path))
        return str(output_path)

    # -- per-draft rendering --------------------------------------------------

    def _write_draft(self, document, draft: DraftingResult) -> None:
        if draft.skipped or not draft.clause_text.strip():
            self._write_placeholder(document, draft)
            return
        for raw_line in draft.clause_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            match = _HEADING_RE.match(line)
            if match:
                self._add_heading(document, line, _heading_depth(match.group("num")))
            else:
                self._add_body(document, line)

    def _write_placeholder(self, document, draft: DraftingResult) -> None:
        """Keep skipped/empty articles in the document with a traceable note."""
        gc = draft.request.general_condition
        heading = f"{gc.article}. {gc.title}".strip().rstrip(".") or f"Article {draft.article}"
        self._add_heading(document, heading, depth=1)
        paragraph = document.add_paragraph()
        run = paragraph.add_run(f"[No draft produced: {draft.error or 'unknown reason'}]")
        run.italic = True

    def _add_heading(self, document, text: str, depth: int) -> None:
        formatting = self._headings.get(depth)
        fallback = f"Heading {min(depth, _MAX_HEADING_DEPTH)}"
        # Prefer the template's own paragraph style; fall back to the built-in
        # heading level when that style is not defined in a fresh document.
        style = formatting.style_name if (formatting and formatting.style_name) else fallback
        try:
            paragraph = document.add_paragraph(style=style)
        except KeyError:
            paragraph = document.add_paragraph(style=fallback)
        run = paragraph.add_run(text)
        _apply_formatting(paragraph, run, formatting)

    def _add_body(self, document, text: str) -> None:
        paragraph = document.add_paragraph()
        run = paragraph.add_run(text)
        _apply_formatting(paragraph, run, self._body)


def _heading_depth(number: str) -> int:
    return min(number.count(".") + 1, _MAX_HEADING_DEPTH)


def write_drafted_docx(
    result,
    output_path,
    template: Optional[ParsedDocument] = None,
    title: str = "Special Conditions",
) -> str:
    """Write a ``TwoPassResult``'s drafts to a .docx and return the output path.

    ``template`` is the parsed General Conditions document whose heading/body
    formatting the output mirrors.
    """
    return DraftedDocxWriter(template=template, title=title).write(
        result.drafts, output_path
    )
