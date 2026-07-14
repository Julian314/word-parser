"""Prompt builders for the two-pass drafting workflow (Pass 1 and Pass 2).

The templates are reproduced verbatim from the treaty drafting specification.
Because both contain literal JSON / output-format braces (e.g. ``{EXACT TERM
SHEET WORDING}``), inputs are substituted with :meth:`str.replace` on explicit
``{placeholder}`` tokens rather than :meth:`str.format`, which would choke on
the literal braces.
"""

from __future__ import annotations

from typing import List

from .models import ChatMessage, ChatRole

# ---------------------------------------------------------------------------
# Pass 1: article selection.
# ---------------------------------------------------------------------------

SELECTION_SYSTEM_PROMPT = "You are an expert life reinsurance treaty analyst."

SELECTION_USER_TEMPLATE = """Task:
Select which General Conditions articles are explicitly supported by the Product Term Sheet.

Selection rule:
Choose an article only if the Term Sheet provides concrete drafting content for it.

Return format:
Return strict JSON only:
{
"selected_articles": ["2.1", "3", "6.3"],
"rationale_by_article": {
"2.1": "Term Sheet explicitly defines covered business.",
"3": "Term Sheet specifies policy term details."
}
}

Constraints:
- Use only article numbers that exist in the provided GC outline.
- Do not invent articles.
- If none match, return an empty list.
- No text outside JSON.

Inputs:
GC OUTLINE:
{gc_outline}

TERM SHEET:
{term_sheet}
"""


def build_selection_messages(gc_outline: str, term_sheet: str) -> List[ChatMessage]:
    """Build the Pass 1 (article selection) system + user messages."""
    user = SELECTION_USER_TEMPLATE.replace("{gc_outline}", gc_outline.strip())
    user = user.replace("{term_sheet}", term_sheet.strip())
    return [
        ChatMessage(role=ChatRole.SYSTEM, content=SELECTION_SYSTEM_PROMPT),
        ChatMessage(role=ChatRole.USER, content=user),
    ]


# ---------------------------------------------------------------------------
# Pass 2: clause drafting.
# ---------------------------------------------------------------------------

DRAFTING_SYSTEM_PROMPT = "You are an expert life reinsurance treaty drafter."

DRAFTING_USER_TEMPLATE = """Task:
Draft the Special Conditions article using:
1. General Conditions article
2. Product Term Sheet
3. Special Conditions template article guidance

Rules:
1. Use exact GC article number and heading.
2. Use exact GC sub-article numbers and sub-headings.
3. Include only sub-articles explicitly addressed in the Term Sheet.
4. Use formal, precise life reinsurance treaty language.
5. In the Special Conditions template articles, every drafting instruction taken from a template shape is wrapped in double curly braces {{...}}. Treat each {{...}} as an instruction you must carry out using the Term Sheet - fulfil it in your wording, never copy the {{...}} text verbatim.
6. For each subsection using Term Sheet content, append exact supporting wording in single curly braces {...}.
7. Output only article text, with no commentary.

Output format:
[ARTICLE NUMBER]. [EXACT ARTICLE HEADING]

[SUB-NUMBER]. [EXACT SUB-HEADING]
[CLAUSE TEXT]
{EXACT TERM SHEET WORDING}

Inputs:
GENERAL CONDITIONS ARTICLE:
{gc_article_text}

SPECIAL CONDITIONS TEMPLATE ARTICLES:
{sc_template_sections}

TERM SHEET:
{term_sheet}
"""


def build_drafting_messages(
    gc_article_text: str, sc_template_sections: str, term_sheet: str
) -> List[ChatMessage]:
    """Build the Pass 2 (clause drafting) system + user messages."""
    user = DRAFTING_USER_TEMPLATE.replace("{gc_article_text}", gc_article_text.strip())
    user = user.replace("{sc_template_sections}", sc_template_sections.strip())
    user = user.replace("{term_sheet}", term_sheet.strip())
    return [
        ChatMessage(role=ChatRole.SYSTEM, content=DRAFTING_SYSTEM_PROMPT),
        ChatMessage(role=ChatRole.USER, content=user),
    ]
