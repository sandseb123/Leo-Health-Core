"""
Leo Health — End-to-End Tests
Covers parse -> ingest -> query across all sources, dedup migrations,
watcher routing/caching, dashboard startup, and LEO_DB_PATH handling.
"""

import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import pytest


def _recent_day(days_ago: int = 1) -> str:
    return (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _make_apple_zip(
    zip_path: Path, xml_content: str, gpx_files: Optional[dict[str, str]] = None
) -> str:
    with zipfile.ZipFile(str(zip_path), "w") as zf:
        zf.writestr("apple_health_export/export.xml", xml_content)
        for name, content in (gpx_files or {}).items():
            zf.writestr(name, content)
    return str(zip_path)


# ── Apple Health E2E ──────────────────────────────────────────────────────────

class TestAppleHealthEndToEnd:
    def test_parse_ingest_query_with_routes_vo2max_and_stats(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.ingest import ingest_apple_health
        from leo_health.parsers import apple_health

        day = _recent_day(1)
        prev_day = _recent_day(2)
        db_path = str(tmp_path / "leo.db")

        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
  <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min" value="150"
          startDate="{day} 07:10:00 -0500" endDate="{day} 07:10:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKQuantityTypeIdentifierRestingHeartRate" unit="count/min" value="52"
          startDate="{day} 06:00:00 -0500" endDate="{day} 06:00:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKQuantityTypeIdentifierOxygenSaturation" unit="%" value="0.98"
          startDate="{day} 06:15:00 -0500" endDate="{day} 06:15:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKQuantityTypeIdentifierRespiratoryRate" unit="count/min" value="14.5"
          startDate="{day} 06:20:00 -0500" endDate="{day} 06:20:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKQuantityTypeIdentifierVO2Max" unit="mL/min·kg" value="46.2"
          startDate="{day} 07:40:00 -0500" endDate="{day} 07:40:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKQuantityTypeIdentifierHeartRateVariabilitySDNN" unit="ms" value="64.5"
          startDate="{day} 06:05:00 -0500" endDate="{day} 06:05:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisAsleepDeep"
          startDate="{prev_day} 23:00:00 -0500" endDate="{day} 00:30:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisAsleepREM"
          startDate="{day} 00:30:00 -0500" endDate="{day} 02:30:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisAsleepCore"
          startDate="{day} 02:30:00 -0500" endDate="{day} 06:30:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisAsleepUnspecified"
          startDate="{prev_day} 23:00:00 -0500" endDate="{day} 06:30:00 -0500" sourceName="Apple Watch"/>
  <Workout workoutActivityType="HKWorkoutActivityTypeRunning"
           duration="1800" durationUnit="s"
           startDate="{day} 07:00:00 -0500" endDate="{day} 07:30:00 -0500"
           sourceName="Apple Watch">
    <WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" sum="1255.2" unit="kJ"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierBasalEnergyBurned" sum="209.2" unit="kJ"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" sum="5000" unit="m"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" average="154.2" maximum="178"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierStepCount" sum="5100" unit="count"/>
  </Workout>
</HealthData>"""

        # 3 trackpoints spanning ~2.2 km (> 1 mile) in UTC timestamps
        gpx = f"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><trkseg>
    <trkpt lat="40.7000" lon="-74.0000"><ele>10.0</ele><time>{day}T12:00:00Z</time></trkpt>
    <trkpt lat="40.7100" lon="-74.0000"><ele>15.0</ele><time>{day}T12:05:00Z</time></trkpt>
    <trkpt lat="40.7200" lon="-74.0000"><ele>20.0</ele><time>{day}T12:10:00Z</time></trkpt>
  </trkseg></trk>
</gpx>"""

        zip_path = _make_apple_zip(
            tmp_path / "export.zip",
            xml,
            {f"apple_health_export/workout-routes/route_{day}_07-00-00.gpx": gpx},
        )

        parsed = apple_health.parse(zip_path)
        counts = ingest_apple_health(parsed, db_path)
        assert counts["heart_rate"] == 5
        assert counts["hrv"] == 1
        assert counts["sleep"] == 4
        assert counts["workouts"] == 1
        assert counts["workout_routes"] == 3

        # Re-importing the exact same export should insert zero duplicates
        re_counts = ingest_apple_health(parsed, db_path)
        assert all(v == 0 for v in re_counts.values())

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)

        summary = dashboard.api_summary()
        assert summary["resting_hr"] == 52
        assert summary["hrv"] == 64.5
        assert summary["spo2"] == 98.0
        assert summary["resp_rate"] == 14.5
        assert summary["vo2_max"] == 46.2
        assert "apple_health" in summary["sources"]

        vo2 = dashboard.api_vo2max(30)
        assert len(vo2) == 1
        assert vo2[0]["value"] == 46.2

        workouts = dashboard.api_workouts(30)
        assert len(workouts) == 1
        w = workouts[0]
        assert w["activity"] == "running"
        assert w["duration"] == 30.0
        assert w["distance_km"] == 5.0
        assert w["active_calories"] == 300.0
        assert w["calories"] == 350.0
        assert w["avg_cadence"] == 170.0
        assert w["avg_hr"] == 154.0
        assert w["max_hr"] == 178.0

        # Non-UTC workout (-05:00) joins cleanly to naive local GPX route
        route = dashboard.api_workout_route(w["recorded_at"])
        assert len(route) == 3
        assert route[0]["lat"] == pytest.approx(40.7000)

        splits = dashboard.api_workout_splits(w["recorded_at"])
        assert len(splits) >= 1
        assert splits[0]["mile"] == 1

    def test_pre_ios16_sleep_stages_in_api_sleep(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.ingest import ingest_apple_health
        from leo_health.parsers import apple_health

        day1 = _recent_day(2)
        day2 = _recent_day(1)
        db_path = str(tmp_path / "leo.db")

        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisAsleep"
          startDate="{day1} 00:00:00 -0500" endDate="{day1} 07:00:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisDeepSleep"
          startDate="{day2} 00:00:00 -0500" endDate="{day2} 01:30:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisREM"
          startDate="{day2} 01:30:00 -0500" endDate="{day2} 03:30:00 -0500" sourceName="Apple Watch"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis"
          value="HKCategoryValueSleepAnalysisCoreSleep"
          startDate="{day2} 03:30:00 -0500" endDate="{day2} 07:30:00 -0500" sourceName="Apple Watch"/>
</HealthData>"""

        zip_path = _make_apple_zip(tmp_path / "export.zip", xml)
        ingest_apple_health(apple_health.parse(zip_path), db_path)

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)
        sleep = dashboard.api_sleep(30)
        by_date = {r["date"]: r for r in sleep}

        assert by_date[day1]["light"] == 7.0
        assert by_date[day1]["deep"] == 0
        assert by_date[day2]["deep"] == 1.5
        assert by_date[day2]["rem"] == 2.0
        assert by_date[day2]["light"] == 4.0

    def test_route_join_does_not_cross_match_unrelated_timezones(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.ingest import ingest_apple_health

        db_path = str(tmp_path / "leo.db")
        # Naive route at 02:00 local, UTC route at 12:00Z (same instant as 07:00-05:00)
        ingest_apple_health(
            {
                "routes": [
                    {
                        "workout_start": "2024-01-15T02:00:00",
                        "timestamp": "2024-01-15T02:00:00Z",
                        "latitude": 10.0,
                        "longitude": 20.0,
                        "altitude_m": 5.0,
                    },
                    {
                        "workout_start": "2024-01-15T12:00:00Z",
                        "timestamp": "2024-01-15T12:00:00Z",
                        "latitude": 30.0,
                        "longitude": 40.0,
                        "altitude_m": 8.0,
                    },
                ]
            },
            db_path,
        )

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)
        # 07:00+05:00 is 02:00 UTC, but its local time is 07:00, so it must NOT match naive 02:00
        assert dashboard.api_workout_route("2024-01-15T07:00:00+05:00") == []
        # 07:00-05:00 is 12:00 UTC, so it matches the tz-aware 12:00:00Z route
        utc_match = dashboard.api_workout_route("2024-01-15T07:00:00-05:00")
        assert len(utc_match) == 1
        assert utc_match[0]["lat"] == 30.0


# ── Whoop E2E ─────────────────────────────────────────────────────────────────

class TestWhoopEndToEnd:
    def test_parse_ingest_query_whoop_all_columns_and_dedup(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.ingest import ingest_whoop
        from leo_health.parsers import whoop

        d1 = _recent_day(2)
        d2 = _recent_day(1)
        db_path = str(tmp_path / "leo.db")

        (tmp_path / "whoop_recovery.csv").write_text(
            "Cycle start time,Recovery Score %,Heart Rate Variability (ms),"
            "Resting Heart Rate (bpm),SpO2 %,Skin Temp (Celsius)\n"
            f"{d1} 08:00:00,78,55.2,52,98.1,33.4\n"
            f"{d2} 08:00:00,84,61.0,50,97.6,33.6\n"
        )
        (tmp_path / "whoop_strain.csv").write_text(
            "Cycle start time,Day Strain,Calories,Max Heart Rate (bpm),Average Heart Rate (bpm)\n"
            f"{d1} 08:00:00,14.2,2650,176,88\n"
            f"{d2} 08:00:00,11.5,2300,162,82\n"
        )
        (tmp_path / "whoop_sleep.csv").write_text(
            "Cycle start time,Sleep Performance %,Time in Bed (hours),"
            "Light Sleep Duration (hours),REM Sleep Duration (hours),"
            "Slow Wave Sleep Duration (hours),Awake Duration (hours)\n"
            f"{d1} 00:00:00,86,8.0,3.5,1.8,1.7,0.5\n"
            f"{d2} 00:00:00,91,8.2,3.8,2.0,1.6,0.4\n"
        )

        parsed = whoop.parse_folder(str(tmp_path))
        counts = ingest_whoop(parsed, db_path)
        assert counts["whoop_recovery"] == 2
        assert counts["whoop_strain"] == 2
        assert counts["hrv"] == 2
        assert counts["sleep"] == 2

        # Re-import must not duplicate rows
        re_counts = ingest_whoop(parsed, db_path)
        assert all(v == 0 for v in re_counts.values())

        # Verify previously dropped Whoop columns were persisted
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        rec = conn.execute("SELECT * FROM whoop_recovery ORDER BY recorded_at").fetchall()
        assert rec[0]["spo2_pct"] == 98.1
        assert rec[0]["skin_temp_celsius"] == 33.4
        strain = conn.execute("SELECT * FROM whoop_strain ORDER BY recorded_at").fetchall()
        assert strain[0]["avg_heart_rate"] == 88.0
        assert strain[0]["max_heart_rate"] == 176.0
        conn.close()

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)
        assert len(dashboard.api_sleep(30)) == 2
        assert len(dashboard.api_blood_oxygen(30)) == 2
        temp = dashboard.api_temperature(30)
        assert len(temp["whoop"]) == 2
        assert temp["whoop"][0]["value"] == 33.4
        recovery = dashboard.api_recovery(30)
        assert len(recovery["whoop"]) == 2
        assert len(recovery["whoop_strain"]) == 2


# ── Oura E2E ──────────────────────────────────────────────────────────────────

class TestOuraEndToEnd:
    def test_parse_ingest_query_oura_zero_temp_and_dedup(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.ingest import ingest_oura
        from leo_health.parsers import oura

        d1 = _recent_day(2)
        d2 = _recent_day(1)
        db_path = str(tmp_path / "leo.db")

        (tmp_path / "oura_readiness.csv").write_text(
            "date,readiness_score,resting_heart_rate,hrv_balance,"
            "temperature_deviation,recovery_index,activity_balance,sleep_balance\n"
            f"{d1},84,51,58.0,0.0,90,82,85\n"
            f"{d2},79,53,52.0,0.25,85,78,80\n"
        )
        (tmp_path / "oura_sleep.csv").write_text(
            "date,bedtime_start,bedtime_end,time_in_bed,deep_sleep_duration,"
            "light_sleep_duration,rem_sleep_duration,awake_duration,efficiency,average_hrv,hr_lowest\n"
            f"{d1},{d1}T23:00:00,{d2}T07:00:00,28800,5400,12600,7200,1800,91,58.0,51\n"
        )

        parsed = oura.parse_folder(str(tmp_path))
        counts = ingest_oura(parsed, db_path)
        assert counts["oura_readiness"] == 2
        assert counts["sleep"] == 1

        # Re-import must not duplicate rows
        re_counts = ingest_oura(parsed, db_path)
        assert all(v == 0 for v in re_counts.values())

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)
        temps = dashboard.api_temperature(30)["oura"]
        assert len(temps) == 2
        assert temps[0]["value"] == 0.0
        assert temps[1]["value"] == 0.25

        rec = dashboard.api_recovery(30)["oura"]
        assert len(rec) == 2
        assert rec[0]["value"] == 84.0
        assert len(dashboard.api_sleep(30)) == 1


# ── Fitbit E2E ────────────────────────────────────────────────────────────────

class TestFitbitEndToEnd:
    def test_parse_ingest_query_fitbit_sleep_and_dedup(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.ingest import ingest_fitbit
        from leo_health.parsers import fitbit

        day = _recent_day(1)
        prev_day = _recent_day(2)
        db_path = str(tmp_path / "leo.db")

        zip_path = tmp_path / "fitbit_export.zip"
        with zipfile.ZipFile(str(zip_path), "w") as zf:
            zf.writestr(
                f"activities-heart-{day}.json",
                json.dumps([{"dateTime": day, "value": {"restingHeartRate": 58}}]),
            )
            zf.writestr(
                f"hrv-{day}.json",
                json.dumps([{"hrv": [{"dateTime": day, "value": {"dailyRmssd": 49.5}}]}]),
            )
            zf.writestr(
                f"sleep-{day}.json",
                json.dumps([
                    {
                        "dateOfSleep": day,
                        "startTime": f"{prev_day}T23:00:00.000",
                        "endTime": f"{day}T07:00:00.000",
                        "timeInBed": 480,
                        "efficiency": 90,
                        "minutesAwake": 30,
                        "levels": {
                            "summary": {
                                "deep": {"minutes": 90},
                                "light": {"minutes": 240},
                                "rem": {"minutes": 120},
                                "wake": {"minutes": 30},
                            }
                        },
                    },
                    {
                        "dateOfSleep": day,
                        "startTime": f"{day}T14:00:00.000",
                        "endTime": f"{day}T14:45:00.000",
                        "timeInBed": 45,
                        "efficiency": 85,
                        "minutesAwake": 5,
                        "levels": {
                            "summary": {
                                "deep": {"minutes": 0},
                                "light": {"minutes": 30},
                                "rem": {"minutes": 10},
                                "wake": {"minutes": 5},
                            }
                        },
                    },
                ]),
            )
            zf.writestr(
                f"exercise-{day}.json",
                json.dumps([
                    {
                        "activityName": "Run",
                        "startTime": f"{day}T08:00:00.000",
                        "endTime": f"{day}T08:30:00.000",
                        "activeDuration": 1800000,
                        "distance": 5.0,
                        "distanceUnit": "Kilometer",
                        "calories": 320,
                    }
                ]),
            )

        parsed = fitbit.parse(str(zip_path))
        counts = ingest_fitbit(parsed, db_path)
        assert counts["heart_rate"] == 1
        assert counts["hrv"] == 1
        assert counts["sleep"] == 2
        assert counts["workouts"] == 1

        re_counts = ingest_fitbit(parsed, db_path)
        assert all(v == 0 for v in re_counts.values())

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)
        sleep = dashboard.api_sleep(30)
        assert len(sleep) == 1
        assert sleep[0]["deep"] == 1.5
        assert sleep[0]["light"] == 4.0
        assert sleep[0]["rem"] == 2.0

        summary = dashboard.api_summary()
        assert "fitbit" in summary["sources"]
        assert summary["resting_hr"] == 58
        assert summary["hrv"] == 49.5
        assert summary["sleep_hours"] == 7.5


# ── Dedup Migrations & Dashboard Startup ──────────────────────────────────────

class TestMigrationsAndDashboard:
    def test_legacy_db_dedup_migration_all_tables(self, tmp_path):
        from leo_health.db.schema import SCHEMA, _migrate_dedup, create_schema

        db_path = str(tmp_path / "legacy.db")
        conn = sqlite3.connect(db_path)
        conn.executescript(SCHEMA)
        for _ in range(2):
            conn.execute(
                "INSERT INTO heart_rate (source, metric, value, recorded_at, device) "
                "VALUES ('apple_health', 'heart_rate', 70, '2024-01-15T08:00:00', 'Watch')"
            )
            conn.execute(
                "INSERT INTO hrv (source, metric, value, recorded_at, device) "
                "VALUES ('apple_health', 'hrv_sdnn', 50, '2024-01-15T08:00:00', 'Watch')"
            )
            conn.execute(
                "INSERT INTO sleep (source, stage, start, end, recorded_at, device) "
                "VALUES ('apple_health', 'asleepdeep', '2024-01-15T00:00:00', "
                "'2024-01-15T01:00:00', '2024-01-15T00:00:00', 'Watch')"
            )
            conn.execute(
                "INSERT INTO workouts (source, activity, recorded_at, device) "
                "VALUES ('apple_health', 'running', '2024-01-15T07:00:00', 'Watch')"
            )
            conn.execute(
                "INSERT INTO whoop_recovery (source, recorded_at, recovery_score) "
                "VALUES ('whoop', '2024-01-15T08:00:00', 80)"
            )
            conn.execute(
                "INSERT INTO whoop_strain (source, recorded_at, day_strain) "
                "VALUES ('whoop', '2024-01-15T08:00:00', 12.5)"
            )
            conn.execute(
                "INSERT INTO oura_readiness (source, recorded_at, readiness_score) "
                "VALUES ('oura', '2024-01-15T00:00:00', 85)"
            )
            conn.execute(
                "INSERT INTO workout_routes (workout_start, timestamp, latitude, longitude) "
                "VALUES ('2024-01-15T07:00:00', '2024-01-15T07:00:01Z', 40.7, -74.0)"
            )
        conn.commit()
        conn.close()

        c = create_schema(db_path)
        for table in (
            "heart_rate",
            "hrv",
            "sleep",
            "workouts",
            "whoop_recovery",
            "whoop_strain",
            "oura_readiness",
            "workout_routes",
        ):
            assert c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1

        idx_sql = c.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_sleep_unique'"
        ).fetchone()[0]
        assert "recorded_at" in idx_sql

        # Re-running dedup migration must skip all DELETE statements
        deletes = []

        def authorizer(action, arg1, arg2, db_name, trigger):
            if action == sqlite3.SQLITE_DELETE:
                deletes.append(arg1)
            return sqlite3.SQLITE_OK

        c.set_authorizer(authorizer)
        _migrate_dedup(c)
        assert deletes == []
        c.close()

        # Legacy idx_sleep_unique without recorded_at is upgraded automatically
        legacy_idx_db = str(tmp_path / "legacy_idx.db")
        lc = sqlite3.connect(legacy_idx_db)
        lc.executescript(SCHEMA)
        lc.execute("""
            CREATE UNIQUE INDEX idx_sleep_unique
            ON sleep (source, COALESCE(stage, ''), COALESCE(start, ''), COALESCE(end, ''), COALESCE(device, ''))
        """)
        lc.commit()
        lc.close()

        upgraded = create_schema(legacy_idx_db)
        upgraded_sql = upgraded.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_sleep_unique'"
        ).fetchone()[0]
        assert "recorded_at" in upgraded_sql
        upgraded.close()

    def test_startup_migrate_skips_delete_when_index_exists(self, tmp_path, monkeypatch):
        from leo_health import dashboard
        from leo_health.db.schema import create_schema

        db_path = str(tmp_path / "leo.db")
        conn = create_schema(db_path)
        conn.execute(
            "INSERT INTO sleep (source, stage, recorded_at) VALUES ('whoop', 'asleep', '2024-01-15T00:00:00')"
        )
        conn.commit()
        conn.close()

        deletes = []
        orig_conn = dashboard._conn

        def tracking_conn():
            c = orig_conn()

            def authorizer(action, arg1, arg2, db_name, trigger):
                if action == sqlite3.SQLITE_DELETE:
                    deletes.append(arg1)
                return sqlite3.SQLITE_OK

            c.set_authorizer(authorizer)
            return c

        monkeypatch.setattr(dashboard, "DB_PATH", db_path)
        monkeypatch.setattr(dashboard, "_conn", tracking_conn)

        dashboard._startup_migrate()
        assert deletes == []

    def test_dashboard_fresh_docker_db_initializes_and_serves_empty(self, tmp_path, monkeypatch):
        from leo_health import dashboard

        fresh_db = str(tmp_path / "docker_data" / "leo.db")
        started = {"called": False}

        monkeypatch.setattr(dashboard, "DB_PATH", fresh_db)
        monkeypatch.setattr(dashboard, "HOST", "0.0.0.0")
        monkeypatch.setattr(dashboard, "PORT", 0)
        monkeypatch.setattr(dashboard, "start_server", lambda: started.update(called=True))

        dashboard.main()
        assert os.path.exists(fresh_db)
        assert started["called"] is True

        # Every API endpoint should return cleanly on an empty DB
        summary = dashboard.api_summary()
        assert summary["sources"] == []
        assert summary["sleep_hours"] is None
        assert dashboard.api_sleep(30) == []
        assert dashboard.api_workouts(30) == []
        assert dashboard.api_vo2max(30) == []
        assert dashboard.api_workout_route("2024-01-15T07:00:00-05:00") == []


# ── Watcher Fixes ─────────────────────────────────────────────────────────────

class TestWatcherFixes:
    def test_oura_sleep_and_fitbit_routing_and_processed_log_location(self, tmp_path, monkeypatch):
        from leo_health import watcher

        watch_dir = tmp_path / "imports"
        watch_dir.mkdir()
        data_dir = tmp_path / "docker_data"
        db_path = data_dir / "leo.db"

        monkeypatch.setenv("LEO_DB_PATH", str(db_path))
        monkeypatch.setattr(watcher, "_is_file_ready", lambda p: True)

        oura_sleep = watch_dir / "oura_sleep.csv"
        oura_sleep.write_text(
            "date,bedtime_start,bedtime_end,time_in_bed,deep_sleep_duration,efficiency\n"
            "2024-01-15,2024-01-14T23:00:00,2024-01-15T07:00:00,28800,5400,90\n"
        )
        generic_oura_sleep = watch_dir / "sleep.csv"
        generic_oura_sleep.write_text(
            "date,bedtime_start,deep_sleep_duration\n"
            "2024-01-16,2024-01-15T23:00:00,5400\n"
        )
        whoop_sleep = watch_dir / "whoop_sleep.csv"
        whoop_sleep.write_text(
            "Cycle start time,Sleep Performance %,Time in Bed (hours)\n"
            "2024-01-15 00:00:00,88,7.5\n"
        )
        fitbit_zip = watch_dir / "fitbit_export.zip"
        with zipfile.ZipFile(str(fitbit_zip), "w") as zf:
            zf.writestr(
                "activities-heart-2024-01-15.json",
                json.dumps([{"dateTime": "2024-01-15", "value": {"restingHeartRate": 60}}]),
            )

        assert watcher._is_oura_export(oura_sleep) is True
        assert watcher._is_whoop_export(oura_sleep) is False
        assert watcher._is_oura_export(generic_oura_sleep) is True
        assert watcher._is_whoop_export(generic_oura_sleep) is False
        assert watcher._is_whoop_export(whoop_sleep) is True
        assert watcher._is_oura_export(whoop_sleep) is False
        assert watcher._is_fitbit_export(fitbit_zip) is True
        assert watcher._is_apple_health_export(fitbit_zip) is False

        processed: set[str] = set()
        watcher.scan_once(watch_dir, processed, stat_cache={})

        # processed.txt must live next to LEO_DB_PATH
        processed_log = data_dir / "processed.txt"
        assert processed_log.exists()
        assert len(processed_log.read_text().splitlines()) == 4

        # Verify each file landed under the right source
        conn = sqlite3.connect(str(db_path))
        sources = {
            r[0] for r in conn.execute("SELECT DISTINCT source FROM sleep").fetchall()
        }
        assert sources == {"oura", "whoop"}
        fb_hr = conn.execute(
            "SELECT COUNT(*) FROM heart_rate WHERE source='fitbit'"
        ).fetchone()[0]
        assert fb_hr == 1
        conn.close()

    def test_unchanged_zip_not_rehashed_on_repeated_scans(self, tmp_path, monkeypatch):
        from leo_health import watcher

        watch_dir = tmp_path / "imports"
        watch_dir.mkdir()
        db_path = tmp_path / "data" / "leo.db"

        monkeypatch.setenv("LEO_DB_PATH", str(db_path))
        monkeypatch.setattr(watcher, "_is_file_ready", lambda p: True)

        xml1 = """<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
  <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min" value="70"
          startDate="2024-01-15 08:00:00 -0500" endDate="2024-01-15 08:00:00 -0500" sourceName="Watch"/>
</HealthData>"""
        export_zip = watch_dir / "export.zip"
        _make_apple_zip(export_zip, xml1)

        hash_calls = []
        orig_hash = watcher._file_hash

        def counting_hash(path: str) -> str:
            hash_calls.append(path)
            return orig_hash(path)

        monkeypatch.setattr(watcher, "_file_hash", counting_hash)

        processed: set[str] = set()
        stat_cache: dict[str, tuple[int, int, str]] = {}

        watcher.scan_once(watch_dir, processed, stat_cache=stat_cache)
        watcher.scan_once(watch_dir, processed, stat_cache=stat_cache)
        watcher.scan_once(watch_dir, processed, stat_cache=stat_cache)
        assert len(hash_calls) == 1

        # Updating the zip must trigger a re-hash and ingest
        xml2 = xml1.replace('value="70"', 'value="75"').replace("08:00:00", "09:00:00")
        _make_apple_zip(export_zip, xml2)
        st = export_zip.stat()
        os.utime(export_zip, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

        watcher.scan_once(watch_dir, processed, stat_cache=stat_cache)
        assert len(hash_calls) == 2


# ── LEO_DB_PATH in status.py and import_data.py ───────────────────────────────

class TestCliDbPathEnv:
    def test_status_respects_leo_db_path(self, tmp_path, monkeypatch, capsys):
        from leo_health import status
        from leo_health.db.ingest import ingest_apple_health

        db_path = str(tmp_path / "custom" / "leo.db")
        ingest_apple_health(
            {
                "heart_rate": [
                    {
                        "source": "apple_health",
                        "metric": "heart_rate",
                        "value": 68.0,
                        "unit": "count/min",
                        "recorded_at": "2024-01-15T08:00:00",
                        "device": "Apple Watch",
                    }
                ]
            },
            db_path,
        )

        monkeypatch.setenv("LEO_DB_PATH", db_path)
        status.main()
        out = capsys.readouterr().out
        assert db_path in out
        assert "No database found" not in out
        assert "68 BPM" in out

    def test_import_data_respects_leo_db_path(self, tmp_path):
        db_path = str(tmp_path / "custom" / "leo.db")
        oura_csv = tmp_path / "oura_readiness.csv"
        oura_csv.write_text(
            "date,readiness_score,resting_heart_rate,hrv_balance,temperature_deviation\n"
            "2024-01-15,82,52,48.5,0.0\n"
        )

        repo_root = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ)
        env["LEO_DB_PATH"] = db_path
        env["PYTHONPATH"] = repo_root

        res = subprocess.run(
            [sys.executable, str(Path(repo_root) / "import_data.py"), "--oura", str(oura_csv)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert db_path in res.stdout
        assert os.path.exists(db_path)

        status_res = subprocess.run(
            [sys.executable, str(Path(repo_root) / "import_data.py"), "--status"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert db_path in status_res.stdout
        assert "oura_readiness" in status_res.stdout
