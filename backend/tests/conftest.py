"""Shared fixtures: schema reset, accounts, a completed run and a 180-coupon batch."""
import os
import time
import uuid

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://lab@127.0.0.1:15432/lab")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:16379/0")
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-0123456789")

from src.database import migrate, pool  # noqa: E402
from src.domain.contract import Parameters  # noqa: E402
from src.domain.fixture import sample_rows  # noqa: E402
from src.enums import Role  # noqa: E402
from src.models import datasets, runs, users  # noqa: E402
from src.schemas.datasets import DatasetInput  # noqa: E402
from src.schemas.runs import RunInput  # noqa: E402
from src.security import password_digest  # noqa: E402
from src.services import compute  # noqa: E402
from src.services.datasets import prepare  # noqa: E402


def _truncate(conn):
    conn.execute(
        "TRUNCATE retest_verdicts, retest_measurements, retest_rounds, "
        "reviews, audit_events, runs, datasets, users RESTART IDENTITY CASCADE"
    )


@pytest.fixture(scope="session", autouse=True)
def _schema():
    pool.open(wait=True)
    migrate()
    yield
    pool.close()


@pytest.fixture()
def db():
    with pool.connection() as conn:
        _truncate(conn)
    yield pool
    with pool.connection() as conn:
        _truncate(conn)


@pytest.fixture()
def accounts(db):
    with pool.connection() as conn:
        for role in Role:
            users.insert(conn, role.value, role, password_digest("Local-seal-2026!"))
        return {
            role.value: users.by_username(conn, role.value)
            for role in Role
        }


@pytest.fixture()
def succeeded_run(accounts):
    analyst = accounts["analyst"]
    with pool.connection() as conn:
        rows, checksum = prepare(DatasetInput(name="fixture-standard", rows=sample_rows()))
        item, _ = datasets.insert(conn, "fixture-standard", checksum, rows, analyst["id"])
        dataset_id = item["id"]
    run = __import__("src.services.runs", fromlist=["submit"]).submit(
        RunInput(dataset_id=dataset_id, parameters=Parameters()), analyst["id"],
        "run-" + uuid.uuid4().hex,
    )
    # Poll for a terminal state so tests do not depend on which worker (in-process
    # or a shared background worker) claims the queued job.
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
    return detail, rows
