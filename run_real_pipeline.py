"""Run the full treaty drafting pipeline from three Word documents.

Parses the General Conditions, Special Conditions and Term Sheet DOCX files and
produces the GC-article -> SC-articles mapping enriched with the real GC article
text, ready to send (with the Term Sheet and a prompt) to an LLM to draft the
Special Conditions.

Outputs (written under ``--out-dir`` unless overridden):
* ``templates.json``         parsed GC + SC template store (yearly artifact)
* ``drafting_payload.json``  the GC-centric drafting payload (mapping + content)
* ``prompts/``               one ready-to-send LLM prompt .txt per GC article

Example (Windows)::

    python run_real_pipeline.py ^
      --gc-docx "C:\\docs\\General Conditions.docx" ^
      --sc-docx "C:\\docs\\Special Conditions.docx" ^
      --term-docx "C:\\docs\\Term Sheet.docx" ^
      --out-dir "C:\\out" --year 2026
"""

from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path

from extractor import DocxTemplateParser
from models import DocumentType
from special_conditions.adapters import parsed_document_to_plain_text
from special_conditions.drafting import TreatyDraftingPipeline
from template_store import TemplateStore

logger = logging.getLogger(__name__)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--gc-docx", required=True, help="Path to General Conditions DOCX.")
    parser.add_argument("--sc-docx", required=True, help="Path to Special Conditions DOCX.")
    parser.add_argument("--term-docx", required=True, help="Path to Term Sheet DOCX.")
    parser.add_argument("--out-dir", default="out", help="Directory for all outputs.")
    parser.add_argument("--templates-json", default=None, help="Override templates JSON path.")
    parser.add_argument("--payload-json", default=None, help="Override drafting payload JSON path.")
    parser.add_argument("--prompts-dir", default=None, help="Override prompts output directory.")
    parser.add_argument("--year", type=int, default=None, help="Treaty year label.")
    return parser.parse_args(argv)


def _slug(article: str) -> str:
    return "article_" + re.sub(r"[^0-9a-zA-Z]+", "_", article).strip("_")


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    out_dir = Path(args.out_dir)
    templates_json = Path(args.templates_json) if args.templates_json else out_dir / "templates.json"
    payload_json = Path(args.payload_json) if args.payload_json else out_dir / "drafting_payload.json"
    prompts_dir = Path(args.prompts_dir) if args.prompts_dir else out_dir / "prompts"
    for directory in (templates_json.parent, payload_json.parent, prompts_dir):
        directory.mkdir(parents=True, exist_ok=True)

    logger.info("Parsing GC + SC templates from DOCX...")
    store = TemplateStore.build(gc_path=args.gc_docx, sc_path=args.sc_docx, year=args.year)
    store.save(str(templates_json))
    gc_doc = store.general_conditions
    sc_doc = store.special_conditions
    if gc_doc is None or sc_doc is None:
        raise RuntimeError("Failed to parse the GC or SC template.")

    logger.info("Parsing Term Sheet from DOCX...")
    term_doc = DocxTemplateParser(args.term_docx, DocumentType.TERMS_SHEET).parse()
    term_text = parsed_document_to_plain_text(term_doc)

    logger.info("Building GC <-> SC drafting payload...")
    pipeline = TreatyDraftingPipeline()
    payload = pipeline.build_payload(gc_doc, sc_doc, term_text)
    payload_json.write_text(payload.model_dump_json(indent=2), encoding="utf-8")

    prompts = pipeline.prompt_generator.render_payload(payload)
    for article, prompt in prompts:
        (prompts_dir / f"{_slug(article)}.txt").write_text(prompt, encoding="utf-8")

    logger.info("Done. %d drafting job(s).", len(payload.jobs))
    logger.info("Templates JSON : %s", templates_json)
    logger.info("Payload JSON   : %s", payload_json)
    logger.info("Prompts        : %s (%d files)", prompts_dir, len(prompts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
