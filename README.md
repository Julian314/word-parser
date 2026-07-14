# word-parser

Parses the yearly **General Conditions (GC)** and **Special Conditions (SC)**
reinsurance treaty templates (Word `.docx`) into an auditable JSON structure, then
drafts the Special Conditions for a product with a two-pass LLM workflow.

## Two-pass LLM drafting workflow

The drafting is **GC-article-centric**: each unit of work is one General
Conditions article plus the Special Conditions sections that reference it and the
shared Product Term Sheet.

```
Pass 1  Article selection (self-consistency)
        GC outline + Term Sheet ──▶ run selection prompt N× (parallel, temp 0.3)
                                 ──▶ normalize + validate each run's articles
                                 ──▶ majority vote (keep article if ≥ threshold)

Pass 2  Clause drafting
        for each voted article:
          exact GC article text + mapped SC sections + full Term Sheet
                                 ──▶ drafting prompt ──▶ final SC clause text
```

### Run flow

```python
from special_conditions import (
    FunctionLLMClient, RetryingLLMClient, LLMConfig, TreatyDraftingWorkflow,
)

# 1. Wire a provider by adapting its SDK call into a FunctionLLMClient, then
#    wrap it with retries + structured logging.
client = RetryingLLMClient(FunctionLLMClient(my_provider_call))

# 2. Configure the two passes independently.
workflow = TreatyDraftingWorkflow(
    client,
    selection_config=LLMConfig(model="gpt-4o", temperature=0.3, max_tokens=512),
    drafting_config=LLMConfig(model="gpt-4o", temperature=0.0, max_tokens=2048),
    runs=3,        # self-consistency samples for Pass 1
    threshold=2,   # votes required to keep an article
)

# 3. Run both passes end to end (gc/sc are ParsedDocument, term_sheet is text).
result = workflow.run(gc_document, sc_document, term_sheet)

print(result.vote.selected_articles)          # final voted GC articles
for draft in result.drafts:
    print(draft.article, draft.clause_text)    # drafted SC clause per article

# 4. Persist the full audit trail (raw prompts/responses, per-run normalized
#    selections, final voted set) for reproducibility.
open("audit.json", "w").write(result.model_dump_json(indent=2))
```

See a runnable, network-free example (deterministic mock LLM):

```
python -m special_conditions.llm_demo
```

### Quick start with real API

1. Install dependencies in your venv:

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

2. Put your API key in [.env](.env):

```env
OPENAI_API_KEY=your_real_key_here
OPENAI_MODEL=gpt-4o-mini
```

3. Run the full two-pass workflow with `run_two_pass.py` (one runner, two input modes).

Option A (parse DOCX directly, requires Windows + Word/COM):

```bash
python run_two_pass.py \
  --gc-docx "path/to/General Conditions.docx" \
  --sc-docx "path/to/Special Conditions.docx" \
  --term-docx "path/to/Term Sheet.docx" \
  --out-dir out
```

Option B (cross-platform: use prebuilt templates JSON + term-sheet text):

```bash
python run_two_pass.py \
  --templates-json path/to/templates.json \
  --term-sheet-txt path/to/term_sheet.txt \
  --out-dir out
```

Outputs:
- out/two_pass_result.json: full audit trail (all prompts/responses, vote details, drafts).
- out/drafted_articles: one drafted article text file per selected GC article.
- out/drafted_special_conditions.docx: all drafted articles assembled into a single
  Word document, styled to mirror the General Conditions template (heading styles/fonts
  + body text). Written via `python-docx`, so no MS Word install is needed to produce it.

### Configuration

`LLMConfig` (per pass) controls the model call and its transport retries:

| Field | Default | Purpose |
| --- | --- | --- |
| `model` | `gpt-4o` | Provider model name. |
| `temperature` | `0.3` | Sampling temperature (Pass 1 uses 0.3, Pass 2 defaults to 0.0). |
| `max_tokens` | `1024` | Generation cap. |
| `timeout_s` | `60.0` | Per-call timeout. |
| `max_retries` | `3` | Transport retries (network/5xx) before raising `LLMError`. |
| `backoff_base_s` / `backoff_max_s` | `0.5` / `8.0` | Exponential-backoff-with-jitter bounds. |

`TreatyDraftingWorkflow` / `ArticleSelector` add: `runs` (self-consistency
samples), `threshold` (majority-vote cutoff), and `max_parse_retries` (re-sample
count when a run returns malformed JSON).

### Guarantees

- **Determinism & traceability** — every run persists its raw prompt, raw
  response and normalized selection; the final voted set and every draft are
  stored on the serializable `TwoPassResult`.
- **Validation** — selected article numbers are normalized (`2.1.`, `Article 2.1`
  → `2.1`) and validated against the GC outline; malformed JSON is re-sampled;
  articles that cannot be resolved in the GC template are skipped with a warning.
- **Provider-agnostic** — the workflow depends only on the `LLMClient` port, so
  it is fully unit-testable with no network access.

## Tests

Pure Python, no Word/network required. With `pytest`:

```
python -m pytest tests/ -q
```

Or run any module directly via its standalone harness, e.g.:

```
python tests/test_llm_workflow.py
```