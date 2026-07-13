"""Load a template-library JSON and render it to a plain-text preview.

This is a pipeline smoke-test / inspection tool.  It loads the JSON produced by
``main.py`` (via :class:`~template_store.TemplateStore`) and writes a readable
``.txt`` rendering of every parsed document - headings, numbering, body text,
tables and, importantly, the wrapped **shape** instructions.

It is intentionally simple and will be extended later to pull the relevant
drafting information out of the JSON to feed the LLM calls.

Example
-------
    python export_txt.py --in templates.json --out templates_preview.txt
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List

from models import DocumentNode, ParsedDocument
from template_store import TemplateStore

_INDENT_UNIT = "  "
_SEPARATOR = "=" * 80


def _render_block(block, indent: str) -> List[str]:
    """Render one content block (paragraph, table or shape) to text lines."""
    if block.kind == "paragraph":
        return [indent + line for line in block.text.splitlines()] or [indent]

    if block.kind == "table":
        return [indent + " | ".join(row) for row in block.rows]

    if block.kind == "shape":
        label = f"[SHAPE INSTRUCTION{': ' + block.name if block.name else ''}]"
        lines = [indent + label]
        lines += [indent + _INDENT_UNIT + line for line in block.text.splitlines()]
        return lines

    # Forward-compatible: unknown future block kinds still render something.
    return [indent + f"[{getattr(block, 'kind', 'unknown')}]"]


def _render_node(node: DocumentNode, lines: List[str]) -> None:
    """Append the text rendering of a node and its children (depth-first)."""
    indent = _INDENT_UNIT * max(0, node.depth - 1)
    number = f"{node.list_string} " if node.list_string else ""
    lines.append(f"{indent}{number}{node.heading_text}    [{node.node_id}]")

    content_indent = indent + _INDENT_UNIT * 2
    for block in node.content:
        lines.extend(_render_block(block, content_indent))

    for child in node.children:
        _render_node(child, lines)


def _render_document(document: ParsedDocument) -> List[str]:
    """Render a full parsed document (header + node tree) to text lines."""
    meta = document.metadata
    lines = [
        _SEPARATOR,
        f"{meta.document_type.value} - {meta.source_filename}",
        f"parsed_at={meta.parsed_at.isoformat()}  "
        f"sha256={meta.content_sha256[:12]}  word={meta.word_version}",
        _SEPARATOR,
        "",
    ]
    for node in document.root_nodes:
        _render_node(node, lines)
        lines.append("")
    return lines


def render_library(store: TemplateStore) -> str:
    """Render every document in the store's library to a single text string."""
    lines: List[str] = []
    for document in store.library.documents:
        lines.extend(_render_document(document))
    return "\n".join(lines)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--in", dest="input_path", default="templates.json", help="Template library JSON."
    )
    parser.add_argument(
        "--out",
        dest="output_path",
        default="templates_preview.txt",
        help="Text file to write.",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    store = TemplateStore.load(args.input_path)
    Path(args.output_path).write_text(render_library(store), encoding="utf-8")
    print(f"Wrote preview of {len(store.library.documents)} document(s) to {args.output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
