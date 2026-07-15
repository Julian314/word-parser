"""Run the two-pass Special Conditions drafting workflow with a real LLM (OpenAI).

Two mutually-exclusive input modes:

  A) Parse DOCX templates directly (requires Windows + MS Word for extraction)::

       python run_two_pass.py --gc-docx GC.docx --sc-docx SC.docx \
           --term-docx "Term Sheet.docx" --out-dir out

  B) Use a prebuilt templates JSON + term-sheet text (cross-platform)::

       python run_two_pass.py --templates-json templates.json \
           --term-sheet-txt term_sheet.txt --out-dir out

The workflow runs Pass 1 (article selection, self-consistency + majority vote)
then Pass 2 (clause drafting), and writes an audit JSON plus one drafted-article
text file per result.

Environment variables (loaded from .env when present):
- OPENAI_API_KEY   required for OpenAI calls.
- OPENAI_MODEL     optional default model (fallback: gpt-4o-mini).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from pathlib import Path
from typing import Optional, Tuple

from dotenv import load_dotenv
from openai import OpenAI

from extractor import DocxTemplateParser
from models import DocumentType, ParsedDocument
from special_conditions import (
    AnchorStore,
    CachingLLMClient,
    FunctionLLMClient,
    LLMConfig,
    LLMResponse,
    LLMUsage,
    RetryingLLMClient,
    TreatyDraftingWorkflow,
)
from special_conditions.adapters import parsed_document_to_plain_text
from special_conditions.anchors import AnchorMatcher
from anchor_extractor import AnchorTreatyExtractor
from docx_writer import write_drafted_docx
from template_store import TemplateStore

logger = logging.getLogger(__name__)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    # Mode A: parse DOCX templates directly.
    parser.add_argument("--gc-docx", help="Path to General Conditions DOCX (mode A).")
    parser.add_argument("--sc-docx", help="Path to Special Conditions DOCX (mode A).")
    parser.add_argument("--term-docx", help="Path to Term Sheet DOCX (mode A).")
    # Mode B: use a prebuilt templates JSON + term-sheet text.
    parser.add_argument("--templates-json", help="Path to prebuilt templates JSON (mode B).")
    parser.add_argument("--term-sheet-txt", help="Path to term-sheet text file (mode B).")

    # Anchor Treaties (optional, independent of the template input mode): inject
    # previously signed Special Conditions chapters as few-shot drafting guides.
    parser.add_argument(
        "--anchors-docx",
        nargs="*",
        help="Signed Special Conditions .docx anchors to parse via pywin32 (Windows).",
    )
    parser.add_argument(
        "--anchors-json",
        help="Prebuilt anchor library JSON (cross-platform; alternative to --anchors-docx).",
    )
    parser.add_argument(
        "--anchors-out",
        help="When parsing --anchors-docx, also persist the anchor library to this JSON path.",
    )
    parser.add_argument(
        "--anchor-limit",
        type=int,
        default=3,
        help="Max anchor chapters injected per drafted chapter (default: 3).",
    )
    parser.add_argument(
        "--anchor-threshold",
        type=float,
        default=0.6,
        help="Min fuzzy title similarity [0-1] for an anchor to match (default: 0.6).",
    )

    parser.add_argument("--out-dir", default="out", help="Directory for all outputs.")
    parser.add_argument("--year", type=int, default=None, help="Treaty year label (mode A).")
    parser.add_argument(
        "--model",
        default=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        help="OpenAI model name (default: OPENAI_MODEL or gpt-4o-mini).",
    )
    parser.add_argument("--selection-temperature", type=float, default=0.3)
    parser.add_argument("--drafting-temperature", type=float, default=0.0)
    parser.add_argument("--selection-max-tokens", type=int, default=800)
    parser.add_argument("--drafting-max-tokens", type=int, default=2200)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--threshold", type=int, default=2)
    parser.add_argument(
        "--cache-dir",
        default=os.getenv("LLM_CACHE_DIR", ".llm_cache"),
        help="Directory for the on-disk LLM response cache (default: .llm_cache).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable LLM response caching.",
    )
    parser.add_argument(
        "--cache-sampled",
        action="store_true",
        help="Also cache sampled (temperature > 0) selection calls.",
    )
    return parser.parse_args(argv)


def _slug(article: str) -> str:
    return "article_" + re.sub(r"[^0-9a-zA-Z]+", "_", article).strip("_")


def _build_openai_client(model_name: str) -> RetryingLLMClient:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit(
            "OPENAI_API_KEY is missing. Put it in .env (or export it) and run again."
        )

    sdk = OpenAI(api_key=api_key)

    def _complete(messages, config):
        response = sdk.chat.completions.create(
            model=config.model or model_name,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            messages=[{"role": m.role.value, "content": m.content} for m in messages],
        )
        usage = response.usage
        return LLMResponse(
            text=response.choices[0].message.content or "",
            model=response.model,
            usage=LLMUsage(
                prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                total_tokens=getattr(usage, "total_tokens", 0) or 0,
            ),
            raw=json.loads(response.model_dump_json()),
        )

    return RetryingLLMClient(FunctionLLMClient(_complete))


def load_inputs(args: argparse.Namespace) -> Tuple[ParsedDocument, ParsedDocument, str]:
    """Return ``(gc_document, sc_document, term_sheet_text)`` for the selected mode."""
    docx_mode = any([args.gc_docx, args.sc_docx, args.term_docx])
    json_mode = any([args.templates_json, args.term_sheet_txt])
    if docx_mode == json_mode:
        raise SystemExit(
            "Choose exactly one input mode: DOCX (--gc-docx/--sc-docx/--term-docx) "
            "OR prebuilt (--templates-json/--term-sheet-txt)."
        )

    if json_mode:
        if not (args.templates_json and args.term_sheet_txt):
            raise SystemExit("Mode B requires both --templates-json and --term-sheet-txt.")
        store = TemplateStore.load(args.templates_json)
        term_text = Path(args.term_sheet_txt).read_text(encoding="utf-8").strip()
        if not term_text:
            raise SystemExit("Term-sheet text file is empty.")
    else:
        if not (args.gc_docx and args.sc_docx and args.term_docx):
            raise SystemExit("Mode A requires --gc-docx, --sc-docx and --term-docx.")
        logger.info("Parsing GC + SC templates from DOCX...")
        store = TemplateStore.build(gc_path=args.gc_docx, sc_path=args.sc_docx, year=args.year)
        logger.info("Parsing Term Sheet from DOCX...")
        term_doc = DocxTemplateParser(args.term_docx, DocumentType.TERMS_SHEET).parse()
        term_text = parsed_document_to_plain_text(term_doc)

    gc_doc = store.general_conditions
    sc_doc = store.special_conditions
    if gc_doc is None or sc_doc is None:
        raise SystemExit("Both a GC and an SC parsed document are required.")
    return gc_doc, sc_doc, term_text


def load_anchor_matcher(args: argparse.Namespace) -> Optional[AnchorMatcher]:
    """Build a fuzzy anchor matcher from prebuilt JSON or freshly parsed anchors.

    Returns ``None`` when no anchors are supplied, in which case drafting runs
    exactly as before (no few-shot examples injected).
    """
    if args.anchors_json and args.anchors_docx:
        raise SystemExit("Use either --anchors-json or --anchors-docx, not both.")

    if args.anchors_json:
        store = AnchorStore.load(args.anchors_json)
        logger.info(
            "Loaded %d anchor treaty(ies) from %s",
            len(store.library.treaties),
            args.anchors_json,
        )
    elif args.anchors_docx:
        # Windows + MS Word required: parse the signed treaties via pywin32.
        logger.info("Parsing %d anchor treaty(ies) from DOCX...", len(args.anchors_docx))
        store = AnchorTreatyExtractor().extract(args.anchors_docx)
        if args.anchors_out:
            store.save(args.anchors_out)
    else:
        return None

    matcher = store.matcher(threshold=args.anchor_threshold, limit=args.anchor_limit)
    logger.info(
        "Anchor matching enabled: %d chapter(s) available, limit=%d, threshold=%.2f.",
        len(store.library.all_chapters()),
        args.anchor_limit,
        args.anchor_threshold,
    )
    return matcher


def main(argv=None) -> int:
    load_dotenv()
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    gc_doc, sc_doc, term_text = load_inputs(args)

    out_dir = Path(args.out_dir)
    drafts_dir = out_dir / "drafted_articles"
    drafts_dir.mkdir(parents=True, exist_ok=True)

    logger.info("Running two-pass LLM workflow...")
    client = _build_openai_client(args.model)
    if not args.no_cache:
        client = CachingLLMClient(
            client,
            cache_dir=args.cache_dir,
            cache_sampled=args.cache_sampled,
        )
        logger.info(
            "LLM response caching enabled (dir=%s, cache_sampled=%s).",
            args.cache_dir,
            args.cache_sampled,
        )
    anchor_matcher = load_anchor_matcher(args)
    workflow = TreatyDraftingWorkflow(
        client,
        selection_config=LLMConfig(
            model=args.model,
            temperature=args.selection_temperature,
            max_tokens=args.selection_max_tokens,
        ),
        drafting_config=LLMConfig(
            model=args.model,
            temperature=args.drafting_temperature,
            max_tokens=args.drafting_max_tokens,
        ),
        runs=args.runs,
        threshold=args.threshold,
        anchor_matcher=anchor_matcher,
    )
    result = workflow.run(gc_doc, sc_doc, term_text)

    result_json = out_dir / "two_pass_result.json"
    result_json.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    for draft in result.drafts:
        text = draft.clause_text or f"[NO OUTPUT] {draft.error}".strip()
        (drafts_dir / f"{_slug(draft.article)}.txt").write_text(text + "\n", encoding="utf-8")

    # Also assemble every drafted article into one Word document that is a native
    # clone of the General Conditions template, preserving its exact styles,
    # headers, footers and margins. This requires the GC .docx (mode A) on a
    # Windows machine with MS Word installed.
    if args.gc_docx:
        docx_path = out_dir / "drafted_special_conditions.docx"
        write_drafted_docx(result, docx_path, template=gc_doc, template_path=args.gc_docx)
        logger.info("Drafted DOCX: %s", docx_path)
    else:
        docx_path = None
        logger.info(
            "Skipping DOCX assembly: native rendering requires the GC .docx "
            "(mode A --gc-docx) on Windows with MS Word."
        )

    logger.info("Done. Selected articles: %s", result.vote.selected_articles)
    logger.info("Audit JSON: %s", result_json)
    logger.info("Drafted articles: %s (%d files)", drafts_dir, len(result.drafts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
