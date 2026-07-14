"""Run the full two-pass Special Conditions drafting workflow with a real LLM.

This runner:
1) parses GC/SC/Term Sheet DOCX files,
2) executes Pass 1 article selection (self-consistency + majority vote),
3) executes Pass 2 clause drafting for the voted articles,
4) writes audit-friendly JSON plus one drafted article text file per result.

Environment variables (loaded from .env when present):
- OPENAI_API_KEY   required for OpenAI calls.
- OPENAI_MODEL     optional default model (fallback: gpt-4o-mini).

Example:
    python run_two_pass_workflow.py \
      --gc-docx "docs/General Conditions.docx" \
      --sc-docx "docs/Special Conditions.docx" \
      --term-docx "docs/Term Sheet.docx" \
      --out-dir out
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

from extractor import DocxTemplateParser
from models import DocumentType
from special_conditions import (
    FunctionLLMClient,
    LLMConfig,
    LLMResponse,
    LLMUsage,
    RetryingLLMClient,
    TreatyDraftingWorkflow,
)
from special_conditions.adapters import parsed_document_to_plain_text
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
    parser.add_argument("--year", type=int, default=None, help="Treaty year label.")

    parser.add_argument(
        "--model",
        default=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        help="OpenAI model name (default: OPENAI_MODEL or gpt-4o-mini).",
    )
    parser.add_argument(
        "--selection-temperature",
        type=float,
        default=0.3,
        help="Pass 1 temperature (default: 0.3).",
    )
    parser.add_argument(
        "--drafting-temperature",
        type=float,
        default=0.0,
        help="Pass 2 temperature (default: 0.0).",
    )
    parser.add_argument(
        "--selection-max-tokens",
        type=int,
        default=800,
        help="Pass 1 max tokens (default: 800).",
    )
    parser.add_argument(
        "--drafting-max-tokens",
        type=int,
        default=2200,
        help="Pass 2 max tokens (default: 2200).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=3,
        help="Pass 1 self-consistency run count (default: 3).",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=2,
        help="Pass 1 majority-vote threshold (default: 2).",
    )
    return parser.parse_args(argv)


def _slug(article: str) -> str:
    return "article_" + re.sub(r"[^0-9a-zA-Z]+", "_", article).strip("_")


def _build_openai_client(model_name: str):
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is missing. Put it in .env (or export it) and run again."
        )

    sdk = OpenAI(api_key=api_key)

    def _complete(messages, config):
        response = sdk.chat.completions.create(
            model=config.model or model_name,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            messages=[{"role": message.role.value, "content": message.content} for message in messages],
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


def main(argv=None) -> int:
    load_dotenv()
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    drafts_dir = out_dir / "drafted_articles"
    drafts_dir.mkdir(parents=True, exist_ok=True)

    logger.info("Parsing GC + SC templates from DOCX...")
    store = TemplateStore.build(gc_path=args.gc_docx, sc_path=args.sc_docx, year=args.year)
    gc_doc = store.general_conditions
    sc_doc = store.special_conditions
    if gc_doc is None or sc_doc is None:
        raise RuntimeError("Failed to parse the GC or SC template.")

    logger.info("Parsing Term Sheet from DOCX...")
    term_doc = DocxTemplateParser(args.term_docx, DocumentType.TERMS_SHEET).parse()
    term_text = parsed_document_to_plain_text(term_doc)

    logger.info("Running two-pass LLM workflow...")
    workflow = TreatyDraftingWorkflow(
        _build_openai_client(args.model),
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
    )
    result = workflow.run(gc_doc, sc_doc, term_text)

    result_json = out_dir / "two_pass_result.json"
    result_json.write_text(result.model_dump_json(indent=2), encoding="utf-8")

    for draft in result.drafts:
        path = drafts_dir / f"{_slug(draft.article)}.txt"
        text = draft.clause_text if draft.clause_text else f"[NO OUTPUT] {draft.error}".strip()
        path.write_text(text + "\n", encoding="utf-8")

    logger.info("Done.")
    logger.info("Selected articles: %s", result.vote.selected_articles)
    logger.info("Audit JSON: %s", result_json)
    logger.info("Drafted articles: %s (%d files)", drafts_dir, len(result.drafts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
