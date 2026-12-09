"""Retest submission, first-sealed protection and system-adjudicated release scope."""
import csv
import hashlib
import io
import json

from src.database import pool
from src.domain import algorithm, retest as retest_domain
from src.domain.contract import Parameters
from src.enums import RetestState, RunState
from src.errors import Problem
from src.models import audit, datasets, retest as retest_model, runs, users


def _load_run(conn, run_id, lock=False):
    run = runs.retrieve(conn, run_id, lock=lock)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "run_not_complete", "Retests require a successful run.")
    return run


def _validate_coupons(rows, receipts):
    known = {row["id"] for row in rows}
    unknown = sorted({item.coupon_id for item in receipts} - known)
    if unknown:
        raise Problem(422, "unknown_coupon", f"Coupon id is not part of this batch: {', '.join(unknown[:8])}")


def _payload_checksum(data):
    payload = [item.model_dump(mode="json") for item in data.receipts]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _status_payload(conn, run, round_id):
    dataset = datasets.retrieve(conn, run["dataset_id"])
    stored = retest_model.measurement_map(conn, run_id=run["id"])
    covered, pending = retest_domain.coverage(dataset["rows"], stored)
    verdict_row = retest_model.retrieve_verdict(conn, run["id"])
    return {
        "run_id": run["id"],
        "state": RetestState.ADJUDICATED if verdict_row else RetestState.COLLECTING,
        "covered": len(covered),
        "total": len(dataset["rows"]),
        "duplicate_coupons": [],
        "pending_coupons": pending,
        "round_id": round_id,
        "receipts_accepted": 0,
        "verdict": verdict_row["verdict"] if verdict_row else None,
    }


def _adjudicate(conn, run, dataset, stored, actor_id):
    params = Parameters.model_validate(run["parameters"])
    predictions = {
        item["id"]: item for item in algorithm.initial_predictions(dataset["rows"], params)
    }
    receipts = {coupon_id: {"peel_n": float(row["peel_n"])} for coupon_id, row in stored.items()}
    eligible = bool(run["report"]["handoff"]["eligible"])
    result = retest_domain.adjudicate(dataset["rows"], predictions, receipts, eligible)
    saved = retest_model.save_verdict(conn, run["id"], actor_id, result)
    audit.record(
        conn, actor_id, "retest.adjudicated", run["id"],
        {"verdict": result["verdict"].value, "release_count": result["summary"]["release_count"],
         "review_count": result["summary"]["review_count"], "hold_count": result["summary"]["hold_count"]},
    )
    return saved


def submit(run_id, actor_id, data, key):
    with pool.connection() as conn:
        run = _load_run(conn, run_id, lock=True)
        checksum = _payload_checksum(data)
        replay = retest_model.find_round_by_key(conn, actor_id, key)
        if replay is not None:
            if replay["run_id"] != run_id or replay["payload_sha256"] != checksum:
                raise Problem(409, "request_key_conflict", "Use a different idempotency key for this retest.")
            # An identical retry returns the settled state, even after adjudication.
            return _status_payload(conn, run, replay["id"])
        if retest_model.retrieve_verdict(conn, run_id) is not None:
            raise Problem(409, "retest_adjudicated", "This batch already has a final retest verdict.")

        dataset = datasets.retrieve(conn, run["dataset_id"])
        _validate_coupons(dataset["rows"], data.receipts)

        submitted_ids = [item.coupon_id for item in data.receipts]
        in_request_dupes = {cid for cid in set(submitted_ids) if submitted_ids.count(cid) > 1}
        before = retest_model.measurement_map(conn, run_id)

        round_row = retest_model.create_round(conn, run_id, actor_id, key, checksum, len(data.receipts))
        retest_model.insert_measurements(conn, run_id, round_row["id"], data.receipts)

        after = retest_model.measurement_map(conn, run_id)
        duplicate_coupons = sorted(in_request_dupes | (set(submitted_ids) & set(before)))
        covered, pending = retest_domain.coverage(dataset["rows"], after)
        audit.record(
            conn, actor_id, "retest.submitted", run_id,
            {"round_id": str(round_row["id"]), "accepted": len(after) - len(before),
             "duplicates": len(duplicate_coupons), "covered": len(covered)},
        )

        verdict_value = None
        if not pending:
            verdict_row = _adjudicate(conn, run, dataset, after, actor_id)
            verdict_value = verdict_row["verdict"]

        return {
            "run_id": run_id,
            "state": RetestState.ADJUDICATED if not pending else RetestState.COLLECTING,
            "covered": len(covered),
            "total": len(dataset["rows"]),
            "duplicate_coupons": duplicate_coupons,
            "pending_coupons": pending,
            "round_id": round_row["id"],
            "receipts_accepted": len(after) - len(before),
            "verdict": verdict_value,
        }


def status(run_id):
    with pool.connection() as conn:
        run = _load_run(conn, run_id)
        rounds = retest_model.rounds_for_run(conn, run_id)
        round_id = rounds[-1]["id"] if rounds else None
        payload = _status_payload(conn, run, round_id)
    if round_id is None:
        raise Problem(404, "retest_round_missing", "The run has no retest receipts yet.")
    return payload


def progress(run_id):
    with pool.connection() as conn:
        run = _load_run(conn, run_id)
        dataset = datasets.retrieve(conn, run["dataset_id"])
        stored = retest_model.measurement_map(conn, run_id)
        covered, pending = retest_domain.coverage(dataset["rows"], stored)
        verdict_row = retest_model.retrieve_verdict(conn, run_id)
        return {
            "run_id": run_id,
            "state": RetestState.ADJUDICATED if verdict_row else RetestState.COLLECTING,
            "covered": len(covered),
            "total": len(dataset["rows"]),
            "covered_coupons": covered,
            "pending_coupons": pending,
        }


def _verdict_payload(conn, run_id, verdict_row):
    actor = users.by_id(conn, verdict_row["adjudicated_by"])
    report = verdict_row["report"]
    return {
        "run_id": run_id,
        "state": RetestState.ADJUDICATED,
        "verdict": report["verdict"],
        "summary": report["summary"],
        "release_scope": report["release_scope"],
        "review_ids": report["review_ids"],
        "hold_ids": report["hold_ids"],
        "coupons": report["coupons"],
        "adjudicated_by": actor["username"] if actor else str(verdict_row["adjudicated_by"]),
        "created_at": verdict_row["created_at"],
    }


def verdict(run_id):
    with pool.connection() as conn:
        run = _load_run(conn, run_id)
        verdict_row = retest_model.retrieve_verdict(conn, run_id)
        if verdict_row is None:
            raise Problem(409, "retest_pending", "The batch retest has not been adjudicated yet.")
        return _verdict_payload(conn, run_id, verdict_row)


def adjudicate_now(run_id, actor_id):
    with pool.connection() as conn:
        run = _load_run(conn, run_id, lock=True)
        verdict_row = retest_model.retrieve_verdict(conn, run_id)
        if verdict_row is not None:
            return _verdict_payload(conn, run_id, verdict_row)
        dataset = datasets.retrieve(conn, run["dataset_id"])
        stored = retest_model.measurement_map(conn, run_id)
        _covered, pending = retest_domain.coverage(dataset["rows"], stored)
        if pending:
            raise Problem(409, "retest_incomplete", f"{len(pending)} coupons still await a retest receipt.")
        verdict_row = _adjudicate(conn, run, dataset, stored, actor_id)
        return _verdict_payload(conn, run_id, verdict_row)


def triage(run_id, limit, offset):
    payload = verdict(run_id)
    flagged = [item for item in payload["coupons"] if item["disposition"] != "release"]
    return {
        "run_id": run_id,
        "verdict": payload["verdict"],
        "total": len(flagged),
        "offset": offset,
        "items": flagged[offset:offset + limit],
    }


def render_csv(payload):
    columns = list(payload["coupons"][0])
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for row in payload["coupons"]:
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()
