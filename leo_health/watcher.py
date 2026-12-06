"""
Leo Core — Auto Watcher
Monitors your Downloads folder for new Apple Health or Whoop exports
and automatically ingests them into ~/.leo-health/leo.db

Usage:
    python -m leo_health.watcher          # watches ~/Downloads
    python -m leo_health.watcher --folder ~/Desktop

ZERO network imports. Stdlib only.
"""

import argparse
import csv
import hashlib
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from .db.ingest import ingest_apple_health, ingest_fitbit, ingest_oura, ingest_whoop
from .db.schema import DEFAULT_DB_PATH
from .parsers import apple_health
from .parsers import fitbit as fitbit_parser
from .parsers import oura as oura_parser
from .parsers import whoop as whoop_parser

# ── Config ────────────────────────────────────────────────────────────────────

def _db_path() -> Path:
    return Path(os.environ.get("LEO_DB_PATH", DEFAULT_DB_PATH))


WATCH_FOLDER = Path(os.environ.get("LEO_WATCH_FOLDER", str(Path.home() / "Downloads")))
_INITIAL_PROCESSED_LOG = _db_path().parent / "processed.txt"
PROCESSED_LOG = _INITIAL_PROCESSED_LOG
CHECK_INTERVAL = 10  # seconds between scans
SILENT = True  # set to False to enable macOS notifications

_STAT_CACHE: dict[str, tuple[int, int, str]] = {}


def _processed_log() -> Path:
    if PROCESSED_LOG != _INITIAL_PROCESSED_LOG:
        return PROCESSED_LOG
    return _db_path().parent / "processed.txt"


# ── Notification ──────────────────────────────────────────────────────────────

def _notify(title: str, message: str):
    """Send a macOS notification. Set SILENT=True above to disable."""
    if SILENT:
        return
    try:
        safe_msg   = message.replace("\\", "\\\\").replace('"', '\\"')
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        script = f'display notification "{safe_msg}" with title "{safe_title}" sound name "Glass"'
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True)
    except Exception:
        pass  # Non-macOS or osascript not available — fail silently


# ── File fingerprinting ───────────────────────────────────────────────────────

def _file_hash(filepath: str) -> str:
    """SHA-256 of full file — reliable deduplication."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_processed() -> set:
    """Load set of already-processed file hashes."""
    log_path = _processed_log()
    if not log_path.exists():
        return set()
    return set(log_path.read_text().splitlines())


def _mark_processed(file_hash: str):
    """Record a file hash so we never process it twice."""
    log_path = _processed_log()
    os.makedirs(log_path.parent, exist_ok=True)
    with open(log_path, "a") as f:
        f.write(file_hash + "\n")


# ── File detection ────────────────────────────────────────────────────────────

def _read_csv_headers(filepath: Path) -> Optional[list[str]]:
    try:
        if not filepath.is_file():
            return None
        with open(filepath, newline="", encoding="utf-8-sig") as f:
            return next(csv.reader(f), None)
    except (OSError, UnicodeDecodeError, csv.Error):
        return None


def _is_apple_health_export(filepath: Path) -> bool:
    """Check if a file looks like an Apple Health export.zip"""
    if filepath.suffix.lower() != ".zip":
        return False
    # Check filename patterns Apple Health uses
    name = filepath.name.lower()
    if "fitbit" in name:
        return False
    return (
        "export" in name or
        "apple_health" in name or
        "health" in name
    )


def _is_whoop_export(filepath: Path) -> bool:
    """Check if a file looks like a Whoop CSV export."""
    if filepath.suffix.lower() != ".csv":
        return False
    name = filepath.name.lower()
    if "oura" in name or "readiness" in name:
        return False
    if "whoop" in name or "recovery" in name or "strain" in name:
        return True
    if "sleep" in name:
        headers = _read_csv_headers(filepath)
        if headers is not None:
            return whoop_parser._detect_csv_type(headers) != "unknown"
        return True
    return False


def _is_fitbit_export(filepath: Path) -> bool:
    """Check if a file looks like a Fitbit data export ZIP."""
    if filepath.suffix.lower() != ".zip":
        return False
    name = filepath.name.lower()
    return "fitbit" in name


def _is_oura_export(filepath: Path) -> bool:
    """Check if a file looks like an Oura Ring CSV export."""
    if filepath.suffix.lower() != ".csv":
        return False
    name = filepath.name.lower()
    if "whoop" in name or "strain" in name:
        return False
    if "oura" in name or "readiness" in name:
        return True
    if "sleep" in name:
        headers = _read_csv_headers(filepath)
        if headers is not None:
            return oura_parser._detect_csv_type(headers) != "unknown"
        return True
    return False


def _is_file_ready(filepath: Path) -> bool:
    """
    Check if a file has finished copying (AirDrop files arrive mid-write).
    We check that file size is stable over 2 seconds.
    """
    try:
        size1 = filepath.stat().st_size
        time.sleep(2)
        size2 = filepath.stat().st_size
        return size1 == size2 and size1 > 0
    except OSError:
        return False


# ── Processors ────────────────────────────────────────────────────────────────

def _process_apple_health(filepath: Path) -> dict:
    """Parse and ingest an Apple Health export.zip"""
    print(f"  📱 Detected Apple Health export: {filepath.name}")
    _notify("Leo Health", f"Parsing {filepath.name}...")

    data = apple_health.parse(str(filepath))
    counts = ingest_apple_health(data, db_path=str(_db_path()))
    total = sum(counts.values())

    summary = (
        f"✓ {counts.get('heart_rate', 0):,} heart rate  "
        f"· {counts.get('hrv', 0):,} HRV  "
        f"· {counts.get('sleep', 0):,} sleep  "
        f"· {counts.get('workouts', 0):,} workouts"
    )
    print(f"  {summary}")
    _notify("Leo Health ✓", f"Apple Health ingested — {total:,} records added")
    return counts


def _process_whoop(filepath: Path) -> dict:
    """Parse and ingest a Whoop CSV export."""
    print(f"  ⌚ Detected Whoop export: {filepath.name}")
    _notify("Leo Health", f"Parsing {filepath.name}...")

    data = whoop_parser.parse(str(filepath))
    counts = ingest_whoop(data, db_path=str(_db_path()))
    total = sum(counts.values())

    print(f"  ✓ {total:,} Whoop records ingested")
    _notify("Leo Health ✓", f"Whoop data ingested — {total:,} records added")
    return counts


def _process_oura(filepath: Path) -> dict:
    """Parse and ingest an Oura Ring CSV export."""
    print(f"  💍 Detected Oura export: {filepath.name}")
    _notify("Leo Health", f"Parsing {filepath.name}...")

    data = oura_parser.parse(str(filepath))
    counts = ingest_oura(data, db_path=str(_db_path()))
    total = sum(counts.values())

    summary = (
        f"✓ {counts.get('oura_readiness', 0):,} readiness  "
        f"· {counts.get('sleep', 0):,} sleep  "
        f"· {counts.get('hrv', 0):,} HRV"
    )
    print(f"  {summary}")
    _notify("Leo Health ✓", f"Oura ingested — {total:,} records added")
    return counts


def _process_fitbit(filepath: Path) -> dict:
    """Parse and ingest a Fitbit data export ZIP."""
    print(f"  🟦 Detected Fitbit export: {filepath.name}")
    _notify("Leo Health", f"Parsing {filepath.name}...")

    data = fitbit_parser.parse(str(filepath))
    counts = ingest_fitbit(data, db_path=str(_db_path()))
    total = sum(counts.values())

    summary = (
        f"✓ {counts.get('heart_rate', 0):,} resting HR  "
        f"· {counts.get('hrv', 0):,} HRV  "
        f"· {counts.get('sleep', 0):,} sleep  "
        f"· {counts.get('workouts', 0):,} workouts"
    )
    print(f"  {summary}")
    _notify("Leo Health ✓", f"Fitbit ingested — {total:,} records added")
    return counts


# ── Scanner ───────────────────────────────────────────────────────────────────

def scan_once(
    watch_folder: Path,
    processed: set,
    stat_cache: Optional[dict[str, tuple[int, int, str]]] = None,
) -> set:
    """
    Scan the watch folder once and process any new health exports.
    Returns updated set of processed hashes.
    """
    cache = _STAT_CACHE if stat_cache is None else stat_cache

    try:
        entries = list(watch_folder.iterdir())
    except PermissionError:
        return processed

    current_keys = {str(e) for e in entries}
    prefix = str(watch_folder) + os.sep
    for k in [k for k in cache if k.startswith(prefix) and k not in current_keys]:
        del cache[k]

    for entry in entries:
        if not entry.is_file():
            continue

        is_fitbit = _is_fitbit_export(entry)
        is_apple = _is_apple_health_export(entry)
        is_oura = _is_oura_export(entry)
        is_whoop = _is_whoop_export(entry)

        if not (is_apple or is_whoop or is_fitbit or is_oura):
            continue

        entry_key = str(entry)
        try:
            st = entry.stat()
        except OSError:
            continue

        cached = cache.get(entry_key)
        if (
            cached is not None
            and cached[0] == st.st_size
            and cached[1] == st.st_mtime_ns
            and cached[2] in processed
        ):
            continue

        # Wait for file to finish copying
        if not _is_file_ready(entry):
            continue

        # Skip already processed files
        try:
            st_ready = entry.stat()
            fhash = _file_hash(entry_key)
        except OSError:
            continue

        if fhash in processed:
            cache[entry_key] = (st_ready.st_size, st_ready.st_mtime_ns, fhash)
            continue

        # Process it
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"\n[{timestamp}] New file detected: {entry.name}")

        try:
            if is_fitbit:
                _process_fitbit(entry)
            elif is_apple:
                _process_apple_health(entry)
            elif is_oura:
                _process_oura(entry)
            elif is_whoop:
                _process_whoop(entry)

            _mark_processed(fhash)
            processed.add(fhash)
            cache[entry_key] = (st_ready.st_size, st_ready.st_mtime_ns, fhash)

        except Exception as e:
            print(f"  ⚠️  Error processing {entry.name}: {e}")
            _notify("Leo Health ⚠️", f"Error parsing {entry.name}")

    return processed


# ── Main loop ─────────────────────────────────────────────────────────────────

def watch(folder: Path = WATCH_FOLDER):
    """
    Start watching a folder for new health exports.
    Runs until interrupted with Ctrl+C.
    """
    db_path = _db_path()
    os.makedirs(db_path.parent, exist_ok=True)

    print(f"""
╔═══════════════════════════════════════╗
║         Leo Health — Watcher          ║
╚═══════════════════════════════════════╝
  Watching: {folder}
  Database: {db_path}

  AirDrop your Apple Health export.zip
  or Whoop CSVs to this folder and Leo
  will automatically parse them.

  Press Ctrl+C to stop.
""")

    _notify("Leo Health", "Watcher started — ready for your health exports")
    processed = _load_processed()

    try:
        while True:
            processed = scan_once(folder, processed)
            time.sleep(CHECK_INTERVAL)
    except KeyboardInterrupt:
        print("\n\nWatcher stopped.")


# ── CLI entry ─────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Leo Health Watcher — auto-ingest Apple Health & Whoop exports"
    )
    parser.add_argument(
        "--folder",
        default=str(WATCH_FOLDER),
        help=f"Folder to watch (default: {WATCH_FOLDER})"
    )
    args = parser.parse_args()
    watch(Path(args.folder))


if __name__ == "__main__":
    main()
