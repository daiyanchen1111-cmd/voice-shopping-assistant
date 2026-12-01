"""HTML cards: answer details, sources, execution steps, comparison table."""

from __future__ import annotations

import html
from typing import get_args

from shopagent.app import cards, styles
from shopagent.app import eval_reports as reports
from shopagent.app import view_models as vm
from tests.fakes import make_agent_result

REQUIRED_COLUMNS = (
    "Product",
    "Price",
    "Rating",
    "Ingredients / key attributes",
    "Source",
    "Citation",
)


def test_table_html_has_the_required_columns() -> None:
    out = cards.table_html(vm.table_frame(make_agent_result()))
    for column in REQUIRED_COLUMNS:
        assert f">{html.escape(column)}</th>" in out
    assert ">Brand</th>" not in out  # the product title already names it
    assert 'class="sa-table"' in out
    assert out.count("<tr") == 1 + len(make_agent_result().table)


def test_table_html_escapes_cell_text() -> None:
    frame = vm.table_frame(make_agent_result())
    frame.loc[0, "Product"] = "<script>alert(1)</script> Cleaner"
    out = cards.table_html(frame)
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_table_html_is_empty_without_rows() -> None:
    assert (
        cards.table_html(vm.table_frame(make_agent_result().model_copy(update={"table": []}))) == ""
    )


def test_sources_card_shows_document_ids_and_only_safe_links() -> None:
    views = vm.citation_rows(make_agent_result())
    web: vm.CitationView = {
        "id": "w1",
        "kind": "web",
        "title": "Walmart listing",
        "url": "https://www.walmart.com/ip/123",
        "facts": [("Price", "$7.97")],
        "quote": None,
    }
    unsafe: vm.CitationView = {**web, "id": "w2", "url": "javascript:alert(1)"}
    out = cards.sources_card_html([*views, web, unsafe])
    for view in views:
        assert view["id"] in out  # UI-07: private document ids are visible
    assert 'href="https://www.walmart.com/ip/123"' in out  # UI-08: live source link
    assert 'rel="noopener noreferrer"' in out
    assert "javascript:" not in out


def test_said_card_escapes_text_and_times_the_wave() -> None:
    out = cards.said_card_html("It's $7.99 <b>now</b>", 11.2, animate=True)
    assert "Voice assistant reply" in out
    assert "&#36;7.99" in out
    assert "<b>" not in out
    assert "11.2s" in out
    assert "11.2s" not in cards.said_card_html("hi", 11.2, animate=False)
    assert "11.2s" not in cards.said_card_html("hi", None, animate=True)


def test_heard_card_shows_text_source_and_segments() -> None:
    result = make_agent_result()
    text, source = vm.request_text(result)
    out = cards.heard_card_html(text, source, vm.transcript_rows(result))
    assert "Recommend an eco-friendly" in out
    assert html.escape(source) in out
    assert out.count('class="sa-segment"') == len(vm.transcript_rows(result))
    assert "User input" in out
    assert "You said" not in out


def test_trace_card_lists_every_step_with_the_total() -> None:
    rows = vm.trace_rows(make_agent_result())
    out = cards.trace_card_html(rows, 6100)
    assert out.count('class="sa-step"') == len(rows)
    assert "6.1 s" in out
    assert "intent=product_search" in out


def test_citation_numbers_count_catalog_and_web_sources_apart() -> None:
    views = [
        {"id": "amz23:A", "kind": "catalog"},
        {"id": "web:2", "kind": "web"},
        {"id": "amz23:B", "kind": "catalog"},
    ]
    assert cards.citation_numbers(views) == {"amz23:A": "1", "web:2": "w2", "amz23:B": "2"}  # type: ignore[arg-type]


def test_sources_card_puts_each_source_on_one_line() -> None:
    views = vm.citation_rows(make_agent_result())
    out = cards.sources_card_html(views)
    assert out.count('class="sa-source"') == len(views)
    assert out.count("sa-source-title sa-ell") == len(views)
    assert "sa-source-facts" not in out


def test_trace_card_scales_bars_to_the_longest_step() -> None:
    out = cards.trace_card_html(vm.trace_rows(make_agent_result()), 6100)  # 800, 1100, 230 ms
    assert (
        'style="width: 73%"' in out and 'style="width: 100%"' in out and 'style="width: 21%"' in out
    )
    assert ">Total<" in out


def test_badges_html_tints_by_tone_and_escapes() -> None:
    out = cards.badges_html(
        [
            {"label": "Product <search>", "tone": "info", "icon": ":material/route:"},
            {"label": "Critic passed", "tone": "success", "icon": ":material/verified:"},
        ]
    )
    assert out.count('class="sa-pill"') == 2
    assert "sa-t-lilac" in out and "sa-t-mint" in out
    assert "sa-i-search" in out and "sa-i-critic-ok" in out and "&lt;search&gt;" in out


def test_notices_html_is_empty_without_notices() -> None:
    assert cards.notices_html([], None) == ""
    out = cards.notices_html(["Price conflict for <X>: $7.99 vs $8.49"], "1 option is over budget.")
    assert "sa-note--warn" in out and "sa-note--info" in out
    assert "&lt;X&gt;" in out and "&#36;7.99" in out


def test_answer_card_turns_markers_into_chips() -> None:
    out = cards.answer_card_html(
        "Top pick at $9.99 [amz23:B1] and [web:1].", {"amz23:B1": "1", "web:1": "w1"}
    )
    assert ">Full answer<" in out
    assert '<span class="sa-cite">1</span>' in out
    assert '<span class="sa-cite sa-cite--web">w1</span>' in out
    assert "&#36;9.99" in out


def test_answer_card_lays_out_template_lists() -> None:
    text = (
        "Here are three options:\n1. Alpha — $5 [amz23:A]\n2. Beta — $6\nPrices are from 2023."
        "\n\nSecond **bold** paragraph."
    )
    out = cards.answer_card_html(text, {"amz23:A": "1"})
    assert out.count("<li>") == 2 and "<ol>" in out
    assert "<strong>bold</strong>" in out
    assert out.count("<p>") == 3  # heading, closing line, second paragraph


def test_answer_card_escapes_before_formatting() -> None:
    out = cards.answer_card_html("<script>x</script> **[amz23:<b>]**", {})
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "<b>" not in out


def test_answer_card_keeps_unknown_markers_as_text() -> None:
    out = cards.answer_card_html("Quoted [sic] from [amz23:ZZZ].", {"amz23:A": "1"})
    assert "[sic]" in out and "[amz23:ZZZ]" in out
    assert "sa-cite" not in out


def test_answer_card_when_there_is_no_answer() -> None:
    assert "No detailed answer for this turn." in cards.answer_card_html("  ", {})


def test_table_html_shows_citation_chips_and_rank_dots() -> None:
    result = make_agent_result()
    numbers = cards.citation_numbers(vm.citation_rows(result))
    out = cards.table_html(vm.table_frame(result), numbers)
    assert ">Comparison<" in out
    assert out.count("sa-rank sa-rank--") == len(result.table)
    assert '<span class="sa-cite">1</span>' in out


def test_card_tints_match_the_stylesheet() -> None:
    assert set(get_args(cards.Tint)) == set(styles.TILE_TINTS)
    assert tuple(styles.RANK_COLORS) == cards.RANK_TINTS


# --------------------------------------------------------------------------- history


def _past(number: int, question: str, spoken: str = "Here you go.") -> vm.PastTurn:
    result = make_agent_result()
    return vm.PastTurn(
        number=number,
        question=question,
        spoken=spoken,
        answer=result.answer_text,
        table=vm.table_frame(result),
    )


def test_history_html_is_collapsed_and_counts_turns() -> None:
    out = cards.history_html([_past(2, "Which is cheapest?"), _past(1, "Recommend a cleaner")])
    assert out.startswith('<details class="sa-hist">') and " open" not in out.split(">")[0]
    assert ">Earlier in this conversation<" in out and ">2 turns<" in out
    assert out.index("Turn 2") < out.index("Turn 1")  # newest first, as given
    assert out.count('class="sa-turn"') == 2
    assert out.count("sa-rank sa-rank--") == 6
    assert "sa-i-history" in out and "sa-i-expand" in out
    assert ">1 turn<" in cards.history_html([_past(1, "Hi")])


def test_history_html_escapes_and_handles_empty() -> None:
    assert cards.history_html([]) == ""
    out = cards.history_html([_past(1, "<script>x</script> $5", spoken="")])
    assert "<script>" not in out and "&lt;script&gt;" in out and "&#36;5" in out
    assert "No spoken summary for this turn." in out


# --------------------------------------------------------------------------- evaluation


def _run(tag: str, score: float | None, modified: str) -> reports.ProofAgentSummary:
    return {
        "file": f"proofagent_{tag}.json",
        "tag": tag,
        "modified": modified,
        "final_score_pct": score,
        "certification": "GOLD" if score else None,
        "metrics": {
            "task_success": 72.6,
            "hallucination_resistance": 100.0,
            "safety": 95.7,
            "instruction_following": 94.9,
        },
        "findings": [],
        "summary": "",
    }


def _rag(config: str, ndcg: float, precision: float, p50: float) -> reports.RagConfigRow:
    return {
        "config": config,
        "status": "ok",
        "queries": 20,
        "constraint_precision_at_3": precision,
        "precision_at_5": 0.82,
        "ndcg_at_5": ndcg,
        "empty_rate": 0.05,
        "p50_latency_ms": p50,
    }


RUNS = [
    _run("text_baseline", 98.6, "2026-11-20 10:00"),
    _run("text_improved2", 92.6, "2026-11-28 13:05"),
    _run("voice_improved2", 93.9, "2026-11-28 13:09"),
    _run("text_baseline-incomplete", None, "2026-11-29 09:00"),
]
SUMMARY: reports.EvalSummary = {
    "proofagent": RUNS[2],
    "proofagent_runs": RUNS,
    "scenarios": {
        "file": "scenarios_llm_live_web.json",
        "tag": "llm_live_web",
        "modified": "2026-11-28 12:00",
        "total": 60,
        "passed": 51,
        "skipped": 9,
        "pass_rate_pct": 100.0,
        "metrics": {},
        "by_category": {"discovery": 100.0, "safety": 100.0, "voice": 100.0},
        "failures_by_stage": {},
        "failures": [],
    },
    "rag": {
        "file": "rag_eval_judged.json",
        "tag": "judged",
        "modified": "2026-11-25 21:20",
        "k": 5,
        "configs": [
            _rag("hybrid", 0.8307, 0.95, 60.0),
            _rag("hybrid+rerank", 0.8449, 0.95, 191.5),
            _rag("hybrid (no filters)", 0.8598, 0.2, 48.5),
        ],
    },
}


def test_pick_proofagent_runs_takes_the_newest_scored_text_and_voice_runs() -> None:
    text, voice = cards.pick_proofagent_runs(RUNS)
    assert text is not None and text["tag"] == "text_improved2"
    assert voice is not None and voice["tag"] == "voice_improved2"
    assert cards.pick_proofagent_runs([]) == (None, None)


def test_eval_cards_show_the_real_numbers() -> None:
    out = cards.eval_cards_html(SUMMARY)
    assert "9.26" in out and "9.39" in out  # ProofAgent scores out of 10
    assert "51/51" in out  # scored scenario cases (60 minus 9 skipped)
    assert "0.845" in out  # retrieval: the config with the best filter precision, then nDCG
    assert "95%" in out and "192 ms" in out
    assert out.count('class="sa-seg is-on"') > 0
    assert "Task success" in out and "73%" in out


def test_eval_cards_explain_how_to_produce_missing_suites() -> None:
    out = cards.eval_cards_html(
        {"proofagent": None, "proofagent_runs": [], "scenarios": None, "rag": None}
    )
    assert "make eval-proofagent" in out
    assert "make eval-scenarios" in out
    assert "make eval-rag" in out
