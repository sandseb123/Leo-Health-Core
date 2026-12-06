"""
Leo Core — Apple Health Parser
Parses export.zip from Apple Health into normalized dicts.
ZERO network imports. Stdlib only.
"""

import re
import xml.etree.ElementTree as ET
import xml.sax
import xml.sax.handler
import zipfile
from datetime import datetime
from typing import Generator, Optional

# ── Helpers ──────────────────────────────────────────────────────────────────

def _iso(date_str: str) -> str:
    """Normalize Apple Health date strings to ISO8601."""
    if not date_str:
        return ""
    # Apple uses: "2024-01-15 08:23:44 -0500"
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt).isoformat()
        except ValueError:
            continue
    return date_str.strip()


def _float(val: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    s = val.strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _to_minutes(val: float, unit: str) -> float:
    u = (unit or "min").strip().lower()
    if u in ("min", "minute", "minutes"):
        return val
    if u in ("s", "sec", "second", "seconds"):
        return val / 60.0
    if u in ("hr", "h", "hour", "hours"):
        return val * 60.0
    if u == "ms":
        return val / 60000.0
    return val


def _to_km(val: float, unit: str) -> float:
    u = (unit or "km").strip().lower()
    if u in ("km", "kilometer", "kilometers"):
        return val
    if u in ("mi", "mile", "miles"):
        return val * 1.60934
    if u in ("m", "meter", "meters"):
        return val / 1000.0
    if u in ("yd", "yard", "yards"):
        return val * 0.0009144
    if u in ("ft", "foot", "feet"):
        return val * 0.0003048
    if u == "cm":
        return val / 100000.0
    return val


def _to_kcal(val: float, unit: str) -> float:
    raw = (unit or "kcal").strip()
    if raw == "Cal":
        return val
    u = raw.lower()
    if u in ("kcal", "kilocalorie", "kilocalories"):
        return val
    if u == "kj":
        return val / 4.184
    if u == "j":
        return val / 4184.0
    if u == "cal":
        return val / 1000.0
    return val


# ── SAX Handler ───────────────────────────────────────────────────────────────

class _HealthHandler(xml.sax.handler.ContentHandler):
    """
    Streaming SAX parser — memory efficient for 4GB+ XML files.
    Emits normalized dicts for each supported record type.
    """

    # Apple Health type identifiers → our internal metric names
    HEART_RATE_TYPES = {
        "HKQuantityTypeIdentifierHeartRate": "heart_rate",
        "HKQuantityTypeIdentifierRestingHeartRate": "resting_heart_rate",
        "HKQuantityTypeIdentifierWalkingHeartRateAverage": "walking_heart_rate_avg",
    }
    HRV_TYPES = {
        "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": "hrv_sdnn",
    }
    # Stored in heart_rate table as distinct metrics
    VITAL_TYPES = {
        "HKQuantityTypeIdentifierOxygenSaturation": "blood_oxygen_spo2",
        "HKQuantityTypeIdentifierRespiratoryRate":  "respiratory_rate",
        "HKQuantityTypeIdentifierVO2Max":           "vo2_max",
    }
    SLEEP_VALUES = {
        "HKCategoryValueSleepAnalysisAsleep": "asleep",
        "HKCategoryValueSleepAnalysisInBed": "in_bed",
        "HKCategoryValueSleepAnalysisAwake": "awake",
        "HKCategoryValueSleepAnalysisREM": "rem",
        "HKCategoryValueSleepAnalysisDeepSleep": "deep",
        "HKCategoryValueSleepAnalysisCoreSleep": "core",
    }
    WORKOUT_TYPES = {
        "HKWorkoutActivityTypeRunning": "running",
        "HKWorkoutActivityTypeCycling": "cycling",
        "HKWorkoutActivityTypeWalking": "walking",
        "HKWorkoutActivityTypeSwimming": "swimming",
        "HKWorkoutActivityTypeHIIT": "hiit",
        "HKWorkoutActivityTypeStrengthTraining": "strength_training",
        "HKWorkoutActivityTypeYoga": "yoga",
        "HKWorkoutActivityTypeFunctionalStrengthTraining": "functional_strength",
    }

    def __init__(self) -> None:
        super().__init__()
        self.heart_rate: list[dict] = []
        self.hrv: list[dict] = []
        self.sleep: list[dict] = []
        self.workouts: list[dict] = []
        self._current_workout: Optional[dict] = None
        self._workout_activity_depth: int = 0
        self._current_workout_basal_cal: Optional[float] = None
        self._current_workout_has_total_cal: bool = False

    def startElement(self, name: str, attrs):
        if name == "Record":
            self._handle_record(attrs)
        elif name == "Workout":
            self._handle_workout_start(attrs)
        elif name == "WorkoutActivity" and self._current_workout is not None:
            self._workout_activity_depth += 1
        elif (
            name == "WorkoutStatistics"
            and self._current_workout is not None
            and self._workout_activity_depth == 0
        ):
            self._handle_workout_statistics(attrs)

    def endElement(self, name: str):
        if name == "WorkoutActivity" and self._workout_activity_depth > 0:
            self._workout_activity_depth -= 1
        elif name == "Workout" and self._current_workout is not None:
            w = self._current_workout
            if not self._current_workout_has_total_cal:
                if w["active_calories"] is not None:
                    w["calories"] = round(
                        w["active_calories"] + (self._current_workout_basal_cal or 0.0),
                        1,
                    )
                elif self._current_workout_basal_cal is not None:
                    w["calories"] = round(self._current_workout_basal_cal, 1)
            self.workouts.append(w)
            self._current_workout = None
            self._workout_activity_depth = 0
            self._current_workout_basal_cal = None
            self._current_workout_has_total_cal = False

    def _handle_record(self, attrs):
        rtype = attrs.get("type", "")

        # Heart rate
        if rtype in self.HEART_RATE_TYPES:
            val = _float(attrs.get("value"))
            if val is not None:
                self.heart_rate.append({
                    "source": "apple_health",
                    "metric": self.HEART_RATE_TYPES[rtype],
                    "value": val,
                    "unit": attrs.get("unit", "count/min"),
                    "recorded_at": _iso(attrs.get("startDate", "")),
                    "device": attrs.get("sourceName", ""),
                })

        # HRV
        elif rtype in self.HRV_TYPES:
            val = _float(attrs.get("value"))
            if val is not None:
                self.hrv.append({
                    "source": "apple_health",
                    "metric": self.HRV_TYPES[rtype],
                    "value": val,
                    "unit": attrs.get("unit", "ms"),
                    "recorded_at": _iso(attrs.get("startDate", "")),
                    "device": attrs.get("sourceName", ""),
                })

        # Blood oxygen, respiration rate, VO2 max (stored in heart_rate table)
        elif rtype in self.VITAL_TYPES:
            raw = _float(attrs.get("value"))
            if raw is None:
                return
            metric = self.VITAL_TYPES[rtype]
            # Apple exports SpO2 as a fraction (0.0–1.0) with unit "%"; convert to pct
            if metric == "blood_oxygen_spo2" and raw <= 1.0:
                raw = round(raw * 100, 2)
            self.heart_rate.append({
                "source": "apple_health",
                "metric": metric,
                "value": raw,
                "unit": attrs.get("unit", ""),
                "recorded_at": _iso(attrs.get("startDate", "")),
                "device": attrs.get("sourceName", ""),
            })

        # Sleep
        elif rtype == "HKCategoryTypeIdentifierSleepAnalysis":
            stage_raw = attrs.get("value", "")
            stage = self.SLEEP_VALUES.get(stage_raw, stage_raw.replace("HKCategoryValueSleepAnalysis", "").lower())
            self.sleep.append({
                "source": "apple_health",
                "stage": stage,
                "start": _iso(attrs.get("startDate", "")),
                "end": _iso(attrs.get("endDate", "")),
                "recorded_at": _iso(attrs.get("startDate", "")),
                "device": attrs.get("sourceName", ""),
            })

    def _handle_workout_start(self, attrs):
        activity_raw = attrs.get("workoutActivityType", "")
        activity = self.WORKOUT_TYPES.get(
            activity_raw, activity_raw.replace("HKWorkoutActivityType", "").lower()
        )
        duration_raw = _float(attrs.get("duration"))
        distance_raw = _float(attrs.get("totalDistance"))
        energy_raw = _float(attrs.get("totalEnergyBurned"))

        duration_min = (
            round(_to_minutes(duration_raw, attrs.get("durationUnit", "min")), 2)
            if duration_raw is not None else None
        )
        distance_km = (
            round(_to_km(distance_raw, attrs.get("totalDistanceUnit", "km")), 3)
            if distance_raw is not None else None
        )
        calories = (
            round(_to_kcal(energy_raw, attrs.get("totalEnergyBurnedUnit", "kcal")), 1)
            if energy_raw is not None else None
        )

        self._current_workout_basal_cal = None
        self._current_workout_has_total_cal = calories is not None and calories > 0
        self._workout_activity_depth = 0
        self._current_workout = {
            "source": "apple_health",
            "activity": activity,
            "duration_minutes": duration_min,
            "distance_km": distance_km,
            "calories": calories,
            "recorded_at": _iso(attrs.get("startDate", "")),
            "end": _iso(attrs.get("endDate", "")),
            "device": attrs.get("sourceName", ""),
            "active_calories": None,
            "avg_cadence": None,
            "avg_hr": None,
            "max_hr": None,
        }

    def _handle_workout_statistics(self, attrs):
        w = self._current_workout
        if w is None:
            return
        stype = attrs.get("type", "")
        unit = attrs.get("unit", "")

        if stype == "HKQuantityTypeIdentifierActiveEnergyBurned":
            val = _float(attrs.get("sum"))
            if val is not None:
                w["active_calories"] = round(_to_kcal(val, unit or "kcal"), 1)
        elif stype == "HKQuantityTypeIdentifierBasalEnergyBurned":
            val = _float(attrs.get("sum"))
            if val is not None:
                self._current_workout_basal_cal = _to_kcal(val, unit or "kcal")
        elif stype.startswith("HKQuantityTypeIdentifierDistance"):
            val = _float(attrs.get("sum"))
            if val is not None and not w["distance_km"]:
                w["distance_km"] = round(_to_km(val, unit or "km"), 3)
        elif stype == "HKQuantityTypeIdentifierHeartRate":
            avg = _float(attrs.get("average"))
            mx = _float(attrs.get("maximum"))
            if avg is not None:
                w["avg_hr"] = round(avg, 1)
            if mx is not None:
                w["max_hr"] = round(mx, 1)
        elif stype == "HKQuantityTypeIdentifierStepCount":
            steps = _float(attrs.get("sum"))
            dur = w.get("duration_minutes")
            if steps is not None and dur and dur > 0 and w["avg_cadence"] is None:
                w["avg_cadence"] = round(steps / dur, 1)


# ── GPX route parser ──────────────────────────────────────────────────────────

_GPX_NS = {"gpx": "http://www.topografix.com/GPX/1/1"}


def _parse_gpx(content: bytes, workout_start: str) -> list[dict]:
    """Parse a single GPX file and return a list of route point dicts."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return []

    points = []
    for trkpt in root.findall(".//gpx:trkpt", _GPX_NS):
        try:
            lat = float(trkpt.get("lat", 0))
            lon = float(trkpt.get("lon", 0))
        except (TypeError, ValueError):
            continue
        ele_el  = trkpt.find("gpx:ele",  _GPX_NS)
        time_el = trkpt.find("gpx:time", _GPX_NS)
        ts = time_el.text.strip() if (time_el is not None and time_el.text) else workout_start
        alt = _float(ele_el.text) if ele_el is not None else None
        points.append({
            "workout_start": workout_start,
            "timestamp":     ts,
            "latitude":      lat,
            "longitude":     lon,
            "altitude_m":    alt,
        })
    return points


def _gpx_workout_start(gpx_path: str) -> str:
    """
    Extract a workout start timestamp from a GPX filename.
    Apple Health names them:  route_2024-01-15_14-30-45.gpx
    Falls back to empty string if the pattern doesn't match.
    """
    m = re.search(r"route_(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})", gpx_path)
    if m:
        return f"{m.group(1)}T{m.group(2).replace('-', ':')}"
    return ""


# ── Public API ────────────────────────────────────────────────────────────────

def parse(zip_path: str) -> dict:
    """
    Parse an Apple Health export.zip and return normalized data.

    Args:
        zip_path: Path to Apple Health export.zip

    Returns:
        Dict with keys: heart_rate, hrv, sleep, workouts
        Each is a list of normalized dicts ready for DB ingest.

    Example:
        >>> data = parse("~/Downloads/export.zip")
        >>> print(f"Parsed {len(data['heart_rate'])} heart rate records")
    """
    handler = _HealthHandler()

    routes = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        # Apple Health zip contains apple_health_export/export.xml
        xml_candidates = [n for n in zf.namelist() if n.endswith("export.xml")]
        if not xml_candidates:
            raise FileNotFoundError("No export.xml found in zip. Is this an Apple Health export?")

        xml_path = xml_candidates[0]
        with zf.open(xml_path) as xml_file:
            xml.sax.parse(xml_file, handler)

        # Parse GPS workout routes (workout-routes/*.gpx inside the ZIP)
        gpx_files = [n for n in zf.namelist() if n.endswith(".gpx")]
        for gpx_path in gpx_files:
            workout_start = _gpx_workout_start(gpx_path)
            with zf.open(gpx_path) as gpx_file:
                data = gpx_file.read()
                if data:
                    routes.extend(_parse_gpx(data, workout_start))

    return {
        "heart_rate": handler.heart_rate,
        "hrv": handler.hrv,
        "sleep": handler.sleep,
        "workouts": handler.workouts,
        "routes": routes,
    }


def parse_stream(zip_path: str) -> Generator[tuple[str, dict], None, None]:
    """
    Streaming variant — yields (table_name, record) tuples.
    Use for very large exports where you want to ingest as you parse.
    """
    handler = _HealthHandler()

    with zipfile.ZipFile(zip_path, "r") as zf:
        xml_candidates = [n for n in zf.namelist() if n.endswith("export.xml")]
        if not xml_candidates:
            raise FileNotFoundError("No export.xml found in zip.")

        with zf.open(xml_candidates[0]) as xml_file:
            xml.sax.parse(xml_file, handler)

    for record in handler.heart_rate:
        yield ("heart_rate", record)
    for record in handler.hrv:
        yield ("hrv", record)
    for record in handler.sleep:
        yield ("sleep", record)
    for record in handler.workouts:
        yield ("workouts", record)
