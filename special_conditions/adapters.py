"""Adapters bridging parsed Word documents into the Special Conditions pipeline.

Two renderings of a :class:`~models.ParsedDocument` are provided, sharing one
node-walking core so the logic lives in a single place:

* :func:`parsed_document_to_sc_input` - the tagged, numbered text consumed by
  :class:`~special_conditions.parser.StructuredTextParser`; tables become
  ``[text]`` lines so they survive the round-trip.
* :func:`render_node_text` / :func:`parsed_document_to_plain_text` - readable
  plain text used for the Term Sheet and for General Conditions article bodies.
"""

from __future__ import annotations

from typing import List

from models import DocumentNode, ParsedDocument

from .parser import SHAPE_LINE_SEPARATOR


def _paragraph_lines(text: str) -> List[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def _shape_line(text: str) -> str:
    cleaned = (text or "").strip()
    return f"[shape] {cleaned}" if cleaned else "[shape]"


def _shape_tag_line(text: str) -> str:
    """Serialize a shape as a single tagged line for the structured parser.

    A shape's text may span several lines (e.g. an instruction followed by a
    bullet/numbered list).  The newlines are folded onto one line with
    :data:`SHAPE_LINE_SEPARATOR` so the parser keeps the whole shape as one
    block (and later wraps all of it, list included, in ``{{...}}``); the parser
    restores the newlines.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return "[shape]"
    folded = cleaned.replace(SHAPE_LINE_SEPARATOR, " ").replace("\n", SHAPE_LINE_SEPARATOR)
    return f"[shape] {folded}"


def _block_lines(block, *, table_as_tag: bool) -> List[str]:
    """Render one content block to text lines.

    ``table_as_tag`` prefixes table rows with ``[text]`` so the structured parser
    keeps them as content (used for parser input, not for human-readable text).
    """
    if block.kind == "paragraph":
        return _paragraph_lines(block.text)
    if block.kind == "shape":
        return [_shape_tag_line(block.text)] if table_as_tag else [_shape_line(block.text)]
    if block.kind == "table":
        rows = [" | ".join((cell or "").strip() for cell in row).strip() for row in block.rows]
        rows = [row for row in rows if row]
        return [f"[text] {row}" for row in rows] if table_as_tag else rows
    return []


def _node_lines(node: DocumentNode, *, table_as_tag: bool) -> List[str]:
    lines: List[str] = []
    heading = f"{node.list_string} {node.heading_text}".strip()
    if heading:
        lines.append(heading)
    for block in node.content:
        lines.extend(_block_lines(block, table_as_tag=table_as_tag))
    for child in node.children:
        lines.extend(_node_lines(child, table_as_tag=table_as_tag))
    return lines


def render_node_text(node: DocumentNode) -> str:
    """Readable plain text for a single node subtree (heading + content + children)."""
    return "\n".join(_node_lines(node, table_as_tag=False)).strip()


def parsed_document_to_plain_text(document: ParsedDocument) -> str:
    """Flatten a whole parsed document into readable plain text."""
    parts = [render_node_text(root) for root in document.root_nodes]
    return "\n\n".join(part for part in parts if part).strip()


def parsed_document_to_sc_input(document: ParsedDocument) -> str:
    """Convert a parsed SC document into the tagged text the parser consumes."""
    sections: List[str] = []
    for root in document.root_nodes:
        section = "\n".join(_node_lines(root, table_as_tag=True)).strip()
        if section:
            sections.append(section)
    return "\n\n".join(sections).strip() + "\n"
