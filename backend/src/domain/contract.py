"""Input contract for 纸盒封签压合组合."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-seal-interactions'
TITLE = '纸盒封签压合组合'
METHOD = '多项式交叉项'
TEAM = '白岸馆藏装帧车间'
WORKFLOW = '由压合试片记录驻留秒数、含湿量和纸张克重，校验联合项能否解释剥离力。'
DOWNSTREAM = '发布组合强度估计和弱封签复核名单，供包装工艺小试。'
RESOURCE = 'seal-coupons'
SAMPLE_FILE = 'seal-coupon-p02.csv'
MIN_ROWS = 35

# 弱封签阈值：预测剥离力低于该值（牛）的试片一律进入复核清单。
WEAK_PEEL_N = 11.0
# 复测与初测实测值的等效容差（牛），含边界。
RETEST_TOLERANCE_N = 0.5
# 全批复测一致性比例门槛，达到即判定复测一致。
CONSISTENCY_THRESHOLD = 0.8


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    dwell_s: float = Field(ge=0.5, le=12)
    humidity: float = Field(ge=20, le=85)
    stock_gsm: float = Field(ge=50, le=400)
    peel_n: float = Field(ge=0, le=40)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    ridge_alpha: float = Field(0.5, ge=0.01, le=20)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
