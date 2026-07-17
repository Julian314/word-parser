"""Article-number primitives shared across the Special Conditions pipeline.

A single, dependency-free home for the canonical GC/SC article-number regex and
the two helpers built on it, so parsing, drafting, selection and anchor matching
all agree on what an article number is (and how to order it) without importing
these low-level utilities from a higher-level module such as
:mod:`special_conditions.drafting`.
"""

from __future__ import annotations

import re
from typing import Tuple

# A dotted article number such as '3', '2.1' or '6.3.1'.
ARTICLE_NUM_RE = re.compile(r"\d+(?:\.\d+)*")


def normalize_article(article: str) -> str:
    """Canonicalize an article number, e.g. '2.1.' -> '2.1', 'Article 3' -> '3'."""
    match = ARTICLE_NUM_RE.search(article or "")
    return match.group(0) if match else (article or "").strip()


def article_sort_key(article: str) -> Tuple[int, ...]:
    """Natural sort key so '2.1' < '3' < '6.3' rather than lexicographic order."""
    return tuple(int(part) for part in normalize_article(article).split(".") if part.isdigit())
