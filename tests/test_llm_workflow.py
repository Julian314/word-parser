"""Tests for the two-pass LLM drafting workflow (pure, no Word/network needed).

Covers Pass 1 normalization + majority voting, both prompt builders, the LLM
transport layer (retry/backoff, function adapter) and the end-to-end two-pass
pipeline with a mocked LLM, plus failure modes (malformed JSON, unresolved GC
articles, exhausted retries).
"""

from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import Executor, Future

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import (  # noqa: E402
    DocumentMetadata,
    DocumentNode,
    DocumentType,
    Formatting,
    ParagraphBlock,
    ParsedDocument,
    ShapeBlock,
)
from special_conditions import (  # noqa: E402
    ArticleSelector,
    ChatMessage,
    ChatRole,
    ClauseDrafter,
    CachingLLMClient,
    DraftingJob,
    FunctionLLMClient,
    GcOutline,
    GcOutlineEntry,
    GeneralConditionArticle,
    LLMClient,
    LLMConfig,
    LLMError,
    LLMResponse,
    RetryingLLMClient,
    TreatyDraftingWorkflow,
    build_drafting_messages,
    build_selection_messages,
    normalize_article,
    restrict_outline,
)
# ---------------------------------------------------------------------------
# Test doubles.
# ---------------------------------------------------------------------------


class InlineExecutor(Executor):
    """Synchronous, deterministic Executor stand-in (runs work in submit)."""

    def submit(self, fn, *args, **kwargs):  # type: ignore[override]
        future: Future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:  # noqa: BLE001 - mirror real Future behaviour
            future.set_exception(exc)
        return future


def scripted_client(responses) -> FunctionLLMClient:
    """A client that returns the given strings in order (one per call)."""
    it = iter(responses)

    def _fn(messages, config):
        try:
            return next(it)
        except StopIteration:  # pragma: no cover - defensive
            raise AssertionError("scripted client ran out of responses")

    return FunctionLLMClient(_fn)


class RaisingClient(LLMClient):
    """A client whose calls always fail at the transport layer."""

    def complete(self, messages, config):
        raise LLMError("boom")


# ---------------------------------------------------------------------------
# Fixtures (parsed GC/SC documents, mirroring test_drafting).
# ---------------------------------------------------------------------------


def _para(text: str) -> ParagraphBlock:
    return ParagraphBlock(text=text, formatting=Formatting())


def _gc_document() -> ParsedDocument:
    art_21 = DocumentNode(
        depth=1,
        list_string="2.1",
        heading_text="Business Covered",
        content=[_para("The reinsurer covers the business defined in the schedule.")],
    )
    duration = DocumentNode(
        depth=2,
        list_string="3.1",
        heading_text="Duration",
        content=[_para("The duration is as stated in the schedule.")],
    )
    art_3 = DocumentNode(
        depth=1,
        list_string="3",
        heading_text="Policy Terms",
        content=[_para("Policy terms apply as follows.")],
        children=[duration],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="a1",
        ),
        root_nodes=[art_21, art_3],
    )


def _sc_document() -> ParsedDocument:
    business = DocumentNode(
        depth=2,
        list_string="1.1",
        heading_text="Business Covered",
        content=[
            _para("(Article 2.1 General Conditions)"),
            ShapeBlock(name="Text Box 1", text="Insert covered business from the term sheet."),
        ],
    )
    scope = DocumentNode(
        depth=1, list_string="1", heading_text="Scope of the Agreement", children=[business]
    )
    policy = DocumentNode(
        depth=1,
        list_string="2",
        heading_text="Policy",
        content=[_para("(Articles 3, 6.3 General Conditions)")],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename="sc.docx",
            content_sha256="b2",
        ),
        root_nodes=[scope, policy],
    )


TERM_SHEET = "Product: Term Life 2026\nQuota Share: 50%\nCurrency: EUR"


def _outline(*articles: str) -> GcOutline:
    return GcOutline(entries=[GcOutlineEntry(article=a) for a in articles])


# ---------------------------------------------------------------------------
# Normalization.
# ---------------------------------------------------------------------------


def test_normalize_article_variants():
    assert normalize_article("2.1.") == "2.1"
    assert normalize_article("Article 3") == "3"
    assert normalize_article(" 6.3 ") == "6.3"
    assert normalize_article("2.1") == "2.1"


# ---------------------------------------------------------------------------
# Pass 1: majority voting.
# ---------------------------------------------------------------------------


def test_majority_vote_includes_only_articles_with_two_votes():
    responses = [
        '{"selected_articles": ["2.1", "3"]}',
        '{"selected_articles": ["2.1", "6.3"]}',
        '{"selected_articles": ["2.1", "3"]}',
    ]
    selector = ArticleSelector(
        scripted_client(responses), runs=3, threshold=2, executor=InlineExecutor()
    )
    vote = selector.select(_outline("2.1", "3", "6.3"), TERM_SHEET)

    assert vote.selected_articles == ["2.1", "3"]
    assert vote.vote_counts == {"2.1": 3, "3": 2, "6.3": 1}
    assert vote.valid_runs == 3
    assert vote.total_runs == 3
    assert len(vote.runs) == 3


def test_vote_normalizes_before_counting():
    # Same article expressed three different ways must count as one article.
    responses = [
        '{"selected_articles": ["2.1."]}',
        '{"selected_articles": ["Article 2.1"]}',
        '{"selected_articles": ["2.1"]}',
    ]
    selector = ArticleSelector(
        scripted_client(responses), runs=3, threshold=2, executor=InlineExecutor()
    )
    vote = selector.select(_outline("2.1"), TERM_SHEET)

    assert vote.selected_articles == ["2.1"]
    assert vote.vote_counts == {"2.1": 3}


def test_selection_drops_articles_not_in_outline():
    responses = ['{"selected_articles": ["2.1", "9.9"]}']
    selector = ArticleSelector(
        scripted_client(responses), runs=1, threshold=1, executor=InlineExecutor()
    )
    vote = selector.select(_outline("2.1"), TERM_SHEET)

    assert vote.selected_articles == ["2.1"]
    assert vote.runs[0].normalized_articles == ["2.1"]


def test_empty_selection_yields_no_articles():
    responses = ['{"selected_articles": []}'] * 3
    selector = ArticleSelector(
        scripted_client(responses), runs=3, threshold=2, executor=InlineExecutor()
    )
    vote = selector.select(_outline("2.1", "3"), TERM_SHEET)

    assert vote.selected_articles == []
    assert vote.valid_runs == 3


# ---------------------------------------------------------------------------
# Pass 1: failure modes.
# ---------------------------------------------------------------------------


def test_malformed_json_is_resampled():
    responses = ["not json at all", '{"selected_articles": ["2.1"]}']
    selector = ArticleSelector(
        scripted_client(responses),
        runs=1,
        threshold=1,
        max_parse_retries=2,
        executor=InlineExecutor(),
    )
    vote = selector.select(_outline("2.1"), TERM_SHEET)

    assert vote.selected_articles == ["2.1"]
    assert vote.runs[0].valid is True
    assert vote.runs[0].normalized_articles == ["2.1"]


def test_persistently_malformed_run_is_invalid():
    responses = ["nope", "still nope"]
    selector = ArticleSelector(
        scripted_client(responses),
        runs=1,
        threshold=1,
        max_parse_retries=1,
        executor=InlineExecutor(),
    )
    vote = selector.select(_outline("2.1"), TERM_SHEET)

    assert vote.selected_articles == []
    assert vote.valid_runs == 0
    assert vote.runs[0].valid is False
    assert "malformed" in vote.runs[0].error
    assert vote.runs[0].raw_response == "still nope"  # last raw response persisted


def test_transport_failure_marks_run_invalid():
    selector = ArticleSelector(RaisingClient(), runs=1, threshold=1, executor=InlineExecutor())
    vote = selector.select(_outline("2.1"), TERM_SHEET)

    assert vote.runs[0].valid is False
    assert "llm error" in vote.runs[0].error


def test_threshold_must_not_exceed_runs():
    try:
        ArticleSelector(scripted_client([]), runs=2, threshold=3)
        assert False, "expected ValueError"
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# Prompt builders.
# ---------------------------------------------------------------------------


def test_selection_prompt_contains_inputs_and_json_contract():
    messages = build_selection_messages("2.1 Business Covered\n3 Policy Terms", "Product: X")

    assert messages[0].role == ChatRole.SYSTEM
    assert messages[0].content == "You are an expert life reinsurance treaty analyst."
    user = messages[1].content
    assert messages[1].role == ChatRole.USER
    assert "GC OUTLINE:\n2.1 Business Covered\n3 Policy Terms" in user
    assert "TERM SHEET:\nProduct: X" in user
    assert "Return strict JSON only:" in user
    assert '"selected_articles"' in user
    # The literal placeholder tokens must be substituted, not left behind.
    assert "{gc_outline}" not in user
    assert "{term_sheet}" not in user


def test_drafting_prompt_preserves_output_format_and_inputs():
    messages = build_drafting_messages(
        "2.1. Business Covered\nBody text.",
        "--- SC 1.1 Business Covered ---\n  - [shape] Insert business.",
        "Quota Share: 50%",
    )

    assert messages[0].content == "You are an expert life reinsurance treaty drafter."
    user = messages[1].content
    assert "GENERAL CONDITIONS ARTICLE:\n2.1. Business Covered\nBody text." in user
    assert "SPECIAL CONDITIONS TEMPLATE ARTICLES:\n--- SC 1.1 Business Covered ---" in user
    assert "TERM SHEET:\nQuota Share: 50%" in user
    # The output-format brace token is literal guidance and must survive intact.
    assert "{EXACT TERM SHEET WORDING}" in user
    assert "append exact supporting wording in single curly braces" in user
    # Crucial: the prompt must document the double-curly convention for the
    # wrapped shape drafting instructions in the SC template articles.
    assert "double curly braces {{...}}" in user
    assert "{gc_article_text}" not in user


# ---------------------------------------------------------------------------
# LLM transport layer.
# ---------------------------------------------------------------------------


def test_function_client_wraps_string_into_response():
    client = FunctionLLMClient(lambda messages, config: "hello")
    response = client.complete(
        [ChatMessage(role=ChatRole.USER, content="hi")], LLMConfig(model="m1")
    )
    assert response.text == "hello"
    assert response.model == "m1"


def test_retrying_client_recovers_after_transient_failures():
    class Flaky(LLMClient):
        def __init__(self, fail_times):
            self.calls = 0
            self.fail_times = fail_times

        def complete(self, messages, config):
            self.calls += 1
            if self.calls <= self.fail_times:
                raise RuntimeError("transient")
            return LLMResponse(text="ok", model=config.model)

    sleeps = []
    inner = Flaky(fail_times=2)
    client = RetryingLLMClient(inner, sleep=sleeps.append, jitter=lambda: 1.0)
    response = client.complete(
        [ChatMessage(role=ChatRole.USER, content="hi")],
        LLMConfig(max_retries=3, backoff_base_s=0.5, backoff_max_s=8.0),
    )

    assert response.text == "ok"
    assert inner.calls == 3
    assert sleeps == [0.5, 1.0]  # base*2^0, base*2^1 (jitter fixed at 1.0)


def test_retrying_client_raises_after_exhausting_retries():
    class AlwaysFail(LLMClient):
        def complete(self, messages, config):
            raise RuntimeError("down")

    sleeps = []
    client = RetryingLLMClient(AlwaysFail(), sleep=sleeps.append, jitter=lambda: 1.0)
    try:
        client.complete(
            [ChatMessage(role=ChatRole.USER, content="hi")], LLMConfig(max_retries=1)
        )
        assert False, "expected LLMError"
    except LLMError as exc:
        assert "failed after 2 attempt" in str(exc)
    assert len(sleeps) == 1  # one backoff between the two attempts


# ---------------------------------------------------------------------------
# Pass 2: drafting.
# ---------------------------------------------------------------------------


def test_draft_job_returns_clause_text():
    gc = GeneralConditionArticle(
        article="2.1",
        title="Business Covered",
        text="2.1 Business Covered\nThe reinsurer covers the schedule business.",
        found=True,
    )
    job = DraftingJob(general_condition=gc, related_special_conditions=[])
    drafter = ClauseDrafter(scripted_client(["2.1. Business Covered\n{Quota Share: 50%}"]))

    result = drafter.draft_job(job, "Quota Share: 50%")

    assert result.skipped is False
    assert result.clause_text == "2.1. Business Covered\n{Quota Share: 50%}"
    assert result.request.messages  # prompt persisted for audit


def test_draft_job_skips_unresolved_gc_article():
    gc = GeneralConditionArticle(article="6.3", found=False)
    job = DraftingJob(general_condition=gc, related_special_conditions=[])
    drafter = ClauseDrafter(scripted_client(["should not be called"]))

    result = drafter.draft_job(job, TERM_SHEET)

    assert result.skipped is True
    assert "not found" in result.error
    assert result.request.messages == []


# ---------------------------------------------------------------------------
# End-to-end two-pass workflow.
# ---------------------------------------------------------------------------


def _routing_client() -> FunctionLLMClient:
    def _fn(messages, config):
        joined = "\n".join(message.content for message in messages)
        if "Select which General Conditions" in joined:
            return '{"selected_articles": ["2.1", "3"], "rationale_by_article": {}}'
        if "Draft the Special Conditions article" in joined:
            return "DRAFTED CLAUSE\n{Quota Share: 50%}"
        raise AssertionError("unexpected prompt routed to the client")

    return FunctionLLMClient(_fn)


def test_two_pass_workflow_selects_then_drafts():
    workflow = TreatyDraftingWorkflow(_routing_client(), runs=3, threshold=2)
    result = workflow.run(_gc_document(), _sc_document(), TERM_SHEET)

    # Pass 1: both articles voted in by all three runs.
    assert result.vote.selected_articles == ["2.1", "3"]
    assert result.vote.valid_runs == 3

    # Pass 2: one non-skipped draft per selected article.
    drafts = {draft.article: draft for draft in result.drafts}
    assert set(drafts) == {"2.1", "3"}
    assert all(not draft.skipped for draft in result.drafts)
    assert all(draft.clause_text.startswith("DRAFTED CLAUSE") for draft in result.drafts)

    # Traceability: raw prompts persisted per run, result fully serializable.
    assert len(result.vote.runs) == 3
    assert all(run.prompt for run in result.vote.runs)
    assert result.model_dump_json()


def _chaptered_gc_document() -> ParsedDocument:
    """GC chapter '8' (Claims) with subheaders 8.1/8.2/8.3."""
    subs = [
        DocumentNode(depth=2, list_string="8.1", heading_text="Notice", content=[_para("Give notice.")]),
        DocumentNode(depth=2, list_string="8.2", heading_text="Proof", content=[_para("Provide proof.")]),
        DocumentNode(depth=2, list_string="8.3", heading_text="Payment", content=[_para("Pay claims.")]),
    ]
    chapter = DocumentNode(
        depth=1,
        list_string="8",
        heading_text="Claims",
        content=[_para("Claims handling applies.")],
        children=subs,
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.GENERAL_CONDITIONS,
            source_filename="gc.docx",
            content_sha256="c3",
        ),
        root_nodes=[chapter],
    )


def _chaptered_sc_document() -> ParsedDocument:
    """SC sections referencing two sub-articles (8.2, 8.3) of the same chapter."""
    proof = DocumentNode(
        depth=1,
        list_string="1",
        heading_text="Proof of Claim",
        content=[_para("(Article 8.2 General Conditions)"), ShapeBlock(text="Insert proof docs.")],
    )
    payment = DocumentNode(
        depth=1,
        list_string="2",
        heading_text="Claim Payment",
        content=[_para("(Article 8.3 General Conditions)"), ShapeBlock(text="Insert payment terms.")],
    )
    return ParsedDocument(
        metadata=DocumentMetadata(
            document_type=DocumentType.SPECIAL_CONDITIONS,
            source_filename="sc.docx",
            content_sha256="d4",
        ),
        root_nodes=[proof, payment],
    )


class _ChapterRoutingClient(LLMClient):
    """Selects sub-article 8.2 and records the drafting prompt it receives."""

    def __init__(self) -> None:
        self.drafting_prompts = []

    def complete(self, messages, config):
        joined = "\n".join(message.content for message in messages)
        if "Select which General Conditions" in joined:
            # Select only ONE sub-article of chapter 8.
            return LLMResponse(
                text='{"selected_articles": ["8.2"], "rationale_by_article": {}}',
                model=config.model,
            )
        if "Draft the Special Conditions article" in joined:
            self.drafting_prompts.append(joined)
            return LLMResponse(text="DRAFTED CHAPTER 8", model=config.model)
        raise AssertionError("unexpected prompt routed to the client")


def test_workflow_drafts_whole_chapter_once_from_a_selected_subarticle():
    # Selecting sub-article 8.2 must draft the WHOLE chapter 8 exactly once, with
    # every subheader and both SC sections (8.2 and 8.3) in the single prompt.
    client = _ChapterRoutingClient()
    workflow = TreatyDraftingWorkflow(client, runs=1, threshold=1)
    result = workflow.run(_chaptered_gc_document(), _chaptered_sc_document(), TERM_SHEET)

    # Exactly one draft, keyed by the chapter number.
    assert [draft.article for draft in result.drafts] == ["8"]

    prompt = client.drafting_prompts[0]
    # Whole chapter (heading + all subheaders + body) is present.
    for fragment in ["8 Claims", "8.1 Notice", "8.2 Proof", "8.3 Payment", "Pay claims."]:
        assert fragment in prompt
    # Both corresponding SC template sections are bundled in.
    assert "--- SC 1 Proof of Claim ---" in prompt
    assert "--- SC 2 Claim Payment ---" in prompt
    assert "{{Insert proof docs.}}" in prompt
    assert "{{Insert payment terms.}}" in prompt


# ---------------------------------------------------------------------------
# Pass 1 outline restriction (only offer SC-covered GC articles).
# ---------------------------------------------------------------------------


def test_restrict_outline_keeps_only_covered_articles():
    outline = _outline("2.1", "3", "3.1", "6.3")
    restricted = restrict_outline(outline, ["2.1", "3"])

    assert [entry.article for entry in restricted.entries] == ["2.1", "3"]


def test_restrict_outline_normalizes_article_forms():
    outline = _outline("2.1", "3")
    restricted = restrict_outline(outline, ["Article 2.1", "3."])

    assert {entry.article for entry in restricted.entries} == {"2.1", "3"}


class _RecordingClient(LLMClient):
    """Routing client that records the GC outline seen by Pass 1 selection."""

    def __init__(self) -> None:
        self.selection_outlines = []

    def complete(self, messages, config):
        joined = "\n".join(message.content for message in messages)
        if "Select which General Conditions" in joined:
            self.selection_outlines.append(joined)
            return LLMResponse(
                text='{"selected_articles": ["2.1", "3"], "rationale_by_article": {}}',
                model=config.model,
            )
        if "Draft the Special Conditions article" in joined:
            return LLMResponse(text="DRAFTED CLAUSE\n{Quota Share: 50%}", model=config.model)
        raise AssertionError("unexpected prompt routed to the client")


def test_workflow_offers_only_sc_covered_articles_to_selection():
    # GC defines 2.1, 3 and 3.1; the SC template only references 2.1, 3 and 6.3.
    # Pass 1 must therefore see 2.1 and 3, but never the uncovered GC sub-article
    # 3.1 (nor 6.3, which has no GC article at all).
    client = _RecordingClient()
    workflow = TreatyDraftingWorkflow(client, runs=1, threshold=1)
    result = workflow.run(_gc_document(), _sc_document(), TERM_SHEET)

    assert client.selection_outlines, "selection prompt was never issued"
    prompt = client.selection_outlines[0]
    # Isolate the rendered GC OUTLINE block (the JSON contract below also mentions
    # article numbers as examples, so scope the assertions to the outline itself).
    outline_block = prompt.split("GC OUTLINE:", 1)[1].split("TERM SHEET:", 1)[0]
    outline_articles = {
        line.split()[0] for line in outline_block.splitlines() if line.strip()
    }
    assert outline_articles == {"2.1", "3"}
    assert result.vote.selected_articles == ["2.1", "3"]


# ---------------------------------------------------------------------------
# LLM response caching.
# ---------------------------------------------------------------------------


class _CountingClient(LLMClient):
    """Counts calls and returns a fresh, distinguishable response each time."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages, config):
        self.calls += 1
        return LLMResponse(text=f"response-{self.calls}", model=config.model)


def test_caching_client_memoizes_deterministic_calls():
    inner = _CountingClient()
    client = CachingLLMClient(inner)
    messages = [ChatMessage(role=ChatRole.USER, content="draft it")]
    config = LLMConfig(model="m", temperature=0.0)

    first = client.complete(messages, config)
    second = client.complete(messages, config)

    assert inner.calls == 1  # second call served from cache
    assert first.text == second.text == "response-1"


def test_caching_client_bypasses_sampled_calls_by_default():
    inner = _CountingClient()
    client = CachingLLMClient(inner)
    messages = [ChatMessage(role=ChatRole.USER, content="select")]
    config = LLMConfig(model="m", temperature=0.3)

    first = client.complete(messages, config)
    second = client.complete(messages, config)

    assert inner.calls == 2  # sampled calls stay independent (self-consistency)
    assert first.text == "response-1"
    assert second.text == "response-2"


def test_caching_client_can_opt_into_caching_sampled_calls():
    inner = _CountingClient()
    client = CachingLLMClient(inner, cache_sampled=True)
    messages = [ChatMessage(role=ChatRole.USER, content="select")]
    config = LLMConfig(model="m", temperature=0.3)

    client.complete(messages, config)
    client.complete(messages, config)

    assert inner.calls == 1


def test_caching_client_differentiates_by_prompt_and_config():
    inner = _CountingClient()
    client = CachingLLMClient(inner)
    config = LLMConfig(model="m", temperature=0.0)

    client.complete([ChatMessage(role=ChatRole.USER, content="a")], config)
    client.complete([ChatMessage(role=ChatRole.USER, content="b")], config)
    client.complete(
        [ChatMessage(role=ChatRole.USER, content="a")],
        LLMConfig(model="m", temperature=0.0, max_tokens=99),
    )

    assert inner.calls == 3  # different content/config -> distinct cache keys


def test_caching_client_persists_across_instances_via_disk():
    messages = [ChatMessage(role=ChatRole.USER, content="draft it")]
    config = LLMConfig(model="m", temperature=0.0)
    with tempfile.TemporaryDirectory() as cache_dir:
        first_inner = _CountingClient()
        CachingLLMClient(first_inner, cache_dir=cache_dir).complete(messages, config)
        assert first_inner.calls == 1

        # A brand-new client (cold in-memory cache) must reuse the disk entry.
        second_inner = _CountingClient()
        response = CachingLLMClient(second_inner, cache_dir=cache_dir).complete(
            messages, config
        )
        assert second_inner.calls == 0
        assert response.text == "response-1"


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"\n{len(tests)} tests passed.")


if __name__ == "__main__":
    _run_all()
