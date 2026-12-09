"""End-to-end HTTP tests for the post-retest joint-trial release API."""
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.cache import client as redis
from src.database import pool
from src.enums import Role


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    # Write/login routes enforce fixed-window Redis quotas; tests exercise them
    # repeatedly, so reset those counters without changing the application code.
    for key in redis.scan_iter("quota:*"):
        redis.delete(key)
    yield


@pytest.fixture()
def client(accounts):
    # The app lifespan owns the shared pool and would close it on shutdown; tests
    # share that pool, so neutralize shutdown closing for the client context.
    original_close = pool.close
    pool.close = lambda: None
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        pool.close = original_close


def token(client, username, password="Local-seal-2026!"):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def auth(token_value):
    return {"Authorization": f"Bearer {token_value}"}


def receipts_payload(rows, shift=0.1):
    return {"receipts": [{"coupon_id": row["id"], "peel_n": round(row["peel_n"] + shift, 3)} for row in rows]}


def test_workflow_exposes_retest_rules(client):
    response = client.get("/api/workflow")
    assert response.status_code == 200
    rules = response.json()["retest_release"]
    assert rules["weak_peel_n"] == 11.0
    assert rules["tolerance_n"] == 0.5
    assert rules["consistency_threshold"] == 0.8


def test_reader_cannot_submit_receipts(client, succeeded_run, accounts):
    run, _rows = succeeded_run
    reader = token(client, Role.READER.value)
    response = client.post(
        f"/api/runs/{run['id']}/retest/receipts",
        headers=auth(reader), json={"receipts": [{"coupon_id": "x", "peel_n": 12.0}]},
    )
    assert response.status_code == 403


def test_full_retest_flow_over_http_completes_under_two_seconds(client, succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = token(client, Role.ANALYST.value)

    # No rounds yet.
    missing = client.get(f"/api/runs/{run['id']}/retest/status", headers=auth(analyst))
    assert missing.status_code == 404
    assert missing.json()["code"] == "retest_round_missing"

    # Progress works before the first round and tracks coverage afterwards.
    empty_progress = client.get(f"/api/runs/{run['id']}/retest/progress", headers=auth(analyst))
    assert empty_progress.status_code == 200
    assert empty_progress.json()["covered"] == 0
    assert len(empty_progress.json()["pending_coupons"]) == 180

    key = "http-" + uuid.uuid4().hex
    start = time.perf_counter()
    response = client.post(
        f"/api/runs/{run['id']}/retest/receipts",
        headers={**auth(analyst), "Idempotency-Key": key},
        json=receipts_payload(rows),
    )
    elapsed = time.perf_counter() - start
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["state"] == "adjudicated"
    assert body["covered"] == 180
    assert body["verdict"] in {"full_release", "partial_release", "withhold"}
    assert elapsed < 2.0, f"submit-to-adjudication took {elapsed:.3f}s"

    # Idempotent replay with the same key returns the same round.
    replay = client.post(
        f"/api/runs/{run['id']}/retest/receipts",
        headers={**auth(analyst), "Idempotency-Key": key},
        json=receipts_payload(rows),
    )
    assert replay.status_code == 202
    assert replay.json()["round_id"] == body["round_id"]

    verdict = client.get(f"/api/runs/{run['id']}/retest/verdict", headers=auth(analyst))
    assert verdict.status_code == 200
    report = verdict.json()
    assert len(report["coupons"]) == 180
    assert len(set(report["release_scope"]) | set(report["review_ids"]) | set(report["hold_ids"])) == 180
    weak = {c["id"] for c in report["coupons"] if c["initial_predicted_peel_n"] < 11.0}
    assert weak <= set(report["review_ids"])


def test_unknown_coupon_returns_422(client, succeeded_run, accounts):
    run, _rows = succeeded_run
    analyst = token(client, Role.ANALYST.value)
    response = client.post(
        f"/api/runs/{run['id']}/retest/receipts",
        headers=auth(analyst),
        json={"receipts": [{"coupon_id": "ghost-coupon", "peel_n": 15.0}]},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "unknown_coupon"


def test_triage_and_csv_release_endpoints(client, succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = token(client, Role.ANALYST.value)
    client.post(
        f"/api/runs/{run['id']}/retest/receipts",
        headers={**auth(analyst), "Idempotency-Key": "csv-" + uuid.uuid4().hex},
        json=receipts_payload(rows),
    )

    triage = client.get(f"/api/runs/{run['id']}/retest/triage?limit=20&offset=0", headers=auth(analyst))
    assert triage.status_code == 200
    page = triage.json()
    assert len(page["items"]) == 20
    assert all(item["disposition"] != "release" for item in page["items"])

    csv_response = client.get(f"/api/runs/{run['id']}/retest/release.csv", headers=auth(analyst))
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    lines = [line for line in csv_response.text.splitlines() if line]
    assert len(lines) == 181


def test_verdict_before_completion_is_409_and_manual_adjudication(client, succeeded_run, accounts):
    run, rows = succeeded_run
    analyst = token(client, Role.ANALYST.value)
    reviewer = token(client, Role.REVIEWER.value)

    client.post(
        f"/api/runs/{run['id']}/retest/receipts",
        headers={**auth(analyst), "Idempotency-Key": "partial-" + uuid.uuid4().hex},
        json={"receipts": receipts_payload(rows)["receipts"][:10]},
    )
    pending = client.get(f"/api/runs/{run['id']}/retest/verdict", headers=auth(analyst))
    assert pending.status_code == 409
    assert pending.json()["code"] == "retest_pending"

    blocked = client.post(f"/api/runs/{run['id']}/retest/adjudicate", headers=auth(reviewer))
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "retest_incomplete"


def test_analyst_cannot_adjudicate(client, succeeded_run, accounts):
    run, _rows = succeeded_run
    analyst = token(client, Role.ANALYST.value)
    response = client.post(f"/api/runs/{run['id']}/retest/adjudicate", headers=auth(analyst))
    assert response.status_code == 403
