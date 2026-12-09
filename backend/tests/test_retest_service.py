"""Integration tests for retest submission, first-sealed protection and adjudication."""
import time
import uuid

import numpy as np
import pytest

from src.database import pool
from src.domain import algorithm
from src.domain.contract import Parameters, WEAK_PEEL_N
from src.enums import RetestState, RetestVerdict
from src.errors import Problem
from src.models import datasets, retest as retest_model, runs
from src.schemas.datasets import DatasetInput
from src.schemas.runs import RunInput
from src.schemas.retest import RetestReceipt, RetestSubmit
from src.services import compute, retest as retest_service
from src.services.datasets import prepare
from src.services.runs import submit as submit_run


def thin_paper_rows(seed=1):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(180):
        dwell = rng.uniform(2, 8)
        humidity = rng.uniform(31, 70)
        stock = rng.uniform(50, 90)
        peel = 12 + 0.5 * (dwell - 5) + 0.02 * (stock - 70) + rng.normal(0, 0.3)
        out.append({"id": f"thin-{i+1:03d}", "dwell_s": dwell, "humidity": humidity,
                    "stock_gsm": stock, "peel_n": max(0.5, peel)})
    return out


def make_run(analyst, name, rows):
    with pool.connection() as conn:
        prepared, checksum = prepare(DatasetInput(name=name, rows=rows))
        item, _ = datasets.insert(conn, name, checksum, prepared, analyst["id"])
        dataset_id = item["id"]
    run = submit_run(RunInput(dataset_id=dataset_id), analyst["id"], "run-" + uuid.uuid4().hex)
    import time
    detail = None
    for _ in range(60):
        compute.process_one()
        with pool.connection() as conn:
            detail = runs.retrieve(conn, run["id"])
        if detail["state"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    assert detail["state"] == "succeeded"
    return detail, prepared


def receipt(rows, shift_fn):
    return [RetestReceipt(coupon_id=row["id"], peel_n=round(shift_fn(i, row["peel_n"]), 3))
            for i, row in enumerate(rows)]


def test_out_of_order_retry_cannot_overwrite_first_sealed(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    first = RetestReceipt(coupon_id=rows[0]["id"], peel_n=12.345)
    retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=[first]), "k1")
    # A retried receipt for the same coupon arrives later with a conflicting value.
    retry = RetestReceipt(coupon_id=rows[0]["id"], peel_n=39.0)
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=[retry]), "k2")
    assert rows[0]["id"] in status["duplicate_coupons"]
    with pool.connection() as conn:
        stored = retest_model.measurement_map(conn, run["id"])
    assert float(stored[rows[0]["id"]]["peel_n"]) == 12.345


def test_duplicates_inside_one_request_are_reported_not_double_counted(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    receipts = [
        RetestReceipt(coupon_id=rows[0]["id"], peel_n=15.0),
        RetestReceipt(coupon_id=rows[0]["id"], peel_n=18.0),
        RetestReceipt(coupon_id=rows[1]["id"], peel_n=16.0),
    ]
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), "k")
    assert status["receipts_accepted"] == 2
    assert rows[0]["id"] in status["duplicate_coupons"]
    with pool.connection() as conn:
        assert retest_model.count_measurements(conn, run["id"]) == 2
        stored = retest_model.measurement_map(conn, run["id"])
    assert float(stored[rows[0]["id"]]["peel_n"]) == 15.0  # first value in request wins


def test_collecting_then_adjudicated_transition_and_full_coverage(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    half = receipt(rows, lambda i, peel: peel + 0.1)[:90]
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=half), "k1")
    assert status["state"] == RetestState.COLLECTING
    assert status["covered"] == 90
    assert len(status["pending_coupons"]) == 90
    rest = receipt(rows, lambda i, peel: peel + 0.1)[90:]
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=rest), "k2")
    assert status["state"] == RetestState.ADJUDICATED
    assert status["covered"] == 180
    assert status["pending_coupons"] == []
    assert status["verdict"] in {v.value for v in RetestVerdict}


def test_every_coupon_has_strength_and_weak_predictions_enter_review(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    preds = {p["id"]: p for p in algorithm.initial_predictions(rows, Parameters())}
    receipts = receipt(rows, lambda i, peel: peel + 0.1)
    retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), "k")
    verdict = retest_service.verdict(run["id"])
    assert len(verdict["coupons"]) == 180
    assert all(c["strength"] in ("strong", "weak") for c in verdict["coupons"])
    weak_predicted = {cid for cid, p in preds.items() if p["predicted_peel_n"] < WEAK_PEEL_N}
    assert weak_predicted <= set(verdict["review_ids"])
    # No predicted-weak coupon can ever appear in the release scope.
    assert not (weak_predicted & set(verdict["release_scope"]))


def test_eligible_but_inconsistent_batch_is_partial_release(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    assert run["report"]["handoff"]["eligible"] is True
    # 25% of receipts shift well beyond the 0.5 N tolerance.
    receipts = receipt(rows, lambda i, peel: peel + (3.0 if i % 4 == 0 else 0.1))
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), "k")
    assert status["verdict"] == RetestVerdict.PARTIAL_RELEASE
    verdict = retest_service.verdict(run["id"])
    assert verdict["summary"]["retest_consistent"] is False
    assert 0 < len(verdict["release_scope"]) < 180


def test_ineligible_but_consistent_thin_paper_batch_is_partial_release(accounts):
    analyst = accounts["analyst"]
    rows = thin_paper_rows(1)
    run, rows = make_run(analyst, "thin-consistent", rows)
    assert run["report"]["handoff"]["eligible"] is False
    receipts = receipt(rows, lambda i, peel: peel + 0.1)
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), "k")
    assert status["verdict"] == RetestVerdict.PARTIAL_RELEASE
    verdict = retest_service.verdict(run["id"])
    assert verdict["summary"]["retest_consistent"] is True
    assert verdict["summary"]["consistency_ratio"] == 1.0


def test_ineligible_and_inconsistent_batch_is_withheld(accounts):
    analyst = accounts["analyst"]
    rows = thin_paper_rows(7)
    run, rows = make_run(analyst, "thin-inconsistent", rows)
    receipts = receipt(rows, lambda i, peel: peel + (3.0 if i % 3 == 0 else 0.1))
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), "k")
    assert status["verdict"] == RetestVerdict.WITHHOLD
    verdict = retest_service.verdict(run["id"])
    assert verdict["release_scope"] == []


def test_unknown_coupon_is_rejected(succeeded_run, accounts):
    run, _rows = succeeded_run
    analyst = accounts["analyst"]
    bad = [RetestReceipt(coupon_id="does-not-exist", peel_n=15.0)]
    with pytest.raises(Problem) as exc:
        retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=bad), "k")
    assert exc.value.code == "unknown_coupon"


def test_idempotent_replay_returns_same_state(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    receipts = receipt(rows, lambda i, peel: peel + 0.1)
    payload = RetestSubmit(receipts=receipts)
    first = retest_service.submit(run["id"], analyst["id"], payload, "shared-key")
    replay = retest_service.submit(run["id"], analyst["id"], payload, "shared-key")
    assert replay["round_id"] == first["round_id"]
    assert replay["verdict"] == first["verdict"]
    with pool.connection() as conn:
        assert retest_model.count_measurements(conn, run["id"]) == 180


def test_same_key_different_payload_conflicts(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    retest_service.submit(run["id"], analyst["id"],
                          RetestSubmit(receipts=receipt(rows, lambda i, p: p + 0.1)[:5]), "k")
    with pytest.raises(Problem) as exc:
        retest_service.submit(run["id"], analyst["id"],
                              RetestSubmit(receipts=receipt(rows, lambda i, p: p + 0.2)[:5]), "k")
    assert exc.value.code == "request_key_conflict"


def test_new_submission_after_adjudication_is_blocked_but_replay_allowed(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    payload = RetestSubmit(receipts=receipt(rows, lambda i, p: p + 0.1))
    retest_service.submit(run["id"], analyst["id"], payload, "k")
    # Same key + payload still returns the settled verdict.
    replay = retest_service.submit(run["id"], analyst["id"], payload, "k")
    assert replay["state"] == RetestState.ADJUDICATED
    # A genuinely new submission is refused.
    with pytest.raises(Problem) as exc:
        retest_service.submit(run["id"], analyst["id"],
                              RetestSubmit(receipts=[RetestReceipt(coupon_id=rows[0]["id"], peel_n=13.0)]),
                              "brand-new-key")
    assert exc.value.code == "retest_adjudicated"


def test_submission_without_idempotency_key_is_accepted_and_sealed(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    receipts = receipt(rows, lambda i, peel: peel + 0.1)
    status = retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), None)
    assert status["state"] == RetestState.ADJUDICATED
    assert status["receipts_accepted"] == 180
    with pool.connection() as conn:
        assert retest_model.count_measurements(conn, run["id"]) == 180


def test_verdict_before_completion_and_status_without_rounds(succeeded_run, accounts):
    run, _rows = succeeded_run
    with pytest.raises(Problem) as exc:
        retest_service.verdict(run["id"])
    assert exc.value.code == "retest_pending"
    with pytest.raises(Problem) as exc:
        retest_service.status(run["id"])
    assert exc.value.code == "retest_round_missing"
    # Progress is available before any round exists and reports zero coverage.
    progress = retest_service.progress(run["id"])
    assert progress["covered"] == 0
    assert progress["total"] == 180
    assert len(progress["pending_coupons"]) == 180
    assert progress["state"] == RetestState.COLLECTING


def test_reviewer_manual_adjudication_requires_full_coverage(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst, reviewer = accounts["analyst"], accounts["reviewer"]
    partial = RetestSubmit(receipts=receipt(rows, lambda i, p: p + 0.1)[:10])
    retest_service.submit(run["id"], analyst["id"], partial, "k")
    with pytest.raises(Problem) as exc:
        retest_service.adjudicate_now(run["id"], reviewer["id"])
    assert exc.value.code == "retest_incomplete"


def test_triage_pagination_lists_only_non_released(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    retest_service.submit(run["id"], analyst["id"],
                          RetestSubmit(receipts=receipt(rows, lambda i, p: p + 0.1)), "k")
    verdict = retest_service.verdict(run["id"])
    page = retest_service.triage(run["id"], 25, 0)
    assert page["total"] == len(verdict["review_ids"]) + len(verdict["hold_ids"])
    assert len(page["items"]) == 25
    assert all(item["disposition"] != "release" for item in page["items"])


def test_render_csv_covers_all_coupons(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    retest_service.submit(run["id"], analyst["id"],
                          RetestSubmit(receipts=receipt(rows, lambda i, p: p + 0.1)), "k")
    verdict = retest_service.verdict(run["id"])
    csv_text = retest_service.render_csv(verdict)
    body_lines = [line for line in csv_text.splitlines() if line]
    assert len(body_lines) == 181  # header + 180 coupons
    assert "disposition" in body_lines[0]


def test_full_batch_adjudication_under_two_seconds(succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = accounts["analyst"]
    receipts = receipt(rows, lambda i, peel: peel + 0.1)
    start = time.perf_counter()
    retest_service.submit(run["id"], analyst["id"], RetestSubmit(receipts=receipts), "k")
    retest_service.verdict(run["id"])
    elapsed = time.perf_counter() - start
    assert elapsed < 2.0, f"adjudication took {elapsed:.3f}s"
