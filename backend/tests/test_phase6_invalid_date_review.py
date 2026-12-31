"""Independent regression tests for deterministic invalid ISO source-date detection.

Uses newly authored synthetic fixtures (not copied from frozen evaluation sets)
to verify that impossible ISO dates explicitly present in raw source text still
trigger manual review even when extraction-v2 emits null for the date field.
"""

from app.ai.nodes.finalize import finalize
from app.ai.nodes.validate import detect_invalid_iso_source_dates


def test_detect_invalid_iso_source_dates_flags_impossible_calendar_dates():
    assert detect_invalid_iso_source_dates("Bottle printed Mfg 2025-02-29 in carton.") == ["2025-02-29"]
    assert detect_invalid_iso_source_dates("Label shows Exp 2027-04-31 and Mfg 2026-00-12.") == [
        "2027-04-31",
        "2026-00-12",
    ]
    assert detect_invalid_iso_source_dates("Duplicate bad date 2029-13-01 and 2029-13-01.") == ["2029-13-01"]


def test_detect_invalid_iso_source_dates_ignores_valid_missing_ambiguous_and_lot_codes():
    # Valid calendar dates including leap-year Feb 29 (2028)
    assert detect_invalid_iso_source_dates("Mfg 2026-06-15, Exp 2028-02-29.") == []
    # Missing dates
    assert detect_invalid_iso_source_dates("No manufacturing or expiry date supplied.") == []
    # Ambiguous slash formats are deliberately NOT flagged
    assert detect_invalid_iso_source_dates("Received on 03/04/2026 or 12/05/2026.") == []
    # Hyphenated lot/serial identifiers containing numeric groups are ignored
    assert detect_invalid_iso_source_dates("Batch LOT-2026-13-40 arrived damaged.") == []
    assert detect_invalid_iso_source_dates("Serial 1500-99-99 recorded on box.") == []


def test_finalize_flags_invalid_source_date_when_llm_returns_null_and_deduplicates():
    # Case 1: extraction-v2 follows prompt rule and returns null -> finalize still catches source date.
    state_null = {
        "raw_input": (
            "Source: Email. Customer: Harbor Crest Pharma. Date: 2026-09-10.\n"
            "Product: Pantoprazole Tablets 40mg, Batch PNT-8841, Mfg: 2025-02-29, Qty: 4 boxes.\n"
            "Type: Labeling. Non-leap-year date printed on outer box."
        ),
        "extracted_fields": {
            "product_name": "Pantoprazole Tablets",
            "batch_lot_number": "PNT-8841",
            "manufacturing_date": None,
            "description": "Non-leap-year date printed on outer box.",
        },
        "extraction_confidence": 0.92,
        "extraction_warnings": [],
        "risk_assessment": {
            "severity": "Major",
            "priority": "Medium",
            "confidence": 0.90,
            "reasoning": "First-occurrence labeling defect.",
        },
        "risk_review_reasons": [],
    }
    out = finalize(state_null)
    assert out["requires_manual_review"] is True
    assert any("2025-02-29" in reason for reason in out["review_reasons"])

    # Case 2: validator already emitted invalid_date:* warning -> no duplicate reason added.
    state_warned = {
        **state_null,
        "extraction_warnings": ["invalid_date:manufacturing_date"],
    }
    out_warned = finalize(state_warned)
    assert out_warned["requires_manual_review"] is True
    assert any("invalid_date:manufacturing_date" in reason for reason in out_warned["review_reasons"])
    assert not any("Invalid calendar date explicitly present" in reason for reason in out_warned["review_reasons"])
