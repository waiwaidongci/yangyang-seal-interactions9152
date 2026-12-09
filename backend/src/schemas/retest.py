from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import WEAK_PEEL_N
from src.enums import Disposition, RetestState, RetestVerdict, Strength


class RetestReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    coupon_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    peel_n: float = Field(ge=0, le=40)
    measured_at: datetime | None = None


class RetestSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipts: list[RetestReceipt] = Field(min_length=1, max_length=5000)


class RetestStatus(BaseModel):
    run_id: UUID
    state: RetestState
    covered: int
    total: int
    duplicate_coupons: list[str]
    pending_coupons: list[str]
    round_id: UUID
    receipts_accepted: int
    verdict: RetestVerdict | None = None


class RetestProgress(BaseModel):
    run_id: UUID
    state: RetestState
    covered: int
    total: int
    covered_coupons: list[str]
    pending_coupons: list[str]


class CouponDisposition(BaseModel):
    id: str
    initial_predicted_peel_n: float
    initial_actual_peel_n: float
    retest_peel_n: float
    delta_n: float
    within_tolerance: bool
    strength: Strength
    disposition: Disposition


class RetestSummary(BaseModel):
    coupons: int
    consistent_coupons: int
    consistency_ratio: float
    consistency_threshold: float
    tolerance_n: float
    weak_peel_n: float
    mean_abs_delta_n: float
    initial_eligible: bool
    retest_consistent: bool
    release_count: int
    review_count: int
    hold_count: int


class RetestVerdictItem(BaseModel):
    run_id: UUID
    state: RetestState
    verdict: RetestVerdict
    summary: RetestSummary
    release_scope: list[str]
    review_ids: list[str]
    hold_ids: list[str]
    coupons: list[CouponDisposition]
    adjudicated_by: str
    created_at: datetime


class RetestTriage(BaseModel):
    run_id: UUID
    verdict: RetestVerdict
    weak_threshold_n: float = Field(default=WEAK_PEEL_N)
    total: int
    offset: int
    items: list[CouponDisposition]
