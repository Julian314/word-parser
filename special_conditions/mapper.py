"""Resolves a parsed Special Conditions tree into flat GC <-> SC mappings."""

from __future__ import annotations

import logging
from typing import List

from .models import ConditionMapping, ContentKind, ContentTag, ParsedSection

logger = logging.getLogger(__name__)


class ConditionMapper:
    """Turns the section tree into one :class:`ConditionMapping` per referenced section."""

    def map(self, sections: List[ParsedSection]) -> List[ConditionMapping]:
        mappings: List[ConditionMapping] = []
        for section in sections:
            self._visit(section, mappings)
        if not mappings:
            logger.warning("No General Conditions references were found to map.")
        return mappings

    def _visit(self, section: ParsedSection, mappings: List[ConditionMapping]) -> None:
        if section.references:
            mappings.append(
                ConditionMapping(
                    special_condition_ref=section.list_string,
                    special_condition_title=section.title,
                    general_condition_articles=self._dedupe(
                        ref.article for ref in section.references
                    ),
                    content=self._aggregate_content(section),
                )
            )
        for child in section.children:
            self._visit(child, mappings)

    def _aggregate_content(self, section: ParsedSection) -> List[ContentTag]:
        """Collect a referenced section's content plus that of unreferenced descendants.

        Rule 2: a reference on a whole section owns the content of any descendant
        that does not carry its own reference.  Descendants that *do* have a
        reference form their own mapping and are therefore excluded here, which
        prevents any content from being counted twice.
        """
        blocks: List[ContentTag] = list(section.content)
        for child in section.children:
            if not child.references:
                # Keep the sub-section heading (number + title): it often carries
                # useful drafting context that would otherwise be lost, since the
                # child does not form its own mapping.
                label = child.label.strip()
                if label:
                    blocks.append(ContentTag(kind=ContentKind.TEXT, text=label))
                blocks.extend(self._aggregate_content(child))
        return blocks

    @staticmethod
    def _dedupe(articles) -> List[str]:
        """Order-preserving de-duplication of article numbers."""
        return list(dict.fromkeys(articles))
