"""
Leo Core — SQLite Schema
Creates and manages the Leo Health database.
ZERO network imports. Stdlib only.
"""

import os
import sqlite3
from pathlib import Path

# ── Default DB location ───────────────────────────────────────────────────────

DEFAULT_DB_PATH = os.environ.get("LEO_DB_PATH", os.path.join(Path.home(), ".leo-health", "leo.db"))


# ── Schema SQL ────────────────────────────────────────────────────────────────

SCHEMA = """
-- Heart rate records (Apple Health + future sources)
CREATE TABLE IF NOT EXISTS heart_rate (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,              -- 'apple_health'
    metric          TEXT NOT NULL,              -- 'heart_rate', 'resting_heart_rate', etc.
    value           REAL NOT NULL,              -- BPM
    unit            TEXT DEFAULT 'count/min',
    recorded_at     TEXT NOT NULL,              -- ISO8601
    device          TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- HRV records (Apple Health SDNN + Whoop HRV)
CREATE TABLE IF NOT EXISTS hrv (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,              -- 'apple_health' or 'whoop'
    metric          TEXT NOT NULL,              -- 'hrv_sdnn'
    value           REAL NOT NULL,              -- milliseconds
    unit            TEXT DEFAULT 'ms',
    recorded_at     TEXT NOT NULL,
    device          TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- Sleep sessions (Apple Health stages + Whoop sleep)
CREATE TABLE IF NOT EXISTS sleep (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,
    stage           TEXT,                       -- 'asleep','rem','deep','core','in_bed','awake'
    start           TEXT,                       -- ISO8601 (Apple Health)
    end             TEXT,                       -- ISO8601 (Apple Health)
    recorded_at     TEXT NOT NULL,
    device          TEXT,
    -- Aggregate fields (Whoop / Oura — NULL for Apple Health stage rows)
    sleep_performance_pct   REAL,
    time_in_bed_hours       REAL,
    light_sleep_hours       REAL,
    rem_sleep_hours         REAL,
    deep_sleep_hours        REAL,
    awake_hours             REAL,
    disturbances            REAL,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- Workouts (Apple Health)
CREATE TABLE IF NOT EXISTS workouts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,
    activity        TEXT NOT NULL,              -- 'running', 'cycling', etc.
    duration_minutes REAL,
    distance_km     REAL,
    calories        REAL,
    recorded_at     TEXT NOT NULL,
    end             TEXT,
    device          TEXT,
    active_calories REAL,
    avg_cadence     REAL,
    avg_hr          REAL,
    max_hr          REAL,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- Whoop Recovery scores
CREATE TABLE IF NOT EXISTS whoop_recovery (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL DEFAULT 'whoop',
    recorded_at     TEXT NOT NULL,
    recovery_score  REAL,                       -- 0–100
    hrv_ms          REAL,
    resting_heart_rate REAL,
    spo2_pct        REAL,
    skin_temp_celsius REAL,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- Whoop Strain scores
CREATE TABLE IF NOT EXISTS whoop_strain (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL DEFAULT 'whoop',
    recorded_at     TEXT NOT NULL,
    day_strain      REAL,                       -- 0–21 Whoop strain scale
    calories        REAL,
    max_heart_rate  REAL,
    avg_heart_rate  REAL,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- Oura Ring readiness scores
CREATE TABLE IF NOT EXISTS oura_readiness (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    source                  TEXT NOT NULL DEFAULT 'oura',
    recorded_at             TEXT NOT NULL,
    readiness_score         REAL,               -- 0–100
    hrv_balance             REAL,               -- ms RMSSD (relative to 3-month baseline)
    resting_heart_rate      REAL,               -- BPM
    temperature_deviation   REAL,               -- degrees C from personal baseline
    recovery_index          REAL,               -- 0–100
    activity_balance        REAL,               -- 0–100
    sleep_balance           REAL,               -- 0–100
    created_at              TEXT DEFAULT (datetime('now'))
);

-- GPS route points extracted from Apple Health workout-routes/*.gpx files
CREATE TABLE IF NOT EXISTS workout_routes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    workout_start   TEXT NOT NULL,  -- matches workouts.recorded_at (for joining)
    timestamp       TEXT NOT NULL,  -- GPS fix time (ISO8601)
    latitude        REAL NOT NULL,
    longitude       REAL NOT NULL,
    altitude_m      REAL,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- Indexes for common query patterns
CREATE INDEX IF NOT EXISTS idx_heart_rate_recorded_at ON heart_rate(recorded_at);
CREATE INDEX IF NOT EXISTS idx_hrv_recorded_at ON hrv(recorded_at);
CREATE INDEX IF NOT EXISTS idx_sleep_recorded_at ON sleep(recorded_at);
CREATE INDEX IF NOT EXISTS idx_workouts_recorded_at ON workouts(recorded_at);
CREATE INDEX IF NOT EXISTS idx_whoop_recovery_recorded_at ON whoop_recovery(recorded_at);
CREATE INDEX IF NOT EXISTS idx_whoop_strain_recorded_at ON whoop_strain(recorded_at);
CREATE INDEX IF NOT EXISTS idx_oura_readiness_recorded_at ON oura_readiness(recorded_at);
CREATE INDEX IF NOT EXISTS idx_heart_rate_source ON heart_rate(source);
CREATE INDEX IF NOT EXISTS idx_hrv_source ON hrv(source);
CREATE INDEX IF NOT EXISTS idx_workout_routes_start ON workout_routes(workout_start);
"""

_DEDUP_INDEXES = [
    (
        "idx_heart_rate_unique",
        "heart_rate",
        "source, metric, recorded_at, COALESCE(device, '')",
    ),
    (
        "idx_hrv_unique",
        "hrv",
        "source, metric, recorded_at, COALESCE(device, '')",
    ),
    (
        "idx_sleep_unique",
        "sleep",
        "source, COALESCE(stage, ''), COALESCE(start, ''), COALESCE(end, ''), recorded_at, COALESCE(device, '')",
    ),
    (
        "idx_workouts_unique",
        "workouts",
        "source, activity, recorded_at, COALESCE(device, '')",
    ),
    (
        "idx_whoop_recovery_unique",
        "whoop_recovery",
        "source, recorded_at",
    ),
    (
        "idx_whoop_strain_unique",
        "whoop_strain",
        "source, recorded_at",
    ),
    (
        "idx_oura_readiness_unique",
        "oura_readiness",
        "source, recorded_at",
    ),
    (
        "idx_workout_routes_unique",
        "workout_routes",
        "workout_start, timestamp, latitude, longitude",
    ),
]


# ── Public API ────────────────────────────────────────────────────────────────

def get_connection(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """
    Get a SQLite connection, creating the DB and schema if needed.

    Args:
        db_path: Path to SQLite database file. Defaults to ~/.leo-health/leo.db

    Returns:
        sqlite3.Connection with row_factory set for dict-like access
    """
    db_dir = os.path.dirname(db_path)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
        try:
            os.chmod(db_dir, 0o700)
        except OSError:
            pass
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # Better concurrent read performance
    conn.execute("PRAGMA synchronous=NORMAL") # Faster writes, still crash-safe
    return conn


def _migrate_dedup(conn: sqlite3.Connection) -> None:
    """
    Idempotent dedup migration across all tables.
    Skips tables whose unique index is already up to date.
    """
    for index_name, table, key_expr in _DEDUP_INDEXES:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
            (index_name,),
        ).fetchone()
        if row is not None:
            # Upgrade legacy idx_sleep_unique that omitted recorded_at (broke Whoop multi-night sleep)
            if index_name == "idx_sleep_unique" and "recorded_at" not in (row["sql"] or ""):
                conn.execute("DROP INDEX idx_sleep_unique")
            else:
                continue

        conn.execute(f"""
            DELETE FROM {table}
            WHERE id NOT IN (
                SELECT MIN(id)
                FROM {table}
                GROUP BY {key_expr}
            )
        """)
        conn.execute(f"""
            CREATE UNIQUE INDEX IF NOT EXISTS {index_name}
            ON {table} ({key_expr})
        """)


def create_schema(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """
    Create the Leo Health database schema.
    Safe to call multiple times — uses CREATE IF NOT EXISTS.

    Args:
        db_path: Path to SQLite database file

    Returns:
        Open sqlite3.Connection
    """
    conn = get_connection(db_path)
    conn.executescript(SCHEMA)
    _migrate_dedup(conn)
    conn.commit()
    return conn


def get_stats(db_path: str = DEFAULT_DB_PATH) -> dict:
    """
    Return row counts for all tables — used by the CLI status command.
    """
    conn = get_connection(db_path)
    tables = [
        "heart_rate",
        "hrv",
        "sleep",
        "workouts",
        "whoop_recovery",
        "whoop_strain",
        "oura_readiness",
        "workout_routes",
    ]
    stats = {}
    for table in tables:
        try:
            row = conn.execute(f"SELECT COUNT(*) as n FROM {table}").fetchone()
            stats[table] = row["n"]
        except sqlite3.OperationalError:
            stats[table] = 0
    conn.close()
    return stats
