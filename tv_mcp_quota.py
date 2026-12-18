#!/usr/bin/env python3
"""
Persistenter TradingView MCP Quota- & Einsparungs-Tracker.
==========================================================
Speichert Tagesverbrauch, aktive Quota-/Cooldown-Sperren und die durch
kostenlose Quellen (Yahoo, Binance, Cache, Aggregation) eingesparten Calls
atomar in knowledge_base/tv_mcp_state.json.

Überlebt Cron-Neustarts und verhindert erneute Sperr-Verlängerungen.
"""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "knowledge_base" / "tv_mcp_state.json"

DEFAULT_TOOLS = ("watchlists", "ohlcv", "batch", "other")
DEFAULT_SAVED = ("yahoo", "binance", "cache_hit", "aggregated", "dex_skipped")


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _blank_state(date_utc: str = "") -> Dict[str, Any]:
    return {
        "date_utc": date_utc or _today_utc(),
        "calls_today_total": 0,
        "calls_by_tool": {k: 0 for k in DEFAULT_TOOLS},
        "saved_by_free_sources": {k: 0 for k in DEFAULT_SAVED},
        "suspended_until_ts": 0.0,
        "suspended_until_iso": "",
        "last_error": "",
        "last_call_at": "",
    }


def _load_state() -> Dict[str, Any]:
    today = _today_utc()
    try:
        if STATE_FILE.exists():
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict):
                if st.get("date_utc") != today:
                    fresh = _blank_state(today)
                    # Noch aktive Sperre (z. B. kurzer Cooldown über Mitternacht) mitnehmen
                    now_ts = time.time()
                    if float(st.get("suspended_until_ts") or 0.0) > now_ts:
                        fresh["suspended_until_ts"] = float(st["suspended_until_ts"])
                        fresh["suspended_until_iso"] = st.get("suspended_until_iso", "")
                        fresh["last_error"] = st.get("last_error", "")
                    _save_state(fresh)
                    return fresh
                for k in DEFAULT_TOOLS:
                    st.setdefault("calls_by_tool", {}).setdefault(k, 0)
                for k in DEFAULT_SAVED:
                    st.setdefault("saved_by_free_sources", {}).setdefault(k, 0)
                st.setdefault("calls_today_total", 0)
                st.setdefault("suspended_until_ts", 0.0)
                st.setdefault("suspended_until_iso", "")
                st.setdefault("last_error", "")
                st.setdefault("last_call_at", "")
                return st
    except Exception:
        pass
    return _blank_state(today)


def _save_state(st: Dict[str, Any]) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, indent=2, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass


def _next_midnight_utc_ts() -> float:
    now_utc = datetime.now(timezone.utc)
    target = now_utc.replace(hour=0, minute=2, second=0, microsecond=0)
    if target <= now_utc:
        target += timedelta(days=1)
    return target.timestamp()


def is_suspended() -> bool:
    st = _load_state()
    until = float(st.get("suspended_until_ts") or 0.0)
    if until <= 0.0:
        return False
    if time.time() < until:
        return True
    st["suspended_until_ts"] = 0.0
    st["suspended_until_iso"] = ""
    _save_state(st)
    return False


def mark_suspended(msg: str = "") -> float:
    st = _load_state()
    txt = str(msg or "")
    low = txt.lower()

    if "daily usage limit" in low or "00:00 utc" in low:
        until_ts = _next_midnight_utc_ts()
    else:
        m = re.search(r"in\s+(\d+)\s*min", low)
        if m:
            mins = max(1, int(m.group(1)))
            until_ts = time.time() + (mins + 1) * 60
        else:
            until_ts = _next_midnight_utc_ts()

    until_iso = datetime.fromtimestamp(until_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    st["suspended_until_ts"] = round(until_ts, 2)
    st["suspended_until_iso"] = until_iso
    st["last_error"] = txt[:240]
    _save_state(st)
    return until_ts


def record_mcp_call(tool_kind: str = "other") -> None:
    st = _load_state()
    kind = tool_kind if tool_kind in DEFAULT_TOOLS else "other"
    st["calls_today_total"] = int(st.get("calls_today_total") or 0) + 1
    st["calls_by_tool"][kind] = int(st["calls_by_tool"].get(kind) or 0) + 1
    st["last_call_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    _save_state(st)


def record_free_source_batch(counts: Dict[str, int]) -> None:
    if not counts:
        return
    if not any(int(v or 0) > 0 for v in counts.values()):
        return
    st = _load_state()
    saved = st["saved_by_free_sources"]
    for k, v in counts.items():
        if k in DEFAULT_SAVED and int(v or 0) > 0:
            saved[k] = int(saved.get(k) or 0) + int(v)
    _save_state(st)


def get_status_summary() -> Dict[str, Any]:
    st = _load_state()
    now_ts = time.time()
    until_ts = float(st.get("suspended_until_ts") or 0.0)
    suspended = until_ts > now_ts
    if not suspended and until_ts > 0.0:
        st["suspended_until_ts"] = 0.0
        st["suspended_until_iso"] = ""
        _save_state(st)

    saved = st.get("saved_by_free_sources", {})
    saved_total = sum(int(saved.get(k) or 0) for k in DEFAULT_SAVED)
    return {
        "date_utc": st.get("date_utc", _today_utc()),
        "is_suspended": suspended,
        "suspended_until_iso": st.get("suspended_until_iso", "") if suspended else "",
        "calls_today_total": int(st.get("calls_today_total") or 0),
        "calls_by_tool": dict(st.get("calls_by_tool", {})),
        "saved_by_free_sources": dict(saved),
        "saved_total": saved_total,
        "last_error": st.get("last_error", ""),
        "last_call_at": st.get("last_call_at", ""),
    }
