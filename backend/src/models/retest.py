from uuid import uuid4

from psycopg.types.json import Jsonb


def create_round(conn, run_id, actor_id, request_key, payload_sha256, receipt_count):
    return conn.execute(
        """INSERT INTO retest_rounds(id,run_id,submitted_by,request_key,payload_sha256,receipt_count)
        VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
        (uuid4(), run_id, actor_id, request_key, payload_sha256, receipt_count),
    ).fetchone()


def find_round_by_key(conn, actor_id, request_key):
    if not request_key:
        return None
    return conn.execute(
        "SELECT * FROM retest_rounds WHERE submitted_by=%s AND request_key=%s",
        (actor_id, request_key),
    ).fetchone()


def rounds_for_run(conn, run_id):
    return conn.execute(
        "SELECT * FROM retest_rounds WHERE run_id=%s ORDER BY created_at, id", (run_id,),
    ).fetchall()


def insert_measurements(conn, run_id, round_id, receipts):
    # First-sealed rows only: ON CONFLICT DO NOTHING guarantees out-of-order retries
    # can never overwrite an already determined coupon, even under concurrency.
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO retest_measurements(run_id,coupon_id,peel_n,round_id,measured_at)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT (run_id,coupon_id) DO NOTHING""",
            [
                (run_id, item.coupon_id, item.peel_n, round_id, item.measured_at)
                for item in receipts
            ],
        )


def measurement_map(conn, run_id):
    rows = conn.execute(
        "SELECT coupon_id, peel_n, measured_at, sealed_at, round_id FROM retest_measurements WHERE run_id=%s",
        (run_id,),
    ).fetchall()
    return {row["coupon_id"]: row for row in rows}


def count_measurements(conn, run_id):
    return conn.execute(
        "SELECT count(*) AS n FROM retest_measurements WHERE run_id=%s", (run_id,),
    ).fetchone()["n"]


def save_verdict(conn, run_id, actor_id, report):
    return conn.execute(
        """INSERT INTO retest_verdicts(run_id,verdict,report,adjudicated_by)
        VALUES (%s,%s,%s,%s) RETURNING *""",
        (run_id, report["verdict"].value, Jsonb(report), actor_id),
    ).fetchone()


def retrieve_verdict(conn, run_id):
    return conn.execute("SELECT * FROM retest_verdicts WHERE run_id=%s", (run_id,)).fetchone()
