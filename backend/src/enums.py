from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class RetestState(StrEnum):
    COLLECTING = "collecting"
    ADJUDICATED = "adjudicated"


class RetestVerdict(StrEnum):
    FULL_RELEASE = "full_release"
    PARTIAL_RELEASE = "partial_release"
    WITHHOLD = "withhold"


class Disposition(StrEnum):
    RELEASE = "release"
    REVIEW = "review"
    HOLD = "hold"


class Strength(StrEnum):
    STRONG = "strong"
    WEAK = "weak"
