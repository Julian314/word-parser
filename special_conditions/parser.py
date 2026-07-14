"""Parsing strategies that turn a raw Special Conditions document into a tree.

:class:`SpecialConditionsParser` is the Strategy interface: a new input format
only needs a new implementation of ``parse`` - the mapper and prompt generator
are unaffected.  :class:`StructuredTextParser` handles the numbered, tagged
plain-text format.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from typing import List

from .models import ContentKind, ContentTag, GeneralConditionReference, ParsedSection

logger = logging.getLogger(__name__)

# A header line: a dotted number followed by a title, e.g. "1.1 Business Covered".
_HEADER_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)*)\s+(?P<title>.+?)\s*$")
# A content tag line, e.g. "[text]" or "[shape] some inline content".
_CONTENT_TAG_RE = re.compile(r"^\[(?P<kind>text|shape)\]\s*(?P<rest>.*)$", re.IGNORECASE)
# A GC reference, e.g. "(Article 2.1 General Conditions)" / "(Articles 3, 6.3 ...)".
_REFERENCE_RE = re.compile(
    r"\(\s*Articles?\s+(?P<body>.*?)\s+General\s+Conditions\s*\)", re.IGNORECASE
)
# Individual article numbers inside a reference body, e.g. "3", "6.3".
_ARTICLE_NUM_RE = re.compile(r"\d+(?:\.\d+)*")

# Sentinel that folds a multi-line shape's text (regular text + any bullet/
# numbered list) onto its single ``[shape]`` tag line, so the line-based
# round-trip keeps it as ONE shape block; it is decoded back to newlines when
# the tag is parsed.  ASCII Unit Separator: it never occurs in cleaned template
# text and (unlike \x1c-\x1e) is NOT a ``str.splitlines()`` boundary, so it
# survives the parser's line splitting.
SHAPE_LINE_SEPARATOR = "\x1f"


class SpecialConditionsParser(ABC):
    """Strategy interface: turn raw SC text into a list of root sections."""

    @abstractmethod
    def parse(self, raw_text: str) -> List[ParsedSection]:
        """Parse ``raw_text`` into a hierarchy of :class:`ParsedSection`."""
        raise NotImplementedError


class StructuredTextParser(SpecialConditionsParser):
    """Parses the numbered, ``[text]``/``[shape]``-tagged SC plain-text format.

    Structural references (on their own line) attach to a section following the
    documented rules; inline references (rule 3) are stripped and ignored.
    """

    def parse(self, raw_text: str) -> List[ParsedSection]:
        root = ParsedSection(list_string="", title="__root__", level=0)
        stack: List[ParsedSection] = [root]
        # References seen before a header apply to the next header (rule 2).
        pending_refs: List[GeneralConditionReference] = []

        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            header = _HEADER_RE.match(line)
            if header:
                pending_refs = self._handle_header(header, stack, pending_refs)
                continue

            tag = _CONTENT_TAG_RE.match(line)
            if tag:
                self._handle_content(tag.group("kind"), tag.group("rest"), stack)
                continue

            if line.startswith("(") and _REFERENCE_RE.search(line):
                pending_refs = self._handle_reference(line, stack, pending_refs)
                continue

            # Fallback: any other non-empty line is treated as body text so real
            # exported content is preserved rather than silently dropped.
            self._handle_content(ContentKind.TEXT.value, line, stack)

        if pending_refs:
            logger.warning(
                "Discarding %d GC reference(s) that had no following header.", len(pending_refs)
            )
        return root.children

    def _handle_header(
        self,
        match: "re.Match[str]",
        stack: List[ParsedSection],
        pending_refs: List[GeneralConditionReference],
    ) -> List[GeneralConditionReference]:
        num = match.group("num")
        title = match.group("title").strip()
        level = num.count(".") + 1

        # Rule 3: a reference inside the header line itself is not a structural
        # mapping - strip it from the title and ignore it.
        inline = _REFERENCE_RE.search(title)
        if inline:
            logger.info("Ignoring inline reference in header '%s': %s", num, inline.group(0).strip())
            title = _REFERENCE_RE.sub("", title).strip()

        section = ParsedSection(list_string=num, title=title, level=level)

        # Rule 2: references seen above this header apply to the whole section.
        if pending_refs:
            section.references.extend(pending_refs)

        while len(stack) > 1 and stack[-1].level >= level:
            stack.pop()
        stack[-1].children.append(section)
        stack.append(section)
        return []  # pending references are now flushed

    def _handle_content(self, kind: str, rest: str, stack: List[ParsedSection]) -> None:
        text = rest.strip()
        if kind.lower() == ContentKind.SHAPE.value:
            # Restore the newlines a multi-line shape (e.g. a bullet/numbered
            # list) carried, so the whole instruction stays one shape block.
            text = text.replace(SHAPE_LINE_SEPARATOR, "\n")
        tag = ContentTag(kind=ContentKind(kind.lower()), text=text)
        current = stack[-1]
        if current.level == 0:
            logger.warning("Content before the first header is ignored: %r", tag.render())
            return
        current.content.append(tag)

    def _handle_reference(
        self,
        line: str,
        stack: List[ParsedSection],
        pending_refs: List[GeneralConditionReference],
    ) -> List[GeneralConditionReference]:
        refs = self._parse_references(line)
        if not refs:
            logger.warning("Could not parse GC reference line: %r", line)
            return pending_refs

        current = stack[-1]
        # Rule 1 (direct): a reference that immediately follows a header (before
        # any content) binds to that header.  Rule 2 (above next header): once a
        # section already has content, a following reference belongs to the NEXT
        # header instead, so it is deferred.
        if current.level > 0 and not current.content:
            current.references.extend(refs)
            return pending_refs
        return pending_refs + refs

    @staticmethod
    def _parse_references(line: str) -> List[GeneralConditionReference]:
        results: List[GeneralConditionReference] = []
        for match in _REFERENCE_RE.finditer(line):
            raw = match.group(0).strip()
            for article in _ARTICLE_NUM_RE.findall(match.group("body")):
                results.append(GeneralConditionReference(article=article, raw=raw))
        return results
