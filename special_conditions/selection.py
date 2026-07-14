"""Pass 1: self-consistent article selection with majority voting.

The same selection prompt is run ``runs`` times (in parallel, at a fixed
temperature); each run's JSON is parsed, its article numbers normalized and
validated against the GC outline, and an article is kept only when at least
``threshold`` runs selected it.  Every run - including malformed ones - is
persisted on the :class:`~special_conditions.models.MajorityVoteResult` for
auditability.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import Executor, ThreadPoolExecutor
from typing import Dict, List, Optional

from .drafting import _article_sort_key, normalize_article
from .llm import LLMClient, LLMError
from .llm_prompts import build_selection_messages
from .models import (
    ArticleSelection,
    ArticleSelectionRun,
    ChatMessage,
    GcOutline,
    LLMConfig,
    LLMUsage,
    MajorityVoteResult,
)

logger = logging.getLogger(__name__)

# First ``{ ... }`` block in a response (greedy to the last brace, DOTALL so it
# spans lines); tolerates code fences and stray prose around the JSON.
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json_object(text: str) -> str:
    """Pull the first ``{...}`` block out of a model response."""
    match = _JSON_OBJECT_RE.search(text or "")
    if not match:
        raise ValueError("no JSON object found in response")
    return match.group(0)


def parse_selection(raw_text: str) -> ArticleSelection:
    """Parse and validate a Pass 1 response into an :class:`ArticleSelection`.

    Raises :class:`ValueError` (which includes :class:`pydantic.ValidationError`
    and :class:`json.JSONDecodeError`) when the response is not valid selection
    JSON, so callers can re-sample.
    """
    payload = json.loads(_extract_json_object(raw_text))
    return ArticleSelection.model_validate(payload)


class ArticleSelector:
    """Runs the selection prompt N times in parallel and majority-votes."""

    def __init__(
        self,
        client: LLMClient,
        config: Optional[LLMConfig] = None,
        *,
        runs: int = 3,
        threshold: int = 2,
        max_parse_retries: int = 2,
        executor: Optional[Executor] = None,
    ) -> None:
        if runs < 1:
            raise ValueError("runs must be >= 1")
        if not 1 <= threshold <= runs:
            raise ValueError("threshold must be between 1 and runs")
        self._client = client
        self._config = config or LLMConfig(temperature=0.3)
        self._runs = runs
        self._threshold = threshold
        self._max_parse_retries = max_parse_retries
        self._executor = executor

    def select(self, outline: GcOutline, term_sheet: str) -> MajorityVoteResult:
        """Execute the self-consistency runs and return the majority-voted set."""
        messages = build_selection_messages(outline.render(), term_sheet)
        runs = self._execute_runs(messages, outline)
        return self._tally(runs)

    # -- execution ------------------------------------------------------------

    def _execute_runs(
        self, messages: List[ChatMessage], outline: GcOutline
    ) -> List[ArticleSelectionRun]:
        if self._executor is not None:
            runs = self._submit(self._executor, messages, outline)
        else:
            with ThreadPoolExecutor(max_workers=self._runs) as executor:
                runs = self._submit(executor, messages, outline)
        runs.sort(key=lambda run: run.run_index)
        return runs

    def _submit(
        self, executor: Executor, messages: List[ChatMessage], outline: GcOutline
    ) -> List[ArticleSelectionRun]:
        futures = [
            executor.submit(self._single_run, index, messages, outline)
            for index in range(self._runs)
        ]
        return [future.result() for future in futures]

    def _single_run(
        self, run_index: int, messages: List[ChatMessage], outline: GcOutline
    ) -> ArticleSelectionRun:
        allowed = outline.article_set()
        raw_text = ""
        latency = 0.0
        usage: Optional[LLMUsage] = None
        last_error = ""

        # Re-sample on malformed JSON (rule: reject malformed LLM JSON and retry).
        for attempt in range(self._max_parse_retries + 1):
            try:
                response = self._client.complete(messages, self._config)
            except LLMError as exc:
                last_error = f"llm error: {exc}"
                logger.warning("selection run %d transport failure: %s", run_index, exc)
                break

            raw_text = response.text
            latency = response.latency_s
            usage = response.usage
            try:
                selection = parse_selection(raw_text)
            except (ValueError, json.JSONDecodeError) as exc:
                last_error = f"malformed JSON: {exc}"
                logger.warning(
                    "selection run %d attempt %d returned malformed JSON: %s",
                    run_index,
                    attempt + 1,
                    exc,
                )
                continue

            normalized = self._normalize_and_validate(selection, allowed, run_index)
            return ArticleSelectionRun(
                run_index=run_index,
                prompt=messages,
                raw_response=raw_text,
                selection=selection,
                normalized_articles=normalized,
                valid=True,
                latency_s=latency,
                usage=usage or LLMUsage(),
            )

        return ArticleSelectionRun(
            run_index=run_index,
            prompt=messages,
            raw_response=raw_text,
            selection=None,
            normalized_articles=[],
            valid=False,
            error=last_error or "no valid selection produced",
            latency_s=latency,
            usage=usage or LLMUsage(),
        )

    def _normalize_and_validate(
        self, selection: ArticleSelection, allowed: set, run_index: int
    ) -> List[str]:
        """Normalize selected numbers and drop any not present in the GC outline."""
        kept: List[str] = []
        for raw_article in selection.selected_articles:
            article = normalize_article(raw_article)
            if article not in allowed:
                logger.warning(
                    "selection run %d dropped unknown article %r (not in GC outline).",
                    run_index,
                    raw_article,
                )
                continue
            if article not in kept:
                kept.append(article)
        return kept

    # -- voting ---------------------------------------------------------------

    def _tally(self, runs: List[ArticleSelectionRun]) -> MajorityVoteResult:
        counts: Dict[str, int] = {}
        valid_runs = 0
        for run in runs:
            if not run.valid:
                continue
            valid_runs += 1
            for article in run.normalized_articles:
                counts[article] = counts.get(article, 0) + 1

        selected = sorted(
            (article for article, votes in counts.items() if votes >= self._threshold),
            key=_article_sort_key,
        )
        logger.info(
            "article selection: %d/%d valid run(s); %d article(s) reached threshold %d.",
            valid_runs,
            len(runs),
            len(selected),
            self._threshold,
        )
        return MajorityVoteResult(
            selected_articles=selected,
            vote_counts=counts,
            threshold=self._threshold,
            total_runs=len(runs),
            valid_runs=valid_runs,
            runs=runs,
        )
