CREATE TABLE retest_rounds (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    submitted_by uuid NOT NULL REFERENCES users(id),
    request_key text,
    payload_sha256 char(64) NOT NULL,
    receipt_count integer NOT NULL CHECK (receipt_count BETWEEN 1 AND 5000),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX retest_rounds_request_key ON retest_rounds (submitted_by, request_key)
    WHERE request_key IS NOT NULL;
CREATE TABLE retest_measurements (
    run_id uuid NOT NULL REFERENCES runs(id),
    coupon_id text NOT NULL,
    peel_n numeric(6,3) NOT NULL CHECK (peel_n BETWEEN 0 AND 40),
    round_id uuid NOT NULL REFERENCES retest_rounds(id),
    measured_at timestamptz,
    sealed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, coupon_id)
);
CREATE TABLE retest_verdicts (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    state text NOT NULL DEFAULT 'adjudicated' CHECK (state = 'adjudicated'),
    verdict text NOT NULL CHECK (verdict IN ('full_release','partial_release','withhold')),
    report jsonb NOT NULL,
    adjudicated_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX retest_rounds_run ON retest_rounds (run_id, created_at);
CREATE INDEX retest_measurements_round ON retest_measurements (round_id);
CREATE INDEX retest_measurements_run ON retest_measurements (run_id, coupon_id);
