"""LLM API layer: a small, dependency-free port for chat completions.

The rest of the workflow talks to an :class:`LLMClient`, never to a concrete
provider SDK.  This keeps the two-pass drafting importable and unit-testable
with no network access, while a real provider (OpenAI, Anthropic, Azure, ...)
is wired in by adapting its SDK call into a :class:`FunctionLLMClient`.

Cross-cutting concerns are decorators, so they compose cleanly::

    provider SDK -> FunctionLLMClient -> RetryingLLMClient -> workflow

:class:`RetryingLLMClient` adds exponential backoff with full jitter and
structured logging of prompt size, latency, token usage and failures around any
client; the raw prompts/responses themselves are persisted by the workflow's
audit models rather than only being logged.
"""

from __future__ import annotations

import logging
import random
import time
from abc import ABC, abstractmethod
from typing import Callable, List, Optional, Sequence, Union

from .models import ChatMessage, LLMConfig, LLMResponse

logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """Raised when an LLM call ultimately fails after exhausting retries."""


class LLMClient(ABC):
    """Port for a chat-completion provider."""

    @abstractmethod
    def complete(self, messages: Sequence[ChatMessage], config: LLMConfig) -> LLMResponse:
        """Return a completion for ``messages`` under ``config``."""
        raise NotImplementedError


CompletionFn = Callable[[List[ChatMessage], LLMConfig], Union[str, LLMResponse]]


class FunctionLLMClient(LLMClient):
    """Adapts a plain callable into an :class:`LLMClient`.

    The callable receives the prompt messages and the config and returns either
    the raw completion text or a fully-formed :class:`LLMResponse`.  This is the
    seam used both by tests (to inject deterministic responses) and by
    production code (to wrap a real provider SDK)::

        def _openai(messages, config):
            resp = client.chat.completions.create(
                model=config.model,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
                messages=[{"role": m.role.value, "content": m.content} for m in messages],
            )
            usage = resp.usage
            return LLMResponse(
                text=resp.choices[0].message.content,
                model=resp.model,
                usage=LLMUsage(
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    total_tokens=usage.total_tokens,
                ),
            )

        client = RetryingLLMClient(FunctionLLMClient(_openai))
    """

    def __init__(self, fn: CompletionFn) -> None:
        self._fn = fn

    def complete(self, messages: Sequence[ChatMessage], config: LLMConfig) -> LLMResponse:
        result = self._fn(list(messages), config)
        if isinstance(result, LLMResponse):
            return result
        return LLMResponse(text=result, model=config.model)


class RetryingLLMClient(LLMClient):
    """Wraps a client with exponential backoff + structured call logging.

    ``sleep`` and ``jitter`` are injectable so tests run instantly and
    deterministically without patching :mod:`time`/:mod:`random`.
    """

    def __init__(
        self,
        inner: LLMClient,
        *,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._inner = inner
        self._sleep = sleep
        self._jitter = jitter

    def complete(self, messages: Sequence[ChatMessage], config: LLMConfig) -> LLMResponse:
        messages = list(messages)
        prompt_chars = sum(len(message.content) for message in messages)
        attempts = config.max_retries + 1
        last_error: Optional[Exception] = None

        for attempt in range(attempts):
            start = time.perf_counter()
            try:
                response = self._inner.complete(messages, config)
            except Exception as exc:  # noqa: BLE001 - surfaced as LLMError below
                last_error = exc
                logger.warning(
                    "llm.call failed model=%s attempt=%d/%d elapsed=%.3fs error=%s",
                    config.model,
                    attempt + 1,
                    attempts,
                    time.perf_counter() - start,
                    exc,
                )
                if attempt + 1 >= attempts:
                    break
                self._sleep(self._backoff(config, attempt))
                continue

            if not response.latency_s:
                response.latency_s = time.perf_counter() - start
            logger.info(
                "llm.call ok model=%s attempt=%d latency=%.3fs prompt_chars=%d "
                "tokens=%d/%d resp_chars=%d",
                config.model,
                attempt + 1,
                response.latency_s,
                prompt_chars,
                response.usage.prompt_tokens,
                response.usage.completion_tokens,
                len(response.text),
            )
            logger.debug("llm.prompt model=%s messages=%s", config.model, messages)
            logger.debug("llm.response model=%s text=%s", config.model, response.text)
            return response

        raise LLMError(
            f"LLM call failed after {attempts} attempt(s): {last_error}"
        ) from last_error

    def _backoff(self, config: LLMConfig, attempt: int) -> float:
        delay = min(config.backoff_base_s * (2**attempt), config.backoff_max_s)
        # Full jitter (delay * U[0,1)) avoids synchronized retry storms.
        return delay * self._jitter()
