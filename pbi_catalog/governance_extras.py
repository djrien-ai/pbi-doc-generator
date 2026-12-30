"""
Refresh Reliability, Schedule Summary & Upstream Dataflow Clash Analytics.

Contracts:
- Computes failure rate %, median duration, and p95 duration (ONLY when >= 10 completed runs exist).
- Text-only upstream Dataflow schedule/timing clash finding ONLY when both timestamps/schedules are known.
- Masks any secrets in `serviceExceptionJson` error excerpts.
- Handles HTTP 403 role-restricted datasets cleanly ("Not available with your role").
"""

from __future__ import annotations

import json
import math
import statistics
from datetime import datetime, timezone
from typing import Any

from .security import mask_secrets


def _parse_iso_dt(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def extract_refresh_error_summary(raw_exc: Any) -> str:
    """Safely extract and secret-mask a short human-readable message from Power BI `serviceExceptionJson`."""
    if not raw_exc:
        return ""
    text = ""
    if isinstance(raw_exc, dict):
        text = str(raw_exc.get("errorDescription") or raw_exc.get("message") or raw_exc.get("errorCode") or "")
    else:
        s = str(raw_exc).strip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    text = str(parsed.get("errorDescription") or parsed.get("message") or parsed.get("errorCode") or s)
                else:
                    text = s
            except ValueError:
                text = s
        else:
            text = s
    text = " ".join(text.split())
    return mask_secrets(text[:280])


def normalize_refresh_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Power BI `/refreshes` entry into a compact, secret-masked record."""
    start_s = str(raw.get("startTime") or raw.get("start_time") or "").strip()
    end_s = str(raw.get("endTime") or raw.get("end_time") or "").strip()
    dur_sec: float | None = None
    st_dt = _parse_iso_dt(start_s)
    en_dt = _parse_iso_dt(end_s)
    if st_dt and en_dt:
        diff = (en_dt - st_dt).total_seconds()
        if diff >= 0:
            dur_sec = round(diff, 1)
    elif raw.get("duration_sec") is not None:
        try:
            dur_sec = round(float(raw["duration_sec"]), 1)
        except (TypeError, ValueError):
            dur_sec = None

    return {
        "request_id": str(raw.get("requestId") or raw.get("request_id") or ""),
        "status": str(raw.get("status") or "Unknown"),
        "refresh_type": str(raw.get("refreshType") or raw.get("refresh_type") or ""),
        "start_time": start_s,
        "end_time": end_s,
        "duration_sec": dur_sec,
        "error_summary": extract_refresh_error_summary(raw.get("serviceExceptionJson") or raw.get("error_summary")),
    }


def _hhmm_to_minutes(t_str: str) -> int | None:
    s = str(t_str or "").strip()
    if ":" not in s:
        return None
    parts = s.split(":")
    try:
        h = int(parts[0])
        m = int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except (TypeError, ValueError):
        return None
    return None


def format_duration_short(sec: float | None) -> str:
    if sec is None:
        return "-"
    s = int(round(sec))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m {rem:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def summarize_refresh_schedule(sched: dict[str, Any] | None) -> str:
    if not isinstance(sched, dict) or not sched:
        return ""
    if sched.get("access_status") == "role_restricted":
        return "Not available with your role"
    if sched.get("enabled") is False:
        return "Disabled"
    times = [str(t) for t in (sched.get("times") or []) if t]
    days = [str(d) for d in (sched.get("days") or []) if d]
    tz = str(sched.get("localTimeZoneId") or sched.get("time_zone") or "").strip()
    if not times:
        return "Enabled (no slots)" if sched.get("enabled") else ""
    day_lbl = "Daily" if (not days or len(days) == 7) else ", ".join(d[:3] for d in days[:4]) + ("..." if len(days) > 4 else "")
    time_lbl = ", ".join(times[:3]) + (f" (+{len(times) - 3})" if len(times) > 3 else "")
    tz_lbl = f" ({tz})" if tz else ""
    return f"{day_lbl} {time_lbl}{tz_lbl}"


def analyze_refresh_telemetry(
    refresh_history: list[dict[str, Any]] | None,
    refresh_schedule: dict[str, Any] | None = None,
    refresh_access: str = "",
    upstream_dataflows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute refresh SLA summary, failure rate, median/p95 duration, and text-only Dataflow timing clash findings."""
    runs = [normalize_refresh_entry(r) for r in (refresh_history or []) if isinstance(r, dict)]
    if refresh_access == "role_restricted":
        return {
            "access_status": "role_restricted",
            "status_label": "Not available with your role",
            "runs_count": 0,
            "completed_count": 0,
            "failed_count": 0,
            "failure_rate_pct": None,
            "median_duration_sec": None,
            "p95_duration_sec": None,
            "last_status": "Not available with your role",
            "last_error": "",
            "schedule_summary": summarize_refresh_schedule(refresh_schedule),
            "schedule": refresh_schedule or {},
            "history": [],
            "dataflow_clash_warnings": [],
        }

    completed_durs: list[float] = []
    failed_count = 0
    completed_count = 0
    last_error = ""
    consecutive_failures = 0
    still_failing = True

    for run in runs:
        st_low = run["status"].lower()
        if st_low == "completed":
            completed_count += 1
            still_failing = False
            if run["duration_sec"] is not None:
                completed_durs.append(float(run["duration_sec"]))
        elif st_low == "failed":
            failed_count += 1
            if not last_error and run.get("error_summary"):
                last_error = run["error_summary"]
            if still_failing:
                consecutive_failures += 1
        else:
            still_failing = False

    finished = completed_count + failed_count
    failure_rate = round((failed_count / finished) * 100.0, 1) if finished > 0 else None
    median_dur = round(statistics.median(completed_durs), 1) if completed_durs else None

    # Show p95 ONLY with 10 or more completed runs
    p95_dur: float | None = None
    if len(completed_durs) >= 10:
        sorted_durs = sorted(completed_durs)
        idx = min(len(sorted_durs) - 1, max(0, math.ceil(0.95 * len(sorted_durs)) - 1))
        p95_dur = round(sorted_durs[idx], 1)

    # Text-only Dataflow clash check: ONLY when both model run/schedule timestamp and upstream Dataflow finish timestamp are known
    clash_warnings: list[str] = []
    latest_model_start = _parse_iso_dt(runs[0]["start_time"]) if runs else None
    latest_model_end = _parse_iso_dt(runs[0]["end_time"]) if runs else None
    if latest_model_start and upstream_dataflows:
        for df in upstream_dataflows:
            if not isinstance(df, dict):
                continue
            df_name = str(df.get("name") or df.get("id") or "Dataflow")
            df_txs = df.get("transactions") or []
            if not df_txs or not isinstance(df_txs[0], dict):
                continue
            df_start = _parse_iso_dt(df_txs[0].get("startTime") or df_txs[0].get("start_time"))
            df_end = _parse_iso_dt(df_txs[0].get("endTime") or df_txs[0].get("end_time"))
            if not (df_start and df_end):
                continue
            # Overlap: model started while upstream Dataflow was still running (df_start <= model_start < df_end)
            if df_start <= latest_model_start < df_end:
                overlap_min = max(1, int(round((df_end - latest_model_start).total_seconds() / 60.0)))
                clash_warnings.append(
                    f"Refresh overlap with upstream Dataflow '{df_name}': model started at "
                    f"{latest_model_start.strftime('%H:%M UTC')}, ~{overlap_min} min before Dataflow finished "
                    f"({df_end.strftime('%H:%M UTC')}). Move the model schedule later or orchestrate sequentially."
                )
            elif latest_model_end and latest_model_end < df_end and (df_end - latest_model_end).total_seconds() <= 3600:
                clash_warnings.append(
                    f"Timing mismatch with upstream Dataflow '{df_name}': model finished at "
                    f"{latest_model_end.strftime('%H:%M UTC')} before Dataflow completed at "
                    f"{df_end.strftime('%H:%M UTC')} (model likely read previous cycle's data)."
                )

    return {
        "access_status": "ok" if runs else ("scheduled_only" if refresh_schedule else "none"),
        "runs_count": len(runs),
        "completed_count": completed_count,
        "failed_count": failed_count,
        "consecutive_failures": consecutive_failures,
        "failure_rate_pct": failure_rate,
        "median_duration_sec": median_dur,
        "p95_duration_sec": p95_dur,
        "last_status": runs[0]["status"] if runs else "",
        "last_start_time": runs[0]["start_time"] if runs else "",
        "last_end_time": runs[0]["end_time"] if runs else "",
        "last_duration_sec": runs[0]["duration_sec"] if runs else None,
        "last_refresh_type": runs[0]["refresh_type"] if runs else "",
        "last_error": last_error,
        "schedule_summary": summarize_refresh_schedule(refresh_schedule),
        "schedule": refresh_schedule or {},
        "history": runs[:20],
        "dataflow_clash_warnings": clash_warnings,
    }
