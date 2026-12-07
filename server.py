#!/usr/bin/env python3
"""Read-only AI quota aggregator and iPhone 4s (iOS 6.1.3) dashboard server.

Pure Python standard library. Three data-source modes are supported:

* live      - aggregate ``agy usage --json``, ``magpie quota --json`` and
              ``magpie usage --csv today`` (60 s cache).
* json-file - serve a JSON document produced by another tool.
* demo      - serve realistic built-in sample data, no external CLI needed.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import io
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import zlib

APP_VERSION = "1.0.0"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


DEFAULT_PORT = _env_int("QUOTA_MONITOR_PORT", 18490)
CACHE_TTL_SECONDS = 60.0
FORCE_COOLDOWN_SECONDS = 15.0
CLI_TIMEOUT_SECONDS = 15.0

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML_PATH = os.path.join(BASE_DIR, "index.html")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

_USAGE_SUMMARY_RE = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?[KMBTkmbt]?)\s+tokens\s+today\s+·\s+(\d+)\s+calls\s+·\s+≈?(\$[0-9]+(?:\.[0-9]+)?)",
    re.MULTILINE,
)


class DataSource:
    """Resolved runtime data source configuration."""

    mode: str = "live"
    agy_bin: str | None = None
    magpie_bin: str | None = None
    json_file: str | None = None
    fallback: bool = False
    fallback_reason: str | None = None
    warnings: list[str] | None = None


_DATA_SOURCE = DataSource()


def _say(message: str) -> None:
    print(message, flush=True)


def _expand_path(value: str) -> str:
    return os.path.expanduser(os.path.expandvars(value.strip().strip('"').strip("'")))


def _default_candidates(kind: str) -> list[str]:
    if kind == "agy":
        return [
            r"%LOCALAPPDATA%\agy\bin\agy.exe",
            r"%LOCALAPPDATA%\Programs\agy\agy.exe",
            r"%LOCALAPPDATA%\Programs\agy\bin\agy.exe",
            r"%PROGRAMFILES%\agy\agy.exe",
            r"%PROGRAMFILES%\agy\bin\agy.exe",
            "~/.local/bin/agy",
            "~/.local/share/agy/bin/agy",
            "/usr/local/bin/agy",
            "/opt/homebrew/bin/agy",
        ]
    return [
        r"%LOCALAPPDATA%\Programs\magpie\magpie.com",
        r"%LOCALAPPDATA%\Programs\magpie\magpie.exe",
        r"%LOCALAPPDATA%\magpie\magpie.com",
        r"%LOCALAPPDATA%\magpie\bin\magpie.com",
        r"%PROGRAMFILES%\Magpie\magpie.com",
        r"%PROGRAMFILES%\magpie\magpie.com",
        "~/.local/bin/magpie",
        "/usr/local/bin/magpie",
        "/opt/homebrew/bin/magpie",
    ]


def _resolve_executable(
    explicit: str | None,
    env_name: str,
    program: str,
    kind: str,
) -> tuple[str | None, str | None]:
    """Resolve a CLI in explicit/env -> PATH -> common install-path order."""
    raw = (explicit or os.environ.get(env_name) or "").strip()
    warning = None
    if raw:
        candidate = _expand_path(raw)
        if candidate and os.path.isfile(candidate):
            return candidate, None
        found = shutil.which(candidate) if candidate else None
        if found:
            return found, None
        warning = (
            "The configured %s executable was not found; falling back to PATH "
            "and default install locations." % kind
        )

    found = shutil.which(program)
    if found:
        return found, warning

    for raw_candidate in _default_candidates(kind):
        candidate = _expand_path(raw_candidate)
        if candidate and os.path.isfile(candidate):
            return candidate, warning
    return None, warning


def _configure_data_source(args: argparse.Namespace) -> DataSource:
    ds = DataSource()
    ds.warnings = []

    if args.demo:
        ds.mode = "demo"
        _DATA_SOURCE.__dict__.update(ds.__dict__)
        return ds

    if args.json_file:
        ds.mode = "json-file"
        ds.json_file = os.path.abspath(_expand_path(args.json_file))
        _DATA_SOURCE.__dict__.update(ds.__dict__)
        return ds

    ds.agy_bin, warning = _resolve_executable(
        args.agy_bin, "QUOTA_MONITOR_AGY_BIN", "agy", "agy"
    )
    if warning:
        ds.warnings.append(warning)
    ds.magpie_bin, warning = _resolve_executable(
        args.magpie_bin, "QUOTA_MONITOR_MAGPIE_BIN", "magpie", "magpie"
    )
    if warning:
        ds.warnings.append(warning)

    if ds.agy_bin or ds.magpie_bin:
        ds.mode = "live"
    else:
        ds.mode = "demo"
        ds.fallback = True
        ds.fallback_reason = "agy_and_magpie_not_found"

    _DATA_SOURCE.__dict__.update(ds.__dict__)
    return ds


def _run_cli(args: list[str]) -> tuple[bool, str, str]:
    """Run a local CLI command without spawning a console window."""
    executable = args[0]
    if not os.path.exists(executable):
        found = shutil.which(executable)
        if not found:
            return False, "", "executable_not_found"
        args = [found] + args[1:]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CLI_TIMEOUT_SECONDS,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return False, proc.stdout, "exit_%s" % proc.returncode
        return True, proc.stdout, ""
    except subprocess.TimeoutExpired:
        return False, "", "timeout"
    except OSError:
        return False, "", "os_error"


def _fetch_agy() -> dict:
    if not _DATA_SOURCE.agy_bin:
        return {"ok": False, "error": "agy_not_configured", "groups": []}
    ok, stdout, err = _run_cli([_DATA_SOURCE.agy_bin, "usage", "--json"])
    if not ok:
        return {"ok": False, "error": err or "agy_failed", "groups": []}
    try:
        payload = json.loads(stdout)
        groups_raw = payload.get("command", {}).get("data", {}).get("groups", [])
        groups = []
        for grp in groups_raw:
            name = str(grp.get("name", ""))
            buckets = []
            for bucket in grp.get("buckets", []):
                frac = bucket.get("remaining_fraction")
                pct = (
                    round(float(frac) * 100.0, 1)
                    if isinstance(frac, (int, float)) and math.isfinite(float(frac))
                    else None
                )
                buckets.append({
                    "window": str(bucket.get("window", "")),
                    "remaining_pct": pct,
                    "reset_time": str(bucket.get("reset_time", "")),
                })
            groups.append({"name": name, "buckets": buckets})
        return {"ok": True, "error": None, "groups": groups}
    except (ValueError, TypeError, AttributeError):
        return {"ok": False, "error": "parse_error", "groups": []}


def _fetch_magpie_quota() -> dict:
    if not _DATA_SOURCE.magpie_bin:
        return {"ok": False, "error": "magpie_not_configured", "opencode_go": None, "balances": []}
    ok, stdout, err = _run_cli([_DATA_SOURCE.magpie_bin, "quota", "--json"])
    if not ok:
        return {"ok": False, "error": err or "magpie_quota_failed", "opencode_go": None, "balances": []}
    try:
        items = json.loads(stdout)
        if not isinstance(items, list):
            raise ValueError("expected list")
        opencode_go = None
        balances = []
        for item in items:
            provider = str(item.get("provider", ""))
            kind = str(item.get("kind", ""))
            if provider == "opencode-go" or kind == "plan":
                windows = []
                for window in item.get("windows", []):
                    windows.append({
                        "name": str(window.get("name", "")),
                        "remaining": _coerce_num_or_none(window.get("remaining")),
                        "used": _coerce_num_or_none(window.get("used")),
                        "resets_at": str(window.get("resetsAt", "")),
                    })
                opencode_go = {
                    "name": str(item.get("name", "OpenCode Go")),
                    "windows": windows,
                }
            elif kind == "balance":
                balances.append({
                    "provider": provider,
                    "name": str(item.get("name", provider)),
                    "balance": str(item.get("balance", "--")),
                })
        return {"ok": True, "error": None, "opencode_go": opencode_go, "balances": balances}
    except (ValueError, TypeError, AttributeError):
        return {"ok": False, "error": "parse_error", "opencode_go": None, "balances": []}


def _parse_usage_block(text: str) -> dict | None:
    match = _USAGE_SUMMARY_RE.search(text)
    if not match:
        return None
    return {
        "tokens": match.group(1),
        "calls": int(match.group(2)),
        "cost": match.group(3),
    }


def _fmt_cn_tokens(val: int) -> str:
    if val >= 100_000_000:
        return "%.2f亿" % (val / 100_000_000)
    if val >= 10_000:
        return "%.1f万" % (val / 10_000)
    return str(val)


def _to_int(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        return int(float(raw))
    except (ValueError, TypeError):
        return 0


def _to_float(raw: str | None) -> float:
    if not raw:
        return 0.0
    try:
        value = float(raw)
        return value if math.isfinite(value) else 0.0
    except (ValueError, TypeError):
        return 0.0


def _fetch_magpie_usage() -> dict:
    if not _DATA_SOURCE.magpie_bin:
        return {
            "ok": False,
            "error": "magpie_not_configured",
            "summary": None,
            "top_models": [],
            "hourly": [],
        }

    ok, stdout, err = _run_cli([_DATA_SOURCE.magpie_bin, "usage", "--csv", "today"])
    if ok and stdout.strip():
        try:
            reader = csv.DictReader(io.StringIO(stdout))
            total_in = 0
            total_out = 0
            total_cw = 0
            total_cr = 0
            total_cost = 0.0
            calls = 0

            model_stats: dict[str, dict] = {}
            hourly_model_cost: list[dict[str, float]] = [{} for _ in range(24)]
            hourly_total: list[float] = [0.0 for _ in range(24)]

            for row in reader:
                calls += 1
                in_t = _to_int(row.get("input_tokens"))
                out_t = _to_int(row.get("output_tokens"))
                cw_t = _to_int(row.get("cache_write_tokens"))
                cr_t = _to_int(row.get("cache_read_tokens"))
                cost = _to_float(row.get("cost_usd"))

                total_in += in_t
                total_out += out_t
                total_cw += cw_t
                total_cr += cr_t
                total_cost += cost

                model_name = (
                    row.get("model") or row.get("requested_model") or row.get("served_model") or ""
                ).strip()
                if not model_name:
                    model_name = "other"

                model = model_stats.get(model_name)
                if model is None:
                    model = {"model": model_name, "cost": 0.0, "calls": 0, "tokens": 0}
                    model_stats[model_name] = model
                model["cost"] += cost
                model["calls"] += 1
                model["tokens"] += in_t + out_t + cw_t + cr_t

                time_raw = (row.get("time") or "").strip()
                if time_raw:
                    try:
                        dt = datetime.datetime.fromisoformat(time_raw.replace("Z", "+00:00")).astimezone()
                        hour = dt.hour
                        if 0 <= hour < 24:
                            hourly_total[hour] += cost
                            hourly_model_cost[hour][model_name] = (
                                hourly_model_cost[hour].get(model_name, 0.0) + cost
                            )
                    except ValueError:
                        pass

            total_tokens = total_in + total_out + total_cw + total_cr
            denominator = total_in + total_cr + total_cw
            cache_hit_pct = round((total_cr / denominator) * 100.0, 2) if denominator > 0 else 0.0

            ranked = sorted(model_stats.values(), key=lambda item: item["cost"], reverse=True)
            top3 = [item for item in ranked if item["model"] != "other"][:3]
            top3_names = [item["model"] for item in top3]

            top_models = []
            for item in top3:
                pct = round((item["cost"] / total_cost) * 100.0, 1) if total_cost > 0 else 0.0
                top_models.append({
                    "model": item["model"],
                    "cost_usd": round(item["cost"], 2),
                    "cost_str": "$%.2f" % item["cost"],
                    "pct": pct,
                    "calls": item["calls"],
                    "tokens": item["tokens"],
                    "tokens_str": _fmt_cn_tokens(item["tokens"]),
                })

            hourly = []
            for hour in range(24):
                model_map = hourly_model_cost[hour]
                seg0 = round(model_map.get(top3_names[0], 0.0), 4) if len(top3_names) > 0 else 0.0
                seg1 = round(model_map.get(top3_names[1], 0.0), 4) if len(top3_names) > 1 else 0.0
                seg2 = round(model_map.get(top3_names[2], 0.0), 4) if len(top3_names) > 2 else 0.0
                other_cost = max(0.0, round(hourly_total[hour] - (seg0 + seg1 + seg2), 4))
                hourly.append({
                    "hour": hour,
                    "cost": round(hourly_total[hour], 4),
                    "segs": [seg0, seg1, seg2, other_cost],
                })

            return {
                "ok": True,
                "error": None,
                "summary": {
                    "total_tokens": total_tokens,
                    "total_tokens_str": _fmt_cn_tokens(total_tokens),
                    "input_tokens": total_in,
                    "output_tokens": total_out,
                    "cache_read_tokens": total_cr,
                    "calls": calls,
                    "cost_usd": round(total_cost, 2),
                    "cost_str": "$%.2f" % total_cost,
                    "cache_hit_pct": cache_hit_pct,
                },
                "top_models": top_models,
                "hourly": hourly,
            }
        except (csv.Error, ValueError, TypeError):
            pass

    ok_txt, stdout_txt, err_txt = _run_cli([_DATA_SOURCE.magpie_bin, "usage", "today"])
    if not ok_txt:
        return {
            "ok": False,
            "error": err or err_txt or "magpie_usage_failed",
            "summary": None,
            "top_models": [],
            "hourly": [],
        }
    try:
        marker = "not through magpie"
        idx = stdout_txt.find(marker)
        magpie_part = stdout_txt[:idx] if idx >= 0 else stdout_txt
        local_part = stdout_txt[idx:] if idx >= 0 else ""
        magpie_summary = _parse_usage_block(magpie_part)
        local_summary = _parse_usage_block(local_part) if local_part else None
        return {
            "ok": magpie_summary is not None or local_summary is not None,
            "error": None,
            "summary": None,
            "top_models": [],
            "hourly": [],
            "magpie": magpie_summary,
            "local": local_summary,
        }
    except (ValueError, TypeError):
        return {
            "ok": False,
            "error": "parse_error",
            "summary": None,
            "top_models": [],
            "hourly": [],
        }


def _collect_all_sources() -> dict:
    results: dict[str, dict] = {}

    def _run_and_store(key: str, fn) -> None:
        results[key] = fn()

    threads = [
        threading.Thread(target=_run_and_store, args=("agy", _fetch_agy), daemon=True),
        threading.Thread(target=_run_and_store, args=("magpie_quota", _fetch_magpie_quota), daemon=True),
        threading.Thread(target=_run_and_store, args=("magpie_usage", _fetch_magpie_usage), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=CLI_TIMEOUT_SECONDS + 2.0)

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_local = datetime.datetime.now().astimezone()
    return {
        "fetched_at_epoch": int(now_utc.timestamp()),
        "fetched_at_iso": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fetched_at_local": now_local.strftime("%H:%M:%S"),
        "agy": results.get("agy", {"ok": False, "error": "thread_timeout", "groups": []}),
        "magpie": results.get(
            "magpie_quota",
            {"ok": False, "error": "thread_timeout", "opencode_go": None, "balances": []},
        ),
        "usage_today": results.get(
            "magpie_usage",
            {"ok": False, "error": "thread_timeout", "summary": None, "top_models": [], "hourly": []},
        ),
        "demo": False,
        "data_source": "live",
    }


class QuotaCache:
    """Thread-safe 60s cache with 15s force-refresh cooldown."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict | None = None
        self._last_fetch_mono: float = 0.0

    def get(self, force: bool = False) -> dict:
        with self._lock:
            now = time.monotonic()
            age = now - self._last_fetch_mono if self._data is not None else float("inf")
            should_refresh = (
                self._data is None
                or age >= CACHE_TTL_SECONDS
                or (force and age >= FORCE_COOLDOWN_SECONDS)
            )
            if should_refresh:
                self._data = _collect_all_sources()
                self._last_fetch_mono = time.monotonic()
                age = 0.0
                cached = False
                cooldown_active = False
            else:
                cached = True
                cooldown_active = bool(force and age < FORCE_COOLDOWN_SECONDS)

            out = dict(self._data)
            out["cached"] = cached
            out["cache_age_sec"] = round(age, 1)
            out["cooldown_active"] = cooldown_active
            return out


def _iso_utc(value: datetime.datetime) -> str:
    return value.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_after(now: datetime.datetime, seconds: int) -> str:
    return _iso_utc(now + datetime.timedelta(seconds=seconds))


DEMO_TOTAL_TOKENS = 18_734_512
DEMO_INPUT_TOKENS = 2_845_120
DEMO_OUTPUT_TOKENS = 1_236_480
DEMO_CACHE_READ_TOKENS = 14_652_912
DEMO_CALLS = 1_284
DEMO_TOTAL_COST = 47.83
DEMO_MODEL_NAMES = ["gemini-4-neon", "claude-opus-5.5", "gpt-6.1-terra"]
DEMO_HOURLY_WEIGHTS = [
    0.08, 0.05, 0.03, 0.02, 0.02, 0.04,
    0.09, 0.16, 0.28, 0.46, 0.62, 0.55,
    0.40, 0.36, 0.48, 0.67, 0.82, 0.95,
    0.88, 0.74, 0.60, 0.48, 0.34, 0.19,
]


def _build_demo_usage() -> tuple[dict, list[dict], list[dict]]:
    weight_total = sum(DEMO_HOURLY_WEIGHTS)
    hourly_costs = [DEMO_TOTAL_COST * weight / weight_total for weight in DEMO_HOURLY_WEIGHTS]
    rounded_costs = [round(value, 4) for value in hourly_costs]
    rounded_costs[-1] = round(rounded_costs[-1] + (DEMO_TOTAL_COST - sum(rounded_costs)), 4)

    hourly = []
    model_totals = [0.0, 0.0, 0.0, 0.0]
    for hour, cost in enumerate(rounded_costs):
        ratio0 = 0.36 + 0.04 * math.sin((hour + 1) / 24.0 * math.tau)
        ratio1 = 0.27 + 0.03 * math.cos((hour + 3) / 24.0 * math.tau)
        ratio2 = 0.21 + 0.02 * math.sin((hour + 7) / 24.0 * math.tau)
        ratio3 = max(0.05, 1.0 - (ratio0 + ratio1 + ratio2))
        segs = [
            round(cost * ratio0, 4),
            round(cost * ratio1, 4),
            round(cost * ratio2, 4),
            round(cost * ratio3, 4),
        ]
        cost_total = round(sum(segs), 4)
        for i in range(4):
            model_totals[i] += segs[i]
        hourly.append({"hour": hour, "cost": cost_total, "segs": segs})

    actual_cost = round(sum(model_totals), 2)
    top_models = []
    for i, name in enumerate(DEMO_MODEL_NAMES):
        cost = model_totals[i]
        tokens = int(round(DEMO_TOTAL_TOKENS * cost / actual_cost)) if actual_cost > 0 else 0
        top_models.append({
            "model": name,
            "cost_usd": round(cost, 2),
            "cost_str": "$%.2f" % cost,
            "pct": round(cost / actual_cost * 100.0, 1) if actual_cost > 0 else 0.0,
            "calls": int(round(DEMO_CALLS * cost / actual_cost)) if actual_cost > 0 else 0,
            "tokens": tokens,
            "tokens_str": _fmt_cn_tokens(tokens),
        })

    cache_denominator = DEMO_INPUT_TOKENS + DEMO_CACHE_READ_TOKENS
    summary = {
        "total_tokens": DEMO_TOTAL_TOKENS,
        "total_tokens_str": _fmt_cn_tokens(DEMO_TOTAL_TOKENS),
        "input_tokens": DEMO_INPUT_TOKENS,
        "output_tokens": DEMO_OUTPUT_TOKENS,
        "cache_read_tokens": DEMO_CACHE_READ_TOKENS,
        "calls": DEMO_CALLS,
        "cost_usd": actual_cost,
        "cost_str": "$%.2f" % actual_cost,
        "cache_hit_pct": (
            round(DEMO_CACHE_READ_TOKENS / cache_denominator * 100.0, 2)
            if cache_denominator > 0
            else 0.0
        ),
    }
    return summary, top_models, hourly


def build_demo_payload() -> dict:
    """Build a realistic sample payload with the exact live API schema."""
    now = datetime.datetime.now(datetime.timezone.utc)
    now_local = datetime.datetime.now().astimezone()
    summary, top_models, hourly = _build_demo_usage()

    return {
        "fetched_at_epoch": int(now.timestamp()),
        "fetched_at_iso": _iso_utc(now),
        "fetched_at_local": now_local.strftime("%H:%M:%S"),
        "agy": {
            "ok": True,
            "error": None,
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "window": "weekly",
                            "remaining_pct": 62.4,
                            "reset_time": _iso_after(now, 2 * 86400 + 4 * 3600 + 12 * 60),
                        },
                        {
                            "window": "5h",
                            "remaining_pct": 88.0,
                            "reset_time": _iso_after(now, 3 * 3600 + 12 * 60),
                        },
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {
                            "window": "weekly",
                            "remaining_pct": 41.7,
                            "reset_time": _iso_after(now, 5 * 86400 + 8 * 3600),
                        },
                        {
                            "window": "5h",
                            "remaining_pct": 100.0,
                            "reset_time": "1970-01-01T00:00:00Z",
                        },
                    ],
                },
            ],
        },
        "magpie": {
            "ok": True,
            "error": None,
            "opencode_go": {
                "name": "OpenCode Go",
                "windows": [
                    {
                        "name": "5 hours",
                        "remaining": 76,
                        "used": 24,
                        "resets_at": _iso_after(now, 2 * 3600 + 15 * 60),
                    },
                    {
                        "name": "7 days",
                        "remaining": 54,
                        "used": 46,
                        "resets_at": _iso_after(now, 4 * 86400 + 18 * 3600),
                    },
                    {
                        "name": "Month",
                        "remaining": 33,
                        "used": 67,
                        "resets_at": _iso_after(now, 17 * 86400 + 6 * 3600),
                    },
                ],
            },
            "balances": [
                {"provider": "codex-runtoken", "name": "codex-runtoken", "balance": "$42.80"},
                {"provider": "claude-ultra-runtoken", "name": "claude-ultra-runtoken", "balance": "$18.25"},
                {"provider": "deepseek-runtoken", "name": "Deepseek-Runtoken", "balance": "$6.10"},
            ],
        },
        "usage_today": {
            "ok": True,
            "error": None,
            "summary": summary,
            "top_models": top_models,
            "hourly": hourly,
        },
        "cached": False,
        "cache_age_sec": 0.0,
        "cooldown_active": False,
        "demo": True,
        "data_source": "demo",
    }


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _coerce_int(value, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = int(float(value))
        return number
    except (TypeError, ValueError, OverflowError):
        return default


def _coerce_float(value, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _coerce_num_or_none(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _normalize_agy(raw) -> dict:
    data = _as_dict(raw)
    groups = []
    for group in _as_list(data.get("groups")):
        group_data = _as_dict(group)
        buckets = []
        for bucket in _as_list(group_data.get("buckets")):
            bucket_data = _as_dict(bucket)
            buckets.append({
                "window": str(bucket_data.get("window", "") or ""),
                "remaining_pct": _coerce_num_or_none(bucket_data.get("remaining_pct")),
                "reset_time": str(bucket_data.get("reset_time", "") or ""),
            })
        groups.append({
            "name": str(group_data.get("name", "") or ""),
            "buckets": buckets,
        })
    ok = data.get("ok")
    if ok is None:
        ok = bool(groups)
    error = data.get("error")
    return {
        "ok": bool(ok),
        "error": str(error) if error not in (None, "") else None,
        "groups": groups,
    }


def _normalize_magpie(raw) -> dict:
    data = _as_dict(raw)
    opencode_go = None
    opencode_raw = data.get("opencode_go")
    if isinstance(opencode_raw, dict):
        windows = []
        for window in _as_list(opencode_raw.get("windows")):
            window_data = _as_dict(window)
            windows.append({
                "name": str(window_data.get("name", "") or ""),
                "remaining": _coerce_num_or_none(window_data.get("remaining")),
                "used": _coerce_num_or_none(window_data.get("used")),
                "resets_at": str(window_data.get("resets_at", "") or ""),
            })
        opencode_go = {
            "name": str(opencode_raw.get("name", "OpenCode Go") or "OpenCode Go"),
            "windows": windows,
        }

    balances = []
    for balance in _as_list(data.get("balances")):
        balance_data = _as_dict(balance)
        provider = str(balance_data.get("provider", "") or "")
        balances.append({
            "provider": provider,
            "name": str(balance_data.get("name", provider) or provider),
            "balance": str(balance_data.get("balance", "--") or "--"),
        })

    ok = data.get("ok")
    if ok is None:
        ok = bool(opencode_go or balances)
    error = data.get("error")
    return {
        "ok": bool(ok),
        "error": str(error) if error not in (None, "") else None,
        "opencode_go": opencode_go,
        "balances": balances,
    }


def _normalize_summary(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    input_tokens = _coerce_int(raw.get("input_tokens"))
    output_tokens = _coerce_int(raw.get("output_tokens"))
    cache_read_tokens = _coerce_int(raw.get("cache_read_tokens"))
    total_tokens = _coerce_int(raw.get("total_tokens"))
    if total_tokens <= 0:
        total_tokens = input_tokens + output_tokens + cache_read_tokens

    cost_usd = round(_coerce_float(raw.get("cost_usd")), 2)
    cache_hit_pct = _coerce_num_or_none(raw.get("cache_hit_pct"))
    if cache_hit_pct is None:
        denominator = input_tokens + cache_read_tokens
        cache_hit_pct = (
            round(cache_read_tokens / denominator * 100.0, 2)
            if denominator > 0
            else 0.0
        )

    return {
        "total_tokens": total_tokens,
        "total_tokens_str": str(raw.get("total_tokens_str") or _fmt_cn_tokens(total_tokens)),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "calls": _coerce_int(raw.get("calls")),
        "cost_usd": cost_usd,
        "cost_str": str(raw.get("cost_str") or "$%.2f" % cost_usd),
        "cache_hit_pct": cache_hit_pct,
    }


def _normalize_top_models(raw) -> list[dict]:
    models = []
    for item in _as_list(raw)[:3]:
        data = _as_dict(item)
        name = str(data.get("model", "") or "other")
        cost_usd = round(_coerce_float(data.get("cost_usd")), 2)
        tokens = _coerce_int(data.get("tokens"))
        models.append({
            "model": name,
            "cost_usd": cost_usd,
            "cost_str": str(data.get("cost_str") or "$%.2f" % cost_usd),
            "pct": _coerce_num_or_none(data.get("pct")) or 0.0,
            "calls": _coerce_int(data.get("calls")),
            "tokens": tokens,
            "tokens_str": str(data.get("tokens_str") or _fmt_cn_tokens(tokens)),
        })
    return models


def _normalize_hourly(raw) -> list[dict]:
    hourly = [
        {"hour": hour, "cost": 0.0, "segs": [0.0, 0.0, 0.0, 0.0]}
        for hour in range(24)
    ]
    for index, item in enumerate(_as_list(raw)):
        data = _as_dict(item)
        hour = _coerce_int(data.get("hour"), index)
        if hour < 0 or hour > 23:
            continue
        segs_raw = _as_list(data.get("segs"))
        segs = []
        for i in range(4):
            value = _coerce_float(segs_raw[i]) if i < len(segs_raw) else 0.0
            segs.append(round(max(0.0, value), 4))
        cost = _coerce_float(data.get("cost"), sum(segs))
        if cost <= 0 and sum(segs) > 0:
            cost = sum(segs)
        hourly[hour] = {
            "hour": hour,
            "cost": round(max(0.0, cost), 4),
            "segs": segs,
        }
    return hourly


def _normalize_usage_today(raw) -> dict:
    data = _as_dict(raw)
    summary = _normalize_summary(data.get("summary"))
    top_models = _normalize_top_models(data.get("top_models"))
    hourly = _normalize_hourly(data.get("hourly"))

    ok = data.get("ok")
    if ok is None:
        ok = bool(summary or top_models or any(item["cost"] > 0 for item in hourly))
    error = data.get("error")
    out = {
        "ok": bool(ok),
        "error": str(error) if error not in (None, "") else None,
        "summary": summary,
        "top_models": top_models,
        "hourly": hourly,
    }
    for key in ("magpie", "local"):
        if key in data:
            value = data.get(key)
            out[key] = _as_dict(value) if isinstance(value, dict) else None
    return out


def _source_error_payload(code: str) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc)
    now_local = datetime.datetime.now().astimezone()
    return {
        "fetched_at_epoch": int(now.timestamp()),
        "fetched_at_iso": _iso_utc(now),
        "fetched_at_local": now_local.strftime("%H:%M:%S"),
        "agy": {"ok": False, "error": code, "groups": []},
        "magpie": {"ok": False, "error": code, "opencode_go": None, "balances": []},
        "usage_today": {
            "ok": False,
            "error": code,
            "summary": None,
            "top_models": [],
            "hourly": [],
        },
        "cached": False,
        "cache_age_sec": 0.0,
        "cooldown_active": False,
        "demo": False,
        "data_source": "json-file",
        "source_error": code,
    }


def _normalize_external_payload(document: dict) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc)
    now_local = datetime.datetime.now().astimezone()
    fetched_at_epoch = _coerce_int(document.get("fetched_at_epoch"), int(now.timestamp()))
    payload = {
        "fetched_at_epoch": fetched_at_epoch,
        "fetched_at_iso": str(document.get("fetched_at_iso") or _iso_utc(now)),
        "fetched_at_local": str(
            document.get("fetched_at_local") or now_local.strftime("%H:%M:%S")
        ),
        "agy": _normalize_agy(document.get("agy")),
        "magpie": _normalize_magpie(document.get("magpie")),
        "usage_today": _normalize_usage_today(document.get("usage_today")),
        "cached": False,
        "cache_age_sec": 0.0,
        "cooldown_active": False,
        "demo": bool(document.get("demo", False)),
        "data_source": "json-file",
    }
    if document.get("source_error"):
        payload["source_error"] = str(document["source_error"])
    return payload


def _probe_json_file(path: str | None) -> tuple[bool, str | None]:
    if not path:
        return False, "json_file_not_configured"
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            document = json.load(handle)
    except FileNotFoundError:
        return False, "json_file_not_found"
    except json.JSONDecodeError:
        return False, "json_file_invalid_json"
    except UnicodeDecodeError:
        return False, "json_file_encoding_error"
    except OSError:
        return False, "json_file_read_error"
    if not isinstance(document, dict):
        return False, "json_file_not_object"
    return True, None


def load_json_file_payload(path: str | None) -> dict:
    ok, error = _probe_json_file(path)
    if not ok:
        return _source_error_payload(error or "json_file_error")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            document = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return _source_error_payload("json_file_read_error")
    return _normalize_external_payload(document)


def _lan_ipv4_addresses() -> list[str]:
    addresses: list[str] = []

    def _add(address: str) -> None:
        if not address:
            return
        if address.startswith("127.") or address.startswith("169.254.") or address == "0.0.0.0":
            return
        if address not in addresses:
            addresses.append(address)

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.settimeout(0.5)
        probe.connect(("8.8.8.8", 80))
        _add(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _add(info[4][0])
    except OSError:
        pass
    return addresses


def _health_payload() -> dict:
    ds = _DATA_SOURCE
    payload = {
        "status": "ok",
        "version": APP_VERSION,
        "mode": ds.mode,
        "demo": ds.mode == "demo",
    }
    if ds.mode == "json-file":
        ok, error = _probe_json_file(ds.json_file)
        payload["source_ok"] = ok
        if error:
            payload["error"] = error
    elif ds.mode == "demo":
        payload["source_ok"] = True
        payload["fallback"] = bool(ds.fallback)
        if ds.fallback_reason:
            payload["reason"] = ds.fallback_reason
    else:
        payload["source_ok"] = bool(ds.agy_bin or ds.magpie_bin)
        payload["agy_available"] = bool(ds.agy_bin)
        payload["magpie_available"] = bool(ds.magpie_bin)
    if not payload["source_ok"]:
        payload["status"] = "degraded"
    return payload


def _print_startup(host: str, port: int) -> None:
    ds = _DATA_SOURCE
    _say("Quota Monitor %s" % APP_VERSION)
    _say("Data source mode: %s" % ds.mode)
    for warning in ds.warnings or []:
        _say("Warning: %s" % warning)
    if ds.mode == "demo":
        if ds.fallback:
            _say(
                "No agy or magpie executable was found; serving built-in demo data. "
                "Use --agy-bin/--magpie-bin, --json-file, or install a local CLI for live data."
            )
        else:
            _say("Demo data: built-in realistic sample (no external CLI is executed).")
    elif ds.mode == "json-file":
        _say("JSON file: %s" % os.path.basename(ds.json_file or ""))
        ok, error = _probe_json_file(ds.json_file)
        if not ok:
            _say("Warning: the JSON file is not ready yet (%s); it will be read again per request." % error)
    else:
        _say("agy CLI: %s" % ("found" if ds.agy_bin else "not found"))
        _say("magpie CLI: %s" % ("found" if ds.magpie_bin else "not found"))

    if host in ("0.0.0.0", ""):
        _say("Local URL: http://127.0.0.1:%d/" % port)
        lan_addresses = _lan_ipv4_addresses()
        if lan_addresses:
            for address in lan_addresses:
                _say("LAN URL: http://%s:%d/" % (address, port))
        else:
            _say("LAN URL: (not detected; use this machine's IPv4 address)")
    else:
        _say("URL: http://%s:%d/" % (host, port))
        if not host.startswith("127.") and host not in ("localhost", "::1"):
            _say("LAN URL: http://%s:%d/" % (host, port))
    _say("Press Ctrl+C to stop.")


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk = chunk_type + data
    return struct.pack("!I", len(data)) + chunk + struct.pack("!I", zlib.crc32(chunk) & 0xFFFFFFFF)


def build_app_icon_png(size: int = 120) -> bytes:
    """Generate a crisp 120x120 dark dashboard icon PNG using only stdlib."""
    rows = []
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    outer_r = size * 0.36
    inner_r = size * 0.25

    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist = math.hypot(dx, dy)
            bg_mix = max(0.0, 1.0 - dist / (size * 0.72))
            r = int(11 + 12 * bg_mix)
            g = int(15 + 16 * bg_mix)
            b = int(20 + 22 * bg_mix)

            if inner_r <= dist <= outer_r:
                angle = math.degrees(math.atan2(dy, dx))
                norm = (angle + 225.0) % 360.0
                if norm <= 270.0:
                    if norm <= 195.0:
                        r, g, b = 16, 185, 129
                    else:
                        r, g, b = 38, 50, 65

            bar_w = size * 0.055
            if abs(dy) <= size * 0.11:
                if abs(dx + size * 0.10) <= bar_w / 2 and dy >= -size * 0.03:
                    r, g, b = 56, 189, 248
                elif abs(dx) <= bar_w / 2 and dy >= -size * 0.09:
                    r, g, b = 16, 185, 129
                elif abs(dx - size * 0.10) <= bar_w / 2 and dy >= -size * 0.06:
                    r, g, b = 245, 158, 11

            row.extend((r, g, b))
        rows.append(bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack("!IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=6))
        + _png_chunk(b"IEND", b"")
    )


_CACHE = QuotaCache()
_ICON_PNG = build_app_icon_png(120)


class QuotaRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        pass

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            try:
                with open(INDEX_HTML_PATH, "rb") as handle:
                    html = handle.read()
                self._send_bytes(200, "text/html; charset=utf-8", html, "no-cache")
            except OSError:
                self._send_bytes(500, "text/plain; charset=utf-8", b"index.html not found")
            return

        if path == "/api/quota":
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            if _DATA_SOURCE.mode == "demo":
                data = build_demo_payload()
            elif _DATA_SOURCE.mode == "json-file":
                data = load_json_file_payload(_DATA_SOURCE.json_file)
            else:
                data = _CACHE.get(force=force)
            try:
                body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError):
                self._send_bytes(
                    500,
                    "application/json; charset=utf-8",
                    b'{"error":"serialization_error"}',
                    "no-store",
                )
                return
            self._send_bytes(200, "application/json; charset=utf-8", body, "no-store")
            return

        if path == "/icon.png" or path == "/apple-touch-icon.png":
            self._send_bytes(200, "image/png", _ICON_PNG, "public, max-age=86400")
            return

        if path == "/health":
            body = json.dumps(_health_payload(), ensure_ascii=False).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", body, "no-store")
            return

        self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only AI quota monitor (iPhone 4s / iOS 6.1.3 dashboard)",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="Listen port (default: %d or QUOTA_MONITOR_PORT)" % DEFAULT_PORT,
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--demo",
        action="store_true",
        help="Serve built-in realistic sample data; no local CLI is executed",
    )
    mode_group.add_argument(
        "--json-file",
        default=os.environ.get("QUOTA_MONITOR_JSON_FILE") or None,
        help="Serve JSON produced by your own script (or QUOTA_MONITOR_JSON_FILE)",
    )
    parser.add_argument(
        "--agy-bin",
        default=os.environ.get("QUOTA_MONITOR_AGY_BIN") or None,
        help="Path to agy executable (or QUOTA_MONITOR_AGY_BIN)",
    )
    parser.add_argument(
        "--magpie-bin",
        default=os.environ.get("QUOTA_MONITOR_MAGPIE_BIN") or None,
        help="Path to magpie executable (or QUOTA_MONITOR_MAGPIE_BIN)",
    )
    parser.add_argument("--version", action="version", version="quota-monitor " + APP_VERSION)
    args = parser.parse_args()

    _configure_data_source(args)

    try:
        server = ThreadingHTTPServer((args.host, args.port), QuotaRequestHandler)
    except OSError as exc:
        _say("Failed to bind %s:%d: %s" % (args.host, args.port, exc))
        sys.exit(1)

    _print_startup(args.host, args.port)
    if _DATA_SOURCE.mode == "live":
        _say("Warming up live data in background ...")
        threading.Thread(target=_CACHE.get, kwargs={"force": True}, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _say("Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
