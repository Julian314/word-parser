"""Adapters between parsed Word templates and the SC mapping pipeline.

These helpers bridge the output of the DOCX parser (``ParsedDocument`` from
``models.py``) into the text format consumed by ``StructuredTextParser`` and
build readable plain text for prompt fields.
"""

from __future__ import annotations

from typing import List

from models import ParsedDocument


def parsed_document_to_sc_input(document: ParsedDocument) -> str:
    """Convert a parsed Special Conditions document into structured SC input text.

    Output format is compatible with ``special_conditions.parser.StructuredTextParser``:
    numbered headers, standalone GC reference lines, and ``[text]``/``[shape]``
    markers. Shape content is preserved on the same line as ``[shape]``.
    """
    lines: List[str] = []

    def walk(node) -> None:
        heading = f"{node.list_string} {node.heading_text}".strip()
        if heading:
            lines.append(heading)

        for block in node.content:
            if block.kind == "paragraph":
                text = (block.text or "").strip()
                if text:
                    for part in text.splitlines():
                        lines.append(part.strip())
            elif block.kind == "shape":
                shape_text = (block.text or "").strip()
                lines.append(f"[shape] {shape_text}" if shape_text else "[shape]")
            elif block.kind == "table":
                for row in block.rows:
                    row_text = " | ".join((cell or "").strip() for cell in row).strip()
                    if row_text:
                        lines.append(f"[text] {row_text}")

        if node.children:
            lines.append("")
        for child in node.children:
            walk(child)

    for root in document.root_nodes:
        walk(root)
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def parsed_document_to_plain_text(document: ParsedDocument) -> str:
    """Flatten a parsed document into readable plain text."""
    lines: List[str] = []

    def walk(node) -> None:
        heading = f"{node.list_string} {node.heading_text}".strip()
        if heading:
            lines.append(heading)

        for block in node.content:
            if block.kind == "paragraph":
                text = (block.text or "").strip()
                if text:
                    lines.extend(text.splitlines())
            elif block.kind == "shape":
                shape_text = (block.text or "").strip()
                lines.append(f"[shape] {shape_text}" if shape_text else "[shape]")
            elif block.kind == "table":
                for row in block.rows:
                    lines.append(" | ".join(row))

        for child in node.children:
            walk(child)

    for root in document.root_nodes:
        walk(root)
        lines.append("")

    return "\n".join(lines).strip()
