"""Regression guard for the pre-retest run, review and release workflow."""
import time
import uuid

import numpy as np
import pytest

from src.database import pool
from src.domain import algorithm
from src.domain.contract import Parameters, WEAK_PEEL_N
from src.domain.fixture import sample_rows
from src.enums import Verdict
from src.errors import Problem
from src.models import datasets, runs
from src.schemas.datasets import DatasetInput
from src.schemas.reviews import ReviewInput
from src.schemas.runs import RunInput
from src.services import compute
from src.services.datasets import prepare
from src.services.exports import publication
from src.services.reviews import decide
from src.services.runs import submit as submit_run


def test_evaluate_shape_and_weak_flag_are_unchanged():
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    # Hold-out stays at 25% of the 180 coupons.
    assert len(result["records"]) == 45
    expected = {"id", "estimated_peel_n", "actual_peel_n", "review"}
    assert set(result["records"][0]) == expected
    for record in result["records"]:
        assert record["review"] == (record["estimated_peel_n"] < WEAK_PEEL_N)
    assert "interaction_gain" in result["metrics"]


def test_legacy_review_and_release_still_work(succeeded_run, accounts):
    run, _rows = succeeded_run
    reviewer = accounts["reviewer"]
    assert run["report"]["handoff"]["eligible"] is True

    review = decide(run["id"], reviewer["id"],
                    ReviewInput(verdict=Verdict.APPROVE, note="legacy regression approval note"))
    assert review["verdict"] == Verdict.APPROVE

    release = publication(run["id"])
    assert release["dataset_sha256"] == run["report"]["dataset_sha256"]
    assert set(release["artifact"]["records"][0]) == {"id", "estimated_peel_n", "actual_peel_n", "review"}


def test_legacy_review_cannot_approve_ineligible_run(accounts):
    # Build a thin-paper ineligible run through the same pipeline.
    rng = np.random.default_rng(1)
    rows = []
    for i in range(180):
        dwell = rng.uniform(2, 8)
        humidity = rng.uniform(31, 70)
        stock = rng.uniform(50, 90)
        peel = 12 + 0.5 * (dwell - 5) + 0.02 * (stock - 70) + rng.normal(0, 0.3)
        rows.append({"id": f"thin-{i+1:03d}", "dwell_s": dwell, "humidity": humidity,
                     "stock_gsm": stock, "peel_n": max(0.5, peel)})
    analyst = accounts["analyst"]
    with pool.connection() as conn:
        prepared, checksum = prepare(DatasetInput(name="legacy-ineligible", rows=rows))
        item, _ = datasets.insert(conn, "legacy-ineligible", checksum, prepared, analyst["id"])
        dataset_id = item["id"]
    run = submit_run(RunInput(dataset_id=dataset_id),
                     analyst["id"], "run-" + uuid.uuid4().hex)
    for _ in range(60):
        compute.process_one()
        with pool.connection() as conn:
            detail = runs.retrieve(conn, run["id"])
        if detail["state"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    assert detail["report"]["handoff"]["eligible"] is False
    with pytest.raises(Problem) as exc:
        decide(run["id"], accounts["reviewer"]["id"],
               ReviewInput(verdict=Verdict.APPROVE, note="should be blocked by the gate note"))
    assert exc.value.code == "gate_not_met"
