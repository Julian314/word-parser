"""Orchestrator wiring parser (strategy) -> mapper -> prompt generator."""

from __future__ import annotations

import logging
from typing import Optional

from .mapper import ConditionMapper
from .models import PromptPayload
from .parser import SpecialConditionsParser, StructuredTextParser
from .prompt import PromptGenerator

logger = logging.getLogger(__name__)


class SpecialConditionsPipeline:
    """End-to-end Special Conditions -> prompt payload pipeline.

    Each stage is injectable, so a new input format only requires passing a
    different :class:`~special_conditions.parser.SpecialConditionsParser`; the
    mapper and prompt generator remain untouched.
    """

    def __init__(
        self,
        term_sheet: str,
        parser: Optional[SpecialConditionsParser] = None,
        mapper: Optional[ConditionMapper] = None,
    ) -> None:
        self.parser = parser or StructuredTextParser()
        self.mapper = mapper or ConditionMapper()
        self.generator = PromptGenerator(term_sheet)

    def run(self, raw_special_conditions: str) -> PromptPayload:
        """Parse, map and assemble the structured prompt payload."""
        sections = self.parser.parse(raw_special_conditions)
        mappings = self.mapper.map(sections)
        logger.info("Mapped %d Special Conditions section(s) to GC articles.", len(mappings))
        return self.generator.generate(mappings)

    def render(self, raw_special_conditions: str) -> str:
        """Convenience: run the pipeline and return the rendered prompt string."""
        return self.generator.render(self.run(raw_special_conditions))
