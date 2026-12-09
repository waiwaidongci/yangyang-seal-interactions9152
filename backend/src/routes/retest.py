from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import Response

from src.cache import write_allowed
from src.domain.contract import RESOURCE
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.retest import (
    RetestProgress,
    RetestStatus,
    RetestSubmit,
    RetestTriage,
    RetestVerdictItem,
)
from src.services import retest


router = APIRouter(prefix="/runs/{run_id}/retest", tags=["Post-retest joint-trial release"])


@router.post("/receipts", response_model=RetestStatus, status_code=202)
def submit_receipts(
    run_id: UUID,
    data: RetestSubmit,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"retest:{user['id']}", 30):
        raise Problem(429, "retest_limited", "Retest receipt quota reached.")
    return retest.submit(run_id, user["id"], data, key)


@router.get("/progress", response_model=RetestProgress)
def retest_progress(run_id: UUID, _user=Depends(current_user)):
    return retest.progress(run_id)


@router.get("/status", response_model=RetestStatus)
def retest_status(run_id: UUID, _user=Depends(current_user)):
    return retest.status(run_id)


@router.post("/adjudicate", response_model=RetestVerdictItem)
def adjudicate(run_id: UUID, user=Depends(require(Role.REVIEWER))):
    return retest.adjudicate_now(run_id, user["id"])


@router.get("/verdict", response_model=RetestVerdictItem)
def read_verdict(run_id: UUID, _user=Depends(current_user)):
    return retest.verdict(run_id)


@router.get("/triage", response_model=RetestTriage)
def list_triage(
    run_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return retest.triage(run_id, limit, offset)


@router.get("/release", response_model=RetestVerdictItem)
def release(run_id: UUID, _user=Depends(current_user)):
    return retest.verdict(run_id)


@router.get("/release.csv", response_class=Response)
def download(run_id: UUID, _user=Depends(current_user)):
    payload = retest.verdict(run_id)
    return Response(
        retest.render_csv(payload), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{RESOURCE}-retest-{run_id}.csv"'},
    )
