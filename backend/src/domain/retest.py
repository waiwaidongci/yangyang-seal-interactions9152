"""Post-retest joint-trial release arbitration.

The system, not the workshop or QC, settles a batch once retest receipts arrive.
Every coupon receives a strong/weak conclusion; coupons predicted below the weak
threshold always land on the review list. Out-of-order retries never overwrite a
first-sealed receipt, and the batch verdict derives from two independent signals:

* initial model eligibility (the existing interaction_gain handoff gate);
* retest consistency (share of receipts within the peel-force tolerance).
"""
from src.domain.contract import (
    CONSISTENCY_THRESHOLD,
    RETEST_TOLERANCE_N,
    WEAK_PEEL_N,
)
from src.enums import Disposition, RetestVerdict, Strength
from src.domain.numeric import number


def _within_tolerance(initial_actual, retest_peel):
    return abs(retest_peel - initial_actual) <= RETEST_TOLERANCE_N


def adjudicate(rows, predictions, receipts, eligible):
    """Build the immutable retest verdict for one fully covered batch.

    ``rows``        original observations keyed by coupon id;
    ``predictions`` initial full-batch model predictions keyed by coupon id;
    ``receipts``    first-sealed retest measurements keyed by coupon id;
    ``eligible``    whether the initial run passed the interaction_gain gate.
    """
    identifiers = [row["id"] for row in rows]
    if set(receipts) != set(identifiers):
        missing = sorted(set(identifiers) - set(receipts))
        raise ValueError(f"Retest coverage is incomplete; missing coupons: {', '.join(missing[:8])}")

    consistent_count = 0
    delta_total = 0.0
    dispositions = []
    rows_index = rows_by_id(rows)
    for coupon_id in identifiers:
        row = rows_index[coupon_id]
        prediction = predictions[coupon_id]
        retest_peel = receipts[coupon_id]["peel_n"]
        initial_actual = number(row["peel_n"])
        predicted = prediction["predicted_peel_n"]
        delta = number(abs(retest_peel - initial_actual))
        consistent = _within_tolerance(initial_actual, retest_peel)
        consistent_count += int(consistent)
        delta_total += delta

        predicted_weak = predicted < WEAK_PEEL_N
        measured_weak = retest_peel < WEAK_PEEL_N
        if predicted_weak or measured_weak:
            # Below-threshold coupons are never released; predictions alone force review.
            disposition = Disposition.REVIEW if predicted_weak else Disposition.HOLD
        elif not consistent:
            # A strong prediction contradicted by an out-of-tolerance retest stays in review.
            disposition = Disposition.REVIEW
        else:
            disposition = Disposition.RELEASE

        dispositions.append({
            "id": coupon_id,
            "initial_predicted_peel_n": predicted,
            "initial_actual_peel_n": initial_actual,
            "retest_peel_n": number(retest_peel),
            "delta_n": delta,
            "within_tolerance": consistent,
            "strength": Strength.WEAK if (predicted_weak or measured_weak) else Strength.STRONG,
            "disposition": disposition,
        })

    coverage = len(identifiers)
    consistency_ratio = number(consistent_count / coverage)
    consistent = consistency_ratio >= CONSISTENCY_THRESHOLD
    if eligible and consistent:
        verdict = RetestVerdict.FULL_RELEASE
    elif eligible or consistent:
        verdict = RetestVerdict.PARTIAL_RELEASE
    else:
        verdict = RetestVerdict.WITHHOLD

    if verdict == RetestVerdict.WITHHOLD:
        # A withheld batch has no release scope: strong coupons are held back with
        # the rest while the system keeps their per-coupon strength conclusion.
        for item in dispositions:
            if item["disposition"] == Disposition.RELEASE:
                item["disposition"] = Disposition.HOLD

    release_ids = [item["id"] for item in dispositions if item["disposition"] == Disposition.RELEASE]
    review_ids = [item["id"] for item in dispositions if item["disposition"] == Disposition.REVIEW]
    hold_ids = [item["id"] for item in dispositions if item["disposition"] == Disposition.HOLD]

    summary = {
        "coupons": coverage,
        "consistent_coupons": consistent_count,
        "consistency_ratio": consistency_ratio,
        "consistency_threshold": CONSISTENCY_THRESHOLD,
        "tolerance_n": RETEST_TOLERANCE_N,
        "weak_peel_n": WEAK_PEEL_N,
        "mean_abs_delta_n": number(delta_total / coverage),
        "initial_eligible": bool(eligible),
        "retest_consistent": bool(consistent),
        "release_count": len(release_ids),
        "review_count": len(review_ids),
        "hold_count": len(hold_ids),
    }
    return {
        "verdict": verdict,
        "summary": summary,
        "release_scope": release_ids,
        "review_ids": review_ids,
        "hold_ids": hold_ids,
        "coupons": dispositions,
    }


def rows_by_id(rows):
    return {row["id"]: row for row in rows}


def coverage(rows, stored_receipts):
    """Return covered coupon ids and the ids still awaiting a retest."""
    identifiers = {row["id"] for row in rows}
    covered = identifiers.intersection(stored_receipts)
    return sorted(covered), sorted(identifiers - covered)
