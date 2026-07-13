"""Runnable demo of the Special Conditions pipeline.

Run with::

    python -m special_conditions.demo
"""

from __future__ import annotations

import logging

from .pipeline import SpecialConditionsPipeline

# The provided example Special Conditions structure.
EXAMPLE_SPECIAL_CONDITIONS = """
1 Scope of the Agreement
1.1 Business Covered
(Article 2.1 General Conditions)
[shape]
[text]
[shape]

1.2 Business Out of Scope
(Article 2.2 General Conditions)
[text]
[shape]

1.3 Conversions
(Article 2.3 General Conditions)
[text]

2 Policy
(Articles 3, 6.3 General Conditions)
"""

# The Term Sheet is mocked as a simple string for now.
MOCK_TERM_SHEET = """
Product: Term Life Reinsurance 2026
Cedent: Example Life Ltd.
Quota Share: 50%
Currency: EUR
"""


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    pipeline = SpecialConditionsPipeline(term_sheet=MOCK_TERM_SHEET)
    payload = pipeline.run(EXAMPLE_SPECIAL_CONDITIONS)

    print("\n========== RENDERED LLM PROMPT ==========\n")
    print(pipeline.generator.render(payload))

    print("\n\n========== STRUCTURED JSON PAYLOAD ==========\n")
    print(payload.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
