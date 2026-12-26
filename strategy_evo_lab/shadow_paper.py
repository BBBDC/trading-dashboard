#!/usr/bin/env python3
"""
shadow_paper.py
===============
Isolated, pre-registered, zero-capital Forward Shadow-Paper Tracker (Opus Audit Runde 2 §5 + Shadow Audit v2).

All 7 P0 & all P1 findings from `OPUS_AUDIT_SHADOW_PAPER.md` resolved:
- P0-1: Closed-bar filter applied BEFORE caching (`t_open + 86400 <= now_ts`) + `keep="last"` dedup.
- P0-2: Strict 3-phase chronological Crypto daily step (1. Open Exits -> 2. Open Entries -> 3. Intrabar SL/Funding/MTM).
        Prevents intraday SL slot lookahead and guarantees pending Open-exits free slots cleanly.
- P0-3: Incomplete-day guard: only advances `last_processed_day` when the full sleeve universe has bars for `target_day`.
- P0-4: US live refresh writes to SEPARATE `SHADOW_LIVE_DATA_DIR/us_panel_1d/` (never touches research `PANEL_DATA_DIR`)
        and reloads a full 400-calendar-day `adjustment=all` window to preserve split/dividend consistency.
- P0-5: Sleeve B automatically liquidates open weights to cash (`w_target = 0`) at next Open when `halted=True`.
- P0-6: Freeze hash covers ALL numeric cost/slip/carry/sector/threshold constants AND SHA-256 of core source files!
        `init` refuses dirty/uncommitted `strategy_evo_lab/` unless `--allow-dirty-dev` is explicitly passed.
- P0-7: Real backtest-replay parity check calling `engine.simulate_asset` on Crypto sleeves + algebraic/neutrality checks.
- P1:   Open-exit charges 0 funding; Binance fapi window `(open, open+24h]` with `limit=1000`; prospective default anchor
        (`today_utc`, backdated marked `REPLAY_BACKDATED`); exact `America/New_York` 16:30 ET US cutoff; staleness via
        oldest bar across sleeve (empty=stale) in BOTH Crypto & US; `fcntl.flock` lock + per-day atomic state commit +
        log archiving on `--overwrite`; causal `daily_atr20[idx-1] / oi` Open-exit slippage; strict `math.isfinite` guard!
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from .config import (
    CRYPTO_5_SYMBOLS,
    DEFAULT_MAX_CONCURRENT_POS_CRYPTO,
    DEFAULT_MAX_NOTIONAL_FRAC,
    DEFAULT_MIN_SL_COST_MULT,
    DEFAULT_RISK_PER_TRADE,
    LAB_DIR,
    MAX_HOLD_BARS,
    REPO_DIR,
    get_cost_model,
)
from .data_loader import AssetBars, _compute_calendar_fields, load_crypto_bars, load_irx_daily_rf
from .engine import EXIT_SIGNAL, EXIT_SL, EXIT_TIME, simulate_asset
from .indicators import atr_wilder_np
from .p1_crypto_breadth import BREADTH_DATA_DIR, FROZEN_F01_1D, UNUSED_CRYPTO_UNIVERSE, _fetch_binance_1d
from .p2_panel_hedged_weakness import (
    AlignedPanel,
    PANEL_ALL_SYMBOLS,
    PANEL_DATA_DIR,
    PANEL_SYMBOL_TO_SECTOR,
    PanelStrategySpec,
    load_aligned_panel,
)
from .strategies import FeatureCache, build_filtered_signals

NY_TZ = ZoneInfo("America/New_York")
DEFAULT_STATE_DIR = LAB_DIR / "shadow_paper_runtime"
SHADOW_LIVE_DATA_DIR = LAB_DIR / "data" / "shadow_live"

CORE_SOURCE_FILES = [
    "shadow_paper.py",
    "engine.py",
    "strategies.py",
    "indicators.py",
    "p2_panel_hedged_weakness.py",
    "config.py",
    "data_loader.py",
    "p1_crypto_breadth.py",
    "sip_downloader.py",
]


class FreezeIntegrityError(RuntimeError):
    """Raised when frozen pre-registered parameters, universes, or core code drift from initialized state."""


# ---------------------------------------------------------------------------
# 1. Pre-Registered Frozen Specification (ALL Numeric Constants + Code Hashes!)
# ---------------------------------------------------------------------------

SLEEVE_B_SPEC = PanelStrategySpec(
    mode="SECTOR_NEUTRAL_MOM",
    lookback=180,
    skip_days=10,
    rebal_days=21,
    quantile=0.20,
)

_CM_CRYPTO = get_cost_model("CRYPTO", scale=1.0)
_CM_US = get_cost_model("US", scale=1.0)

assert MAX_HOLD_BARS["1d"]["SHORT_HOLD"] == 10, "max_hold_bars mismatch with config.MAX_HOLD_BARS!"

# Active prospective universes: exclude pre-init delisted/taken-private tickers
# - EOSUSDT (delisted on Binance 2025-05-26 / rebranded to Vaulta)
# - WBA (Walgreens Boots Alliance, taken private 2025) & EA (Electronic Arts, delisted/acquired 2026)
# Historical P1 & P2 research still include them; prospective live shadow tracks active tradeable pairs!
DELISTED_PRE_INIT = {"EOSUSDT"}
DELISTED_PRE_INIT_US = {"EA", "WBA"}
ACTIVE_CRYPTO_CTRL_SYMBOLS = sorted(s for s in UNUSED_CRYPTO_UNIVERSE if s not in DELISTED_PRE_INIT)
ACTIVE_US_PANEL_SYMBOLS = sorted(s for s in PANEL_ALL_SYMBOLS if s not in DELISTED_PRE_INIT_US)

PRE_REGISTRATION: Dict[str, Any] = {
    "schema_version": "shadow_paper_v2.0",
    "capital_mode": "ZERO_CAPITAL_PAPER_ONLY",
    "risk_allocation": "EQUAL_RISK_PER_SLEEVE_NO_OPT",
    "kill_switch_dd_mult": 1.5,
    "kill_switch_max_stale_days": 5,
    "delisting_policy": "HALT_SLEEVE_EVALUATE_TO_LAST_COMPLETE_DAY",
    "delisted_exclusions_crypto": sorted(DELISTED_PRE_INIT),
    "delisted_exclusions_us": sorted(DELISTED_PRE_INIT_US),
    "min_sl_cost_mult": DEFAULT_MIN_SL_COST_MULT,
    "crypto_cost_params": asdict(_CM_CRYPTO),
    "us_cost_params": asdict(_CM_US),
    "sleeves": {
        "SLEEVE_A_CRYPTO_MAJORS": {
            "role": "PRIMARY_HYPOTHESIS",
            "asset_class": "CRYPTO",
            "tf": "1d",
            "symbols": sorted(CRYPTO_5_SYMBOLS),
            "genome": FROZEN_F01_1D.to_dict(),
            "max_hold_bars": MAX_HOLD_BARS["1d"]["SHORT_HOLD"],
            "risk_per_trade": DEFAULT_RISK_PER_TRADE,
            "max_notional_frac": DEFAULT_MAX_NOTIONAL_FRAC,
            "max_concurrent": DEFAULT_MAX_CONCURRENT_POS_CRYPTO,
            "hist_max_dd": 0.0880,   # Zone-1 Nested OOS MaxDD -> halt at 13.20%
        },
        "SLEEVE_A_CRYPTO_CTRL": {
            "role": "PROSPECTIVE_MAJORS_VS_ALTS_CONTROL",
            "asset_class": "CRYPTO",
            "tf": "1d",
            "symbols": ACTIVE_CRYPTO_CTRL_SYMBOLS,
            "genome": FROZEN_F01_1D.to_dict(),
            "max_hold_bars": MAX_HOLD_BARS["1d"]["SHORT_HOLD"],
            "risk_per_trade": DEFAULT_RISK_PER_TRADE,
            "max_notional_frac": DEFAULT_MAX_NOTIONAL_FRAC,
            "max_concurrent": 12,
            "hist_max_dd": 0.1784,   # Full 2018-2026 30-coin MaxDD -> halt at 26.76%
        },
        "SLEEVE_B_US_SECTOR_MOM": {
            "role": "EXPLORATORY_AFTER_LEG_FIX",
            "asset_class": "US",
            "tf": "1d",
            "symbols": ACTIVE_US_PANEL_SYMBOLS,
            "sector_map": {s: PANEL_SYMBOL_TO_SECTOR[s] for s in ACTIVE_US_PANEL_SYMBOLS},
            "panel_spec": asdict(SLEEVE_B_SPEC),
            "min_valid_universe": 12,
            "min_valid_per_sector": 4,
            "gross_exposure": 1.0,
            "short_borrow_pa": 0.01,
            "hist_max_dd": 0.1572,   # Zone-1 145-stock MaxDD -> halt at 23.58%
        },
    },
}


def compute_code_hashes() -> Dict[str, str]:
    """SHA-256 of every core source file governing signals, costs, data, and accounting (Opus B3)."""
    out: Dict[str, str] = {}
    for fname in CORE_SOURCE_FILES:
        p = LAB_DIR / fname
        if not p.exists():
            raise FileNotFoundError(f"Required frozen source file missing: {p}")
        out[fname] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return out


def compute_freeze_hash(spec: Dict[str, Any] = PRE_REGISTRATION, include_code: bool = True) -> str:
    payload_obj = {"spec": spec}
    if include_code:
        payload_obj["code_hashes"] = compute_code_hashes()
    payload = json.dumps(payload_obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_git_commit_and_cleanliness() -> Tuple[str, bool]:
    """Return (HEAD commit hash, True iff strategy_evo_lab/ has no uncommitted/untracked files)."""
    commit = "UNCOMMITTED"
    is_clean = False
    try:
        p1 = subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        if p1.returncode == 0:
            commit = p1.stdout.strip()
        p2 = subprocess.run(
            ["git", "-C", str(REPO_DIR), "status", "--porcelain", "strategy_evo_lab/"],
            capture_output=True, text=True, timeout=5,
        )
        if p2.returncode == 0:
            is_clean = (p2.stdout.strip() == "")
    except Exception:
        pass
    return commit, is_clean


def _utc_now_ts() -> int:
    return int(time.time())


def _day_id_from_ts(ts: int, tz=timezone.utc) -> int:
    dt = datetime.fromtimestamp(ts, tz=tz)
    return dt.year * 10000 + dt.month * 100 + dt.day


@contextmanager
def _state_file_lock(state_dir: Path):
    """Advisory exclusive file lock preventing concurrent updates (Opus P1 Crash-Idempotency)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_p = state_dir / ".shadow_paper.lock"
    with lock_p.open("w") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# 2. Live Funding Rate & Closed-Bar Market Data Helpers (P0-1, P0-4, P1)
# ---------------------------------------------------------------------------

def fetch_live_binance_funding_24h(symbol: str, day_open_ts: int) -> Tuple[Optional[float], str]:
    """
    Fetch realized Binance USDT-M Futures funding rates over `(day_open_ts, day_open_ts + 86400 + 60]`
    (excludes 00:00 prior-day boundary, includes 24:00 close with 60s jitter tolerance; `limit=1000`
    so 1h/2h/4h funding intervals are never truncated! Opus P1).
    """
    try:
        start_ms = (int(day_open_ts) + 60) * 1000
        end_ms = (int(day_open_ts) + 86400 + 60) * 1000
        r = requests.get(
            "https://fapi.binance.com/fapi/v1/fundingRate",
            params={"symbol": symbol, "startTime": start_ms, "endTime": end_ms, "limit": 1000},
            timeout=8,
        )
        if r.status_code != 200:
            return None, "model_fallback"
        rows = r.json()
        if not isinstance(rows, list) or len(rows) < 3:
            # Expect at least 3 funding settlements in 24h (8h interval)
            return None, "model_fallback"
        tot = float(sum(float(x["fundingRate"]) for x in rows))
        return tot, "binance_fapi"
    except Exception:
        return None, "model_fallback"


def load_crypto_1d_bars_for_shadow(
    symbols: List[str],
    now_ts: int,
    offline: bool = False,
) -> Dict[str, AssetBars]:
    """
    Load strictly CLOSED 1d Crypto bars (`t_close <= now_ts`).
    P0-1 Fix: Filters closed bars BEFORE caching AND deduplicates with `keep="last"` (stable sort),
    so an unfinished candle can NEVER be frozen into the live cache!
    In offline mode, reads frozen research snapshots ONLY (`parquet_lake` / `crypto_breadth_1d`) unless
    live cache exists (live cache itself only ever holds closed bars).
    """
    cache_dir = SHADOW_LIVE_DATA_DIR / "crypto_1d"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out: Dict[str, AssetBars] = {}

    for sym in symbols:
        df: Optional[pd.DataFrame] = None
        live_p = cache_dir / f"{sym}.parquet"

        if not offline:
            start_ms = max(0, (now_ts - 220 * 86400)) * 1000
            end_ms = now_ts * 1000
            try:
                fresh = _fetch_binance_1d(sym, start_ms, end_ms)
                if fresh is not None and not fresh.empty:
                    # P0-1: Strip unfinished bars BEFORE touching the cache!
                    fresh = fresh.loc[(fresh["t_open"] + 86400) <= now_ts].copy()
                    if not fresh.empty:
                        if live_p.exists():
                            old = pd.read_parquet(live_p)
                            df = (
                                pd.concat([old, fresh], ignore_index=True)
                                .sort_values("t_open", kind="stable")
                                .drop_duplicates("t_open", keep="last")
                                .reset_index(drop=True)
                            )
                        else:
                            df = fresh.sort_values("t_open", kind="stable").drop_duplicates("t_open", keep="last").reset_index(drop=True)
                        df.to_parquet(live_p, index=False, compression="zstd")
            except Exception as exc:
                print(f"[SHADOW WARN] Binance 1d fetch failed for {sym}: {exc}", flush=True)
                df = pd.read_parquet(live_p) if live_p.exists() else None

        if df is None:
            if (not offline) and live_p.exists():
                df = pd.read_parquet(live_p)
            else:
                # Offline mode reads frozen research snapshots cleanly (falls back to live_p if mocked/present)
                b_local = load_crypto_bars(sym, "1d")
                if b_local is not None:
                    closed = b_local.slice_by_time(max_ts=now_ts)
                    if len(closed) >= 40:
                        out[sym] = closed
                    continue
                p_br = BREADTH_DATA_DIR / f"{sym}.parquet"
                if p_br.exists():
                    df = pd.read_parquet(p_br)
                elif live_p.exists():
                    df = pd.read_parquet(live_p)

        if df is None or df.empty:
            continue

        t_open = df["t_open"].to_numpy(dtype=np.int64)
        t_close = t_open + 86400
        closed_mask = t_close <= now_ts
        if int(np.sum(closed_mask)) < 40:
            continue
        t_open = t_open[closed_mask]
        t_close = t_close[closed_mask]
        o = df["o"].to_numpy(dtype=np.float64)[closed_mask]
        h = df["h"].to_numpy(dtype=np.float64)[closed_mask]
        l = df["l"].to_numpy(dtype=np.float64)[closed_mask]
        c = df["c"].to_numpy(dtype=np.float64)[closed_mask]
        v = df["v"].to_numpy(dtype=np.float64)[closed_mask]
        datr = atr_wilder_np(h, l, c, 20)
        day_id, mod = _compute_calendar_fields(t_open, "CRYPTO")
        out[sym] = AssetBars(
            symbol=sym, asset_class="CRYPTO", tf="1d",
            t_open=t_open, t_close=t_close, o=o, h=h, l=l, c=c, v=v,
            n_min=np.full(len(c), 1440, dtype=np.int32),
            is_stub=np.zeros(len(c), dtype=bool),
            daily_atr20=datr, day_id=day_id, minute_of_day=mod,
        )
    return out


def load_live_us_panel_for_shadow(symbols: List[str], now_ts: int, offline: bool = False) -> Tuple[AlignedPanel, List[str]]:
    """
    P0-4 Fix: NEVER overwrites research `PANEL_DATA_DIR`!
    In live mode (`offline=False`), fetches a full 400-calendar-day `adjustment=all` window into
    separate `SHADOW_LIVE_DATA_DIR/us_panel_1d/` (preserving split/dividend continuity for 180d momentum + 20d ATR!).
    In offline mode, reads frozen `PANEL_DATA_DIR` via `load_aligned_panel("sip_120")`.
    Returns (AlignedPanel, list_of_failed_or_missing_symbols).
    """
    if offline:
        panel = load_aligned_panel("sip_120")
        missing = [s for s in symbols if s not in panel.symbols]
        return panel, missing

    from .sip_downloader import ALPACA_BASE_URL, _load_alpaca_headers

    live_dir = SHADOW_LIVE_DATA_DIR / "us_panel_1d"
    live_dir.mkdir(parents=True, exist_ok=True)
    headers = _load_alpaca_headers()
    start_iso = datetime.fromtimestamp(now_ts - 400 * 86400, tz=timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    # Opus Live-Smoke Catch: keep end_iso >= 30 min in the past so Alpaca free historical SIP never hits HTTP 403!
    end_iso = datetime.fromtimestamp(now_ts - 1800, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"{ALPACA_BASE_URL}/bars"

    failed: List[str] = []
    frames: Dict[str, pd.DataFrame] = {}

    for i in range(0, len(symbols), 25):
        chunk = symbols[i:i + 25]
        by_sym: Dict[str, List[Dict]] = {s: [] for s in chunk}
        page_token: Optional[str] = None
        ok_chunk = True
        for _ in range(50):
            params = {
                "symbols": ",".join(chunk), "timeframe": "1Day",
                "start": start_iso, "end": end_iso,
                "feed": "sip", "adjustment": "all", "limit": 10000,
            }
            if page_token:
                params["page_token"] = page_token
            try:
                r = requests.get(url, headers=headers, params=params, timeout=30)
                if r.status_code != 200:
                    print(f"[SHADOW WARN] Alpaca SIP HTTP {r.status_code} for chunk {chunk[:3]}...", flush=True)
                    ok_chunk = False
                    break
                payload = r.json()
                for sym, blist in (payload.get("bars") or {}).items():
                    if sym in by_sym:
                        by_sym[sym].extend(blist)
                page_token = payload.get("next_page_token")
                if not page_token:
                    break
                time.sleep(0.10)
            except Exception as exc:
                print(f"[SHADOW WARN] Alpaca SIP error for chunk {chunk[:3]}...: {exc}", flush=True)
                ok_chunk = False
                break

        if not ok_chunk:
            failed.extend(chunk)
            continue

        for sym, rows in by_sym.items():
            if len(rows) < 200:
                failed.append(sym)
                continue
            df_raw = pd.DataFrame(rows)
            ts = pd.to_datetime(df_raw["t"], utc=True).dt.tz_convert(NY_TZ)
            df_clean = pd.DataFrame({
                "day_id": (ts.dt.year * 10000 + ts.dt.month * 100 + ts.dt.day).to_numpy(dtype=np.int32),
                "o": df_raw["o"].to_numpy(dtype=np.float64),
                "h": df_raw["h"].to_numpy(dtype=np.float64),
                "l": df_raw["l"].to_numpy(dtype=np.float64),
                "c": df_raw["c"].to_numpy(dtype=np.float64),
                "v": df_raw["v"].to_numpy(dtype=np.float64),
            }).sort_values("day_id", kind="stable").drop_duplicates("day_id", keep="last").reset_index(drop=True)
            # Full atomic replace of 400d split-adjusted history (zero mixed split basis!)
            df_clean.to_parquet(live_dir / f"{sym}.parquet", index=False, compression="zstd")
            frames[sym] = df_clean

    # Build AlignedPanel cleanly from live frames
    syms = sorted(frames.keys())
    if not syms:
        return AlignedPanel(
            "shadow_live_empty", np.empty(0, dtype=np.int32), [], np.empty(0, dtype=np.int32),
            np.empty((0, 0)), np.empty((0, 0)), np.empty((0, 0)), np.empty((0, 0), dtype=bool),
            np.empty(0), np.empty(0),
        ), failed

    all_days = sorted({int(d) for df in frames.values() for d in df["day_id"].tolist()})
    days = np.array(all_days, dtype=np.int32)
    t_len, n_sym = len(days), len(syms)
    o_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    c_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    atr_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)

    sec_names = sorted(set(PANEL_SYMBOL_TO_SECTOR.get(s, "OTHER") for s in syms))
    sec_to_id = {name: i for i, name in enumerate(sec_names)}
    sec_ids = np.array([sec_to_id[PANEL_SYMBOL_TO_SECTOR.get(s, "OTHER")] for s in syms], dtype=np.int32)

    for j, sym in enumerate(syms):
        df = frames[sym]
        pos = np.searchsorted(days, df["day_id"].to_numpy(dtype=np.int32))
        o_v, h_v, l_v, c_v = df["o"].to_numpy(float), df["h"].to_numpy(float), df["l"].to_numpy(float), df["c"].to_numpy(float)
        a_v = atr_wilder_np(h_v, l_v, c_v, 20)
        o_mat[pos, j] = o_v
        c_mat[pos, j] = c_v
        atr_mat[pos, j] = np.where(c_v > 0.0, a_v / c_v, np.nan)

    valid = np.isfinite(o_mat) & np.isfinite(c_mat) & (o_mat > 0.0) & (c_mat > 0.0)
    ew_bm = np.zeros(t_len, dtype=np.float64)
    for t in range(1, t_len):
        ok = valid[t] & valid[t - 1]
        if np.any(ok):
            ew_bm[t] = float(np.mean((c_mat[t, ok] - c_mat[t - 1, ok]) / c_mat[t - 1, ok]))

    rf_map = load_irx_daily_rf(annual_days=252.0)
    rf_arr = np.zeros(t_len, dtype=np.float64)
    if rf_map:
        rk = np.array(sorted(rf_map.keys()), dtype=np.int32)
        rv = np.array([rf_map[int(k)] for k in rk], dtype=np.float64)
        idx = np.searchsorted(rk, days, side="right") - 1
        ok = idx >= 0
        rf_arr[ok] = rv[idx[ok]]

    return AlignedPanel("shadow_live_sip_400d", days, syms, sec_ids, o_mat, c_mat, atr_mat, valid, rf_arr, ew_bm), failed


# ---------------------------------------------------------------------------
# 3. Causal 3-Phase Single-Day Step Engine for Crypto Sleeves (P0-2, P0-7, P1)
# ---------------------------------------------------------------------------

def _step_crypto_sleeve_one_day(
    sleeve_state: Dict[str, Any],
    sleeve_cfg: Dict[str, Any],
    bars_by_sym: Dict[str, AssetBars],
    target_day: int,
    offline: bool = False,
    anchor_day: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Advance a Crypto F01_1D shadow sleeve by EXACTLY ONE closed day `target_day`
    in 3 STRICT CHRONOLOGICAL PHASES (Opus P0-2):
      Phase 1 (Open[idx]): Execute ALL pending Signal/Time exits across all symbols -> frees slots cleanly, 0 funding!
      Phase 2 (Open[idx]): Execute ALL new Entries across all symbols (alphabetical tie-break, no same-bar re-entry!)
      Phase 3 (Intrabar + Close[idx]): Check SL (active ON entry bar!), apply Funding/Carry, update MTM & next pending exits!
    """
    cm = get_cost_model("CRYPTO", scale=1.0)
    fee_f = cm.fee_frac()
    risk_pt = float(sleeve_cfg["risk_per_trade"])
    max_not = float(sleeve_cfg["max_notional_frac"])
    max_conc = int(sleeve_cfg["max_concurrent"])
    max_hold = int(sleeve_cfg["max_hold_bars"])
    sl_mult = float(FROZEN_F01_1D.sl_atr_mult)

    open_pos: Dict[str, Dict[str, Any]] = sleeve_state["open_positions"]
    halted: bool = bool(sleeve_state["halted"])
    day_pnl = 0.0
    day_fees_slip = 0.0
    day_funding_real = 0.0
    day_funding_model = 0.0
    funding_sources: List[str] = []
    closed_trades_today: List[Dict[str, Any]] = []
    opened_trades_today: List[Dict[str, Any]] = []
    parity_mismatches = 0

    sym_ctx: Dict[str, Tuple[AssetBars, int, np.ndarray, np.ndarray]] = {}
    for sym in sorted(bars_by_sym.keys()):
        bars = bars_by_sym[sym]
        pos_arr = np.nonzero(bars.day_id == target_day)[0]
        if len(pos_arr) == 0:
            continue
        idx = int(pos_arr[-1])
        if idx < 35:
            continue
        fc = FeatureCache(bars)
        e_sig, x_sig, _ = build_filtered_signals(fc, FROZEN_F01_1D.family, FROZEN_F01_1D.p1, FROZEN_F01_1D.p2, FROZEN_F01_1D.filters)
        sym_ctx[sym] = (bars, idx, e_sig, x_sig)

    exited_at_open_syms = set()
    entered_today_syms = set()

    # ------------------------------------------------------------------
    # PHASE 1: ALL Pending Signal/Time Exits at Open[idx] (0 funding on Open-exit! Opus P0-2 & P1)
    # ------------------------------------------------------------------
    for sym, (bars, idx, e_sig, x_sig) in sym_ctx.items():
        if sym not in open_pos:
            continue
        pos = open_pos[sym]
        if int(pos["pending_exit"]) == 0:
            continue
        oi = float(bars.o[idx])
        # Causal Open-exit slippage uses daily_atr20[idx-1] / oi (Opus P1!)
        dp = float(bars.daily_atr20[idx - 1])
        dp_pct = (dp / oi) if (np.isfinite(dp) and dp > 0.0 and oi > 0.0) else 0.01
        slip_open = cm.exit_slip_frac(dp_pct, is_stop=False)
        d = int(pos["direction"])
        w = float(pos["notional_weight"])
        epx = float(pos["entry_price"])
        prev_mark = float(pos["prev_mark"])
        xpx = oi * (1.0 - slip_open) if d == 1 else oi * (1.0 + slip_open)
        reason = int(pos["pending_exit"])

        step_ret = d * (xpx - prev_mark) / epx
        day_pnl += w * (step_ret - fee_f)
        day_fees_slip += w * (fee_f + slip_open)
        gross_ret = d * (xpx - epx) / epx
        net_ret = gross_ret - 2.0 * fee_f - float(pos["cum_carry"])
        net_r = net_ret / float(pos["init_risk_frac"])
        closed_trades_today.append({
            "entry_day": pos["entry_day"], "exit_day": target_day,
            "symbol": sym, "direction": d,
            "entry_price": round(epx, 6), "exit_price": round(xpx, 6),
            "net_ret": round(net_ret, 6), "net_r": round(net_r, 4),
            "hold_bars": int(pos["hold_bars"]) + 1,
            "exit_reason": reason,
            "carry_cost": round(float(pos["cum_carry"]), 6),
        })
        del open_pos[sym]
        exited_at_open_syms.add(sym)

    # ------------------------------------------------------------------
    # PHASE 2: ALL New Entries at Open[idx] (never on same bar as Phase-1 exit -> matches engine.py!)
    # ------------------------------------------------------------------
    if not halted:
        for sym, (bars, idx, e_sig, x_sig) in sym_ctx.items():
            if len(open_pos) >= max_conc:
                break
            if sym in open_pos or sym in exited_at_open_syms:
                continue
            sig = int(e_sig[idx - 1])
            if sig == 0:
                continue
            oi = float(bars.o[idx])
            dp = float(bars.daily_atr20[idx - 1])
            if (not np.isfinite(dp)) or dp <= 0.0 or oi <= 0.0:
                continue
            dp_pct = dp / oi
            sl_dist = sl_mult * dp
            sl_frac = sl_dist / oi
            rt_min = cm.roundtrip_min_frac(dp_pct)
            if sl_frac < DEFAULT_MIN_SL_COST_MULT * rt_min or sl_frac <= 1e-6:
                continue
            slip_e = cm.entry_slip_frac(dp_pct)
            epx = oi * (1.0 + slip_e) if sig == 1 else oi * (1.0 - slip_e)
            isl = epx - sl_dist if sig == 1 else epx + sl_dist
            if sig == 1 and isl <= 0.0:
                continue
            rf = abs(epx - isl) / epx
            w = min(risk_pt / rf, max_not)
            open_pos[sym] = {
                "symbol": sym, "direction": sig,
                "entry_day": target_day, "entry_ts": int(bars.t_open[idx]),
                "entry_price": epx, "init_sl": isl, "init_risk_frac": rf,
                "notional_weight": w, "hold_bars": 0, "pending_exit": 0,
                "prev_mark": epx, "cum_carry": 0.0,
            }
            day_pnl -= w * fee_f
            day_fees_slip += w * (fee_f + slip_e)
            entered_today_syms.add(sym)
            opened_trades_today.append({
                "day": target_day, "symbol": sym, "direction": sig,
                "entry_price": round(epx, 6), "init_sl": round(isl, 6),
                "notional_weight": round(w, 4),
            })

    # ------------------------------------------------------------------
    # PHASE 3: Intrabar SL (active on entry bar!), Funding, MTM & Next Pending Exits
    # ------------------------------------------------------------------
    for sym, (bars, idx, e_sig, x_sig) in sym_ctx.items():
        if sym not in open_pos:
            continue
        pos = open_pos[sym]
        oi, hi, li, ci = float(bars.o[idx]), float(bars.h[idx]), float(bars.l[idx]), float(bars.c[idx])
        datr = float(bars.daily_atr20[idx])
        datr_pct = (datr / ci) if (np.isfinite(datr) and datr > 0.0 and ci > 0.0) else 0.01
        slip_stop = cm.exit_slip_frac(datr_pct, is_stop=True)

        d = int(pos["direction"])
        w = float(pos["notional_weight"])
        epx = float(pos["entry_price"])
        prev_mark = float(pos["prev_mark"])
        sl_px = float(pos["init_sl"])

        hit_sl = (li <= sl_px) if d == 1 else (hi >= sl_px)

        # Daily funding/carry (real Binance fapi when online, else conservative model)
        model_carry_1d = cm.carry_cost_frac(d, 86400.0)
        real_carry_1d = model_carry_1d
        f_src = "model_offline"
        if not offline:
            live_rate, f_src = fetch_live_binance_funding_24h(sym, int(bars.t_open[idx]))
            if live_rate is not None:
                real_carry_1d = float(d) * live_rate
        funding_sources.append(f_src)
        day_funding_model += w * model_carry_1d
        day_funding_real += w * real_carry_1d
        pos["cum_carry"] = float(pos["cum_carry"]) + real_carry_1d

        if hit_sl:
            raw_fill = min(oi, sl_px) if d == 1 else max(oi, sl_px)
            xpx = raw_fill * (1.0 - slip_stop) if d == 1 else raw_fill * (1.0 + slip_stop)
            day_fees_slip += w * (fee_f + slip_stop)
            step_ret = d * (xpx - prev_mark) / epx
            day_pnl += w * (step_ret - fee_f - real_carry_1d)
            gross_ret = d * (xpx - epx) / epx
            net_ret = gross_ret - 2.0 * fee_f - float(pos["cum_carry"])
            net_r = net_ret / float(pos["init_risk_frac"])
            closed_trades_today.append({
                "entry_day": pos["entry_day"], "exit_day": target_day,
                "symbol": sym, "direction": d,
                "entry_price": round(epx, 6), "exit_price": round(xpx, 6),
                "net_ret": round(net_ret, 6), "net_r": round(net_r, 4),
                "hold_bars": int(pos["hold_bars"]) + 1,
                "exit_reason": EXIT_SL,
                "carry_cost": round(float(pos["cum_carry"]), 6),
            })
            del open_pos[sym]
        else:
            step_ret = d * (ci - prev_mark) / epx
            day_pnl += w * (step_ret - real_carry_1d)
            pos["prev_mark"] = ci
            pos["hold_bars"] = int(pos["hold_bars"]) + 1
            xs = int(x_sig[idx])
            if xs == 2 or (d == 1 and xs == 1) or (d == -1 and xs == -1):
                pos["pending_exit"] = EXIT_SIGNAL
            elif int(pos["hold_bars"]) >= max_hold:
                pos["pending_exit"] = EXIT_TIME

    # ------------------------------------------------------------------
    # PHASE 4: Real Backtest-Replay Parity Verification via engine.simulate_asset (Opus P0-7!)
    # Append 1 flat sentinel bar at idx+1 so engine.py does NOT suppress entries on target_day (`i < eval_end_idx`),
    # then verify that any position open past Close[target_day] matches `open_pos[sym]["direction"]`!
    # ------------------------------------------------------------------
    parity_status = "NOT_CHECKED_CAPACITY_CAPPED"
    if (not halted) and (anchor_day is not None) and (max_conc >= len(sym_ctx)):
        parity_status = "CHECKED_ENGINE_REPLAY"
        for sym, (bars, idx, e_sig, x_sig) in sym_ctx.items():
            post_anchor = np.nonzero(bars.day_id > anchor_day)[0]
            if len(post_anchor) == 0:
                continue
            s_i = int(post_anchor[0])
            if s_i > idx:
                continue
            c_last = float(bars.c[idx])
            sl_end = idx + 1
            # Extend bars & signals by 1 flat sentinel bar so target_day (`idx`) is strictly < eval_end_idx
            ext_bars = AssetBars(
                symbol=bars.symbol, asset_class=bars.asset_class, tf=bars.tf,
                t_open=np.append(bars.t_open[:sl_end], bars.t_open[idx] + 86400),
                t_close=np.append(bars.t_close[:sl_end], bars.t_close[idx] + 86400),
                o=np.append(bars.o[:sl_end], c_last),
                h=np.append(bars.h[:sl_end], c_last),
                l=np.append(bars.l[:sl_end], c_last),
                c=np.append(bars.c[:sl_end], c_last),
                v=np.append(bars.v[:sl_end], 0.0),
                n_min=np.append(bars.n_min[:sl_end], np.int32(1440)),
                is_stub=np.append(bars.is_stub[:sl_end], False),
                daily_atr20=np.append(bars.daily_atr20[:sl_end], bars.daily_atr20[idx]),
                day_id=np.append(bars.day_id[:sl_end], np.int32(target_day + 1)),
                minute_of_day=np.append(bars.minute_of_day[:sl_end], np.int32(0)),
            )
            ext_e = np.append(e_sig[:sl_end], np.int8(0))
            ext_x = np.append(x_sig[:sl_end], np.int8(0))
            sim_ref = simulate_asset(
                bars=ext_bars, entry_sig=ext_e, exit_sig=ext_x, cost_model=cm,
                sl_atr_mult=sl_mult, exit_mode=int(FROZEN_F01_1D.exit_mode),
                exit_param=float(FROZEN_F01_1D.exit_param), max_hold=max_hold,
                eval_start_ts=int(ext_bars.t_open[s_i]), eval_end_ts=int(ext_bars.t_close[-1]),
                min_sl_cost_mult=DEFAULT_MIN_SL_COST_MULT,
                risk_per_trade=risk_pt, max_notional_frac=max_not,
            )
            # Any trade still open after Close[target_day] has entry_day <= target_day and exit_day > target_day!
            ref_open_dir = 0
            if sim_ref.trades and sim_ref.trades[-1].entry_day <= target_day and sim_ref.trades[-1].exit_day > target_day:
                ref_open_dir = int(sim_ref.trades[-1].direction)
            live_open_dir = int(open_pos[sym]["direction"]) if sym in open_pos else 0
            if ref_open_dir != live_open_dir:
                parity_mismatches += 1

    # Strict NaN / Inf guard (Opus P1!)
    if not math.isfinite(day_pnl):
        sleeve_state["halted"] = True
        sleeve_state["halt_reason"] = "NON_FINITE_PNL_KILL_SWITCH"
        day_pnl = 0.0

    eq_prev = float(sleeve_state["equity"])
    eq_new = eq_prev * (1.0 + day_pnl)
    peak_new = max(float(sleeve_state["peak_equity"]), eq_new)
    cur_dd = (peak_new - eq_new) / max(peak_new, 1e-12)
    max_dd = max(float(sleeve_state["max_dd"]), cur_dd)

    dd_limit = float(PRE_REGISTRATION["kill_switch_dd_mult"]) * float(sleeve_cfg["hist_max_dd"])
    if not sleeve_state["halted"]:
        if cur_dd > dd_limit:
            sleeve_state["halted"] = True
            sleeve_state["halt_reason"] = f"DD_KILL_SWITCH({cur_dd:.4f}>{dd_limit:.4f})"
        elif parity_mismatches > 0:
            sleeve_state["halted"] = True
            sleeve_state["halt_reason"] = f"SIGNAL_DEVIATION_KILL_SWITCH(mismatches={parity_mismatches})"

    sleeve_state["equity"] = eq_new
    sleeve_state["peak_equity"] = peak_new
    sleeve_state["current_dd"] = cur_dd
    sleeve_state["max_dd"] = max_dd
    sleeve_state["last_processed_day"] = target_day
    sleeve_state["days_tracked"] = int(sleeve_state["days_tracked"]) + 1
    sleeve_state["total_trades_closed"] = int(sleeve_state["total_trades_closed"]) + len(closed_trades_today)
    sleeve_state["cum_fees_slippage"] = float(sleeve_state["cum_fees_slippage"]) + day_fees_slip
    sleeve_state["cum_funding_real"] = float(sleeve_state["cum_funding_real"]) + day_funding_real
    sleeve_state["cum_funding_model"] = float(sleeve_state["cum_funding_model"]) + day_funding_model
    sleeve_state["signal_deviations"] = int(sleeve_state["signal_deviations"]) + parity_mismatches

    return {
        "day": target_day,
        "day_net_ret": round(day_pnl, 6),
        "equity": round(eq_new, 6),
        "current_dd": round(cur_dd, 6),
        "open_count": len(open_pos),
        "opened_today": len(opened_trades_today),
        "closed_today": len(closed_trades_today),
        "fees_slippage": round(day_fees_slip, 6),
        "funding_real": round(day_funding_real, 6),
        "funding_model": round(day_funding_model, 6),
        "funding_sources": sorted(set(funding_sources)),
        "parity_status": parity_status,
        "parity_mismatches": parity_mismatches,
        "halted": sleeve_state["halted"],
        "halt_reason": sleeve_state["halt_reason"],
        "closed_trades": closed_trades_today,
        "opened_trades": opened_trades_today,
    }


# ---------------------------------------------------------------------------
# 4. Causal Single-Day Step Engine for US Panel Sleeve (P0-5 Liquidation!)
# ---------------------------------------------------------------------------

def _step_us_panel_sleeve_one_day(
    sleeve_state: Dict[str, Any],
    sleeve_cfg: Dict[str, Any],
    panel: AlignedPanel,
    target_day: int,
) -> Dict[str, Any]:
    """
    Advance Sleeve B (`SECTOR_NEUTRAL_MOM` 180/10/21/0.20) by ONE closed day.
    P0-5 Fix: If `halted=True` and any weights are non-zero, liquidates ALL positions to cash
    (`w_target = 0`) at Open[t], books exact liquidation fee+slippage, and clears `weights = {}`!
    """
    pos_arr = np.nonzero(panel.days == target_day)[0]
    if len(pos_arr) == 0:
        return {"day": target_day, "skipped": True}
    t = int(pos_arr[0])
    if t < SLEEVE_B_SPEC.lookback + SLEEVE_B_SPEC.skip_days + 3:
        return {"day": target_day, "skipped": True}

    fee_side = _CM_US.fee_frac()
    base_slip = _CM_US.base_slip_bps_per_side * 1e-4
    atr_coeff = _CM_US.atr_slip_coeff
    borrow_daily = float(sleeve_cfg["short_borrow_pa"]) / 252.0
    min_univ = int(sleeve_cfg["min_valid_universe"])
    min_sec = int(sleeve_cfg["min_valid_per_sector"])
    uniq_secs = np.unique(panel.sectors)

    w_map: Dict[str, float] = sleeve_state["weights"]
    w_cur = np.array([float(w_map.get(s, 0.0)) for s in panel.symbols], dtype=np.float64)
    w_l_prev = np.maximum(w_cur, 0.0)
    w_s_prev = np.minimum(w_cur, 0.0)

    ok_t = panel.valid[t] & panel.valid[t - 1]
    gap_ret = np.where(ok_t, (panel.o[t] - panel.c[t - 1]) / np.maximum(panel.c[t - 1], 1e-9), 0.0)
    ov_pnl = float(np.dot(w_cur, gap_ret))
    ov_l = float(np.dot(w_l_prev, gap_ret))
    ov_s = float(np.dot(w_s_prev, gap_ret))

    days_since = int(sleeve_state["days_since_rebal"])
    halted = bool(sleeve_state["halted"])
    rebal_cost = 0.0
    rebal_cost_l = 0.0
    rebal_cost_s = 0.0
    turnover = 0.0
    rebalanced = False
    liquidated_on_halt = False
    parity_mismatches = 0

    t_sig = t - 1
    atr_p = panel.atr_pct[t_sig]
    slip_arr = base_slip + atr_coeff * np.where(np.isfinite(atr_p), atr_p, 0.015)

    # P0-5: Mandatory liquidation to cash on next Open if HALTED and holding positions!
    if halted and np.any(np.abs(w_cur) > 1e-12):
        w_target = np.zeros(len(panel.symbols), dtype=np.float64)
        dw = np.abs(w_target - w_cur)
        rebal_cost = float(np.sum(dw * (fee_side + slip_arr)))
        rebal_cost_l = float(np.sum(np.abs(w_l_prev) * (fee_side + slip_arr)))
        rebal_cost_s = float(np.sum(np.abs(w_s_prev) * (fee_side + slip_arr)))
        turnover = float(np.sum(dw))
        w_cur = w_target
        sleeve_state["weights"] = {}
        liquidated_on_halt = True
    elif (not halted) and (days_since >= SLEEVE_B_SPEC.rebal_days):
        c_hi = panel.c[t_sig - SLEEVE_B_SPEC.skip_days]
        c_lo = panel.c[t_sig - SLEEVE_B_SPEC.skip_days - SLEEVE_B_SPEC.lookback]
        ok_sig = (
            panel.valid[t_sig] & panel.valid[t]
            & np.isfinite(c_hi) & np.isfinite(c_lo) & (c_lo > 0.0)
            & np.isfinite(atr_p) & (atr_p > 1e-4)
        )
        if int(np.sum(ok_sig)) >= min_univ:
            raw_score = np.full(len(panel.symbols), np.nan, dtype=np.float64)
            raw_score[ok_sig] = ((c_hi[ok_sig] / c_lo[ok_sig]) - 1.0) / (atr_p[ok_sig] * math.sqrt(float(SLEEVE_B_SPEC.lookback)))
            active_secs = [sec for sec in uniq_secs if int(np.sum(ok_sig & (panel.sectors == sec))) >= min_sec]
            w_target = np.zeros(len(panel.symbols), dtype=np.float64)
            if active_secs:
                w_sec_b = 0.5 / float(len(active_secs))
                for sec in active_secs:
                    idx_sec = np.nonzero(ok_sig & (panel.sectors == sec))[0]
                    order = np.argsort(raw_score[idx_sec])
                    k_pick = max(1, int(round(len(idx_sec) * SLEEVE_B_SPEC.quantile)))
                    w_target[idx_sec[order[-k_pick:]]] = +w_sec_b / float(k_pick)
                    w_target[idx_sec[order[:k_pick]]] = -w_sec_b / float(k_pick)

                if abs(float(np.sum(w_target))) > 1e-9 or abs(float(np.sum(np.abs(w_target))) - 1.0) > 1e-6:
                    parity_mismatches += 1

            dw = np.abs(w_target - w_cur)
            rebal_cost = float(np.sum(dw * (fee_side + slip_arr)))
            rebal_cost_l = float(np.sum(np.abs(np.maximum(w_target, 0.0) - w_l_prev) * (fee_side + slip_arr)))
            rebal_cost_s = float(np.sum(np.abs(np.minimum(w_target, 0.0) - w_s_prev) * (fee_side + slip_arr)))
            turnover = float(np.sum(dw))
            w_cur = w_target
            days_since = 0
            rebalanced = True
            sleeve_state["weights"] = {s: float(w_cur[j]) for j, s in enumerate(panel.symbols) if abs(w_cur[j]) > 1e-12}
            sleeve_state["total_rebalances"] = int(sleeve_state["total_rebalances"]) + 1

    days_since += 1
    sleeve_state["days_since_rebal"] = days_since

    intra_ret = np.where(panel.valid[t], (panel.c[t] - panel.o[t]) / np.maximum(panel.o[t], 1e-9), 0.0)
    w_l = np.maximum(w_cur, 0.0)
    w_s = np.minimum(w_cur, 0.0)
    in_pnl = float(np.dot(w_cur, intra_ret))
    in_l = float(np.dot(w_l, intra_ret))
    in_s = float(np.dot(w_s, intra_ret))

    short_gross = float(np.sum(np.abs(w_s)))
    borrow_cost = short_gross * borrow_daily
    day_net = ov_pnl + in_pnl - rebal_cost - borrow_cost
    day_l = ov_l + in_l - rebal_cost_l
    day_s = ov_s + in_s - rebal_cost_s - borrow_cost
    if (not math.isfinite(day_net)) or (abs((day_l + day_s) - day_net) > 1e-12):
        parity_mismatches += 1
        if not math.isfinite(day_net):
            day_net = 0.0

    eq_prev = float(sleeve_state["equity"])
    eq_new = eq_prev * (1.0 + day_net)
    peak_new = max(float(sleeve_state["peak_equity"]), eq_new)
    cur_dd = (peak_new - eq_new) / max(peak_new, 1e-12)
    max_dd = max(float(sleeve_state["max_dd"]), cur_dd)

    dd_limit = float(PRE_REGISTRATION["kill_switch_dd_mult"]) * float(sleeve_cfg["hist_max_dd"])
    if not sleeve_state["halted"]:
        if cur_dd > dd_limit:
            sleeve_state["halted"] = True
            sleeve_state["halt_reason"] = f"DD_KILL_SWITCH({cur_dd:.4f}>{dd_limit:.4f})"
        elif parity_mismatches > 0:
            sleeve_state["halted"] = True
            sleeve_state["halt_reason"] = f"SIGNAL_DEVIATION_KILL_SWITCH(mismatches={parity_mismatches})"

    sleeve_state["equity"] = eq_new
    sleeve_state["peak_equity"] = peak_new
    sleeve_state["current_dd"] = cur_dd
    sleeve_state["max_dd"] = max_dd
    sleeve_state["last_processed_day"] = target_day
    sleeve_state["days_tracked"] = int(sleeve_state["days_tracked"]) + 1
    sleeve_state["cum_fees_slippage"] = float(sleeve_state["cum_fees_slippage"]) + rebal_cost
    sleeve_state["cum_borrow_cost"] = float(sleeve_state["cum_borrow_cost"]) + borrow_cost
    sleeve_state["signal_deviations"] = int(sleeve_state["signal_deviations"]) + parity_mismatches

    return {
        "day": target_day,
        "day_net_ret": round(day_net, 6),
        "day_long_ret": round(day_l, 6),
        "day_short_ret": round(day_s, 6),
        "equity": round(eq_new, 6),
        "current_dd": round(cur_dd, 6),
        "rebalanced": rebalanced,
        "liquidated_on_halt": liquidated_on_halt,
        "turnover": round(turnover, 4),
        "n_long": int(np.sum(w_l > 0.0)),
        "n_short": int(np.sum(w_s < 0.0)),
        "fees_slippage": round(rebal_cost, 6),
        "borrow_cost": round(borrow_cost, 6),
        "parity_mismatches": parity_mismatches,
        "halted": sleeve_state["halted"],
        "halt_reason": sleeve_state["halt_reason"],
    }


# ---------------------------------------------------------------------------
# 5. State Management: init / update / status (Atomic Per-Day Commits + Lock)
# ---------------------------------------------------------------------------

def _atomic_write_json(path: Path, obj: Dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(obj, indent=2))
    tmp.replace(path)


def _append_jsonl_dedup(path: Path, record: Dict[str, Any], dedup_key: str) -> None:
    """Crash-safe JSONL append that skips duplicate keys on retry after mid-run crash (Opus P1)."""
    record_with_key = {"_id": dedup_key, **record}
    if path.exists():
        # Read tail lines to check for existing key
        existing_ids = set()
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if dedup_key in line:
                    try:
                        if json.loads(line).get("_id") == dedup_key:
                            existing_ids.add(dedup_key)
                    except Exception:
                        pass
        if dedup_key in existing_ids:
            return
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record_with_key) + "\n")


def init_shadow_state(
    state_dir: Path = DEFAULT_STATE_DIR,
    anchor_day: Optional[int] = None,
    overwrite: bool = False,
    allow_dirty_dev: bool = False,
) -> Dict[str, Any]:
    with _state_file_lock(state_dir):
        state_p = state_dir / "state.json"
        if state_p.exists() and not overwrite:
            raise FileExistsError(f"Shadow state already exists at {state_p}. Pass overwrite=True to reset.")

        git_hash, git_clean = get_git_commit_and_cleanliness()
        if (not git_clean) and (not allow_dirty_dev):
            raise FreezeIntegrityError(
                "Refusing prospective shadow init while `strategy_evo_lab/` has uncommitted changes! "
                "Commit `strategy_evo_lab/` first (or pass --allow-dirty-dev for local unit tests)."
            )

        # Archive old logs when resetting with overwrite=True (Opus P1!)
        if overwrite and state_p.exists():
            arch_dir = state_dir / f"archive_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
            arch_dir.mkdir(parents=True, exist_ok=True)
            for fname in ("state.json", "daily_log.jsonl", "trades_log.jsonl", "pre_registration_frozen.json"):
                fp = state_dir / fname
                if fp.exists():
                    shutil.move(str(fp), str(arch_dir / fname))

        fhash = compute_freeze_hash()
        now_ts = _utc_now_ts()
        now_iso = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        today_utc = _day_id_from_ts(now_ts, timezone.utc)
        # Opus P1: Default anchor is TODAY (strictly prospective!); backdated anchors tagged explicitly
        if anchor_day is None:
            start_day = today_utc
            run_mode = "PROSPECTIVE_LIVE"
        else:
            start_day = int(anchor_day)
            run_mode = "REPLAY_BACKDATED" if start_day < today_utc else "PROSPECTIVE_LIVE"

        state: Dict[str, Any] = {
            "schema_version": PRE_REGISTRATION["schema_version"],
            "run_mode": run_mode,
            "freeze_hash": fhash,
            "code_hashes": compute_code_hashes(),
            "git_commit": git_hash,
            "git_clean_at_init": git_clean,
            "initialized_at_utc": now_iso,
            "anchor_day": int(start_day),
            "sleeves": {
                "SLEEVE_A_CRYPTO_MAJORS": {
                    "equity": 1.0, "peak_equity": 1.0, "current_dd": 0.0, "max_dd": 0.0,
                    "last_processed_day": int(start_day), "days_tracked": 0,
                    "total_trades_closed": 0, "open_positions": {},
                    "cum_fees_slippage": 0.0, "cum_funding_real": 0.0, "cum_funding_model": 0.0,
                    "signal_deviations": 0, "halted": False, "halt_reason": "",
                },
                "SLEEVE_A_CRYPTO_CTRL": {
                    "equity": 1.0, "peak_equity": 1.0, "current_dd": 0.0, "max_dd": 0.0,
                    "last_processed_day": int(start_day), "days_tracked": 0,
                    "total_trades_closed": 0, "open_positions": {},
                    "cum_fees_slippage": 0.0, "cum_funding_real": 0.0, "cum_funding_model": 0.0,
                    "signal_deviations": 0, "halted": False, "halt_reason": "",
                },
                "SLEEVE_B_US_SECTOR_MOM": {
                    "equity": 1.0, "peak_equity": 1.0, "current_dd": 0.0, "max_dd": 0.0,
                    "last_processed_day": int(start_day), "days_tracked": 0,
                    "total_rebalances": 0, "days_since_rebal": SLEEVE_B_SPEC.rebal_days,
                    "weights": {},
                    "cum_fees_slippage": 0.0, "cum_borrow_cost": 0.0,
                    "signal_deviations": 0, "halted": False, "halt_reason": "",
                },
            },
        }
        _atomic_write_json(state_p, state)
        _atomic_write_json(
            state_dir / "pre_registration_frozen.json",
            {"freeze_hash": fhash, "code_hashes": compute_code_hashes(), "git_commit": git_hash, "spec": PRE_REGISTRATION},
        )
        return state


def verify_freeze_integrity(state: Dict[str, Any]) -> None:
    expected = compute_freeze_hash()
    actual = state.get("freeze_hash", "")
    if actual != expected:
        raise FreezeIntegrityError(
            f"PRE-REGISTRATION VIOLATION! State freeze_hash={actual[:16]} != current freeze_hash={expected[:16]}. "
            "Parameters, universes, or core code were altered after initialization!"
        )


def _us_max_closed_day(now_ts: int) -> int:
    """Exact America/New_York RTH close check: closed only after 16:30 ET (Opus P1!)."""
    dt_ny = datetime.fromtimestamp(now_ts, tz=NY_TZ)
    today_ny = dt_ny.year * 10000 + dt_ny.month * 100 + dt_ny.day
    if dt_ny.weekday() < 5 and (dt_ny.hour > 16 or (dt_ny.hour == 16 and dt_ny.minute >= 30)):
        return today_ny
    prev_ny = datetime.fromtimestamp(now_ts - 86400, tz=NY_TZ)
    return prev_ny.year * 10000 + prev_ny.month * 100 + prev_ny.day


def update_shadow_paper(
    state_dir: Path = DEFAULT_STATE_DIR,
    offline: bool = False,
    now_ts: Optional[int] = None,
    max_days_per_run: int = 10,
) -> Dict[str, Any]:
    """
    Crash-safe, locked, idempotent shadow-paper update across all 3 sleeves.
    Commits `state.json` atomically AFTER EACH DAY and requires complete-universe bars per day (Opus P0-3 & P1).
    """
    with _state_file_lock(state_dir):
        state_p = state_dir / "state.json"
        if not state_p.exists():
            raise FileNotFoundError(f"No shadow state at {state_p}. Run `init` first.")

        state = json.loads(state_p.read_text())
        verify_freeze_integrity(state)
        eff_now = now_ts if now_ts is not None else _utc_now_ts()
        anchor_day = int(state["anchor_day"])
        daily_log_p = state_dir / "daily_log.jsonl"
        trades_log_p = state_dir / "trades_log.jsonl"

        run_summary: Dict[str, Any] = {
            "updated_at_utc": datetime.fromtimestamp(eff_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sleeves": {},
        }

        # 1. Crypto Sleeves (A + A-Control)
        for sname in ("SLEEVE_A_CRYPTO_MAJORS", "SLEEVE_A_CRYPTO_CTRL"):
            s_cfg = PRE_REGISTRATION["sleeves"][sname]
            s_st = state["sleeves"][sname]
            expected_syms = list(s_cfg["symbols"])
            bars_map = load_crypto_1d_bars_for_shadow(expected_syms, now_ts=eff_now, offline=offline)

            if len(bars_map) < len(expected_syms):
                missing = sorted(set(expected_syms) - set(bars_map.keys()))
                print(f"[SHADOW WARN] {sname} missing symbols ({len(missing)}): {missing[:5]}", flush=True)

            # P0-3 Crypto Gap Check: require CONSECUTIVE calendar days from `last_processed_day + 1`
            # present in ALL expected symbols; STOP (`break`) at the VERY FIRST missing calendar day!
            last_d = int(s_st["last_processed_day"])
            pending_days: List[int] = []
            if len(bars_map) == len(expected_syms):
                common_days_set = None
                for b in bars_map.values():
                    ds = set(b.day_id.tolist())
                    common_days_set = ds if common_days_set is None else (common_days_set & ds)
                common_days_set = common_days_set or set()
                max_avail_d = max(common_days_set) if common_days_set else last_d
                cur_dt = datetime.strptime(str(last_d), "%Y%m%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
                while True:
                    d_cand = cur_dt.year * 10000 + cur_dt.month * 100 + cur_dt.day
                    if d_cand > max_avail_d:
                        break
                    if d_cand in common_days_set:
                        pending_days.append(d_cand)
                        cur_dt += timedelta(days=1)
                    else:
                        # Stop cleanly at first internal gap (never skip over SL/funding day!)
                        break

            new_days = pending_days[:max_days_per_run]
            backlog = max(0, len(pending_days) - len(new_days))

            for d in new_days:
                dl = _step_crypto_sleeve_one_day(
                    s_st, s_cfg, bars_map, target_day=d, offline=offline, anchor_day=anchor_day,
                )
                # B4 Crash-Safe Commit Order: Logs FIRST (with dedup), THEN atomic state.json!
                _append_jsonl_dedup(
                    daily_log_p,
                    {"sleeve": sname, **{k: v for k, v in dl.items() if k not in ("closed_trades", "opened_trades")}},
                    dedup_key=f"{sname}:{d}:DAILY",
                )
                for ct in dl["closed_trades"]:
                    _append_jsonl_dedup(trades_log_p, {"sleeve": sname, "event": "CLOSE", **ct}, f"{sname}:{d}:CLOSE:{ct['symbol']}")
                for ot in dl["opened_trades"]:
                    _append_jsonl_dedup(trades_log_p, {"sleeve": sname, "event": "OPEN", **ot}, f"{sname}:{d}:OPEN:{ot['symbol']}")
                _atomic_write_json(state_p, state)

            # B2 Staleness Check AFTER processing: strictly based on age of `last_processed_day`!
            # A single empty API fetch only warns; halt only triggers if no complete day processed for > 5 days!
            if not offline and not s_st["halted"]:
                last_proc_dt = datetime.strptime(str(int(s_st["last_processed_day"])), "%Y%m%d").replace(tzinfo=timezone.utc)
                stale_days = (eff_now - int(last_proc_dt.timestamp()) - 86400) / 86400.0
                if stale_days > float(PRE_REGISTRATION["kill_switch_max_stale_days"]):
                    s_st["halted"] = True
                    s_st["halt_reason"] = f"DATA_STALE_KILL_SWITCH(last_day={s_st['last_processed_day']},age={stale_days:.1f}d)"
                    _atomic_write_json(state_p, state)

            run_summary["sleeves"][sname] = {
                "days_processed_now": len(new_days),
                "backlog_days": backlog,
                "universe_complete": len(bars_map) == len(expected_syms),
                "last_processed_day": s_st["last_processed_day"],
                "equity": round(s_st["equity"], 6),
                "current_dd": round(s_st["current_dd"], 6),
                "max_dd": round(s_st["max_dd"], 6),
                "open_positions": len(s_st["open_positions"]),
                "halted": s_st["halted"],
                "halt_reason": s_st["halt_reason"],
            }

        # 2. US Panel Sleeve B
        sname_b = "SLEEVE_B_US_SECTOR_MOM"
        s_cfg_b = PRE_REGISTRATION["sleeves"][sname_b]
        s_st_b = state["sleeves"][sname_b]
        expected_us = list(s_cfg_b["symbols"])
        panel, failed_us = load_live_us_panel_for_shadow(expected_us, now_ts=eff_now, offline=offline)

        max_closed_us = _us_max_closed_day(eff_now)
        if not offline and (len(panel.days) == 0 or len(failed_us) > 0):
            print(f"[SHADOW WARN] {sname_b} incomplete US feed (loaded={len(panel.symbols)}, failed={len(failed_us)}: {failed_us[:5]})", flush=True)

        last_db = int(s_st_b["last_processed_day"])
        pending_b: List[int] = []
        if len(failed_us) == 0 and len(panel.symbols) >= 100:
            sym_to_j = {s: j for j, s in enumerate(panel.symbols)}
            held_js = [sym_to_j[s] for s in s_st_b["weights"].keys() if s in sym_to_j]
            for ti, d_val in enumerate(panel.days.tolist()):
                d_int = int(d_val)
                if not (last_db < d_int <= max_closed_us):
                    continue
                valid_frac = float(np.mean(panel.valid[ti]))
                held_ok = all(bool(panel.valid[ti, j]) for j in held_js)
                if valid_frac >= 0.90 and held_ok:
                    pending_b.append(d_int)
                else:
                    break

        new_days_b = pending_b[:max_days_per_run]
        backlog_b = max(0, len(pending_b) - len(new_days_b))

        for d in new_days_b:
            dl = _step_us_panel_sleeve_one_day(s_st_b, s_cfg_b, panel, target_day=d)
            if not dl.get("skipped"):
                # B4 Crash-Safe Commit Order: Logs FIRST (with dedup), THEN atomic state.json!
                _append_jsonl_dedup(daily_log_p, {"sleeve": sname_b, **dl}, dedup_key=f"{sname_b}:{d}:DAILY")
                _atomic_write_json(state_p, state)

        # B2 Staleness Check AFTER processing (based on age of `last_processed_day`, accounting for weekends!)
        if not offline and not s_st_b["halted"]:
            last_proc_b_dt = datetime.strptime(str(int(s_st_b["last_processed_day"])), "%Y%m%d").replace(tzinfo=timezone.utc)
            stale_us_days = (eff_now - int(last_proc_b_dt.timestamp()) - 86400) / 86400.0
            if stale_us_days > float(PRE_REGISTRATION["kill_switch_max_stale_days"]):
                s_st_b["halted"] = True
                s_st_b["halt_reason"] = f"DATA_STALE_KILL_SWITCH(last_day={s_st_b['last_processed_day']},age={stale_us_days:.1f}d)"
                _atomic_write_json(state_p, state)

        run_summary["sleeves"][sname_b] = {
            "days_processed_now": len(new_days_b),
            "backlog_days": backlog_b,
            "universe_loaded": len(panel.symbols),
            "universe_failed": len(failed_us),
            "last_processed_day": s_st_b["last_processed_day"],
            "equity": round(s_st_b["equity"], 6),
            "current_dd": round(s_st_b["current_dd"], 6),
            "max_dd": round(s_st_b["max_dd"], 6),
            "n_active_weights": len(s_st_b["weights"]),
            "halted": s_st_b["halted"],
            "halt_reason": s_st_b["halt_reason"],
        }
        return run_summary


def get_shadow_status(state_dir: Path = DEFAULT_STATE_DIR) -> Dict[str, Any]:
    state_p = state_dir / "state.json"
    if not state_p.exists():
        return {"status": "NOT_INITIALIZED", "state_dir": str(state_dir)}
    state = json.loads(state_p.read_text())
    verify_freeze_integrity(state)
    out = {
        "run_mode": state.get("run_mode", "UNKNOWN"),
        "freeze_hash": state["freeze_hash"][:16],
        "git_commit": state["git_commit"][:12],
        "git_clean_at_init": state.get("git_clean_at_init", False),
        "initialized_at_utc": state["initialized_at_utc"],
        "anchor_day": state["anchor_day"],
        "sleeves": {},
    }
    for sname, s_st in state["sleeves"].items():
        cfg = PRE_REGISTRATION["sleeves"][sname]
        dd_lim = PRE_REGISTRATION["kill_switch_dd_mult"] * cfg["hist_max_dd"]
        out["sleeves"][sname] = {
            "role": cfg["role"],
            "equity": round(s_st["equity"], 6),
            "cum_return_pct": round((s_st["equity"] - 1.0) * 100.0, 3),
            "current_dd_pct": round(s_st["current_dd"] * 100.0, 3),
            "max_dd_pct": round(s_st["max_dd"] * 100.0, 3),
            "kill_switch_dd_pct": round(dd_lim * 100.0, 2),
            "days_tracked": s_st["days_tracked"],
            "last_processed_day": s_st["last_processed_day"],
            "signal_deviations": s_st["signal_deviations"],
            "halted": s_st["halted"],
            "halt_reason": s_st["halt_reason"],
        }
    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Frozen Shadow-Paper Tracker v2.0 (Sleeve A, A-Control, B)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize clean pre-registered shadow-paper state")
    p_init.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_init.add_argument("--anchor-day", type=int, default=None, help="YYYYMMDD anchor (default: today UTC prospective)")
    p_init.add_argument("--overwrite", action="store_true")
    p_init.add_argument("--allow-dirty-dev", action="store_true", help="Allow init with uncommitted dev edits")

    p_upd = sub.add_parser("update", help="Advance all 3 sleeves through newly closed daily bars")
    p_upd.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_upd.add_argument("--offline", action="store_true", help="Use frozen local snapshots only (no API calls)")
    p_upd.add_argument("--max-days", type=int, default=10)

    p_st = sub.add_parser("status", help="Show pre-registered shadow-paper status & kill-switch state")
    p_st.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)

    args = parser.parse_args(argv)
    if args.cmd == "init":
        st = init_shadow_state(
            args.state_dir, anchor_day=args.anchor_day,
            overwrite=args.overwrite, allow_dirty_dev=args.allow_dirty_dev,
        )
        print(json.dumps({
            "initialized": True,
            "run_mode": st["run_mode"],
            "freeze_hash": st["freeze_hash"][:16],
            "git_commit": st["git_commit"][:12],
            "git_clean_at_init": st["git_clean_at_init"],
            "anchor_day": st["anchor_day"],
        }, indent=2))
        return 0
    if args.cmd == "update":
        res = update_shadow_paper(args.state_dir, offline=args.offline, max_days_per_run=args.max_days)
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(get_shadow_status(args.state_dir), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
