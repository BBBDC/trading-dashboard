#!/usr/bin/env python3
"""
strategies.py
=============
Implementierung der 6 orthogonalen Strategie-Familien (+ Ablations-Baselines):
  Kurz-TF:
    - ORAX (Richtung A: Opening-Range Acceptance)
    - FFX  (Richtung B: Forced-Flow Exhaustion Mean-Reversion mit Crash-Guard)
    - CEX  (Richtung C: Multi-Day Compression-Expansion + Donchian Ablation)
  Groß-TF:
    - TPQ  (Richtung 1: Trend Persistence Quality mit asymmetrischer Semivarianz)
    - XSM  (Richtung 2: Cross-Sectional Residual-Momentum + Dispersion + Regime)
    - REG  (Richtung 3: Variance-Ratio Regime-Adaptive Dual-Engine + Ablationen)
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from .data_loader import extract_ny_session_arrays, extract_utc_slot_arrays
from .engine import TradeRecord, simulate_symbol_signals
from .indicators import (
    atr_wilder_np,
    compute_cex_features,
    compute_ffx_features,
    compute_orax_features,
    compute_reg_features,
    compute_tpq_features,
    ema_np,
    rolling_max_np,
    rolling_min_np,
)


# ---------------------------------------------------------------------------
# Richtung A: ORAX (Opening-Range Acceptance)
# ---------------------------------------------------------------------------

def make_orax_signal_fn(
    bars: Dict[str, np.ndarray],
    asset_class: str,
    tf: str,
    bench_bars: Optional[Dict[str, np.ndarray]] = None,
    rvol_min: float = 1.20,
    er_min: float = 0.50,
    max_gap_atr: float = 2.0,
    allow_short: bool = True,
    sl_atr_mult: float = 1.5,
    use_resid_filter: bool = True,
    precomputed: Optional[Dict[str, Any]] = None,
) -> Tuple[Callable[[int, Optional[Dict[str, Any]]], Dict[str, Any]], int]:
    t = bars["t"]
    c = bars["c"]
    h = bars["h"]
    l = bars["l"]
    if precomputed is not None and "feat" in precomputed:
        day_int = precomputed["day_int"]
        mod = precomputed["mod"]
        max_hold = precomputed["max_hold"]
        eod_min = precomputed["eod_min"]
        cutoff_min = precomputed["cutoff_min"]
        feat = precomputed["feat"]
    else:
        if asset_class == "US":
            day_int, mod, bid = extract_ny_session_arrays(t)
            bench_day = extract_ny_session_arrays(bench_bars["t"])[0] if bench_bars is not None else None
            or_bars = 2 if tf == "15m" else 1
            cutoff_min = 14 * 60 + 30  # keine neuen Intraday-Entries ab 14:30 NY
            eod_min = 15 * 60 + 30     # Exit zu 15:45 Open (bzw. 15:30 bei 30m)
            if tf == "30m":
                eod_min = 15 * 60
            max_hold = 26 if tf == "15m" else 13
        else:
            slot_m = 15 if tf == "15m" else 30
            day_int, slots = extract_utc_slot_arrays(t, slot_minutes=slot_m)
            bid = np.zeros(len(t), dtype=np.int32)
            prev_d = -1
            cnt = 0
            for idx, d in enumerate(day_int.tolist()):
                if d != prev_d:
                    prev_d = d
                    cnt = 0
                else:
                    cnt += 1
                bid[idx] = cnt
            mod = ((t % 86400) // 60).astype(np.int32)
            bench_day = extract_utc_slot_arrays(bench_bars["t"], slot_minutes=slot_m)[0] if bench_bars is not None else None
            or_bars = 2 if tf == "15m" else 1
            cutoff_min = 16 * 60
            eod_min = 23 * 60 + 30
            max_hold = 96 if tf == "15m" else 48

        slots = mod
        feat = compute_orax_features(
            bars, day_int, bid, slots, or_bars=or_bars,
            bench_bars=bench_bars, bench_day_int=bench_day,
        )
        if precomputed is not None:
            precomputed.update({
                "day_int": day_int, "mod": mod, "max_hold": max_hold,
                "eod_min": eod_min, "cutoff_min": cutoff_min, "feat": feat,
            })
    or_high = feat["or_high"]
    or_low = feat["or_low"]
    or_ready = feat["or_ready"]
    gap_atr = feat["gap_atr"]
    or_rvol = feat["or_rvol"]
    or_er = feat["or_er"]
    or_resid = feat["or_resid_ret"]
    vwap = feat["session_vwap"]
    atr14 = feat["atr14"]

    # Tracke ob heute bereits gehandelt wurde (max 1 Trade pro Tag & Symbol)
    traded_day = [-1]

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if pos is not None:
            # Session-Close Exit (kausal ueber min_of_day oder Tageswechsel beim naechsten Open)
            if int(mod[i]) >= eod_min:
                return {"exit": True, "reason": "EOD"}
            # Falls am Vortag auf Halbtages-Schluss kein Exit kam und jetzt neuer Tag beginnt
            entry_d = int(day_int[pos["entry_idx"]])
            if int(day_int[i]) != entry_d:
                return {"exit": True, "reason": "EOD_NEXT"}
            # VWAP-Bruch Exit zur Kapitalbindung
            if pos["direction"] == 1 and float(c[i]) < float(vwap[i]):
                return {"exit": True, "reason": "VWAP_FAIL"}
            if pos["direction"] == -1 and float(c[i]) > float(vwap[i]):
                return {"exit": True, "reason": "VWAP_FAIL"}
            return {"exit": False}

        if not bool(or_ready[i]) or int(mod[i]) >= cutoff_min:
            return {"side": 0}
        di = int(day_int[i])
        if traded_day[0] == di:
            return {"side": 0}

        rv = float(or_rvol[i])
        er = float(or_er[i])
        ga = float(gap_atr[i])
        at = float(atr14[i])
        oh = float(or_high[i])
        ol = float(or_low[i])
        vw = float(vwap[i])
        res = float(or_resid[i])
        ci = float(c[i])
        if not (math.isfinite(rv) and math.isfinite(er) and math.isfinite(at) and math.isfinite(oh) and math.isfinite(ol)):
            return {"side": 0}
        if math.isfinite(ga) and abs(ga) > max_gap_atr:
            return {"side": 0}
        if rv < rvol_min or er < er_min:
            return {"side": 0}

        or_rng = oh - ol
        sl_dist = max(sl_atr_mult * at, or_rng * 0.75)

        # Long Acceptance
        if ci > oh and ci > vw and (not use_resid_filter or (math.isfinite(res) and res > 0.0)):
            traded_day[0] = di
            return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}

        # Short Acceptance
        if allow_short and ci < ol and ci < vw and (not use_resid_filter or (math.isfinite(res) and res < 0.0)):
            traded_day[0] = di
            return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0}

        return {"side": 0}

    return signal_fn, max_hold


# ---------------------------------------------------------------------------
# Richtung B: FFX (Forced-Flow Exhaustion Mean Reversion)
# ---------------------------------------------------------------------------

def make_ffx_signal_fn(
    bars: Dict[str, np.ndarray],
    asset_class: str,
    tf: str,
    shock_k: int = 3,
    shock_thresh: float = 2.2,
    vol_z_min: float = 1.2,
    range_exp_min: float = 1.3,
    wick_min: float = 0.25,
    vwap_atr_min: float = 1.0,
    dd_guard: float = -0.20,
    vol_reg_guard: float = 2.2,
    allow_long: bool = True,
    allow_short: bool = True,
    sl_atr_mult: float = 2.5,
    tp_r_mult: float = 2.0,
    use_vwap_exit: bool = True,
    precomputed: Optional[Dict[str, Any]] = None,
) -> Tuple[Callable[[int, Optional[Dict[str, Any]]], Dict[str, Any]], int]:
    t = bars["t"]
    c = bars["c"]
    if precomputed is not None and "feat" in precomputed:
        max_hold = precomputed["max_hold"]
        feat = precomputed["feat"]
    else:
        if asset_class == "US":
            day_int, mod, _ = extract_ny_session_arrays(t)
            slots = mod
            max_hold = 24 if tf == "15m" else (12 if tf == "30m" else 8)
        else:
            slot_m = 15 if tf == "15m" else (30 if tf == "30m" else 60)
            day_int, slots = extract_utc_slot_arrays(t, slot_minutes=slot_m)
            max_hold = 32 if tf == "15m" else (24 if tf == "30m" else 16)

        feat = compute_ffx_features(bars, day_int, slots, shock_k=shock_k)
        if precomputed is not None:
            precomputed.update({"max_hold": max_hold, "feat": feat})
    shock_z = feat["shock_z"]
    vol_z = feat["vol_z"]
    range_exp = feat["range_exp"]
    clv = feat["clv"]
    lw = feat["lower_wick"]
    uw = feat["upper_wick"]
    vwap = feat["vwap"]
    vwap_dist = feat["vwap_dist_atr"]
    atr14 = feat["atr14"]
    day_dd30 = feat["day_dd30"]
    day_vol_reg = feat["day_vol_regime"]
    day_slope = feat["day_ema50_slope"]

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if pos is not None:
            if use_vwap_exit and math.isfinite(vwap[i]):
                if pos["direction"] == 1 and float(c[i]) >= float(vwap[i]):
                    return {"exit": True, "reason": "VWAP_TARGET"}
                if pos["direction"] == -1 and float(c[i]) <= float(vwap[i]):
                    return {"exit": True, "reason": "VWAP_TARGET"}
            return {"exit": False}

        sz = float(shock_z[i])
        vz = float(vol_z[i])
        re = float(range_exp[i])
        vd = float(vwap_dist[i])
        at = float(atr14[i])
        dd = float(day_dd30[i])
        vr = float(day_vol_reg[i])
        slp = float(day_slope[i])
        if not (math.isfinite(sz) and math.isfinite(vz) and math.isfinite(re) and math.isfinite(vd) and math.isfinite(at)):
            return {"side": 0}
        if at <= 0.0:
            return {"side": 0}

        # Crash-Guard gegen kaskadierende Abwaertsregime
        if math.isfinite(vr) and vr > vol_reg_guard:
            return {"side": 0}

        sl_dist = sl_atr_mult * at
        tp_dist = tp_r_mult * sl_dist if tp_r_mult > 0 else 0.0

        # Long nach Verkaufs-Klimax + Absorption
        if allow_long and sz <= -shock_thresh and vz >= vol_z_min and re >= range_exp_min and vd <= -vwap_atr_min:
            # Crash-Guard: nicht im tiefen Struktur-Crash ohne Boden
            if math.isfinite(dd) and dd < dd_guard and math.isfinite(slp) and slp < -0.5:
                return {"side": 0}
            if float(lw[i]) >= wick_min or float(clv[i]) >= -0.15:
                return {"side": 1, "sl_dist": sl_dist, "tp_dist": tp_dist}

        # Short nach Kauf-Erschoepfung + oberem Docht
        if allow_short and sz >= shock_thresh and vz >= vol_z_min and re >= range_exp_min and vd >= vwap_atr_min:
            if float(uw[i]) >= wick_min or float(clv[i]) <= 0.15:
                return {"side": -1, "sl_dist": sl_dist, "tp_dist": tp_dist}

        return {"side": 0}

    return signal_fn, max_hold


# ---------------------------------------------------------------------------
# Richtung C: CEX (Multi-Day Compression-Expansion) + Donchian Ablation
# ---------------------------------------------------------------------------

def make_cex_signal_fn(
    bars: Dict[str, np.ndarray],
    asset_class: str,
    tf: str,
    comp_rank_max: float = 0.35,
    rvol_min: float = 1.25,
    er_min: float = 0.45,
    sl_atr_mult: float = 2.5,
    trail_atr_mult: float = 3.0,
    allow_short: bool = True,
    ablation_raw_donchian: bool = False,
    precomputed: Optional[Dict[str, Any]] = None,
) -> Tuple[Callable[[int, Optional[Dict[str, Any]]], Dict[str, Any]], int]:
    t = bars["t"]
    h = bars["h"]
    l = bars["l"]
    c = bars["c"]
    if precomputed is not None and "feat" in precomputed:
        max_hold = precomputed["max_hold"]
        feat = precomputed["feat"]
    else:
        if asset_class == "US":
            day_int, _, _ = extract_ny_session_arrays(t)
            bpd = 26 if tf == "15m" else (13 if tf == "30m" else 7)
            max_hold = 10 * bpd
        else:
            slot_m = 15 if tf == "15m" else (30 if tf == "30m" else 60)
            day_int, _ = extract_utc_slot_arrays(t, slot_minutes=slot_m)
            bpd = 96 if tf == "15m" else (48 if tf == "30m" else 24)
            max_hold = 7 * bpd

        feat = compute_cex_features(bars, day_int, bars_per_day=bpd)
        if precomputed is not None:
            precomputed.update({"max_hold": max_hold, "feat": feat})
    gk_rank = feat["gk_ratio_rank"]
    box_h = feat["box_high_prev"]
    box_l = feat["box_low_prev"]
    rvol = feat["rvol_break"]
    er6 = feat["er6"]
    atr14 = feat["atr14"]
    mom20 = feat["day_mom20"]

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        at = float(atr14[i])
        if pos is not None:
            if not math.isfinite(at):
                return {"exit": False}
            if pos["direction"] == 1:
                pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                return {"exit": False, "trail_sl": pos["max_fav"] - trail_atr_mult * at}
            else:
                pos["max_fav"] = min(pos["max_fav"], float(l[i]))
                return {"exit": False, "trail_sl": pos["max_fav"] + trail_atr_mult * at}

        bh = float(box_h[i])
        bl = float(box_l[i])
        ci = float(c[i])
        m20 = float(mom20[i])
        if not (math.isfinite(bh) and math.isfinite(bl) and math.isfinite(at) and math.isfinite(m20)):
            return {"side": 0}

        if not ablation_raw_donchian:
            gr = float(gk_rank[i])
            rv = float(rvol[i])
            er = float(er6[i])
            if not (math.isfinite(gr) and math.isfinite(rv) and math.isfinite(er)):
                return {"side": 0}
            if gr > comp_rank_max or rv < rvol_min or er < er_min:
                return {"side": 0}

        sl_dist = max(sl_atr_mult * at, 0.5 * (bh - bl))
        if ci > bh and m20 > 0.0:
            return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
        if allow_short and ci < bl and m20 < 0.0:
            return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0}
        return {"side": 0}

    return signal_fn, max_hold


# ---------------------------------------------------------------------------
# Richtung 1 (Groß-TF): TPQ (Trend Persistence Quality)
# ---------------------------------------------------------------------------

def make_tpq_signal_fn(
    bars: Dict[str, np.ndarray],
    tf: str,
    tpq_thresh: float = 0.25,
    er_min: float = 0.22,
    rs_max_long: float = 1.35,
    overext_max: float = 3.5,
    sl_atr_mult: float = 2.5,
    trail_atr_mult: float = 3.5,
    allow_short: bool = False,
    use_vol_sizing: bool = True,
    ablation_fixed_tp: float = 0.0,
    precomputed: Optional[Dict[str, Any]] = None,
) -> Tuple[Callable[[int, Optional[Dict[str, Any]]], Dict[str, Any]], int]:
    h = bars["h"]
    l = bars["l"]
    c = bars["c"]
    horizons = (20, 60, 120) if tf != "1d" else (10, 30, 60)
    max_hold = 90 if tf != "1d" else 60
    if precomputed is not None and "feat" in precomputed:
        feat = precomputed["feat"]
    else:
        feat = compute_tpq_features(bars, horizons=horizons)
        if precomputed is not None:
            precomputed["feat"] = feat
    tpq = feat["tpq_score"]
    mom = feat["mom_composite"]
    er_m = feat["er_mid"]
    rs = feat["rs_ratio"]
    overext = feat["overext_atr"]
    rv20 = feat["rv20"]
    atr14 = feat["atr14"]

    # Ziel-Bar-Vola fuer Vol-Managed Sizing (median typische Bar-Vola)
    target_rv = 0.02 if tf == "1d" else 0.015

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        at = float(atr14[i])
        mc = float(mom[i])
        rsi = float(rs[i])
        if pos is not None:
            if pos["direction"] == 1:
                if math.isfinite(mc) and mc <= 0.0:
                    return {"exit": True, "reason": "MOM_DECAY"}
                if math.isfinite(rsi) and rsi > 1.75:
                    return {"exit": True, "reason": "SEMIVAR_WARN"}
                if math.isfinite(at):
                    pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                    return {"exit": False, "trail_sl": pos["max_fav"] - trail_atr_mult * at}
            else:
                if math.isfinite(mc) and mc >= 0.0:
                    return {"exit": True, "reason": "MOM_DECAY"}
                if math.isfinite(rsi) and rsi < 0.57:
                    return {"exit": True, "reason": "SEMIVAR_WARN"}
                if math.isfinite(at):
                    pos["max_fav"] = min(pos["max_fav"], float(l[i]))
                    return {"exit": False, "trail_sl": pos["max_fav"] + trail_atr_mult * at}
            return {"exit": False}

        sc = float(tpq[i])
        er = float(er_m[i])
        ox = float(overext[i])
        rv = float(rv20[i])
        if not (math.isfinite(sc) and math.isfinite(er) and math.isfinite(rsi) and math.isfinite(ox) and math.isfinite(at)):
            return {"side": 0}

        sl_dist = sl_atr_mult * at
        tp_dist = ablation_fixed_tp * sl_dist if ablation_fixed_tp > 0 else 0.0
        size_m = 1.0
        if use_vol_sizing and math.isfinite(rv) and rv > 1e-6:
            size_m = max(0.4, min(1.5, target_rv / rv))

        if sc >= tpq_thresh and er >= er_min and rsi <= rs_max_long and ox <= overext_max:
            return {"side": 1, "sl_dist": sl_dist, "tp_dist": tp_dist, "size_mult": size_m}
        if allow_short and sc <= -tpq_thresh and er >= er_min and rsi >= (1.0 / rs_max_long) and ox >= -overext_max:
            return {"side": -1, "sl_dist": sl_dist, "tp_dist": tp_dist, "size_mult": size_m}
        return {"side": 0}

    return signal_fn, max_hold


# ---------------------------------------------------------------------------
# Richtung 3 (Groß-TF): REG (Variance-Ratio Regime-Adaptive Dual-Engine)
# ---------------------------------------------------------------------------

def make_reg_signal_fn(
    bars: Dict[str, np.ndarray],
    vr_hyst: float = 0.10,
    er_trend_min: float = 0.28,
    er_range_max: float = 0.24,
    z_entry: float = 1.6,
    allow_short: bool = True,
    mode: str = "DUAL",  # "DUAL", "TREND_ONLY", "RANGE_ONLY", "RANDOM_REGIME"
    seed: int = 42,
    precomputed: Optional[Dict[str, Any]] = None,
) -> Tuple[Callable[[int, Optional[Dict[str, Any]]], Dict[str, Any]], int]:
    h = bars["h"]
    l = bars["l"]
    c = bars["c"]
    if precomputed is not None and "feat" in precomputed:
        feat = precomputed["feat"]
    else:
        feat = compute_reg_features(bars, vr_q=5, vr_window=60, er_window=20)
        if precomputed is not None:
            precomputed["feat"] = feat
    vr = feat["vr"]
    er = feat["er"]
    zp = feat["z_price"]
    pmax = feat["prev_max20"]
    pmin = feat["prev_min20"]
    ema50 = feat["ema50"]
    ema200 = feat["ema200"]
    atr14 = feat["atr14"]

    # Hysterese-Regime kausal vorberechnen (+1 TREND, -1 RANGE, 0 NEUTRAL)
    n = len(c)
    regime = np.zeros(n, dtype=np.int8)
    cur_reg = 0
    for i in range(n):
        vri = float(vr[i])
        eri = float(er[i])
        if not (math.isfinite(vri) and math.isfinite(eri)):
            continue
        if cur_reg == 0:
            if vri > 1.0 + vr_hyst and eri >= er_trend_min:
                cur_reg = 1
            elif vri < 1.0 - vr_hyst and eri <= er_range_max:
                cur_reg = -1
        elif cur_reg == 1:
            if vri < 1.0:
                cur_reg = 0
        elif cur_reg == -1:
            if vri > 1.0:
                cur_reg = 0
        regime[i] = cur_reg

    if mode == "RANDOM_REGIME":
        import random as _rnd
        rng = _rnd.Random(seed)
        switches = int(np.sum(np.diff(regime) != 0))
        p_sw = switches / max(1, n)
        r_arr = np.zeros(n, dtype=np.int8)
        st = 0
        for i in range(n):
            if rng.random() < p_sw:
                st = rng.choice([-1, 0, 1])
            r_arr[i] = st
        regime = r_arr

    pos_mode = [""]  # trackt ob aktuelle Pos TREND oder RANGE ist

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        at = float(atr14[i])
        zi = float(zp[i])
        ci = float(c[i])
        if pos is not None:
            if pos_mode[0] == "RANGE":
                if math.isfinite(zi):
                    if pos["direction"] == 1 and zi >= 0.0:
                        return {"exit": True, "reason": "Z_MEAN"}
                    if pos["direction"] == -1 and zi <= 0.0:
                        return {"exit": True, "reason": "Z_MEAN"}
            else:
                if math.isfinite(at):
                    if pos["direction"] == 1:
                        pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                        return {"exit": False, "trail_sl": pos["max_fav"] - 3.0 * at}
                    else:
                        pos["max_fav"] = min(pos["max_fav"], float(l[i]))
                        return {"exit": False, "trail_sl": pos["max_fav"] + 3.0 * at}
            return {"exit": False}

        reg = int(regime[i])
        if mode == "TREND_ONLY":
            reg = 1
        elif mode == "RANGE_ONLY":
            reg = -1

        pmx = float(pmax[i])
        pmn = float(pmin[i])
        e50 = float(ema50[i])
        e200 = float(ema200[i])
        if not (math.isfinite(at) and math.isfinite(e50) and math.isfinite(e200)):
            return {"side": 0}

        if reg == 1 and math.isfinite(pmx) and math.isfinite(pmn):
            sl_dist = 2.5 * at
            if ci > pmx and ci > e50:
                pos_mode[0] = "TREND"
                return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
            if allow_short and ci < pmn and ci < e50:
                pos_mode[0] = "TREND"
                return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0}
        elif reg == -1 and math.isfinite(zi):
            sl_dist = 2.5 * at
            if zi <= -z_entry and ci > e200:
                pos_mode[0] = "RANGE"
                return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
            if allow_short and zi >= z_entry and ci < e200:
                pos_mode[0] = "RANGE"
                return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0}

        return {"side": 0}

    return signal_fn, 60


# ---------------------------------------------------------------------------
# Richtung 2 (Groß-TF): XSM (Cross-Sectional Residual-Momentum Portfolio)
# ---------------------------------------------------------------------------

def run_xsm_portfolio(
    bars_by_sym: Dict[str, Dict[str, np.ndarray]],
    bench_sym: str,
    start_ts: int,
    end_ts: int,
    base_cost_rt: float,
    cost_mult: float = 1.0,
    lookback: int = 60,
    skip_bars: int = 5,
    rebal_every: int = 5,
    top_k: int = 5,
    disp_quantile_min: float = 0.25,
    invert_ranking: bool = False,
    use_market_filter: bool = True,
) -> Dict[str, Any]:
    """
    Kausale Multi-Asset-Rotation:
      - Alle Zeitreihen werden auf den Kalender von `bench_sym` ausgerichtet.
      - Signal am Close[i] -> Rebalancing zum Open[i+1].
      - Misst Beta-bereinigtes Residual-Momentum (t-lookback-skip .. t-skip) / Idiosyncratic Vol.
      - Aktiv nur bei ausreichender Dispersion UND positivem Benchmark-Trend (oder Cash).
      - Berechnet Sharpe, CAGR, MaxDD, Turnover, 2x-Kosten, und Vergleich gegen Equal-Weight B&H!
    """
    bench = bars_by_sym.get(bench_sym)
    if not bench:
        return {"error": f"Benchmark {bench_sym} fehlt"}

    bt = bench["t"]
    n = len(bt)
    syms = sorted([s for s in bars_by_sym.keys() if s != bench_sym])
    if len(syms) < top_k:
        top_k = max(1, len(syms) // 2)

    # Zeitachsen-Alignment auf Benchmark-Timestamps (nur exakte Treffer, kausal vorwaerts)
    t_to_idx = {int(ts): idx for idx, ts in enumerate(bt.tolist())}
    o_mat = np.full((len(syms), n), np.nan, dtype=np.float64)
    c_mat = np.full((len(syms), n), np.nan, dtype=np.float64)
    for si, s in enumerate(syms):
        sb = bars_by_sym[s]
        st, so, sc = sb["t"], sb["o"], sb["c"]
        for k in range(len(st)):
            j = t_to_idx.get(int(st[k]))
            if j is not None:
                o_mat[si, j] = float(so[k])
                c_mat[si, j] = float(sc[k])

    bo, bc = bench["o"], bench["c"]
    r_mat = np.full((len(syms), n), np.nan, dtype=np.float64)
    rb = np.full(n, np.nan, dtype=np.float64)
    rb[1:] = bc[1:] / bc[:-1] - 1.0
    r_mat[:, 1:] = c_mat[:, 1:] / c_mat[:, :-1] - 1.0

    # Benchmark 60-Bar-Trend
    b_ema50 = ema_np(bc, 50)
    b_ema200 = ema_np(bc, 150)

    eff_cost_oneway = 0.5 * base_cost_rt * cost_mult
    w_cur = np.zeros(len(syms), dtype=np.float64)
    port_rets: List[float] = []
    bh_rets: List[float] = []
    dates_out: List[int] = []
    rebal_turns: List[float] = []
    disp_hist: List[float] = []
    active_days = 0

    last_rebal_i = -999
    for i in range(max(lookback + skip_bars + 10, 155), n - 1):
        ti = int(bt[i])
        t_next = int(bt[i + 1])

        # Rendite auf Intervall [i -> i+1] wenn innerhalb [start_ts, end_ts]
        # Rebalance-Entscheidung wird am Close[i] getroffen -> Ausfuehrung Open[i+1]
        in_win = (start_ts <= t_next <= end_ts)

        # Halte-Rendite Close[i] -> Open[i+1] mit alten Gewichten
        r_co = 0.0
        for si in range(len(syms)):
            if w_cur[si] > 0 and math.isfinite(c_mat[si, i]) and math.isfinite(o_mat[si, i + 1]) and c_mat[si, i] > 0:
                r_co += w_cur[si] * (o_mat[si, i + 1] / c_mat[si, i] - 1.0)

        # Zielgewichte am Close[i] berechnen (nur alle rebal_every Bars)
        turnover = 0.0
        if (i - last_rebal_i) >= rebal_every:
            last_rebal_i = i
            w_target = np.zeros(len(syms), dtype=np.float64)

            # Markt-Regime pruefen
            mkt_ok = True
            if use_market_filter:
                mkt_ok = math.isfinite(b_ema50[i]) and math.isfinite(b_ema200[i]) and (bc[i] > b_ema50[i] or b_ema50[i] > b_ema200[i])

            # Residual-Momentum je Asset ueber [i - lookback - skip_bars + 1 .. i - skip_bars]
            scores: List[Tuple[int, float, float]] = []
            i0 = i - lookback - skip_bars + 1
            i1 = i - skip_bars + 1
            rb_win = rb[i0:i1]
            if np.all(np.isfinite(rb_win)):
                mb = float(np.mean(rb_win))
                vb = float(np.var(rb_win))
                for si in range(len(syms)):
                    rw = r_mat[si, i0:i1]
                    if np.all(np.isfinite(rw)) and math.isfinite(o_mat[si, i + 1]) and math.isfinite(c_mat[si, i + 1]):
                        mx = float(np.mean(rw))
                        beta = float(np.mean((rw - mx) * (rb_win - mb))) / vb if vb > 1e-12 else 1.0
                        beta = max(0.0, min(2.5, beta))
                        resid = rw - beta * rb_win
                        sd_res = float(np.std(resid, ddof=1))
                        if sd_res > 1e-9:
                            sc = float(np.sum(resid)) / (sd_res * math.sqrt(len(resid)))
                            scores.append((si, sc, sd_res))

            if len(scores) >= top_k:
                disp = float(np.std([x[1] for x in scores]))
                disp_ok = True
                if len(disp_hist) >= 10:
                    sorted_dh = sorted(disp_hist[-60:])
                    q_val = sorted_dh[int(disp_quantile_min * (len(sorted_dh) - 1))]
                    disp_ok = disp >= q_val
                disp_hist.append(disp)

                if mkt_ok and disp_ok:
                    scores.sort(key=lambda x: x[1], reverse=(not invert_ranking))
                    picks = scores[:top_k]
                    inv_vols = [1.0 / max(x[2], 1e-6) for x in picks]
                    tot_iv = sum(inv_vols)
                    for (si, _, _), iv in zip(picks, inv_vols):
                        w_target[si] = iv / tot_iv

            # Wende Gewichte an & berechne Turnover
            turnover = float(np.sum(np.abs(w_target - w_cur)))
            w_cur = w_target

        # Rendite Open[i+1] -> Close[i+1] mit neuen Gewichten
        r_oc = 0.0
        for si in range(len(syms)):
            if w_cur[si] > 0 and math.isfinite(o_mat[si, i + 1]) and math.isfinite(c_mat[si, i + 1]) and o_mat[si, i + 1] > 0:
                r_oc += w_cur[si] * (c_mat[si, i + 1] / o_mat[si, i + 1] - 1.0)

        day_ret = (1.0 + r_co) * (1.0 + r_oc) - 1.0 - turnover * eff_cost_oneway

        # Equal-Weight Buy & Hold Rendite auf denselben handelbaren Assets
        valid_bh = [
            c_mat[si, i + 1] / c_mat[si, i] - 1.0
            for si in range(len(syms))
            if math.isfinite(c_mat[si, i]) and math.isfinite(c_mat[si, i + 1]) and c_mat[si, i] > 0
        ]
        bh_ret = sum(valid_bh) / len(valid_bh) if valid_bh else 0.0

        if in_win:
            port_rets.append(day_ret)
            bh_rets.append(bh_ret)
            dates_out.append(t_next)
            if turnover > 0:
                rebal_turns.append(turnover)
            if float(np.sum(w_cur)) > 0.01:
                active_days += 1

    if len(port_rets) < 20:
        return {"bars": len(port_rets), "sharpe": 0.0, "cagr_pct": 0.0, "max_dd_pct": 0.0}

    pr = np.array(port_rets, dtype=np.float64)
    br = np.array(bh_rets, dtype=np.float64)
    ann_factor = 365.0 if len(syms) <= 5 else 252.0
    m_p, s_p = float(np.mean(pr)), float(np.std(pr, ddof=1))
    m_b, s_b = float(np.mean(br)), float(np.std(br, ddof=1))
    sharpe = (m_p / s_p * math.sqrt(ann_factor)) if s_p > 1e-12 else 0.0
    bh_sharpe = (m_b / s_b * math.sqrt(ann_factor)) if s_b > 1e-12 else 0.0

    eq_p = np.cumprod(1.0 + pr)
    pk_p = np.maximum.accumulate(eq_p)
    dd_p = float(np.max((pk_p - eq_p) / pk_p) * 100.0)
    cagr = (float(eq_p[-1]) ** (ann_factor / len(pr)) - 1.0) * 100.0

    eq_b = np.cumprod(1.0 + br)
    pk_b = np.maximum.accumulate(eq_b)
    dd_b = float(np.max((pk_b - eq_b) / pk_b) * 100.0)
    bh_cagr = (float(eq_b[-1]) ** (ann_factor / len(br)) - 1.0) * 100.0

    # Alpha-t gegen Equal-Weight B&H
    diff = pr - br
    md, sd_d = float(np.mean(diff)), float(np.std(diff, ddof=1))
    alpha_t = (md / (sd_d / math.sqrt(len(diff)))) if sd_d > 1e-12 else 0.0

    # Jensen Alpha (OLS r_p = alpha + beta * r_bh)
    beta_p = float(np.cov(pr, br, ddof=1)[0, 1] / np.var(br, ddof=1)) if np.var(br, ddof=1) > 1e-12 else 0.0
    resid_j = pr - beta_p * br
    mj, sj = float(np.mean(resid_j)), float(np.std(resid_j, ddof=1))
    jensen_t = (mj / (sj / math.sqrt(len(resid_j)))) if sj > 1e-12 else 0.0

    return {
        "bars": len(port_rets),
        "active_pct": round(100.0 * active_days / len(port_rets), 1),
        "sharpe": round(sharpe, 3),
        "cagr_pct": round(cagr, 2),
        "max_dd_pct": round(dd_p, 2),
        "bh_sharpe": round(bh_sharpe, 3),
        "bh_cagr_pct": round(bh_cagr, 2),
        "bh_max_dd_pct": round(dd_b, 2),
        "beta_to_bh": round(beta_p, 3),
        "jensen_alpha_ann_pct": round(mj * ann_factor * 100.0, 2),
        "jensen_t": round(jensen_t, 2),
        "excess_vs_bh_t": round(alpha_t, 2),
        "avg_rebal_turnover": round(float(np.mean(rebal_turns)) if rebal_turns else 0.0, 3),
        "rebalances": len(rebal_turns),
    }
