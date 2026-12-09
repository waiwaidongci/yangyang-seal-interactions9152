"""Unit tests for the retest arbitration rules (no database required)."""
import pytest

from src.domain import retest as domain
from src.domain.contract import RETEST_TOLERANCE_N, WEAK_PEEL_N
from src.enums import Disposition, RetestVerdict, Strength


def coupon(cid, peel):
    return {"id": cid, "dwell_s": 4.0, "humidity": 50.0,
            "stock_gsm": 150.0, "peel_n": peel}


def rows():
    return [coupon(f"c{i:03d}", 20.0) for i in range(10)]


def predictions(values):
    return {f"c{i:03d}": {"id": f"c{i:03d}", "predicted_peel_n": v, "actual_peel_n": 20.0}
            for i, v in enumerate(values)}


def receipts(values):
    return {f"c{i:03d}": {"peel_n": v} for i, v in enumerate(values)}


def test_all_strong_and_consistent_full_release_when_eligible():
    strong = [15.0] * 10
    result = domain.adjudicate(rows(), predictions(strong), receipts([20.2] * 10), eligible=True)
    assert result["verdict"] == RetestVerdict.FULL_RELEASE
    assert len(result["release_scope"]) == 10
    assert all(c["strength"] == "strong" for c in result["coupons"])
    assert result["summary"]["consistency_ratio"] == 1.0
    assert result["summary"]["retest_consistent"] is True


def test_eligible_but_inconsistent_is_partial_release():
    strong = [15.0] * 10
    # 3 of 10 out of tolerance -> 70% consistent, below the 0.8 gate.
    measured = [20.1] * 7 + [24.0] * 3
    result = domain.adjudicate(rows(), predictions(strong), receipts(measured), eligible=True)
    assert result["verdict"] == RetestVerdict.PARTIAL_RELEASE
    assert result["summary"]["retest_consistent"] is False
    assert result["summary"]["consistent_coupons"] == 7
    # Out-of-tolerance strong coupons drop to review instead of release.
    outlier = next(c for c in result["coupons"] if c["id"] == "c007")
    assert outlier["disposition"] == Disposition.REVIEW
    assert outlier["within_tolerance"] is False


def test_ineligible_but_consistent_is_partial_release():
    result = domain.adjudicate(rows(), predictions([15.0] * 10),
                               receipts([20.1] * 10), eligible=False)
    assert result["verdict"] == RetestVerdict.PARTIAL_RELEASE
    assert result["summary"]["initial_eligible"] is False
    assert result["summary"]["retest_consistent"] is True
    # Consistent strong coupons are still releasable even though the initial gate failed.
    assert len(result["release_scope"]) == 10


def test_ineligible_and_inconsistent_is_withhold_without_release_scope():
    measured = [20.1] * 5 + [25.0] * 5
    result = domain.adjudicate(rows(), predictions([15.0] * 10),
                               receipts(measured), eligible=False)
    assert result["verdict"] == RetestVerdict.WITHHOLD
    assert result["release_scope"] == []
    assert len(result["hold_ids"]) + len(result["review_ids"]) == 10


def test_predicted_weak_always_enters_review_even_if_retest_strong():
    preds = [WEAK_PEEL_N - 0.5] + [15.0] * 9  # c000 predicted below 11 N
    # Retest measures it well above the threshold and within tolerance.
    measured = [20.2] * 10
    result = domain.adjudicate(rows(), predictions(preds), receipts(measured), eligible=True)
    c000 = next(c for c in result["coupons"] if c["id"] == "c000")
    assert c000["disposition"] == Disposition.REVIEW
    assert c000["strength"] == "weak"
    assert "c000" in result["review_ids"]
    assert "c000" not in result["release_scope"]


def test_measured_weak_but_predicted_strong_is_held_not_released():
    preds = [15.0] * 10
    measured = [WEAK_PEEL_N - 1.0] + [20.2] * 9  # c000 retests weak
    result = domain.adjudicate(rows(), predictions(preds), receipts(measured), eligible=True)
    c000 = next(c for c in result["coupons"] if c["id"] == "c000")
    assert c000["disposition"] == Disposition.HOLD
    assert c000["strength"] == "weak"
    assert "c000" in result["hold_ids"]


def test_tolerance_is_inclusive_at_the_boundary():
    preds = [15.0] * 10
    measured = [20.0 + RETEST_TOLERANCE_N] * 10  # exactly 0.5 N delta
    result = domain.adjudicate(rows(), predictions(preds), receipts(measured), eligible=True)
    assert result["summary"]["consistent_coupons"] == 10
    assert all(c["within_tolerance"] for c in result["coupons"])


def test_every_coupon_gets_a_strength_and_disposition_partition():
    preds = [10.0, 12.0, 10.0, 13.0, 14.0, 15.0, 16.0, 9.0, 12.5, 13.5]
    measured = [20.2, 20.2, 8.0, 24.0, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1]
    result = domain.adjudicate(rows(), predictions(preds), receipts(measured), eligible=True)
    assert len(result["coupons"]) == 10
    assert all(c["strength"] in (Strength.STRONG, Strength.WEAK) for c in result["coupons"])
    partition = set(result["release_scope"]) | set(result["review_ids"]) | set(result["hold_ids"])
    assert partition == {f"c{i:03d}" for i in range(10)}
    # The three partitions are mutually exclusive.
    assert not (set(result["release_scope"]) & set(result["review_ids"]))
    assert not (set(result["review_ids"]) & set(result["hold_ids"]))


def test_incomplete_coverage_raises_and_names_missing():
    partial = {"c000": {"peel_n": 20.0}}
    with pytest.raises(ValueError, match="incomplete"):
        domain.adjudicate(rows(), predictions([15.0] * 10), partial, eligible=True)


def test_coverage_helper_distinguishes_pending():
    stored = {f"c{i:03d}": {} for i in range(4)}
    covered, pending = domain.coverage(rows(), stored)
    assert covered == [f"c{i:03d}" for i in range(4)]
    assert pending == [f"c{i:03d}" for i in range(4, 10)]
