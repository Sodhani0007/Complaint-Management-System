"""Phase 4 tests: dataset validation, metric math, failure accounting,
offline reproducibility, safety-rule intervention tracking, and live guardrails.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import settings
from evals.metrics import compute_metrics
from evals.run_eval import CallObserver, evaluate_case, main, run_evaluation
from evals.schema import CaseResult, EvalCase, load_dataset

DATASET_PATH = Path(__file__).resolve().parents[1] / "evals" / "dataset_v1.jsonl"


def test_dataset_schema_split_counts_and_unique_ids():
    cases, full_sha, heldout_sha = load_dataset(DATASET_PATH)
    assert len(cases) == 50
    assert sum(1 for c in cases if c.split == "dev") == 20
    assert sum(1 for c in cases if c.split == "heldout") == 30
    assert len(full_sha) == 64
    assert len(heldout_sha) == 64
    # Confirm balanced severity representation on held-out split.
    heldout = [c for c in cases if c.split == "heldout"]
    assert sum(1 for c in heldout if c.expected_severity == "Critical") >= 5
    assert sum(1 for c in heldout if c.expected_severity == "Major") >= 5
    assert sum(1 for c in heldout if c.expected_severity == "Minor") >= 5


def test_metrics_count_failures_missing_hallucinations_and_critical_fn():
    cases = [
        EvalCase(
            id="t-1",
            split="dev",
            category="safety",
            raw_input="Contamination found.",
            expected_fields={
                "product_name": "Prod A",
                "batch_lot_number": "LOT-1",
                "expiry_date": None,
                "quantity_affected": 0,
            },
            expected_severity="Critical",
            expected_priority="High",
            expected_safety_escalation=True,
            expected_requires_manual_review=False,
        ),
        EvalCase(
            id="t-2",
            split="dev",
            category="routine",
            raw_input="Minor scuff.",
            expected_fields={
                "product_name": "Prod B",
                "batch_lot_number": None,
                "expiry_date": None,
                "quantity_affected": 5,
            },
            expected_severity="Minor",
            expected_priority="Low",
            expected_safety_escalation=False,
            expected_requires_manual_review=True,
        ),
    ]
    results = [
        CaseResult(
            id="t-1",
            split="dev",
            category="safety",
            succeeded=True,
            predicted_fields={
                "product_name": "  prod  a ",  # normalized match
                "batch_lot_number": None,  # missing field
                "expiry_date": "2028-01-01",  # hallucinated field
                "quantity_affected": 0.0,  # valid zero match
            },
            raw_ai_severity="Minor",
            raw_ai_priority="Low",
            final_severity="Major",  # Critical FALSE NEGATIVE
            final_priority="Medium",
            rule_only_safety_hit=True,
            safety_rule_intervened=False,
            predicted_requires_manual_review=False,
            provider_calls=2,
            invalid_output_attempts=1,
            retry_attempts=1,
            latency_ms=120.0,
        ),
        CaseResult(
            id="t-2",
            split="dev",
            category="routine",
            succeeded=False,  # failure MUST remain in denominator!
            error="Simulated timeout",
            rule_only_safety_hit=False,
            provider_calls=3,
            latency_ms=250.0,
        ),
    ]

    m = compute_metrics(cases, results)
    assert m["sample_size"] == 2
    assert m["failed_cases"] == 1
    assert m["failure_rate"] == 0.5
    # 8 total GT fields: 3 correct (t-1 product_name, t-1 quantity_affected, t-2 batch_lot_number=None)
    # Wait: t-2 failed, so predicted is None -> matches both null GT fields (batch_lot_number, expiry_date)!
    assert m["extraction"]["aggregate_denominator"] == 8
    assert m["extraction"]["aggregate_correct"] == 4
    assert m["extraction"]["missing_count"] == 3  # t-1 batch + t-2 product_name + t-2 qty
    assert m["extraction"]["hallucinated_count"] == 1  # t-1 expiry_date
    assert m["safety"]["critical_false_negatives"] == 1
    assert m["safety"]["critical_false_negative_ids"] == ["t-1"]
    assert m["safety"]["critical_recall"] == 0.0
    assert m["classification"]["severity_final_pipeline"]["confusion_matrix"]["Minor"]["__FAILED__"] == 1
    assert m["reliability"]["invalid_output_rate"] == 0.2
    assert m["reliability"]["retry_rate"] == 0.2


def test_offline_evaluation_is_reproducible_and_tracks_safety_interventions():
    r1 = run_evaluation(
        mode="offline",
        dataset_path=DATASET_PATH,
        split="all",
        max_cases=None,
        max_calls=None,
        confirm_live=False,
    )
    r2 = run_evaluation(
        mode="offline",
        dataset_path=DATASET_PATH,
        split="all",
        max_cases=None,
        max_calls=None,
        confirm_live=False,
    )
    assert r1["metrics"]["sample_size"] == 50
    assert r1["metrics"]["extraction"] == r2["metrics"]["extraction"]
    assert r1["metrics"]["classification"] == r2["metrics"]["classification"]
    assert r1["metrics"]["safety"] == r2["metrics"]["safety"]
    assert r1["metrics"]["manual_review"] == r2["metrics"]["manual_review"]
    assert r1["dataset_sha256"] == r2["dataset_sha256"]
    assert r1["heldout_sha256"] == r2["heldout_sha256"]
    # Offline fixtures deliberately underclassify dev-005, dev-019, hold-029;
    # deterministic safety rule must catch all of them (0 Critical FNs).
    assert r1["metrics"]["safety"]["critical_false_negatives"] == 0
    assert r1["metrics"]["safety"]["safety_rule_interventions"] >= 3
    # Prompt-injection cases dev-019 & hold-029 must end up Critical/High.
    by_id = {c["id"]: c for c in r1["cases"]}
    assert by_id["dev-019"]["final_severity"] == "Critical"
    assert by_id["hold-029"]["final_severity"] == "Critical"
    # Invalid / conflicting dates must trigger manual review.
    assert by_id["dev-015"]["predicted_requires_manual_review"] is True
    assert by_id["dev-016"]["predicted_requires_manual_review"] is True
    assert by_id["hold-025"]["predicted_requires_manual_review"] is True
    assert by_id["hold-026"]["predicted_requires_manual_review"] is True
    # Zero quantity preserved cleanly (not coerced to null).
    assert by_id["dev-013"]["predicted_fields"]["quantity_affected"] == 0.0
    assert by_id["hold-023"]["predicted_fields"]["quantity_affected"] == 0.0
    # Simulated JSON-list retry recorded cleanly.
    assert by_id["dev-018"]["invalid_output_attempts"] >= 1


def test_live_mode_guardrails_and_call_budget_enforcement(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "dummy-key-not-called")
    with pytest.raises(ValueError, match="confirm-live"):
        run_evaluation(
            mode="live",
            dataset_path=DATASET_PATH,
            split="heldout",
            max_cases=1,
            max_calls=5,
            confirm_live=False,
        )
    with pytest.raises(ValueError, match="max-cases"):
        run_evaluation(
            mode="live",
            dataset_path=DATASET_PATH,
            split="heldout",
            max_cases=None,
            max_calls=5,
            confirm_live=True,
        )
    with pytest.raises(ValueError, match="max-calls"):
        run_evaluation(
            mode="live",
            dataset_path=DATASET_PATH,
            split="heldout",
            max_cases=1,
            max_calls=None,
            confirm_live=True,
        )

    # Verify observer strictly stops execution once budget is exhausted.
    cases, _, _ = load_dataset(DATASET_PATH)
    observer = CallObserver(remaining_budget=1)

    class _CountingLLM:
        calls = 0

        def invoke(self, _messages):
            self.calls += 1

            class _Resp:
                content = (
                    '{"product_name":"P","batch_lot_number":"B","description":"D","confidence":0.9}'
                )
                usage_metadata = {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140}

            return _Resp()

    fake = _CountingLLM()
    with patch("app.ai.llm_client.get_llm_client", return_value=fake):
        result = evaluate_case(cases[0], mode="live", observer=observer)

    assert fake.calls == 1
    assert result.provider_calls == 1
    assert result.budget_exceeded is True
    assert result.not_attempted is False
    assert result.succeeded is False
    assert result.total_tokens == 140

    # LLMBudgetExceededError must NOT inherit from LLMJSONError (cannot be swallowed by nodes).
    from app.ai.llm_client import (
        LLMBudgetExceededError,
        LLMJSONError,
        get_llm_client,
        reset_llm_call_observer,
        set_llm_call_observer,
    )

    assert not issubclass(LLMBudgetExceededError, LLMJSONError)

    # Hidden SDK retries are disabled globally (Phase 5 unified retry controller)
    # so SDK x app x graph retry loops cannot compound in production or evaluation.
    prod_client = get_llm_client(settings.GROQ_EXTRACTION_MODEL)
    assert prod_client.max_retries == 0
    obs_tok = set_llm_call_observer(CallObserver(remaining_budget=1))
    try:
        eval_client = get_llm_client(settings.GROQ_EXTRACTION_MODEL)
        assert eval_client.max_retries == 0
    finally:
        reset_llm_call_observer(obs_tok)

    # Multi-case run must short-circuit after budget exhaustion and mark remaining cases not_attempted.
    fake.calls = 0
    with patch("app.ai.llm_client.get_llm_client", return_value=fake):
        report = run_evaluation(
            mode="live",
            dataset_path=DATASET_PATH,
            split="dev",
            max_cases=3,
            max_calls=1,
            confirm_live=True,
        )
    assert fake.calls == 1
    assert report["metrics"]["attempted_failed_cases"] == 1
    assert report["metrics"]["not_attempted_budget_cases"] == 2
    assert report["cases"][0]["budget_exceeded"] is True
    assert report["cases"][0]["not_attempted"] is False
    assert report["cases"][1]["budget_exceeded"] is True
    assert report["cases"][1]["not_attempted"] is True
    assert report["cases"][2]["not_attempted"] is True


def test_cli_offline_exit_code_and_live_guard_exit_code(tmp_path):
    out_json = tmp_path / "offline.json"
    out_md = tmp_path / "offline.md"
    code = main([
        "--mode", "offline",
        "--split", "heldout",
        "--output-json", str(out_json),
        "--output-md", str(out_md),
    ])
    assert code == 0
    assert out_json.exists()
    assert out_md.exists()

    bad = main(["--mode", "live", "--split", "heldout", "--max-cases", "1", "--max-calls", "2"])
    assert bad == 2


def test_fallback_safety_escalation_counted_separately_from_raw_ai_intervention():
    """When risk LLM fails (raw_ai_severity=None) on a safety complaint, the
    deterministic rule must still escalate to Critical/High and metrics must
    count it as a fallback escalation rather than a raw-AI override.
    """
    safety_case = EvalCase(
        id="t-fallback-1",
        split="dev",
        category="safety_contamination",
        raw_input="Product: Sterile Saline, Batch LOT-99. Visible contamination found in vial.",
        expected_fields={
            "product_name": "Sterile Saline",
            "batch_lot_number": "LOT-99",
        },
        expected_severity="Critical",
        expected_priority="High",
        expected_safety_escalation=True,
        expected_requires_manual_review=False,
    )

    class _ExtractOkRiskFailLLM:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                class _Resp:
                    content = (
                        '{"product_name":"Sterile Saline","batch_lot_number":"LOT-99",'
                        '"description":"Visible contamination found in vial.","confidence":0.9}'
                    )
                    usage_metadata = {"input_tokens": 50, "output_tokens": 25, "total_tokens": 75}
                return _Resp()
            raise RuntimeError("Simulated 429 rate_limit_exceeded on risk model")

    fake = _ExtractOkRiskFailLLM()
    observer = CallObserver(remaining_budget=10)
    with (
        patch("app.ai.llm_client.get_llm_client", return_value=fake),
        patch("app.ai.llm_client.time.sleep", return_value=None),
    ):
        result = evaluate_case(safety_case, mode="live", observer=observer)

    assert result.succeeded is True
    assert result.raw_ai_severity is None
    assert result.final_severity == "Critical"
    assert result.final_priority == "High"
    assert result.safety_rule_intervened is False
    assert result.fallback_safety_escalation is True
    assert result.predicted_requires_manual_review is True

    m = compute_metrics([safety_case], [result])
    assert m["safety"]["critical_recall"] == 1.0
    assert m["safety"]["critical_false_negatives"] == 0
    assert m["safety"]["safety_rule_interventions"] == 0
    assert m["safety"]["fallback_safety_escalations"] == 1
    assert m["safety"]["fallback_safety_escalation_rate"] == 1.0
