#!/usr/bin/env python3
"""
TradingView Super-Analyst – Google Gemini Multi-Key Quota & Pool Manager.
Intelligentes Management und Monitoring mehrerer Google AI Studio API-Keys:
- Verwaltet einen Pool aus mehreren API-Keys (z.B. Key #1 und Key #2)
- Automatischer unterbrechungsfreier Failover: Ist Key #1 erschöpft (20/20),
  übernimmt sofort nahtlos Key #2 (+20 Anfragen) -> 40 Anfragen/Tag im Free Tier!
- Tracking aller Kennzahlen pro Key und aggregiert für das Gesamtsystem
- Sicherheit: Speichert ausschließlich maskierte Kennungen (AQ.***) in Quota-Dateien,
  die echten API-Keys verbleiben sicher in der lokalen gemini_config.json (.gitignore).
"""

import os
import re
import json
import time
import argparse
import subprocess
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from datetime import datetime, timezone, timedelta

try:
    from zoneinfo import ZoneInfo
    TZ_BERLIN = ZoneInfo("Europe/Berlin")
except Exception:
    TZ_BERLIN = timezone(timedelta(hours=1))

BASE_DIR = Path(__file__).resolve().parent
AGY_BIN = Path("/home/admin/.local/bin/agy")
QUOTA_FILE = BASE_DIR / "knowledge_base" / "gemini_quota.json"
EXECUTION_LOG_FILE = BASE_DIR / "knowledge_base" / "gemini_execution_log.json"
DASH_EXECUTION_LOG_FILE = BASE_DIR / "dashboard" / "gemini_execution_log.json"
CONFIG_FILE = BASE_DIR / "gemini_config.json"

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_AGY_QUOTA_LINE_RE = re.compile(
    r"^(?P<pool>.+?)\s+(?P<window>Weekly Limit Remaining|Five Hour Limit Remaining)\s+(?P<pct>\d+(?:\.\d+)?)%(?:\s+(?P<reset>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?:\s+[A-Z]{2,5})?))?\s*$",
    re.IGNORECASE,
)

INITIAL_CALIBRATED_CYCLE_START = "2026-11-23T20:00:00+00:00"
INITIAL_CALIBRATED_CYCLE_RESET = "2026-11-30T20:00:00+00:00"
INITIAL_CALIBRATED_ANCHOR_TS = "2026-11-25T16:56:00+00:00"
INITIAL_CALIBRATED_USED_PCT = 45.0
INITIAL_CALIBRATED_5H_RESET = "2026-11-25T18:00:20Z"
INITIAL_CALIBRATED_5H_USED_PCT = 22.7


def _parse_iso_utc(ts_str):
    """Parst einen ISO-Zeitstempel robust als UTC-aware datetime."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    try:
        dt = datetime.fromisoformat(ts_str.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _entry_ts(entry):
    """Extrahiert den ISO-Zeitstempel sowohl aus Alt-Strings als auch aus Dict-Einträgen."""
    if isinstance(entry, dict):
        return str(entry.get("ts") or "")
    return str(entry or "")


def _format_countdown_de(target_dt, now_dt=None):
    """Formatiert eine Zielzeit als kompakten deutschen Countdown inkl. lokaler Zeit."""
    if target_dt is None:
        return "in wenigen Std."
    now_ref = now_dt or datetime.now(timezone.utc)
    diff_sec = (target_dt - now_ref).total_seconds()
    if diff_sec <= 0:
        return "sofort bereit"
    local_dt = target_dt.astimezone(TZ_BERLIN)
    tz_label = local_dt.tzname() or "CET"
    if diff_sec >= 86400:
        d = int(diff_sec // 86400)
        h = int((diff_sec % 86400) // 3600)
        return f"in {d}d {h}h ({local_dt.strftime('%d.%m. %H:%M')} {tz_label})"
    h = int(diff_sec // 3600)
    m = int((diff_sec % 3600) // 60)
    return f"in {h}h {m}m ({local_dt.strftime('%H:%M')} {tz_label})"


def _get_gemini_routing_meta():
    """Liest aktive Gemini-Routing-, Effort- und Wochen-Governance-Metadaten aus gemini_config.json."""
    meta = {
        "primary_model": "gemini-helium",
        "primary_effort": "high",
        "fallback_model": "gemini-helium",
        "fallback_effort": "medium",
        "deep_dive_model": "gemini-4-neon",
        "deep_dive_effort": "medium",
        "timeout_seconds": 90,
        "max_high_candidates": 20,
        "max_ai_candidates": 36,
        "weekly_budget_5h_pct": 400.0,
        "weekly_throttle_p1_medium_pct": 55.0,
        "weekly_throttle_p1_low_pct": 75.0,
        "weekly_throttle_high_prio_medium_pct": 75.0,
        "weekly_throttle_high_prio_low_pct": 90.0,
        "weekly_hard_stop_pct": 96.0,
        "weekly_pacing_ratio_threshold": 1.35,
        "weekly_pacing_min_used_pct": 30.0,
        "weekly_pacing_min_lead_pct": 12.0,
    }
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            for k in list(meta.keys()):
                if k in cfg and cfg[k] is not None:
                    meta[k] = cfg[k]
        except Exception:
            pass
    return meta


def mask_key(k):
    if not k or len(k) < 12:
        return "AQ.***"
    return f"{k[:6]}...{k[-4:]}"


def get_configured_keys():
    """Liest die konfigurierten Keys aus der lokalen gemini_config.json oder .env."""
    keys = []
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                configured_list = cfg.get("api_keys", [])
                if isinstance(configured_list, list):
                    for k in configured_list:
                        if isinstance(k, str) and k.strip() and not k.startswith("DEIN_"):
                            if k.strip() not in keys:
                                keys.append(k.strip())
                single_key = cfg.get("api_key")
                if single_key and isinstance(single_key, str) and single_key.strip():
                    if single_key.strip() not in keys and not single_key.startswith("DEIN_"):
                        keys.append(single_key.strip())
        except Exception:
            pass

    env_file = BASE_DIR / ".env"
    if env_file.exists():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("GEMINI_API_KEY="):
                        k = line.strip().split("=", 1)[1].strip().strip('"').strip("'")
                        if k and k not in keys:
                            keys.append(k)
        except Exception:
            pass

    return keys


def _ensure_weekly_cycle(pro, now_dt=None):
    """
    Initialisiert oder rollt den kalibrierten 7-Tage-Wochenzyklus weiter.
    Gibt (weekly_cycle_dict, changed_bool) zurück.
    """
    now_ref = now_dt or datetime.now(timezone.utc)
    seed_reset = _parse_iso_utc(INITIAL_CALIBRATED_CYCLE_RESET)
    wc = pro.get("weekly_cycle")
    changed = False

    if not isinstance(wc, dict) or not wc.get("cycle_reset_utc") or not wc.get("cycle_start_utc"):
        changed = True
        if seed_reset and now_ref < seed_reset:
            wc = {
                "cycle_start_utc": INITIAL_CALIBRATED_CYCLE_START,
                "cycle_reset_utc": INITIAL_CALIBRATED_CYCLE_RESET,
                "anchor_ts_utc": INITIAL_CALIBRATED_ANCHOR_TS,
                "anchor_used_pct": INITIAL_CALIBRATED_USED_PCT,
                "anchor_five_h_reset_utc": INITIAL_CALIBRATED_5H_RESET,
                "anchor_five_h_used_pct": INITIAL_CALIBRATED_5H_USED_PCT,
                "source": "Antigravity Usage (25.11. 17:56 CET)",
            }
        else:
            r_dt = seed_reset or (now_ref + timedelta(days=7))
            while r_dt <= now_ref:
                r_dt += timedelta(days=7)
            s_dt = r_dt - timedelta(days=7)
            wc = {
                "cycle_start_utc": s_dt.isoformat(),
                "cycle_reset_utc": r_dt.isoformat(),
                "anchor_ts_utc": s_dt.isoformat(),
                "anchor_used_pct": 0.0,
                "anchor_five_h_reset_utc": None,
                "anchor_five_h_used_pct": 0.0,
                "source": "Auto 7-Tage-Zyklus",
            }
    else:
        reset_dt = _parse_iso_utc(wc.get("cycle_reset_utc"))
        if reset_dt is None:
            reset_dt = now_ref + timedelta(days=7)
            start_dt = reset_dt - timedelta(days=7)
            wc["cycle_start_utc"] = start_dt.isoformat()
            wc["cycle_reset_utc"] = reset_dt.isoformat()
            changed = True
        elif now_ref >= reset_dt:
            while reset_dt <= now_ref:
                reset_dt += timedelta(days=7)
            start_dt = reset_dt - timedelta(days=7)
            wc["cycle_start_utc"] = start_dt.isoformat()
            wc["cycle_reset_utc"] = reset_dt.isoformat()
            wc["anchor_ts_utc"] = start_dt.isoformat()
            wc["anchor_used_pct"] = 0.0
            wc["anchor_five_h_reset_utc"] = None
            wc["anchor_five_h_used_pct"] = 0.0
            wc["source"] = "Auto 7-Tage-Zyklus"
            # Alte 5h-Fenster bis einschließlich Zyklus-Start bereinigen
            raw_wh = pro.get("window_history", [])
            if isinstance(raw_wh, list):
                pro["window_history"] = [
                    w for w in raw_wh
                    if isinstance(w, dict)
                    and _parse_iso_utc(w.get("reset_time")) is not None
                    and _parse_iso_utc(w.get("reset_time")) > start_dt
                ]
            changed = True

    pro["weekly_cycle"] = wc
    return wc, changed


def load_quota_state(now_dt=None):
    now_ref = now_dt or datetime.now(timezone.utc)
    today_str = now_ref.strftime("%Y-%m-%d")
    midnight_utc = (now_ref.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat()
    configured_keys = get_configured_keys()

    meta = _get_gemini_routing_meta()
    p_mod = meta["primary_model"]
    state = {
        "date": today_str,
        "model": p_mod,
        "keys": {},
        "pro_subscription": {
            "daily_budget": 50,
            "requests_used_today": 0,
            "requests_remaining": 50,
            "status": "ACTIVE",
            "last_used": None,
            "requests_history": [],
            "window_history": [],
            "requests_used_this_week": 0,
            "tokens_used_today": 0,
        },
    }
    dirty = False

    if QUOTA_FILE.exists():
        try:
            with open(QUOTA_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            same_day = (saved.get("date") == today_str)
            if same_day and isinstance(saved.get("keys"), dict):
                valid_masks = {mask_key(k) for k in configured_keys}
                state["keys"] = {k: v for k, v in saved.get("keys", {}).items() if k in valid_masks}
            elif not same_day:
                dirty = True

            if saved.get("model") != p_mod:
                dirty = True

            # WICHTIG: pro_subscription (inkl. 7-Tage requests_history, window_history & weekly_cycle)
            # und health_check bleiben über 00:00 UTC Tageswechsel vollständig erhalten!
            if isinstance(saved.get("pro_subscription"), dict):
                saved_pro = dict(saved["pro_subscription"])
                if not same_day:
                    saved_pro["tokens_used_today"] = 0
                state["pro_subscription"].update(saved_pro)
            if isinstance(saved.get("health_check"), dict):
                state["health_check"] = saved["health_check"]
        except Exception:
            dirty = True
    else:
        dirty = True

    pro = state["pro_subscription"]
    if not isinstance(pro.get("requests_history"), list):
        pro["requests_history"] = []
        dirty = True
    if not isinstance(pro.get("window_history"), list):
        pro["window_history"] = []
        dirty = True

    cutoff_7d = (now_ref - timedelta(days=7)).isoformat()
    today_start = now_ref.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    orig_len = len(pro["requests_history"])
    pro["requests_history"] = [e for e in pro["requests_history"] if _entry_ts(e) >= cutoff_7d]
    if len(pro["requests_history"]) != orig_len:
        dirty = True

    req_today = sum(1 for e in pro["requests_history"] if _entry_ts(e) >= today_start)
    req_week = len(pro["requests_history"])
    if pro.get("requests_used_today") != req_today or pro.get("requests_used_this_week") != req_week:
        pro["requests_used_today"] = req_today
        pro["requests_used_this_week"] = req_week
        dirty = True

    _, wc_changed = _ensure_weekly_cycle(pro, now_dt=now_ref)
    if wc_changed:
        dirty = True

    # Sicherstellen, dass alle konfigurierten Keys maskiert im State existieren
    for idx, k in enumerate(configured_keys, 1):
        k_mask = mask_key(k)
        if k_mask not in state["keys"]:
            dirty = True
            state["keys"][k_mask] = {
                "id": f"key_{idx}",
                "name": f"API-Key #{idx}",
                "masked": k_mask,
                "daily_limit": 20,
                "requests_used_today": 0,
                "requests_remaining": 20,
                "tokens_used_today": 0,
                "status": "ACTIVE",
                "is_exhausted": False,
                "reset_time_utc": midnight_utc,
                "last_used_timestamp": None,
                "last_error": None
            }

    if dirty:
        save_quota_state(state)
    return state


def save_quota_state(state):
    QUOTA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = QUOTA_FILE.with_suffix(".json.tmp")
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp_file, QUOTA_FILE)


def get_active_api_key():
    """
    Liefert den aktuell besten / verfügbaren API-Key aus dem Pool.
    Priorisiert aktive Keys mit verbleibendem Kontingent.
    """
    state = load_quota_state()
    keys_dict = state.get("keys", {})
    configured_keys = get_configured_keys()

    # 1. Suche nach Keys mit Status ACTIVE und verbleibenden Requests
    for k in configured_keys:
        k_mask = mask_key(k)
        info = keys_dict.get(k_mask, {})
        if info.get("status") == "ACTIVE" and info.get("requests_remaining", 0) > 0:
            return k, k_mask

    # 2. Falls alle voll/erschöpft sind, liefere den ersten Key zurück
    if configured_keys:
        return configured_keys[0], mask_key(configured_keys[0])

    return None, "Kein Key konfiguriert"


def get_all_available_keys_in_pool():
    """Gibt alle Keys des Pools in Prioritätsreihenfolge zurück (aktive zuerst)."""
    state = load_quota_state()
    keys_dict = state.get("keys", {})
    configured_keys = get_configured_keys()

    available = []
    exhausted = []

    for k in configured_keys:
        k_mask = mask_key(k)
        info = keys_dict.get(k_mask, {})
        if info.get("status") == "ACTIVE" and info.get("requests_remaining", 0) > 0:
            available.append((k, k_mask))
        else:
            exhausted.append((k, k_mask))

    return available + exhausted


def record_successful_request(key, tokens_used=0):
    """Protokolliert einen erfolgreichen API-Aufruf für den entsprechenden Key."""
    state = load_quota_state()
    keys_dict = state.get("keys", {})
    k_mask = mask_key(key)

    if k_mask not in keys_dict:
        idx = len(keys_dict) + 1
        keys_dict[k_mask] = {
            "id": f"key_{idx}",
            "name": f"API-Key #{idx}",
            "masked": k_mask,
            "daily_limit": 20,
            "requests_used_today": 0,
            "requests_remaining": 20,
            "tokens_used_today": 0,
            "status": "ACTIVE",
            "is_exhausted": False,
            "reset_time_utc": (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat(),
            "last_used_timestamp": None,
            "last_error": None
        }

    k_info = keys_dict[k_mask]
    k_info["requests_used_today"] = k_info.get("requests_used_today", 0) + 1
    k_info["tokens_used_today"] = k_info.get("tokens_used_today", 0) + int(tokens_used)
    limit = k_info.get("daily_limit", 20)
    k_info["requests_remaining"] = max(0, limit - k_info["requests_used_today"])
    k_info["last_used_timestamp"] = datetime.now(timezone.utc).isoformat()
    k_info["status"] = "ACTIVE"
    k_info["is_exhausted"] = (k_info["requests_remaining"] == 0)
    if k_info["is_exhausted"]:
        k_info["status"] = "EXHAUSTED"
    k_info["last_error"] = None

    save_quota_state(state)
    return state


def record_quota_exhausted(key, err_message, retry_seconds=None):
    """Markiert einen konkreten Key als erschöpft (HTTP 429) und berechnet den Reset-Zeitpunkt."""
    state = load_quota_state()
    keys_dict = state.get("keys", {})
    k_mask = mask_key(key)

    if k_mask in keys_dict:
        k_info = keys_dict[k_mask]
        k_info["status"] = "EXHAUSTED"
        k_info["is_exhausted"] = True
        limit = k_info.get("daily_limit", 20)
        k_info["requests_used_today"] = max(k_info.get("requests_used_today", 0), limit)
        k_info["requests_remaining"] = 0
        k_info["last_error"] = str(err_message)

        if retry_seconds and retry_seconds > 0:
            reset_dt = datetime.now(timezone.utc) + timedelta(seconds=retry_seconds)
            k_info["reset_time_utc"] = reset_dt.isoformat()

    save_quota_state(state)
    return state


def record_health_check(is_healthy: bool, message: str, tested_key_masked: str, active_tier: str = None):
    """Speichert das Ergebnis des vorangehenden Health-Checks im Quota-State."""
    meta = _get_gemini_routing_meta()
    p_mod = meta["primary_model"]
    p_eff = str(meta["primary_effort"]).capitalize()
    f_mod = meta["fallback_model"]
    f_eff = str(meta["fallback_effort"]).capitalize()
    if active_tier is None:
        active_tier = f"Google AI Pro CLI (mayer.max.1994@gmail.com · {p_mod} {p_eff})"
    state = load_quota_state()
    state["health_check"] = {
        "is_healthy": is_healthy,
        "status": "HEALTHY" if is_healthy else "HIGH_DEMAND_FALLBACK",
        "message": message,
        "tested_key_masked": tested_key_masked,
        "active_tier": active_tier,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "routing_priority": f"1. Google AI Pro ({p_mod} {p_eff}) -> 2. Failover ({f_mod} {f_eff}) -> 3. Math-Core"
    }
    save_quota_state(state)


_live_quota_cache = {
    "timestamp": 0,
    "data": None
}
_last_window_sample = {}


def _record_five_hour_window_sample(reset_time_str, used_pct, is_multi_day_limit=False, now_dt=None):
    """
    Persistiert den Spitzenverbrauch jedes beobachteten 5h-Fensters im 7-Tage-Ledger (window_history).
    Vermeidet unnötige Schreibvorgänge via In-Memory-Filter.
    """
    if not reset_time_str:
        return
    now_ref = now_dt or datetime.now(timezone.utc)
    cache_key = (str(QUOTA_FILE), str(reset_time_str))
    prev_mem = _last_window_sample.get(cache_key)
    used_val = round(float(used_pct), 1)
    if prev_mem:
        if used_val < prev_mem["peak"] + 0.2 and bool(is_multi_day_limit) == prev_mem["multi"]:
            return

    state = load_quota_state(now_dt=now_ref)
    pro = state.setdefault("pro_subscription", {})
    wh = pro.setdefault("window_history", [])
    wc, _ = _ensure_weekly_cycle(pro, now_dt=now_ref)
    cycle_start_dt = _parse_iso_utc(wc.get("cycle_start_utc")) or (now_ref - timedelta(days=7))
    cutoff_dt = max(now_ref - timedelta(days=8), cycle_start_dt)

    found = None
    for entry in wh:
        if isinstance(entry, dict) and entry.get("reset_time") == reset_time_str:
            found = entry
            break

    changed = False
    if found is None:
        wh.append({
            "reset_time": reset_time_str,
            "peak_used_pct": used_val,
            "last_seen_utc": now_ref.isoformat(),
            "is_multi_day_limit": bool(is_multi_day_limit),
        })
        changed = True
    else:
        old_peak = float(found.get("peak_used_pct", 0.0))
        new_peak = round(max(old_peak, used_val), 1)
        if new_peak >= old_peak + 0.2 or bool(found.get("is_multi_day_limit", False)) != bool(is_multi_day_limit):
            found["peak_used_pct"] = new_peak
            found["last_seen_utc"] = now_ref.isoformat()
            found["is_multi_day_limit"] = bool(is_multi_day_limit)
            changed = True
        used_val = new_peak

    # Bereinigen alter Fenster außerhalb des Horizonts
    cleaned = []
    for entry in wh:
        if not isinstance(entry, dict):
            continue
        r_dt = _parse_iso_utc(entry.get("reset_time"))
        if r_dt is None or r_dt > cutoff_dt:
            cleaned.append(entry)
    if len(cleaned) != len(wh):
        pro["window_history"] = cleaned
        changed = True

    _last_window_sample[cache_key] = {"peak": used_val, "multi": bool(is_multi_day_limit)}
    if changed:
        save_quota_state(state)


def _parse_agy_reset_dt(reset_str):
    """Parst Zeitstempel aus `agy usage` (ISO-UTC wie '2026-12-19T21:55:17Z' oder TTY wie '2026-12-19 22:55 CET')."""
    if not reset_str or not isinstance(reset_str, str):
        return None
    s = reset_str.strip()
    iso_dt = _parse_iso_utc(s)
    if iso_dt is not None:
        return iso_dt
    parts = s.split()
    if len(parts) < 2:
        return None
    dt_part = f"{parts[0]} {parts[1]}"
    tz_part = parts[2].upper() if len(parts) >= 3 else ""
    try:
        naive = datetime.strptime(dt_part, "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    if tz_part == "UTC":
        return naive.replace(tzinfo=timezone.utc)
    if tz_part == "CET":
        return naive.replace(tzinfo=timezone(timedelta(hours=1))).astimezone(timezone.utc)
    if tz_part == "CEST":
        return naive.replace(tzinfo=timezone(timedelta(hours=2))).astimezone(timezone.utc)
    return naive.replace(tzinfo=TZ_BERLIN).astimezone(timezone.utc)


def parse_agy_usage_output(raw_text, now_dt=None):
    """
    Parst die native Ausgabe von `agy usage` (sowohl Non-TTY TSV als auch TTY-Tabelle) ohne Schätzungen.
    Non-TTY Beispiel:
      Gemini Models\\tWeekly Limit Remaining\\t30%\\t2026-12-19T21:55:17Z
      Gemini Models\\tFive Hour Limit Remaining\\t94%\\t2026-12-19T09:30:31Z
    """
    if not raw_text:
        return None
    now_ref = now_dt or datetime.now(timezone.utc)
    cleaned = _ANSI_RE.sub("", raw_text)
    pools = {}

    for segment in re.split(r"[\r\n]+", cleaned):
        line = segment.strip()
        if not line:
            continue

        pool_raw = None
        win_raw = None
        pct_raw = None
        reset_raw = None

        if "\t" in segment:
            cols = [c.strip() for c in segment.strip("\r\n").split("\t")]
            if len(cols) >= 3 and cols[2].endswith("%"):
                pool_raw = cols[0].lower()
                win_raw = cols[1].lower()
                pct_raw = cols[2][:-1].strip()
                reset_raw = cols[3].strip() if len(cols) >= 4 and cols[3].strip() else None

        if pool_raw is None:
            m = _AGY_QUOTA_LINE_RE.match(line)
            if not m:
                continue
            pool_raw = m.group("pool").strip().lower()
            win_raw = m.group("window").strip().lower()
            pct_raw = m.group("pct")
            reset_raw = (m.group("reset") or "").strip() or None

        try:
            rem_pct = round(max(0.0, min(100.0, float(pct_raw))), 1)
        except (TypeError, ValueError):
            continue
        used_pct = round(max(0.0, min(100.0, 100.0 - rem_pct)), 1)

        if "gemini" in pool_raw:
            pool_key = "gemini"
        elif "claude" in pool_raw or "gpt" in pool_raw:
            pool_key = "claude_gpt"
        else:
            pool_key = re.sub(r"[^a-z0-9]+", "_", pool_raw).strip("_")

        if "weekly" in win_raw:
            win_key = "weekly"
        elif "five hour" in win_raw or "5 hour" in win_raw or "5h" in win_raw:
            win_key = "five_hour"
        else:
            continue

        r_dt = _parse_agy_reset_dt(reset_raw) if reset_raw else None
        if r_dt is not None:
            diff_sec = (r_dt - now_ref).total_seconds()
            reset_hours_rem = round(max(0.0, diff_sec / 3600.0), 2)
            countdown = _format_countdown_de(r_dt, now_dt=now_ref)
            reset_iso = r_dt.isoformat()
            local_str = r_dt.astimezone(TZ_BERLIN).strftime("%Y-%m-%d %H:%M %Z")
        else:
            reset_hours_rem = 0.0
            countdown = "Voll verfügbar" if rem_pct >= 100.0 else "Kein Reset angegeben"
            reset_iso = None
            local_str = None

        pools.setdefault(pool_key, {})[win_key] = {
            "remaining_pct": rem_pct,
            "used_pct": used_pct,
            "reset_time": reset_iso,
            "reset_str": local_str or reset_raw,
            "reset_countdown": countdown,
            "reset_hours_remaining": reset_hours_rem,
        }

    gem = pools.get("gemini", {})
    if not gem.get("five_hour") and not gem.get("weekly"):
        return None
    return pools


def _refresh_countdowns_on_snapshot(snap, now_dt=None):
    """Aktualisiert deutsche Countdowns auf einem gecachten `agy usage`-Snapshot."""
    if not isinstance(snap, dict):
        return snap
    now_ref = now_dt or datetime.now(timezone.utc)
    out = json.loads(json.dumps(snap))
    pools = out.get("pools", {})
    for pool_val in pools.values():
        if not isinstance(pool_val, dict):
            continue
        for win_val in pool_val.values():
            if not isinstance(win_val, dict):
                continue
            r_dt = _parse_iso_utc(win_val.get("reset_time"))
            if r_dt is not None:
                diff_sec = (r_dt - now_ref).total_seconds()
                win_val["reset_hours_remaining"] = round(max(0.0, diff_sec / 3600.0), 2)
                win_val["reset_countdown"] = _format_countdown_de(r_dt, now_dt=now_ref)
    gem = pools.get("gemini", {})
    g5 = gem.get("five_hour") or {}
    gw = gem.get("weekly") or {}
    if g5:
        out["five_hour_countdown"] = g5.get("reset_countdown")
        out["reset_hours_remaining"] = g5.get("reset_hours_remaining", 0.0)
    if gw:
        out["weekly_countdown"] = gw.get("reset_countdown")
    return out


def get_google_pro_live_quota(timeout=15, force_refresh=False):
    """
    Fragt die exakte Live-Quota direkt über die offizielle `agy usage` CLI ab (keine Schätzungen!):
    - Gemini Models: 5-Stunden- & 7-Tage-Wochenlimit + exakte Reset-Zeiten
    - Claude and GPT models (Antigravity): 5-Stunden- & 7-Tage-Wochenlimit + exakte Reset-Zeiten
    - Persistiert den letzten echten Messwert in `gemini_quota.json`, falls ein einzelner Aufruf fehlschlägt.
    """
    now = time.time()
    if not force_refresh and _live_quota_cache["data"] and (now - _live_quota_cache["timestamp"] < 30):
        return _refresh_countdowns_on_snapshot(_live_quota_cache["data"])

    now_dt = datetime.now(timezone.utc)
    pools = None
    last_err = None
    if AGY_BIN.exists():
        try:
            proc = subprocess.run(
                [str(AGY_BIN), "usage"],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            raw_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if proc.returncode == 0:
                pools = parse_agy_usage_output(raw_out, now_dt=now_dt)
                if pools is None:
                    last_err = "agy usage Ausgabe konnte nicht geparst werden"
            else:
                last_err = f"agy usage Exit-Code {proc.returncode}"
        except subprocess.TimeoutExpired:
            last_err = f"agy usage Timeout ({timeout}s)"
        except Exception as e:
            last_err = f"agy usage Fehler: {e}"
    else:
        last_err = f"agy CLI unter {AGY_BIN} nicht gefunden"

    if pools is not None:
        gem = pools.get("gemini", {})
        g5 = gem.get("five_hour") or {}
        gw = gem.get("weekly") or {}
        fetched_iso = now_dt.isoformat()
        fetched_str = now_dt.astimezone(TZ_BERLIN).strftime("%d.%m.%Y %H:%M:%S %Z")
        r_hours = float(g5.get("reset_hours_remaining", 0.0) or 0.0)
        is_multi_day_limit = bool(r_hours > 6.0)

        data_out = {
            "source": "agy usage (Live)",
            "is_live": True,
            "is_cached": False,
            "is_estimated": False,
            "fetched_at": fetched_iso,
            "fetched_at_str": fetched_str,
            "error": None,
            "five_hour_remaining_pct": g5.get("remaining_pct"),
            "five_hour_used_pct": g5.get("used_pct"),
            "five_hour_reset_time": g5.get("reset_time"),
            "five_hour_reset_str": g5.get("reset_str"),
            "five_hour_countdown": g5.get("reset_countdown", "Nicht verfügbar"),
            "weekly_remaining_pct": gw.get("remaining_pct"),
            "weekly_used_pct": gw.get("used_pct"),
            "weekly_reset_time": gw.get("reset_time"),
            "weekly_reset_str": gw.get("reset_str"),
            "weekly_countdown": gw.get("reset_countdown", "Nicht verfügbar"),
            "is_multi_day_limit": is_multi_day_limit,
            "reset_hours_remaining": r_hours,
            "pools": pools,
        }
        _live_quota_cache["timestamp"] = now
        _live_quota_cache["data"] = data_out

        # Echten Messwert für temporäre CLI-Ausfälle & 5h-Fenster-Historie sichern
        try:
            state = load_quota_state(now_dt=now_dt)
            pro = state.setdefault("pro_subscription", {})
            pro["last_agy_usage"] = data_out
            save_quota_state(state)
            if g5.get("reset_time") and g5.get("used_pct") is not None:
                _record_five_hour_window_sample(
                    g5["reset_time"],
                    g5["used_pct"],
                    is_multi_day_limit=is_multi_day_limit,
                    now_dt=now_dt,
                )
        except Exception:
            pass
        return data_out

    # Fallback ausschließlich auf letzten ECHTEN agy-Messwert (klar als gecacht markiert)
    fallback_snap = None
    if isinstance(_live_quota_cache["data"], dict):
        fallback_snap = _live_quota_cache["data"]
    else:
        try:
            state = load_quota_state(now_dt=now_dt)
            saved_snap = state.get("pro_subscription", {}).get("last_agy_usage")
            if isinstance(saved_snap, dict) and saved_snap.get("pools"):
                fallback_snap = saved_snap
        except Exception:
            fallback_snap = None

    if fallback_snap is not None:
        cached = _refresh_countdowns_on_snapshot(fallback_snap, now_dt=now_dt)
        cached["is_live"] = False
        cached["is_cached"] = True
        cached["is_estimated"] = False
        cached["source"] = f"agy usage (Cache {cached.get('fetched_at_str', 'unbekannt')})"
        cached["error"] = last_err
        return cached

    return {
        "source": "agy usage (nicht verfügbar)",
        "is_live": False,
        "is_cached": False,
        "is_estimated": False,
        "fetched_at": None,
        "fetched_at_str": "Nicht verfügbar",
        "error": last_err,
        "five_hour_remaining_pct": None,
        "five_hour_used_pct": None,
        "five_hour_reset_time": None,
        "five_hour_reset_str": None,
        "five_hour_countdown": "Nicht verfügbar",
        "weekly_remaining_pct": None,
        "weekly_used_pct": None,
        "weekly_reset_time": None,
        "weekly_reset_str": None,
        "weekly_countdown": "Nicht verfügbar",
        "is_multi_day_limit": False,
        "reset_hours_remaining": 0.0,
        "pools": {},
    }


def calibrate_gemini_weekly_anchor(
    remaining_pct=None,
    used_pct=None,
    resets_in_hours=None,
    reset_utc=None,
    source="agy usage (Live)",
    now_dt=None,
):
    """
    Veraltet: Das Wochenlimit wird nicht mehr geschätzt oder manuell kalibriert,
    sondern direkt aus `agy usage` gelesen.
    """
    live_q = get_google_pro_live_quota(force_refresh=True)
    return get_gemini_weekly_status(live_quota=live_q, now_dt=now_dt)


def get_gemini_weekly_status(live_quota=None, state=None, conf=None, now_dt=None):
    """
    Liefert den exakten 7-Tage-Wochenverbrauch direkt aus `agy usage` (keine Schätzungen!).
    """
    now_ref = now_dt or datetime.now(timezone.utc)
    st = state if isinstance(state, dict) else load_quota_state(now_dt=now_ref)
    pro = st.setdefault("pro_subscription", {})

    live_q = live_quota if isinstance(live_quota, dict) else get_google_pro_live_quota()
    meta = dict(_get_gemini_routing_meta())
    if isinstance(conf, dict):
        meta.update({k: v for k, v in conf.items() if v is not None})

    used_pct = live_q.get("weekly_used_pct") if isinstance(live_q, dict) else None
    remaining_pct = live_q.get("weekly_remaining_pct") if isinstance(live_q, dict) else None
    reset_iso = live_q.get("weekly_reset_time") if isinstance(live_q, dict) else None
    reset_str = live_q.get("weekly_reset_str") if isinstance(live_q, dict) else None
    reset_countdown = live_q.get("weekly_countdown", "Nicht verfügbar") if isinstance(live_q, dict) else "Nicht verfügbar"
    src = live_q.get("source", "agy usage (nicht verfügbar)") if isinstance(live_q, dict) else "agy usage (nicht verfügbar)"
    is_live = bool(live_q.get("is_live", False)) if isinstance(live_q, dict) else False
    is_cached = bool(live_q.get("is_cached", False)) if isinstance(live_q, dict) else False
    is_multi_day = bool(live_q.get("is_multi_day_limit", False)) if isinstance(live_q, dict) else False

    cycle_reset_dt = _parse_iso_utc(reset_iso)
    cycle_start_dt = (cycle_reset_dt - timedelta(days=7)) if cycle_reset_dt is not None else None
    elapsed_pct = None
    pace_ratio = None
    is_pacing_ahead = False

    if cycle_start_dt is not None and cycle_reset_dt is not None and used_pct is not None:
        elapsed_hours = max(0.5, (now_ref - cycle_start_dt).total_seconds() / 3600.0)
        total_cycle_hours = max(24.0, (cycle_reset_dt - cycle_start_dt).total_seconds() / 3600.0)
        elapsed_pct = min(100.0, round((elapsed_hours / total_cycle_hours) * 100.0, 1))
        pace_ratio = round(float(used_pct) / max(elapsed_pct, 5.0), 2)
        pacing_ratio_th = float(meta.get("weekly_pacing_ratio_threshold", 1.35))
        pacing_min_used = float(meta.get("weekly_pacing_min_used_pct", 30.0))
        pacing_min_lead = float(meta.get("weekly_pacing_min_lead_pct", 12.0))
        is_pacing_ahead = (
            (float(used_pct) >= pacing_min_used)
            and (pace_ratio >= pacing_ratio_th)
            and ((float(used_pct) - elapsed_pct) >= pacing_min_lead)
        )

    by_effort = {"high": 0, "medium": 0, "low": 0, "neon": 0, "legacy": 0}
    weighted_units = 0.0
    history = pro.get("requests_history", [])
    for entry in history:
        if isinstance(entry, dict):
            m = str(entry.get("model", "")).lower()
            e = str(entry.get("effort", "")).lower()
            w = float(entry.get("weight", 1.0))
            weighted_units += w
            if "neon" in m:
                by_effort["neon"] += 1
            elif e in ("high", "medium", "low"):
                by_effort[e] += 1
            else:
                by_effort["legacy"] += 1
        else:
            by_effort["legacy"] += 1
            weighted_units += 1.0

    return {
        "used_pct": used_pct,
        "remaining_pct": remaining_pct,
        "elapsed_pct": elapsed_pct,
        "pace_ratio": pace_ratio,
        "is_pacing_ahead": is_pacing_ahead,
        "reset_countdown": reset_countdown,
        "reset_str": reset_str,
        "cycle_start_utc": cycle_start_dt.isoformat() if cycle_start_dt else None,
        "cycle_reset_utc": reset_iso,
        "is_multi_day_limit": is_multi_day,
        "is_live": is_live,
        "is_cached": is_cached,
        "is_estimated": False,
        "source": src,
        "cycle": "Rolling 7 Tage (agy usage)",
        "requests_count": len(history),
        "weighted_units": round(weighted_units, 1),
        "by_effort": by_effort,
    }


def record_pro_cli_request(tokens=0, model=None, effort=None, source="market_scan"):
    """
    Zeichnet eine erfolgreiche Anfrage über das Google Pro-Abo (CLI) mit Modell-, Effort- und
    Aufwandsgewicht-Metadaten auf (überlebt Tageswechsel über 00:00 UTC).
    """
    state = load_quota_state()
    pro = state.setdefault("pro_subscription", {})
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    meta = _get_gemini_routing_meta()

    mod_name = str(model or meta.get("primary_model", "gemini-helium"))
    eff_name = str(effort or meta.get("primary_effort", "high")).lower().strip()
    if "neon" in mod_name.lower():
        weight_map = {"low": 2.0, "medium": 6.0, "high": 10.0}
        weight = weight_map.get(eff_name, 6.0)
    else:
        weight_map = {"low": 1.0, "medium": 3.5, "high": 8.0}
        weight = weight_map.get(eff_name, 3.5)

    # 7-Tage Rolling History mit Effort-Gewichtung pflegen
    history = pro.setdefault("requests_history", [])
    history.append({
        "ts": now_iso,
        "model": mod_name,
        "effort": eff_name,
        "weight": weight,
        "source": str(source or "market_scan"),
    })

    # Veraltete Einträge (> 7 Tage) bereinigen
    cutoff_7d = (now_dt - timedelta(days=7)).isoformat()
    history = [e for e in history if _entry_ts(e) >= cutoff_7d]
    pro["requests_history"] = history

    today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    requests_today = sum(1 for e in history if _entry_ts(e) >= today_start)
    requests_week = len(history)

    pro["requests_used_today"] = requests_today
    pro["requests_used_this_week"] = requests_week
    pro["tokens_used_today"] = pro.get("tokens_used_today", 0) + tokens
    pro["last_used"] = now_iso
    pro["status"] = "ACTIVE"

    save_quota_state(state)
    return pro


def record_gemini_execution_event(tier, model, outcome, duration_seconds, assets=None, fallback_used=None, error_message=None):
    """
    Protokolliert eine Batch-Ausführung der Gemini-Kaskade rollierend (letzte 50 Ereignisse).
    outcome: 'SUCCESS', 'TIMEOUT', 'HTTP_503_OVERLOAD', 'ERROR'
    """
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    now_cet = now_dt.astimezone(timezone(timedelta(hours=1)))

    event = {
        "id": f"run_{now_dt.strftime('%Y%m%d_%H%M%S')}_{int(duration_seconds*10)}",
        "timestamp": now_iso,
        "timestamp_str": now_cet.strftime("%d.%m. %H:%M:%S CET"),
        "time_short": now_cet.strftime("%H:%M"),
        "tier": tier,
        "model": model,
        "outcome": outcome,
        "duration_seconds": round(duration_seconds, 1),
        "assets": assets or [],
        "assets_str": ", ".join(assets) if assets else "",
        "fallback_used": fallback_used,
        "error_message": error_message[:150] if error_message else None
    }

    events = []
    if EXECUTION_LOG_FILE.exists():
        try:
            with open(EXECUTION_LOG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    events = data
        except Exception:
            events = []

    # Rolling Window von 50 Events pflegen
    events.insert(0, event)
    events = events[:50]

    # In knowledge_base und dashboard speichern
    try:
        EXECUTION_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(EXECUTION_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"Warnung beim Speichern von {EXECUTION_LOG_FILE}: {e}")

    try:
        DASH_EXECUTION_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(DASH_EXECUTION_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
    except Exception as e:
        pass

    return event


def get_gemini_performance_metrics(hours=24):
    """
    Berechnet die Zuverlässigkeits-Metriken der letzten `hours` Stunden aus gemini_execution_log.json.
    """
    events = []
    if EXECUTION_LOG_FILE.exists():
        try:
            with open(EXECUTION_LOG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    events = data
        except Exception:
            events = []

    now_dt = datetime.now(timezone.utc)
    cutoff = (now_dt - timedelta(hours=hours)).isoformat()
    recent_24h = [e for e in events if e.get("timestamp", "") >= cutoff]

    total = len(recent_24h)
    success = sum(1 for e in recent_24h if e.get("outcome") == "SUCCESS")
    timeouts = sum(1 for e in recent_24h if e.get("outcome") == "TIMEOUT")
    http503 = sum(1 for e in recent_24h if e.get("outcome") == "HTTP_503_OVERLOAD")
    errors = total - success - timeouts - http503

    rate_pct = round((success / total * 100.0), 1) if total > 0 else 100.0
    latencies = [e.get("duration_seconds", 0) for e in recent_24h if e.get("duration_seconds")]
    avg_lat = round(sum(latencies) / len(latencies), 1) if latencies else 0.0

    if total == 0:
        status_label = "BEREIT"
        status_icon = "🟢"
    elif rate_pct >= 85:
        status_label = "STABIL"
        status_icon = "🟢"
    elif rate_pct >= 60:
        status_label = "LASTSPITZEN"
        status_icon = "🟡"
    else:
        status_label = "EINGESCHRÄNKT"
        status_icon = "🔴"

    return {
        "status": status_label,
        "status_icon": status_icon,
        "total_batches_24h": total,
        "success_count_24h": success,
        "timeout_count_24h": timeouts,
        "http503_count_24h": http503,
        "error_count_24h": max(0, errors),
        "success_rate_pct": rate_pct,
        "avg_latency_seconds": avg_lat,
        "recent_runs": events[:10],
        "recent_failures": [e for e in events if e.get("outcome") != "SUCCESS"][:5]
    }


def is_pro_quota_available():
    """
    Prüft, ob das Pro-Abo verfügbar ist (sowohl 5h-Rolling-Limit als auch 7-Tage-Hard-Stop).
    """
    live_q = get_google_pro_live_quota()
    meta = _get_gemini_routing_meta()
    stop_5h = float(meta.get("quota_hard_stop_pct", 98.0))
    stop_wk = float(meta.get("weekly_hard_stop_pct", 96.0))
    if live_q:
        rem_pct = live_q.get("five_hour_remaining_pct", 100.0)
        if rem_pct <= max(0.5, 100.0 - stop_5h):
            return False
    try:
        wk = get_gemini_weekly_status(live_quota=live_q)
        if wk.get("used_pct", 0.0) >= stop_wk:
            return False
    except Exception:
        pass
    return True


def get_connected_account_info():
    """Gibt Informationen über das verknüpfte Google AI Pro Konto zurück."""
    c_token = Path("/home/admin/.gemini/antigravity-cli/antigravity-oauth-token")
    email = "mayer.max.1994@gmail.com"
    if c_token.exists():
        try:
            with open(c_token, "r", encoding="utf-8") as f:
                d = json.load(f)
                email = d.get("id_token_email", email)
        except Exception:
            pass
    return {
        "account_name": "Google AI Pro (Hauptaccount)",
        "email": email,
        "is_dedicated": True,
        "status": "VERKNÜPFT & AKTIV (Google AI Pro)"
    }


def get_quota_summary_for_dashboard():
    """Bereitet aggregierte und detaillierte Kennzahlen für das Dashboard auf."""
    state = load_quota_state()
    keys_dict = state.get("keys", {})
    pro_data = state.get("pro_subscription", {})

    total_limit = 0
    total_used = 0
    total_remaining = 0
    total_tokens = 0
    active_count = 0
    keys_detail = []

    for k_mask, info in keys_dict.items():
        limit = info.get("daily_limit", 20)
        used = info.get("requests_used_today", 0)
        rem = info.get("requests_remaining", max(0, limit - used))
        tokens = info.get("tokens_used_today", 0)
        status = info.get("status", "ACTIVE")
        is_exh = (status == "EXHAUSTED" or rem == 0)
        pct = round((used / limit * 100.0), 1) if limit > 0 else 100.0

        if not is_exh:
            active_count += 1

        total_limit += limit
        total_used += used
        total_remaining += rem
        total_tokens += tokens

        reset_str = info.get("reset_time_utc")
        countdown = "in wenigen Std."
        if reset_str:
            try:
                reset_dt = datetime.fromisoformat(reset_str)
                diff = reset_dt - datetime.now(timezone.utc)
                if diff.total_seconds() > 0:
                    h = int(diff.total_seconds() // 3600)
                    m = int((diff.total_seconds() % 3600) // 60)
                    countdown = f"in {h}h {m}m"
                else:
                    countdown = "bereit"
            except Exception:
                pass

        keys_detail.append({
            "id": info.get("id"),
            "name": info.get("name", "Key"),
            "masked": info.get("masked", k_mask),
            "daily_limit": limit,
            "requests_used": used,
            "requests_remaining": rem,
            "percent_used": pct,
            "tokens_used": tokens,
            "status": "EXHAUSTED" if is_exh else "ACTIVE",
            "is_exhausted": is_exh,
            "reset_countdown": countdown,
            "last_error": info.get("last_error")
        })

    pool_pct = round((total_used / total_limit * 100.0), 1) if total_limit > 0 else 0.0
    pool_exhausted = (total_remaining == 0) and (total_limit > 0)
    current_active_key, current_active_masked = get_active_api_key()

    reset_countdowns = [kd["reset_countdown"] for kd in keys_detail if kd["is_exhausted"]]
    pool_countdown = reset_countdowns[0] if reset_countdowns else "aktiv (24/7)"
    if not keys_detail:
        pool_countdown = "Google AI Pro unbegrenzt"
        status_val = "PRO_UNLIMITED_ACTIVE"
    else:
        status_val = "EXHAUSTED" if pool_exhausted else "ACTIVE"

    acc_info = get_connected_account_info()
    live_q = get_google_pro_live_quota() or {}
    five_h_rem = live_q.get("five_hour_remaining_pct")
    five_h_used = live_q.get("five_hour_used_pct")
    five_h_reset = live_q.get("five_hour_countdown", "Nicht verfügbar")
    five_h_reset_str = live_q.get("five_hour_reset_str")

    cg_pool = (live_q.get("pools") or {}).get("claude_gpt") or {}
    cg_5h = cg_pool.get("five_hour") or {}
    cg_wk = cg_pool.get("weekly") or {}
    antigravity_claude_out = {
        "name": "Antigravity Claude / GPT Pool",
        "source": live_q.get("source", "agy usage (nicht verfügbar)"),
        "is_live": bool(live_q.get("is_live", False)),
        "is_cached": bool(live_q.get("is_cached", False)),
        "is_estimated": False,
        "fetched_at": live_q.get("fetched_at"),
        "fetched_at_str": live_q.get("fetched_at_str", "Nicht verfügbar"),
        "five_hour_window": {
            "remaining_pct": cg_5h.get("remaining_pct"),
            "used_pct": cg_5h.get("used_pct"),
            "reset_time": cg_5h.get("reset_time"),
            "reset_str": cg_5h.get("reset_str"),
            "reset_countdown": cg_5h.get("reset_countdown", "Nicht verfügbar"),
        },
        "weekly_window": {
            "remaining_pct": cg_wk.get("remaining_pct"),
            "used_pct": cg_wk.get("used_pct"),
            "reset_time": cg_wk.get("reset_time"),
            "reset_str": cg_wk.get("reset_str"),
            "reset_countdown": cg_wk.get("reset_countdown", "Nicht verfügbar"),
        },
    }

    # Wöchentliche und tägliche Anfragen + exakter 7-Tage-Wochenstatus aus agy usage
    req_history = pro_data.get("requests_history", [])
    now_dt = datetime.now(timezone.utc)
    today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    pro_used_today = sum(1 for e in req_history if _entry_ts(e) >= today_start) if req_history else pro_data.get("requests_used_today", 0)
    pro_used_week = len(req_history) if req_history else pro_used_today

    meta = _get_gemini_routing_meta()
    p_mod = meta["primary_model"]
    p_eff = str(meta["primary_effort"]).lower()
    p_eff_title = p_eff.capitalize()
    f_mod = meta["fallback_model"]
    f_eff = str(meta["fallback_effort"]).lower()
    f_eff_title = f_eff.capitalize()
    d_mod = meta["deep_dive_model"]
    d_eff = str(meta["deep_dive_effort"]).lower()

    weekly_st = get_gemini_weekly_status(live_quota=live_q, state=state, conf=meta, now_dt=now_dt)
    eff_core = p_eff
    eff_scan = p_eff
    note_core = None
    note_scan = None
    try:
        from gemini_evaluator import resolve_dynamic_gemini_effort
        c_eff, _, note_core = resolve_dynamic_gemini_effort(
            p_eff, conf=meta, live_quota=live_q, priority_tier=2, weekly_status=weekly_st
        )
        s_eff, _, note_scan = resolve_dynamic_gemini_effort(
            p_eff, conf=meta, live_quota=live_q, priority_tier=1, weekly_status=weekly_st
        )
        eff_core = c_eff or "math_only"
        eff_scan = s_eff or "math_only"
    except Exception:
        pass

    weekly_window_out = dict(weekly_st)
    weekly_window_out["effective_effort_core"] = eff_core
    weekly_window_out["effective_effort_scan"] = eff_scan
    weekly_window_out["throttle_note_core"] = note_core
    weekly_window_out["throttle_note_scan"] = note_scan

    return {
        "model": p_mod,
        "pool_mode": "GOOGLE_AI_PRO_UNLIMITED",
        "total_keys_count": len(keys_detail),
        "active_keys_count": active_count,
        "daily_limit": total_limit,
        "requests_used_today": total_used,
        "requests_remaining": total_remaining,
        "percent_used": pool_pct,
        "tokens_used_today": total_tokens,
        "status": status_val,
        "is_exhausted": pool_exhausted,
        "reset_countdown": pool_countdown,
        "active_key_masked": current_active_masked or "Google AI Pro CLI",
        "keys_detail": keys_detail,
        "antigravity_claude": antigravity_claude_out,
        "pro_subscription": {
            "enabled": True,
            "model": f"{p_mod} (Google AI Pro {p_eff_title})",
            "primary_model": p_mod,
            "primary_effort": p_eff,
            "fallback_model": f_mod,
            "fallback_effort": f_eff,
            "deep_dive_model": d_mod,
            "deep_dive_effort": d_eff,
            "timeout_seconds": int(meta["timeout_seconds"]),
            "max_high_candidates": int(meta["max_high_candidates"]),
            "max_ai_candidates": int(meta["max_ai_candidates"]),
            "account_info": acc_info,
            "monitoring_mode": True,
            "daily_limit_type": "UNLIMITED_MONITORING",
            "source": live_q.get("source", "agy usage (nicht verfügbar)"),
            "is_live": bool(live_q.get("is_live", False)),
            "is_cached": bool(live_q.get("is_cached", False)),
            "is_estimated": False,
            "fetched_at": live_q.get("fetched_at"),
            "fetched_at_str": live_q.get("fetched_at_str", "Nicht verfügbar"),
            "requests_used_today": pro_used_today,
            "requests_used_this_week": pro_used_week,
            "five_hour_window": {
                "remaining_pct": five_h_rem,
                "used_pct": five_h_used,
                "reset_countdown": five_h_reset,
                "reset_str": five_h_reset_str,
                "reset_time": live_q.get("five_hour_reset_time"),
                "is_multi_day_limit": bool(live_q.get("is_multi_day_limit", False)),
                "source": live_q.get("source", "agy usage (nicht verfügbar)"),
                "is_live": bool(live_q.get("is_live", False)),
                "is_estimated": False,
            },
            "weekly_window": weekly_window_out,
            "percent_remaining": five_h_rem,
            "percent_used": five_h_used,
            "status": "ACTIVE",
            "last_used": pro_data.get("last_used")
        },
        "health_check": state.get("health_check", {
            "is_healthy": True,
            "status": "PRO_PRIMARY_ACTIVE",
            "message": f"Google AI Pro aktiv · {p_mod} ({p_eff_title}) · {acc_info.get('email', 'mayer.max.1994@gmail.com')}",
            "tested_key_masked": "Google Pro CLI",
            "active_tier": f"Google AI Pro CLI ({p_mod} {p_eff_title})",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "routing_priority": f"1. Google AI Pro ({p_mod} {p_eff_title}) -> 2. Failover ({f_mod} {f_eff_title}) -> 3. Math-Core"
        }),
        "performance_metrics": get_gemini_performance_metrics(hours=24)
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Gemini Quota Tracker & Weekly Calibrator")
    parser.add_argument("--calibrate-weekly-left", type=float, default=None, help="Verbleibende Wochen-Quota in %% (z.B. 55.0)")
    parser.add_argument("--calibrate-weekly-used", type=float, default=None, help="Verbrauchte Wochen-Quota in %% (z.B. 45.0)")
    parser.add_argument("--resets-in-hours", type=float, default=None, help="Wochen-Reset in Stunden ab jetzt (z.B. 123.0 für 5d 3h)")
    parser.add_argument("--reset-utc", type=str, default=None, help="Exakte Wochen-Reset-Zeit als ISO UTC")
    args = parser.parse_args()

    if args.calibrate_weekly_left is not None or args.calibrate_weekly_used is not None:
        wk = calibrate_gemini_weekly_anchor(
            remaining_pct=args.calibrate_weekly_left,
            used_pct=args.calibrate_weekly_used,
            resets_in_hours=args.resets_in_hours,
            reset_utc=args.reset_utc,
            source="CLI-Kalibrierung",
        )
        print("Wochen-Anker kalibriert:", json.dumps(wk, indent=2, ensure_ascii=False))

    summary = get_quota_summary_for_dashboard()
    pro = summary["pro_subscription"]
    wk = pro["weekly_window"]
    ag_c = summary.get("antigravity_claude", {})
    ag_c5 = ag_c.get("five_hour_window", {})
    ag_cw = ag_c.get("weekly_window", {})
    print("=" * 65)
    print(f"  GOOGLE AI PRO QUOTA STATUS ({pro['primary_model']} [{pro['primary_effort']}])")
    print(f"  Quelle: {pro.get('source', 'agy usage')}")
    print("=" * 65)
    print(f"Gemini 5h-Fenster   : {pro['five_hour_window']['remaining_pct']}% frei ({pro['five_hour_window']['used_pct']}% genutzt) | Reset {pro['five_hour_window']['reset_countdown']}")
    print(f"Gemini Wochen-Limit : {wk['remaining_pct']}% frei ({wk['used_pct']}% genutzt) | Reset {wk['reset_countdown']}")
    print(f"AG Claude/GPT 5h    : {ag_c5.get('remaining_pct')}% frei | Reset {ag_c5.get('reset_countdown')}")
    print(f"AG Claude/GPT Woche : {ag_cw.get('remaining_pct')}% frei | Reset {ag_cw.get('reset_countdown')}")
    print(f"Wochen-Pace         : {wk['pace_ratio']}x (Zyklus {wk['elapsed_pct']}% verstrichen) | Pacing-Bremse: {wk['is_pacing_ahead']}")
    print(f"Aktive Efforts      : Core/Pilot={wk['effective_effort_core']} | Trend-Scan={wk['effective_effort_scan']}")
    print(f"Batches (Heute/7d)  : {pro['requests_used_today']} / {pro['requests_used_this_week']} ({wk['by_effort']})")
    print("=" * 65)
