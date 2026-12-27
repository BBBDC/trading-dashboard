#!/usr/bin/env python3
"""
evo_lab_monitor.py
==================
Stdlib-only Read-Only Aggregator, Telegram-Admin-Alert-Engine & CLI für:
1. Hyperliquid `FROZEN_F01_1D` Read-Only Dry-Run Adapter (`strategy_evo_lab/hl_dryrun_runtime/`)
2. Shadow-Paper Tracker v2.0 (`strategy_evo_lab/shadow_paper_runtime/`, 3 Sleeves + Freeze-Hash-Prüfung)
3. WMA233 8h Beobachtungs-Monitor (`knowledge_base/shadow_paper_portfolio.json`, NUR Beobachtung!)
4. Aktive Strategie-Cronjobs & Log-Status

Laeuft sauber unter `/usr/bin/python3` (keine `.venv`-Pakete noetig!) und veraendert NIEMALS
eine Datei in `strategy_evo_lab/`.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from db_store import atomic_write_json, file_lock, load_json_strict

LAB_DIR = BASE_DIR / "strategy_evo_lab"
HL_RUNTIME_DIR = LAB_DIR / "hl_dryrun_runtime"
SHADOW_RUNTIME_DIR = LAB_DIR / "shadow_paper_runtime"
WMA_PORTFOLIO_FILE = BASE_DIR / "knowledge_base" / "shadow_paper_portfolio.json"
WMA_LOG_FILE = BASE_DIR / "shadow_wma233_8h.log"
EXPORT_JSON_PATH = BASE_DIR / "dashboard" / "evo_lab_status.json"
ALERT_STATE_FILE = BASE_DIR / "knowledge_base" / "evo_lab_alert_state.json"

CORE_SOURCE_FILES = (
    "shadow_paper.py",
    "engine.py",
    "strategies.py",
    "indicators.py",
    "p2_panel_hedged_weakness.py",
    "config.py",
    "data_loader.py",
    "p1_crypto_breadth.py",
    "sip_downloader.py",
)

HL_MAJORS = ("BTC", "ETH", "BNB", "XRP", "SOL")
EARLIEST_GATE_DATE = "2027-01-27"
GATE_TARGET_DAYS = 30

SLEEVE_META = {
    "SLEEVE_A_CRYPTO_MAJORS": {
        "label": "Krypto-Majors (F01_1D)",
        "short_label": "Majors F01",
        "role_label": "Primär-Hypothese",
        "universe_label": "5 Coins (BTC, ETH, BNB, XRP, SOL)",
        "description": "30-Tage-Donchian-Ausbruch (Long & Short, Tagesbasis), SL 1,5× ATR20, Gegensignal oder max. 10 Tage.",
        "hist_max_dd_pct": 8.80,
        "kill_switch_dd_pct": 13.20,
    },
    "SLEEVE_A_CRYPTO_CTRL": {
        "label": "Krypto-Altcoins Kontrolle",
        "short_label": "Altcoins (29)",
        "role_label": "Kontroll-Universum",
        "universe_label": "29 Altcoins (ohne EOSUSDT)",
        "description": "Identische F01_1D-Regel auf breiteren Altcoins als Überlebens- & Übertragbarkeits-Kontrolle gegen Majors.",
        "hist_max_dd_pct": 17.84,
        "kill_switch_dd_pct": 26.76,
    },
    "SLEEVE_B_US_SECTOR_MOM": {
        "label": "US-Aktien Sektor-Momentum",
        "short_label": "US-Sektor (143)",
        "role_label": "Explorativ",
        "universe_label": "143 US-Aktien (sektorneutral)",
        "description": "Sektorneutrales 180d-Momentum (10d Skip, 21d Rebalance): je Sektor Top-20% Long gegen Flop-20% Short.",
        "hist_max_dd_pct": 15.72,
        "kill_switch_dd_pct": 23.58,
    },
}

CRONJOB_SPECS = (
    {
        "id": "shadow_paper",
        "label": "Shadow-Paper Tracker v2.0",
        "match": "strategy_evo_lab.shadow_paper",
        "schedule": "02:20 Uhr täglich",
        "schedule_cron": "20 2 * * *",
        "description": "Aktualisiert 3 eingefrorene Papier-Sleeves (5 Majors, 29 Altcoins, 143 US-Aktien) & Binance-Funding.",
        "log_path": SHADOW_RUNTIME_DIR / "cron_shadow.log",
        "stale_hours": 36.0,
        "badge": "AKTIV (PAPIER)",
    },
    {
        "id": "hl_f01_adapter",
        "label": "Hyperliquid F01_1D Dry-Run",
        "match": "strategy_evo_lab.hl_f01_adapter",
        "schedule": "03:25 Uhr täglich",
        "schedule_cron": "25 3 * * *",
        "description": "Mainnet Read-Only: 1d-Kerzen, 1h-Funding, L2-Orderbuch-Slippage, Signalparität & 30-Tage-Gate.",
        "log_path": HL_RUNTIME_DIR / "cron_hl_dryrun.log",
        "stale_hours": 36.0,
        "badge": "READ-ONLY LOCK",
    },
    {
        "id": "wma233_8h",
        "label": "WMA233 8h Beobachtung",
        "match": "shadow_wma233_8h.py",
        "schedule": "00:05 / 08:05 / 16:05 Uhr",
        "schedule_cron": "5 0,8,16 * * *",
        "description": "Reiner Beobachtungs-Monitor (keine Orders, keine Strategie-Beförderung gemäß Opus-Audit).",
        "log_path": WMA_LOG_FILE,
        "stale_hours": 14.0,
        "badge": "NUR BEOBACHTUNG",
    },
)


def _read_json_safe(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _read_jsonl_safe(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except json.JSONDecodeError:
                    continue
    except Exception:
        return []
    return rows


def _read_log_info(path: Path, tail_lines: int = 20) -> Dict[str, Any]:
    if not path.exists():
        return {
            "exists": False,
            "path": str(path.relative_to(BASE_DIR)) if path.is_relative_to(BASE_DIR) else str(path),
            "size_bytes": 0,
            "mtime_utc": None,
            "age_hours": None,
            "tail": [],
        }
    try:
        st = path.stat()
        mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
        age_h = max(0.0, (datetime.now(timezone.utc) - mtime).total_seconds() / 3600.0)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        trimmed = [ln[:240] for ln in lines[-tail_lines:]]
        return {
            "exists": True,
            "path": str(path.relative_to(BASE_DIR)) if path.is_relative_to(BASE_DIR) else str(path),
            "size_bytes": int(st.st_size),
            "mtime_utc": mtime.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "age_hours": round(age_h, 2),
            "tail": trimmed,
        }
    except Exception:
        return {
            "exists": True,
            "path": str(path),
            "size_bytes": 0,
            "mtime_utc": None,
            "age_hours": None,
            "tail": [],
        }


def _read_crontab_text() -> str:
    try:
        res = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
        if res.returncode == 0:
            return res.stdout or ""
    except Exception:
        pass
    return ""


def _verify_freeze_hashes(
    lab_dir: Path,
    frozen_doc: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    if not frozen_doc:
        return {
            "freeze_integrity_ok": False,
            "freeze_hash_short": "MISSING",
            "freeze_mismatched_files": ["pre_registration_frozen.json"],
            "checked_files": 0,
        }
    expected_hashes = frozen_doc.get("code_hashes") or {}
    mismatched: List[str] = []
    checked = 0
    for fname in CORE_SOURCE_FILES:
        fpath = lab_dir / fname
        if not fpath.exists():
            mismatched.append(f"{fname} (fehlt)")
            continue
        actual = hashlib.sha256(fpath.read_bytes()).hexdigest()[:16]
        exp = expected_hashes.get(fname)
        checked += 1
        if exp is None or actual != exp:
            mismatched.append(fname)
    fhash = str(frozen_doc.get("freeze_hash", ""))
    return {
        "freeze_integrity_ok": len(mismatched) == 0 and checked == len(CORE_SOURCE_FILES),
        "freeze_hash_short": fhash[:16] if fhash else "UNBEKANNT",
        "freeze_mismatched_files": mismatched,
        "checked_files": checked,
    }


def _mean(vals: List[float]) -> Optional[float]:
    return round(sum(vals) / len(vals), 4) if vals else None


def _collect_hl_section(hl_dir: Path) -> Dict[str, Any]:
    st = _read_json_safe(hl_dir / "state.json")
    if not st:
        return {
            "initialized": False,
            "status": "CRITICAL",
            "alerts": ["Hyperliquid Adapter state.json fehlt oder ist nicht lesbar."],
            "gate_30d": {"target_days": GATE_TARGET_DAYS, "consecutive_clean_reconcile_days": 0, "progress_pct": 0.0, "gate_30d_passed": False},
        }

    parity_rows = _read_jsonl_safe(hl_dir / "signal_parity_log.jsonl")
    l2_rows = _read_jsonl_safe(hl_dir / "l2_slippage_log.jsonl")
    daily_rows = _read_jsonl_safe(hl_dir / "daily_log.jsonl")
    trades_rows = _read_jsonl_safe(hl_dir / "trades_log.jsonl")
    audit_rows = _read_jsonl_safe(hl_dir / "audit_events.jsonl")
    rec_rows = _read_jsonl_safe(hl_dir / "reconcile_log.jsonl")
    log_info = _read_log_info(hl_dir / "cron_hl_dryrun.log")

    # Signal-Parität exakt wie hl_f01_adapter.py aus dem Log ableiten
    p_total = 0
    p_mismatch = 0
    p_unexp = 0
    p_explained = 0
    latest_by_coin: Dict[str, Dict[str, Any]] = {}
    for rec in parity_rows:
        status = rec.get("status", "")
        if status == "BINANCE_CACHE_MISSING_OR_STALE":
            continue
        p_total += 1
        if status != "MATCH":
            p_mismatch += 1
        if status == "UNEXPLAINED_SIGNAL_MISMATCH":
            p_unexp += 1
        if status == "EXPLAINED_VENUE_PRICE_BOUNDARY":
            p_explained += 1
        coin = str(rec.get("coin", ""))
        if coin:
            prev = latest_by_coin.get(coin)
            if prev is None or int(rec.get("day", 0)) >= int(prev.get("day", 0)):
                latest_by_coin[coin] = rec

    # L2-Slippage Summary + jüngster Tag
    l2_vals: List[float] = []
    mod_vals: List[float] = []
    diff_vals: List[float] = []
    audit_days = set()
    exhausted = 0
    max_audit_day = 0
    for rec in l2_rows:
        if "l2_slippage_bps" in rec and "model_slippage_bps" in rec:
            lv = float(rec["l2_slippage_bps"])
            mv = float(rec["model_slippage_bps"])
            l2_vals.append(lv)
            mod_vals.append(mv)
            diff_vals.append(lv - mv)
            if rec.get("book_exhausted"):
                exhausted += 1
            if "audit_day" in rec:
                ad = int(rec["audit_day"])
                audit_days.add(ad)
                if ad > max_audit_day:
                    max_audit_day = ad

    latest_l2 = [r for r in l2_rows if int(r.get("audit_day", 0)) == max_audit_day] if max_audit_day else []
    latest_l2.sort(key=lambda r: (str(r.get("coin", "")), str(r.get("probe", ""))))

    consec = int(st.get("consecutive_clean_reconcile_days", 0))
    unexp_pos = int(st.get("unexplained_position_deviations", 0))
    halted = bool(st.get("halted", False))
    rec_halted = bool(st.get("reconcile_halted", False))
    pending_parity = list(st.get("pending_parity_days", []))
    gate_passed = (
        st.get("mode") == "PROSPECTIVE_DRY_RUN"
        and (not halted)
        and (not rec_halted)
        and consec >= GATE_TARGET_DAYS
        and unexp_pos == 0
        and p_unexp == 0
        and len(pending_parity) == 0
        and len(audit_days) >= GATE_TARGET_DAYS
        and exhausted == 0
    )

    open_pos_list = []
    for coin in sorted((st.get("open_positions") or {}).keys()):
        p = st["open_positions"][coin]
        open_pos_list.append({
            "coin": coin,
            "direction": int(p.get("direction", 0)),
            "entry_day": p.get("entry_day"),
            "entry_price": round(float(p.get("entry_price", 0.0)), 6),
            "init_sl": round(float(p.get("init_sl", 0.0)), 6),
            "hl_size": p.get("hl_size"),
            "hl_sl_price": p.get("hl_sl_price"),
            "notional_weight": round(float(p.get("notional_weight", 0.0)), 4),
            "hold_bars": int(p.get("hold_bars", 0)),
            "pending_exit": int(p.get("pending_exit", 0)),
            "cum_carry": round(float(p.get("cum_carry", 0.0)), 6),
        })

    alerts: List[str] = []
    hl_status = "OK"
    if halted:
        hl_status = "CRITICAL"
        alerts.append(f"Hyperliquid Adapter HALTED: {st.get('halt_reason') or 'Kill-Switch'}")
    if rec_halted:
        hl_status = "CRITICAL"
        alerts.append(f"Hyperliquid Reconciliation HALTED: {st.get('reconcile_halt_reason') or 'Abweichung'}")
    if unexp_pos > 0:
        hl_status = "CRITICAL"
        alerts.append(f"Hyperliquid: {unexp_pos} ungeklärte Positionsabweichung(en)")
    if p_unexp > 0:
        hl_status = "CRITICAL"
        alerts.append(f"Hyperliquid: {p_unexp} ungeklärte Signalabweichung(en) Binance ↔ HL")
    if hl_status == "OK":
        if st.get("daily_loss_blocked_day") is not None:
            hl_status = "WARNING"
            alerts.append(f"Hyperliquid: 2%-Tagesverlust-Stopp aktiv für {st.get('daily_loss_blocked_day')}")
        if pending_parity:
            hl_status = "WARNING"
            alerts.append(f"Hyperliquid: {len(pending_parity)} ausstehende Binance-Paritätsprüfung(en)")
        if exhausted > 0:
            hl_status = "WARNING"
            alerts.append(f"Hyperliquid: L2-Orderbuch bei {exhausted} Probe(n) erschöpft")

    latest_rec = rec_rows[-1] if rec_rows else None
    return {
        "initialized": True,
        "status": hl_status,
        "alerts": alerts,
        "schema_version": st.get("schema_version"),
        "strategy_id": st.get("strategy_id", "HL_F01_1D_V1"),
        "mode": st.get("mode", "UNKNOWN"),
        "mainnet_mode": st.get("mainnet_mode", "READ_ONLY_HARD_LOCKED"),
        "mainnet_capital_status": st.get("mainnet_capital_status", "LOCKED_REQUIRES_NEW_OPUS_RULING"),
        "anchor_day": st.get("anchor_day"),
        "last_processed_day": st.get("last_processed_day"),
        "days_tracked": int(st.get("days_tracked", 0)),
        "ref_equity_usd": float(st.get("ref_equity_usd", 10000.0)),
        "equity": round(float(st.get("equity", 1.0)), 6),
        "cum_return_pct": round((float(st.get("equity", 1.0)) - 1.0) * 100.0, 3),
        "current_dd_pct": round(float(st.get("current_dd", 0.0)) * 100.0, 3),
        "max_dd_pct": round(float(st.get("max_dd", 0.0)) * 100.0, 3),
        "gross_exposure": round(float(st.get("gross_exposure", 0.0)), 4),
        "open_count": len(open_pos_list),
        "open_positions": open_pos_list,
        "total_trades_closed": int(st.get("total_trades_closed", 0)),
        "cum_funding_real": round(float(st.get("cum_funding_real", 0.0)), 6),
        "cum_funding_model": round(float(st.get("cum_funding_model", 0.0)), 6),
        "cum_fees_slippage": round(float(st.get("cum_fees_slippage", 0.0)), 6),
        "halted": halted,
        "halt_reason": st.get("halt_reason", ""),
        "reconcile_halted": rec_halted,
        "reconcile_halt_reason": st.get("reconcile_halt_reason", ""),
        "daily_loss_blocked_day": st.get("daily_loss_blocked_day"),
        "parity_diverged_coins": list(st.get("parity_diverged_coins", [])),
        "pending_parity_days": pending_parity,
        "risk_limits": {
            "isolated_margin_only": True,
            "max_gross_exposure": 1.0,
            "daily_loss_stop_pct": 2.0,
            "kill_switch_dd_pct": 10.0,
            "reduce_only_exits": True,
        },
        "gate_30d": {
            "target_days": GATE_TARGET_DAYS,
            "consecutive_clean_reconcile_days": consec,
            "progress_pct": round(min(100.0, (consec / GATE_TARGET_DAYS) * 100.0), 1),
            "earliest_gate_date": EARLIEST_GATE_DATE,
            "unexplained_position_deviations": unexp_pos,
            "signal_parity_total": p_total,
            "signal_parity_mismatches": p_mismatch,
            "signal_parity_explained": p_explained,
            "unexplained_signal_mismatches": p_unexp,
            "avg_l2_slippage_bps": _mean(l2_vals),
            "max_l2_slippage_bps": round(max(l2_vals), 4) if l2_vals else None,
            "avg_model_slippage_bps": _mean(mod_vals),
            "l2_vs_model_diff_bps": _mean(diff_vals),
            "l2_probes_recorded": len(l2_vals),
            "l2_audit_days": len(audit_days),
            "book_exhausted_count": exhausted,
            "gate_30d_passed": gate_passed,
        },
        "latest_parity_rows": [latest_by_coin[c] for c in HL_MAJORS if c in latest_by_coin],
        "recent_parity_rows": list(reversed(parity_rows[-15:])),
        "latest_l2_rows": latest_l2,
        "recent_trades": list(reversed(trades_rows[-20:])),
        "recent_daily": daily_rows[-30:],
        "recent_audit_events": list(reversed(audit_rows[-15:])),
        "latest_shadow_reconcile": latest_rec,
        "cron_log": log_info,
        "all_trade_ids": [str(t.get("_id", "")) for t in trades_rows[-80:] if t.get("_id")],
    }


def _collect_shadow_section(sh_dir: Path, lab_dir: Path) -> Dict[str, Any]:
    st = _read_json_safe(sh_dir / "state.json")
    frozen = _read_json_safe(sh_dir / "pre_registration_frozen.json")
    freeze = _verify_freeze_hashes(lab_dir, frozen)
    log_info = _read_log_info(sh_dir / "cron_shadow.log")

    if not st:
        return {
            "initialized": False,
            "status": "CRITICAL",
            "alerts": ["Shadow-Paper Tracker v2.0 state.json fehlt oder ist nicht lesbar."],
            "freeze": freeze,
            "sleeves": [],
        }

    daily_rows = _read_jsonl_safe(sh_dir / "daily_log.jsonl")
    trades_rows = _read_jsonl_safe(sh_dir / "trades_log.jsonl")

    daily_by_sleeve: Dict[str, List[Dict[str, Any]]] = {}
    for row in daily_rows:
        sn = str(row.get("sleeve", ""))
        if sn:
            daily_by_sleeve.setdefault(sn, []).append({
                "day": row.get("day"),
                "equity": row.get("equity"),
                "day_net_ret": row.get("day_net_ret"),
                "current_dd": row.get("current_dd"),
                "halted": bool(row.get("halted", False)),
            })

    alerts: List[str] = []
    sh_status = "OK"
    if not freeze["freeze_integrity_ok"]:
        sh_status = "CRITICAL"
        alerts.append(
            f"Shadow-Paper Freeze-Hash Drift erkannt: {', '.join(freeze['freeze_mismatched_files'])}"
        )

    sleeves_out: List[Dict[str, Any]] = []
    raw_sleeves = st.get("sleeves") or {}
    for sname in ("SLEEVE_A_CRYPTO_MAJORS", "SLEEVE_A_CRYPTO_CTRL", "SLEEVE_B_US_SECTOR_MOM"):
        s_st = raw_sleeves.get(sname)
        if not isinstance(s_st, dict):
            continue
        meta = SLEEVE_META[sname]
        eq = float(s_st.get("equity", 1.0))
        cur_dd_pct = float(s_st.get("current_dd", 0.0)) * 100.0
        max_dd_pct = float(s_st.get("max_dd", 0.0)) * 100.0
        lim_pct = float(meta["kill_switch_dd_pct"])
        dd_usage = min(100.0, (cur_dd_pct / lim_pct) * 100.0) if lim_pct > 0 else 0.0
        halted = bool(s_st.get("halted", False))
        sig_dev = int(s_st.get("signal_deviations", 0))

        if halted:
            sh_status = "CRITICAL"
            alerts.append(f"Shadow-Sleeve {meta['short_label']} HALTED: {s_st.get('halt_reason') or 'Kill-Switch'}")
        elif sig_dev > 0:
            sh_status = "CRITICAL"
            alerts.append(f"Shadow-Sleeve {meta['short_label']}: {sig_dev} Signal-Abweichung(en)")

        preview: List[Dict[str, Any]] = []
        if "open_positions" in s_st and isinstance(s_st["open_positions"], dict):
            open_count = len(s_st["open_positions"])
            for sym in sorted(s_st["open_positions"].keys())[:12]:
                p = s_st["open_positions"][sym]
                preview.append({
                    "symbol": sym,
                    "direction": int(p.get("direction", 0)),
                    "weight": round(float(p.get("notional_weight", 0.0)), 4),
                    "entry_day": p.get("entry_day"),
                    "entry_price": round(float(p.get("entry_price", 0.0)), 4),
                    "hold_bars": int(p.get("hold_bars", 0)),
                })
        else:
            weights = s_st.get("weights") or {}
            open_count = len(weights)
            sorted_w = sorted(weights.items(), key=lambda kv: float(kv[1]), reverse=True)
            top_long = [(s, float(w)) for s, w in sorted_w if float(w) > 0][:6]
            top_short = [(s, float(w)) for s, w in reversed(sorted_w) if float(w) < 0][:6]
            for sym, w in top_long + top_short:
                preview.append({"symbol": sym, "direction": 1 if w > 0 else -1, "weight": round(w, 4)})

        sleeves_out.append({
            "id": sname,
            "label": meta["label"],
            "short_label": meta["short_label"],
            "role_label": meta["role_label"],
            "universe_label": meta["universe_label"],
            "description": meta["description"],
            "equity": round(eq, 6),
            "cum_return_pct": round((eq - 1.0) * 100.0, 3),
            "current_dd_pct": round(cur_dd_pct, 3),
            "max_dd_pct": round(max_dd_pct, 3),
            "hist_max_dd_pct": meta["hist_max_dd_pct"],
            "kill_switch_dd_pct": lim_pct,
            "dd_usage_pct": round(dd_usage, 1),
            "days_tracked": int(s_st.get("days_tracked", 0)),
            "last_processed_day": s_st.get("last_processed_day"),
            "open_count": open_count,
            "open_positions_preview": preview,
            "total_trades_closed": int(s_st.get("total_trades_closed", 0)),
            "total_rebalances": int(s_st.get("total_rebalances", 0)),
            "cum_fees_slippage": round(float(s_st.get("cum_fees_slippage", 0.0)), 6),
            "cum_funding_real": round(float(s_st.get("cum_funding_real", 0.0)), 6),
            "cum_funding_model": round(float(s_st.get("cum_funding_model", 0.0)), 6),
            "cum_borrow_cost": round(float(s_st.get("cum_borrow_cost", 0.0)), 6),
            "signal_deviations": sig_dev,
            "halted": halted,
            "halt_reason": s_st.get("halt_reason", ""),
        })

    return {
        "initialized": True,
        "status": sh_status,
        "alerts": alerts,
        "run_mode": st.get("run_mode", "UNKNOWN"),
        "anchor_day": st.get("anchor_day"),
        "initialized_at_utc": st.get("initialized_at_utc"),
        "git_commit": str(st.get("git_commit", ""))[:12],
        "git_clean_at_init": bool(st.get("git_clean_at_init", False)),
        "freeze": freeze,
        "sleeves": sleeves_out,
        "recent_trades": list(reversed(trades_rows[-25:])),
        "recent_daily_by_sleeve": {k: v[-30:] for k, v in daily_by_sleeve.items()},
        "cron_log": log_info,
        "all_trade_ids": [str(t.get("_id", "")) for t in trades_rows[-100:] if t.get("_id")],
    }


def _collect_wma_section(wma_file: Path, wma_log: Path) -> Dict[str, Any]:
    raw = _read_json_safe(wma_file) or {}
    m = raw.get("metrics") or {}
    h = raw.get("wma233_8h_health") or {}
    return {
        "status_badge": "NUR BEOBACHTUNG — KEINE ORDERS",
        "updated_at": raw.get("updated_at"),
        "active_count": int(m.get("active_count", 0)),
        "total_trades": int(m.get("total_trades", 0)),
        "win_rate_pct": float(m.get("win_rate_pct", 0.0)),
        "total_r": float(h.get("total_r", m.get("total_r", 0.0))),
        "expectancy_r": float(h.get("expectancy_r", m.get("expectancy_r", 0.0))),
        "max_dd_r": float(h.get("max_dd_r", 0.0)),
        "kill_switch_triggered": bool(h.get("kill_switch_triggered", False)),
        "pilot_eligible": bool(h.get("pilot_eligible", False)),
        "cron_log": _read_log_info(wma_log, tail_lines=12),
    }


def _collect_cronjobs(hl_days_tracked: int, sh_days_tracked: int) -> Tuple[List[Dict[str, Any]], List[str]]:
    cron_txt = _read_crontab_text()
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for spec in CRONJOB_SPECS:
        active = spec["match"] in cron_txt
        linfo = _read_log_info(spec["log_path"], tail_lines=16)
        stale = False
        if active and linfo["exists"] and linfo["age_hours"] is not None:
            if spec["id"] == "hl_f01_adapter" and hl_days_tracked == 0:
                stale = False
            elif spec["id"] == "shadow_paper" and sh_days_tracked == 0:
                stale = False
            else:
                stale = float(linfo["age_hours"]) > float(spec["stale_hours"])
        if not active:
            warnings.append(f"Cronjob fehlt in crontab: {spec['label']}")
        elif stale:
            warnings.append(f"Cronjob-Log veraltet ({linfo['age_hours']}h): {spec['label']}")
        items.append({
            "id": spec["id"],
            "label": spec["label"],
            "schedule": spec["schedule"],
            "schedule_cron": spec["schedule_cron"],
            "description": spec["description"],
            "badge": spec["badge"],
            "active_in_cron": active,
            "stale": stale,
            "log": linfo,
        })
    return items, warnings


def collect_evo_lab_snapshot(
    hl_dir: Path = HL_RUNTIME_DIR,
    sh_dir: Path = SHADOW_RUNTIME_DIR,
    lab_dir: Path = LAB_DIR,
    wma_file: Path = WMA_PORTFOLIO_FILE,
    wma_log: Path = WMA_LOG_FILE,
) -> Dict[str, Any]:
    hl = _collect_hl_section(hl_dir)
    shadow = _collect_shadow_section(sh_dir, lab_dir)
    wma = _collect_wma_section(wma_file, wma_log)
    sh_days = max([s["days_tracked"] for s in shadow.get("sleeves", [])], default=0)
    cronjobs, cron_warnings = _collect_cronjobs(int(hl.get("days_tracked", 0)), int(sh_days))

    alerts_active: List[str] = list(hl.get("alerts", [])) + list(shadow.get("alerts", [])) + cron_warnings
    if hl["status"] == "CRITICAL" or shadow["status"] == "CRITICAL":
        overall = "CRITICAL"
    elif hl["status"] == "WARNING" or shadow["status"] == "WARNING" or cron_warnings:
        overall = "WARNING"
    else:
        overall = "OK"

    # Prüfe Telegram-Konfigurationsstatus (ohne Token auszugeben!)
    tg_configured = False
    admin_count = 0
    try:
        from telegram_bot import load_config as load_tg_config
        tg_cfg = load_tg_config()
        tg_configured = bool(tg_cfg.get("bot_token") and tg_cfg.get("admin_chat_ids"))
        admin_count = len(tg_cfg.get("admin_chat_ids") or [])
    except Exception:
        pass

    return {
        "schema_version": "evo_lab_monitor_v1.0",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall_status": overall,
        "alerts_active": alerts_active,
        "opus_governance": {
            "hl_dryrun": "FREIGEGEBEN",
            "testnet_orders": "GATED (T-1..T-6)",
            "mainnet_capital": "GESPERRT",
            "wma233_8h": "NUR BEOBACHTUNG",
        },
        "telegram_alerts": {
            "configured": tg_configured,
            "admin_recipients": admin_count,
            "commands": ["/evo", "/hl", "/shadow"],
        },
        "hyperliquid": hl,
        "shadow_paper": shadow,
        "wma233_8h": wma,
        "cronjobs": cronjobs,
    }


def _strip_internal_fields(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Entfernt interne Dedup-ID-Listen vor dem Export ins Dashboard-JSON."""
    out = json.loads(json.dumps(snapshot))
    if isinstance(out.get("hyperliquid"), dict):
        out["hyperliquid"].pop("all_trade_ids", None)
    if isinstance(out.get("shadow_paper"), dict):
        out["shadow_paper"].pop("all_trade_ids", None)
    return out


def export_evo_lab_dashboard_json(out_path: Path = EXPORT_JSON_PATH) -> Dict[str, Any]:
    snap = _strip_internal_fields(collect_evo_lab_snapshot())
    with file_lock(out_path):
        atomic_write_json(out_path, snap, indent=2)
    return snap


# ---------------------------------------------------------------------------
# Telegram Admin Alerts & Report Formatting
# ---------------------------------------------------------------------------

def _load_alert_state(state_path: Path) -> Dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_alert_state(state_path: Path, state: Dict[str, Any]) -> None:
    with file_lock(state_path):
        atomic_write_json(state_path, state, indent=2)


def _default_telegram_send(text: str) -> int:
    from telegram_bot import TelegramAPI, load_config as load_tg_config
    cfg = load_tg_config()
    token = cfg.get("bot_token")
    admin_cids = cfg.get("admin_chat_ids", [])
    if not token or not admin_cids:
        return 0
    api = TelegramAPI(token)
    sent = 0
    for cid in admin_cids:
        try:
            api.send_message(cid, text, parse_mode="HTML")
            sent += 1
        except Exception as exc:
            print(f"[EVO ALERT] Telegram Versandfehler an {cid}: {exc}", flush=True)
    return sent


def check_and_send_evo_lab_telegram_alerts(
    snapshot: Optional[Dict[str, Any]] = None,
    daily_summary: bool = False,
    dry_run: bool = False,
    seed_only: bool = False,
    state_path: Path = ALERT_STATE_FILE,
    send_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    snap = snapshot if snapshot is not None else collect_evo_lab_snapshot()
    prev = _load_alert_state(state_path)
    hl = snap.get("hyperliquid") or {}
    sh = snap.get("shadow_paper") or {}
    gate = hl.get("gate_30d") or {}
    freeze = sh.get("freeze") or {}

    cur_hl_halted = bool(hl.get("halted", False))
    cur_hl_rec_halted = bool(hl.get("reconcile_halted", False))
    cur_hl_block_day = hl.get("daily_loss_blocked_day")
    cur_unexp_pos = int(gate.get("unexplained_position_deviations", 0))
    cur_unexp_sig = int(gate.get("unexplained_signal_mismatches", 0))
    cur_explained_sig = int(gate.get("signal_parity_explained", 0))
    cur_gate_passed = bool(gate.get("gate_30d_passed", False))
    cur_freeze_ok = bool(freeze.get("freeze_integrity_ok", False))
    cur_sh_halts = {s["id"]: bool(s.get("halted", False)) for s in (sh.get("sleeves") or [])}
    cur_hl_trade_ids = list(hl.get("all_trade_ids") or [])
    cur_sh_trade_ids = list(sh.get("all_trade_ids") or [])
    cur_hl_last_day = int(hl.get("last_processed_day") or 0)
    cur_sh_last_day = max([int(s.get("last_processed_day") or 0) for s in (sh.get("sleeves") or [])], default=0)
    cur_digest_day = max(cur_hl_last_day, cur_sh_last_day)

    messages: List[str] = []

    if not seed_only:
        # 1. CRITICAL Alerts
        if cur_hl_halted and not prev.get("hl_halted", False):
            messages.append(
                f"🚨 <b>CRITICAL: Hyperliquid F01_1D HALTED</b>\n"
                f"Grund: <code>{html.escape(str(hl.get('halt_reason') or 'Kill-Switch'))}</code>\n"
                f"Mainnet-Kapital bleibt GESPERRT. Prüfe <code>/evo</code>."
            )
        if cur_hl_rec_halted and not prev.get("hl_reconcile_halted", False):
            messages.append(
                f"🚨 <b>CRITICAL: Hyperliquid Reconciliation HALT</b>\n"
                f"Grund: <code>{html.escape(str(hl.get('reconcile_halt_reason') or 'Abweichung'))}</code>\n"
                f"Neue Dry-Run-Entries gestoppt. Prüfe <code>/evo</code>."
            )
        prev_sh_halts = prev.get("shadow_halts") or {}
        for sid, is_h in cur_sh_halts.items():
            if is_h and not prev_sh_halts.get(sid, False):
                s_obj = next((x for x in sh.get("sleeves", []) if x["id"] == sid), {})
                messages.append(
                    f"🚨 <b>CRITICAL: Shadow-Paper {html.escape(s_obj.get('short_label', sid))} HALTED</b>\n"
                    f"Grund: <code>{html.escape(str(s_obj.get('halt_reason') or 'Kill-Switch'))}</code>"
                )
        if (not cur_freeze_ok) and prev.get("freeze_integrity_ok", True):
            bad = ", ".join(freeze.get("freeze_mismatched_files") or ["unbekannt"])
            messages.append(
                f"🚨 <b>CRITICAL: Shadow-Paper Freeze-Hash Drift!</b>\n"
                f"Geänderte Dateien: <code>{html.escape(bad)}</code>"
            )
        if cur_unexp_pos > int(prev.get("unexplained_position_deviations", 0)):
            messages.append(
                f"🚨 <b>CRITICAL: Ungeklärte HL-Positionsabweichung</b>\n"
                f"Zähler: {prev.get('unexplained_position_deviations', 0)} → <b>{cur_unexp_pos}</b>"
            )
        if cur_unexp_sig > int(prev.get("unexplained_signal_mismatches", 0)):
            messages.append(
                f"🚨 <b>CRITICAL: Ungeklärte Signalabweichung Binance ↔ HL</b>\n"
                f"Zähler: {prev.get('unexplained_signal_mismatches', 0)} → <b>{cur_unexp_sig}</b>"
            )
        if cur_hl_block_day and cur_hl_block_day != prev.get("hl_daily_loss_blocked_day"):
            messages.append(
                f"⚠️ <b>Hyperliquid 2%-Tagesverlust-Stopp ausgelöst</b>\n"
                f"Neue Entries gesperrt für Tag <code>{cur_hl_block_day}</code> (Schutz-Stops bleiben aktiv)."
            )

        # 2. EVENT Alerts (neue Trades, Boundary-Mismatch, 30-Tage-Gate)
        seen_hl_trades = set(prev.get("seen_hl_trade_ids") or [])
        new_hl_trades = [t for t in (hl.get("recent_trades") or []) if str(t.get("_id", "")) and str(t.get("_id", "")) not in seen_hl_trades]
        if new_hl_trades:
            lines = ["⚡ <b>Hyperliquid F01_1D Dry-Run — Neue Trade-Events</b>"]
            for t in new_hl_trades[:6]:
                dir_txt = "LONG" if int(t.get("direction", 0)) == 1 else "SHORT"
                ev = t.get("event", "TRADE")
                coin = html.escape(str(t.get("coin", "?")))
                if ev == "OPEN":
                    lines.append(f"• <b>OPEN {dir_txt} {coin}</b> @ {t.get('entry_price')} (SL {t.get('hl_sl_price')}, Sz {t.get('hl_size')})")
                else:
                    lines.append(f"• <b>CLOSE {dir_txt} {coin}</b> ({t.get('exit_reason')}) {float(t.get('net_r', 0.0)):+.2f}R")
            messages.append("\n".join(lines))

        seen_sh_trades = set(prev.get("seen_shadow_trade_ids") or [])
        new_sh_trades = [t for t in (sh.get("recent_trades") or []) if str(t.get("_id", "")) and str(t.get("_id", "")) not in seen_sh_trades]
        if new_sh_trades:
            lines = ["🧪 <b>Shadow-Paper v2.0 — Neue Trade-Events</b>"]
            for t in new_sh_trades[:6]:
                dir_txt = "LONG" if int(t.get("direction", 0)) == 1 else "SHORT"
                ev = t.get("event", "TRADE")
                sym = html.escape(str(t.get("symbol", "?")))
                sl_short = "Majors" if t.get("sleeve") == "SLEEVE_A_CRYPTO_MAJORS" else "AltCtrl"
                if ev == "OPEN":
                    lines.append(f"• [{sl_short}] <b>OPEN {dir_txt} {sym}</b> @ {t.get('entry_price')}")
                else:
                    lines.append(f"• [{sl_short}] <b>CLOSE {dir_txt} {sym}</b> ({t.get('exit_reason')}) {float(t.get('net_r', 0.0)):+.2f}R")
            messages.append("\n".join(lines))

        if cur_explained_sig > int(prev.get("signal_parity_explained", 0)):
            messages.append(
                f"ℹ️ <b>Binance ↔ HL Grenzfall-Signalabweichung (erklärt)</b>\n"
                f"Anzahl: {prev.get('signal_parity_explained', 0)} → <b>{cur_explained_sig}</b> (innerhalb 25/50 bps Cap)."
            )

        if cur_gate_passed and not prev.get("gate_30d_passed", False):
            messages.append(
                "🎯 <b>Hyperliquid 30-Tage-Technik-Gate BESTANDEN!</b>\n"
                "Mainnet-Kapital bleibt weiterhin <b>GESPERRT</b> bis zu einem neuen Claude-Opus-Ruling."
            )

        # 3. Daily Summary (höchstens 1× pro neuem Tag)
        prev_digest_day = int(prev.get("last_summary_day", 0))
        if daily_summary and cur_digest_day > prev_digest_day:
            txt, _ = format_evo_lab_telegram_report(snap)
            messages.append("🌅 <b>Täglicher Evo-Lab &amp; Hyperliquid Report</b>\n\n" + txt)

    sender = send_fn if send_fn is not None else _default_telegram_send
    sent_count = 0
    if not dry_run and not seed_only:
        for msg in messages:
            sent_count += int(sender(msg))

    if not dry_run:
        new_state = {
            "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hl_halted": cur_hl_halted,
            "hl_reconcile_halted": cur_hl_rec_halted,
            "hl_daily_loss_blocked_day": cur_hl_block_day,
            "shadow_halts": cur_sh_halts,
            "freeze_integrity_ok": cur_freeze_ok,
            "unexplained_position_deviations": cur_unexp_pos,
            "unexplained_signal_mismatches": cur_unexp_sig,
            "signal_parity_explained": cur_explained_sig,
            "gate_30d_passed": cur_gate_passed,
            "seen_hl_trade_ids": cur_hl_trade_ids[-200:],
            "seen_shadow_trade_ids": cur_sh_trade_ids[-200:],
            "last_summary_day": cur_digest_day if (seed_only or (daily_summary and cur_digest_day > int(prev.get("last_summary_day", 0)))) else int(prev.get("last_summary_day", 0)),
        }
        _save_alert_state(state_path, new_state)

    return {
        "dry_run": dry_run,
        "seed_only": seed_only,
        "messages_prepared": len(messages),
        "messages_sent": sent_count,
        "messages": messages if dry_run else [],
    }


def format_evo_lab_telegram_report(snapshot: Optional[Dict[str, Any]] = None) -> Tuple[str, Dict[str, Any]]:
    snap = snapshot if snapshot is not None else collect_evo_lab_snapshot()
    hl = snap.get("hyperliquid") or {}
    gate = hl.get("gate_30d") or {}
    sh = snap.get("shadow_paper") or {}
    freeze = sh.get("freeze") or {}
    wma = snap.get("wma233_8h") or {}

    icon = {"OK": "🟢", "WARNING": "🟡", "CRITICAL": "🔴"}.get(snap.get("overall_status", "OK"), "⚪")
    consec = int(gate.get("consecutive_clean_reconcile_days", 0))
    p_tot = int(gate.get("signal_parity_total", 0))
    p_mis = int(gate.get("signal_parity_mismatches", 0))
    l2_avg = gate.get("avg_l2_slippage_bps")
    mod_avg = gate.get("avg_model_slippage_bps")
    l2_txt = f"{l2_avg:.2f} vs. {mod_avg:.2f} bps" if (l2_avg is not None and mod_avg is not None) else "n/a"

    lines = [
        f"{icon} <b>Hyperliquid &amp; Shadow-Lab Status</b>",
        f"<i>Stand: {html.escape(str(snap.get('generated_at_utc', ''))[:16])} UTC · Mainnet-Kapital: GESPERRT</i>",
        "",
        "⚡ <b>Hyperliquid F01_1D (Read-Only Dry-Run)</b>",
        f"• Gate: <b>{consec}/{GATE_TARGET_DAYS} Tage</b> (frühestens {EARLIEST_GATE_DATE})",
        f"• Rendite: <b>{float(hl.get('cum_return_pct', 0.0)):+.2f}%</b> · DD: {float(hl.get('current_dd_pct', 0.0)):.2f}% / 10%",
        f"• Signalparität: <b>{p_tot - p_mis}/{p_tot} MATCH</b> (ungeklärt: {int(gate.get('unexplained_signal_mismatches', 0))})",
        f"• L2-Slippage: <b>{l2_txt}</b> · Offen: {int(hl.get('open_count', 0))}",
        f"• Status: {'🔴 HALT' if (hl.get('halted') or hl.get('reconcile_halted')) else '🟢 Aktiv (gesperrt für Orders)'}",
        "",
        f"🧪 <b>Shadow-Paper v2.0</b> (Freeze <code>{html.escape(str(freeze.get('freeze_hash_short', '?')))}</code> · {'✅ intakt' if freeze.get('freeze_integrity_ok') else '🚨 DRIFT!'})",
    ]
    for s in sh.get("sleeves") or []:
        s_icon = "🔴" if s.get("halted") else "🟢"
        lines.append(
            f"• {s_icon} {html.escape(s['short_label'])}: <b>{float(s['cum_return_pct']):+.2f}%</b> · "
            f"{int(s['days_tracked'])}d · {int(s['open_count'])} offen"
        )
    lines.extend([
        "",
        f"👁️ <b>WMA233 8h</b> <i>(nur Beobachtung)</i>: {int(wma.get('total_trades', 0))} Trades · {float(wma.get('total_r', 0.0)):+.2f}R",
    ])

    alerts = snap.get("alerts_active") or []
    if alerts:
        lines.append("")
        lines.append("⚠️ <b>Aktive Hinweise:</b>")
        for a in alerts[:4]:
            lines.append(f"• {html.escape(a)}")

    kb = {
        "inline_keyboard": [
            [{"text": "🔄 Aktualisieren", "callback_data": "admin_evo_lab_status"}],
            [
                {"text": "🏥 System-Health", "callback_data": "admin_health_check"},
                {"text": "🔙 Admin-Panel", "callback_data": "menu_admin_hub"},
            ],
        ]
    }
    return "\n".join(lines), kb


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Hyperliquid & Shadow-Lab Monitor + Telegram Admin Alerts")
    parser.add_argument("--export-json", action="store_true", help="Write dashboard/evo_lab_status.json atomically")
    parser.add_argument("--check-alerts", action="store_true", help="Check & dispatch Telegram admin alerts")
    parser.add_argument("--daily-summary", action="store_true", help="Include once-daily digest if new day processed")
    parser.add_argument("--seed-alerts", action="store_true", help="Initialize alert baseline without sending messages")
    parser.add_argument("--dry-run", action="store_true", help="Do not send Telegram messages or update alert state")
    parser.add_argument("--sync-r2", action="store_true", help="Upload updated JSONs to Cloudflare R2 if enabled")
    parser.add_argument("--print-status", action="store_true", help="Print compact status JSON")
    args = parser.parse_args(argv)

    snap = collect_evo_lab_snapshot()
    if args.export_json:
        exported = _strip_internal_fields(snap)
        with file_lock(EXPORT_JSON_PATH):
            atomic_write_json(EXPORT_JSON_PATH, exported, indent=2)
    if args.check_alerts or args.seed_alerts:
        res = check_and_send_evo_lab_telegram_alerts(
            snapshot=snap,
            daily_summary=args.daily_summary,
            dry_run=args.dry_run,
            seed_only=args.seed_alerts,
        )
        if args.dry_run or args.seed_alerts:
            print(json.dumps(res, indent=2, ensure_ascii=False))
    if args.sync_r2:
        try:
            from cloudflare_r2_sync import sync_trading_to_r2
            print(json.dumps(sync_trading_to_r2(), ensure_ascii=False))
        except Exception as exc:
            print(f"[EVO R2 WARN] {exc}", flush=True)
    if args.print_status or not any((args.export_json, args.check_alerts, args.seed_alerts, args.sync_r2)):
        print(json.dumps(_strip_internal_fields(snap), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
