"""Run the full SC->GC mapping pipeline from real Word documents.

This command is the practical entry point for production-like runs:
1. Parse GC + SC templates from DOCX and persist ``templates.json``.
2. Parse the Term Sheet DOCX as plain text for prompt injection.
3. Build GC<->SC mappings from the parsed SC content.
4. Write both a structured payload JSON and a rendered LLM prompt text file.

Example
-------
python run_real_pipeline.py \
  --gc-docx "C:\\docs\\General Conditions.docx" \
  --sc-docx "C:\\docs\\Special Conditions.docx" \
  --term-docx "C:\\docs\\Term Sheet.docx" \
  --templates-json "C:\\out\\templates_2026.json" \
  --payload-json "C:\\out\\llm_payload.json" \
  --prompt-txt "C:\\out\\llm_prompt.txt" \
  --year 2026
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from models import DocumentType
from special_conditions.adapters import parsed_document_to_plain_text, parsed_document_to_sc_input
from special_conditions.pipeline import SpecialConditionsPipeline
from template_store import TemplateStore
from extractor import DocxTemplateParser

logger = logging.getLogger(__name__)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gc-docx", required=True, help="Path to General Conditions DOCX.")
    parser.add_argument("--sc-docx", required=True, help="Path to Special Conditions DOCX.")
    parser.add_argument("--term-docx", required=True, help="Path to Term Sheet DOCX.")
    parser.add_argument("--templates-json", default="templates.json", help="Output templates JSON.")
    parser.add_argument("--payload-json", default="llm_payload.json", help="Output payload JSON.")
    parser.add_argument("--prompt-txt", default="llm_prompt.txt", help="Output rendered prompt text.")
    parser.add_argument("--year", type=int, default=None, help="Treaty year label.")
    return parser.parse_args(argv)


def _ensure_parent(path_str: str) -> Path:
    path = Path(path_str)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    logger.info("Parsing GC + SC templates from DOCX...")
    store = TemplateStore.build(gc_path=args.gc_docx, sc_path=args.sc_docx, year=args.year)
    templates_path = _ensure_parent(args.templates_json)
    store.save(str(templates_path))

    sc_doc = store.special_conditions
    if sc_doc is None:
        raise RuntimeError("Special Conditions document was not parsed.")

    logger.info("Parsing Term Sheet DOCX...")
    term_doc = DocxTemplateParser(args.term_docx, DocumentType.TERMS_SHEET).parse()

    sc_input_text = parsed_document_to_sc_input(sc_doc)
    term_sheet_text = parsed_document_to_plain_text(term_doc)

    logger.info("Running SC mapping pipeline...")
    pipeline = SpecialConditionsPipeline(term_sheet=term_sheet_text)
    payload = pipeline.run(sc_input_text)
    rendered_prompt = pipeline.generator.render(payload)

    payload_path = _ensure_parent(args.payload_json)
    prompt_path = _ensure_parent(args.prompt_txt)

    payload_path.write_text(payload.model_dump_json(indent=2), encoding="utf-8")
    prompt_path.write_text(rendered_prompt, encoding="utf-8")

    logger.info("Done.")
    logger.info("Templates JSON: %s", templates_path)
    logger.info("Payload JSON: %s", payload_path)
    logger.info("Prompt TXT: %s", prompt_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
