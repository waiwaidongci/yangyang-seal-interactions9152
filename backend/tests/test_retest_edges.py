"""Edge cases: validation boundaries, threshold at exactly 11 N, and CSV injection."""
import sys

sys.path.insert(0, "/workspace/backend")

import pytest

from src.domain import retest as domain
from src.enums import Disposition, RetestVerdict


def coupon(cid, peel):
    return {"id": cid, "dwell_s": 4.0, "humidity": 50.0, "stock_gsm": 150.0, "peel_n": peel}


def test_prediction_exactly_at_weak_threshold_is_strong():
    # The rule is strictly "< 11"; 11.0 itself is not weak.
    rows = [coupon("c0", 12.0)]
    preds = {"c0": {"id": "c0", "predicted_peel_n": 11.0, "actual_peel_n": 12.0}}
    receipts = {"c0": {"peel_n": 12.1}}
    result = domain.adjudicate(rows, preds, receipts, eligible=True)
    item = result["coupons"][0]
    assert item["strength"] == "strong"
    assert item["disposition"] == Disposition.RELEASE


def test_retest_exactly_at_weak_threshold_is_strong():
    rows = [coupon("c0", 12.0)]
    preds = {"c0": {"id": "c0", "predicted_peel_n": 15.0, "actual_peel_n": 12.0}}
    receipts = {"c0": {"peel_n": 11.0}}
    result = domain.adjudicate(rows, preds, receipts, eligible=True)
    item = result["coupons"][0]
    assert item["strength"] == "strong"


def test_peel_just_below_threshold_is_weak():
    rows = [coupon("c0", 12.0)]
    preds = {"c0": {"id": "c0", "predicted_peel_n": 15.0, "actual_peel_n": 12.0}}
    receipts = {"c0": {"peel_n": 10.999}}
    result = domain.adjudicate(rows, preds, receipts, eligible=True)
    assert result["coupons"][0]["strength"] == "weak"
    assert result["coupons"][0]["disposition"] == Disposition.HOLD


def test_receipt_schema_rejects_out_of_range_peel():
    from src.schemas.retest import RetestReceipt
    with pytest.raises(ValueError):
        RetestReceipt(coupon_id="c0", peel_n=-0.01)
    with pytest.raises(ValueError):
        RetestReceipt(coupon_id="c0", peel_n=40.01)
    # Boundaries accepted.
    assert RetestReceipt(coupon_id="c0", peel_n=0.0).peel_n == 0.0
    assert RetestReceipt(coupon_id="c0", peel_n=40.0).peel_n == 40.0


def test_receipt_schema_rejects_bad_coupon_id_and_extra_fields():
    from src.schemas.retest import RetestReceipt
    with pytest.raises(ValueError):
        RetestReceipt(coupon_id="bad id!", peel_n=12.0)
    with pytest.raises(ValueError):
        RetestReceipt(coupon_id="c0", peel_n=12.0, unexpected=True)


def test_csv_render_neutralizes_formula_prefix():
    from src.services.retest import render_csv
    payload = {
        "verdict": RetestVerdict.PARTIAL_RELEASE,
        "coupons": [{
            "id": "=cmd|x", "initial_predicted_peel_n": 15.0, "initial_actual_peel_n": 12.0,
            "retest_peel_n": 12.1, "delta_n": 0.1, "within_tolerance": True,
            "strength": "strong", "disposition": Disposition.RELEASE,
        }],
    }
    text = render_csv(payload)
    assert "'=cmd|x" in text
    assert "=cmd|x" != text.splitlines()[1].split(",")[0]


def test_full_release_requires_both_signals():
    rows = [coupon(f"c{i}", 12.0) for i in range(4)]
    preds = {f"c{i}": {"id": f"c{i}", "predicted_peel_n": 15.0, "actual_peel_n": 12.0} for i in range(4)}
    # All consistent but ineligible -> cannot be full release.
    receipts = {f"c{i}": {"peel_n": 12.1} for i in range(4)}
    result = domain.adjudicate(rows, preds, receipts, eligible=False)
    assert result["verdict"] == RetestVerdict.PARTIAL_RELEASE
    # Eligible but one inconsistent (75%) -> partial, never full.
    receipts["c3"] = {"peel_n": 20.0}
    result = domain.adjudicate(rows, preds, receipts, eligible=True)
    assert result["verdict"] == RetestVerdict.PARTIAL_RELEASE
