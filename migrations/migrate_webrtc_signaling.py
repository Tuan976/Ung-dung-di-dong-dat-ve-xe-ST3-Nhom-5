"""Safe, idempotent, reversible migration for WebRTC call signaling & telemetry.

Usage:
    python migrations/migrate_webrtc_signaling.py --upgrade
    python migrations/migrate_webrtc_signaling.py --rollback
"""
import argparse
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from sqlalchemy import inspect, text
from app import app
from extensions import db


CALL_SESSION_NEW_COLUMNS = [
    ("caller_id", "INTEGER"),
    ("receiver_id", "INTEGER"),
    ("company_id", "INTEGER"),
    ("trip_id", "INTEGER"),
    ("ice_state", "VARCHAR(30)"),
    ("candidate_type", "VARCHAR(30)"),
    ("failure_reason", "VARCHAR(200)"),
    ("answered_at", "DATETIME"),
    ("connected_at", "DATETIME"),
]


def upgrade():
    with app.app_context():
        inspector = inspect(db.engine)
        existing_tables = set(inspector.get_table_names())

        # 1. Create call_signal table if missing
        if "call_signal" not in existing_tables:
            with db.engine.begin() as conn:
                conn.execute(text("""
                    CREATE TABLE call_signal (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        call_id INTEGER NOT NULL,
                        booking_id INTEGER NOT NULL,
                        sender_id INTEGER,
                        receiver_id INTEGER,
                        sender_role VARCHAR(30) NOT NULL,
                        client_id VARCHAR(100) NOT NULL,
                        signal_type VARCHAR(30) NOT NULL,
                        payload TEXT NOT NULL,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        consumed_at DATETIME
                    )
                """))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_call_signal_call_id ON call_signal (call_id)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_call_signal_booking_id ON call_signal (booking_id)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_call_signal_created_at ON call_signal (created_at)"))
            print("[UPGRADE] Created table call_signal + indexes.")
        else:
            print("[UPGRADE] Table call_signal already exists.")

        # 2. Add telemetry & routing columns to call_session (non-destructive)
        if "call_session" in existing_tables:
            existing_cols = {c["name"] for c in inspector.get_columns("call_session")}
            for col_name, col_type in CALL_SESSION_NEW_COLUMNS:
                if col_name not in existing_cols:
                    with db.engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE call_session ADD COLUMN {col_name} {col_type}"))
                    print(f"[UPGRADE] Added call_session.{col_name}")

        # 3. Add fcm_token to company & staff (non-destructive)
        for tbl in ("company", "staff"):
            if tbl in existing_tables:
                existing_cols = {c["name"] for c in inspector.get_columns(tbl)}
                if "fcm_token" not in existing_cols:
                    with db.engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN fcm_token VARCHAR(255)"))
                    print(f"[UPGRADE] Added {tbl}.fcm_token")

        print("[UPGRADE] WebRTC signaling migration completed safely.")


def rollback():
    """Safe rollback: drops only the new call_signal table.
    Preserves call_session, company, and staff rows intact (SQLite/older DBs
    avoid destructive table rebuilds during rollback to prevent data loss).
    """
    with app.app_context():
        inspector = inspect(db.engine)
        if "call_signal" in inspector.get_table_names():
            with db.engine.begin() as conn:
                conn.execute(text("DROP TABLE call_signal"))
            print("[ROLLBACK] Dropped table call_signal. Existing call_session data preserved.")
        else:
            print("[ROLLBACK] Table call_signal does not exist; nothing to drop.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="WebRTC Signaling DB Migration")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--upgrade", action="store_true", help="Apply migration")
    group.add_argument("--rollback", action="store_true", help="Rollback migration safely")
    args = parser.parse_args()
    if args.upgrade:
        upgrade()
    else:
        rollback()
