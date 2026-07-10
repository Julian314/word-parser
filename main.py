"""CLI entry point: build the yearly GC/SC template library from Word files.

Run once per treaty year (or whenever the governing templates change) to parse
the General Conditions and Special Conditions .docx files into a single,
auditable JSON store that the downstream drafting steps consume.

Example
-------
    python main.py --gc gc_template.docx --sc sc_template.docx \
        --out templates_2026.json --year 2026
"""

import argparse
import logging
import sys

from models import DocumentType
from template_store import TemplateStore

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gc", default="gc_template.docx", help="Path to the GC .docx template.")
    parser.add_argument("--sc", default="sc_template.docx", help="Path to the SC .docx template.")
    parser.add_argument("--out", default="templates.json", help="Output JSON path.")
    parser.add_argument("--year", type=int, default=None, help="Treaty year label.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-parse even if an existing store already matches the source hashes.",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    sources = {
        DocumentType.GENERAL_CONDITIONS: args.gc,
        DocumentType.SPECIAL_CONDITIONS: args.sc,
    }

    # Skip the (relatively expensive) Word round-trip when nothing changed.
    if not args.force:
        try:
            existing = TemplateStore.load(args.out)
            if existing.is_current(sources):
                logger.info("Existing store %s is up to date; nothing to do.", args.out)
                return 0
        except FileNotFoundError:
            pass

    logger.info("Building template library (GC=%s, SC=%s)...", args.gc, args.sc)
    store = TemplateStore.build(gc_path=args.gc, sc_path=args.sc, year=args.year)
    store.save(args.out)
    logger.info("Done. Wrote %s", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())