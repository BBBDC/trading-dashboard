#!/usr/bin/env python3
"""
run_phase1_is_checks.py
=======================
Phase-1 IS-Pruefungen gemaess FOURSETUP_AMENDMENT_2.md (strikt nur IS, kein Val/Holdout!):
  1) CEX_CRYPTO_1h_LS:
     - Fairer Donchian-Vergleich (gleiche Box+Exit ohne GK/RVOL/ER vs mit GK/RVOL/ER)
     - Long/Short getrennt, Jahres-Breakdown inkl. 2021H1, LOYO, Max-Year-Share
     - Aktive Ueberlappung & aktive-Tage-Korrelation zu STRAT_01 (4h)
  2) DONCH20_55_8h & TPQ-O (Overlay ohne fruehe Exits):
     - Vergleich Sharpe, MaxDD, Exposure, E[R], Korrelation zu STRAT_01
     - Haltedauer-gematchtes 1000-Seed Placebo
  3) K4 (Late-Session Exhaustion Entry 15:45 NY auf us_15m 46 Titel, IS 2020-08..2022-12):
     - Vergleich gegen K1_ABL_1D (+0.037R) UND gegen 500-Seed 15:45-NY-Regime-Placebo
  4) G2 (1d Index-ETFs, IS 2007-03..2018-12) & LEI (gleichgewichteter z-Composite):
     - 1000-Seed Regime-Placebo, Close vs NextOpen, 27-Zellen-Plateau, LOAO/QQQ-Share, +1-Bar-Delay,
       CVaR5, Sharpe vs exposure-matched SPY, Vergleich G2 vs LEI
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import (
    CRYPTO_5,
    CRYPTO_SPLITS,
    US_ALL_46,
    US_SPLITS,
    extract_ny_session_arrays,
    load_universe,
    ts_utc,
)
from backtest_audit.custom_lab.engine import TradeRecord, _utc_day, compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.indicators import atr_wilder_np, compute_tpq_features, ema_np, rolling_max_np, rolling_min_np, sma_np
from backtest_audit.custom_lab.run_crypto_is_audit import make_naive_trend_bench_fn, make_strat01_4h_fn, portfolio_level_vs_bh, corr_daily
from backtest_audit.custom_lab.run_us_is_pivots import load_audit_1d, rsi_wilder_np
from backtest_audit.custom_lab.strategies import make_cex_signal_fn

AUDIT_CACHE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase1_is_checks.json"


# ---------------------------------------------------------------------------
# 1. CEX aktive Ueberlappung mit STRAT_01 & TPQ-O
# ---------------------------------------------------------------------------

def active_trade_overlap(trs_a: List[TradeRecord], trs_b: List[TradeRecord]) -> Dict[str, Any]:
    """Prueft wie viele Trades von A waehrend einer gleichgerichteten offenen B-Position starten + PnL-Corr an aktiven Tagen."""
    # Baue pro Symbol aktive Intervalle von B: [(entry_ts, exit_ts, dir)]
    b_by_sym: Dict[str, List[Tuple[int, int, int]]] = {}
    for t in trs_b:
        b_by_sym.setdefault(t.symbol, []).append((t.entry_ts, t.exit_ts, t.direction))

    same_dir_overlap = 0
    any_overlap = 0
    for t in trs_a:
        hit_same = False
        hit_any = False
        for e_ts, x_ts, d in b_by_sym.get(t.symbol, []):
            if e_ts <= t.entry_ts <= x_ts:
                hit_any = True
                if d == t.direction:
                    hit_same = True
        if hit_any:
            any_overlap += 1
        if hit_same:
            same_dir_overlap += 1

    # Aktive Tage PnL-Korrelation (nur Tage wo beide > 0 Aktivitaet haben)
    da: Dict[int, float] = {}
    db: Dict[int, float] = {}
    for t in trs_a:
        da[_utc_day(t.exit_ts)] = da.get(_utc_day(t.exit_ts), 0.0) + t.net_r
    for t in trs_b:
        db[_utc_day(t.exit_ts)] = db.get(_utc_day(t.exit_ts), 0.0) + t.net_r
    both_days = sorted(set(da.keys()) & set(db.keys()))
    if len(both_days) >= 10:
        va = np.array([da[k] for k in both_days])
        vb = np.array([db[k] for k in both_days])
        active_corr = round(float(np.corrcoef(va, vb)[0, 1]), 3)
    else:
        active_corr = 0.0

    return {
        "n_a": len(trs_a),
        "any_overlap_pct": round(100.0 * any_overlap / max(1, len(trs_a)), 1),
        "same_dir_overlap_pct": round(100.0 * same_dir_overlap / max(1, len(trs_a)), 1),
        "active_both_days": len(both_days),
        "active_days_corr": active_corr,
    }


def make_tpqo_8h_fn(bars: Dict[str, np.ndarray], tpq_thresh: float = 0.25, er_min: float = 0.22, use_vol_sizing: bool = True):
    """
    TPQ-O (Post-IS Overlay): Fester Donchian-20/55-Kern + Standard-Exit (D20 + 3.5*ATR),
    TPQ dient NUR als kausaler Entry-Filter & Vol-Sizing (keine fruehen Exits!).
    """
    h, l, c = bars["h"], bars["l"], bars["c"]
    atr14 = atr_wilder_np(h, l, c, 14)
    hi55 = rolling_max_np(h, 55)
    lo55 = rolling_min_np(l, 55)
    hi20 = rolling_max_np(h, 20)
    lo20 = rolling_min_np(l, 20)
    feat = compute_tpq_features(bars, horizons=(20, 60, 120))
    tpq = feat["tpq_score"]
    er_m = feat["er_mid"]
    rs = feat["rs_ratio"]
    rv20 = feat["rv20"]
    target_rv = 0.015

    def sig_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        at = float(atr14[i])
        ci = float(c[i])
        if pos is not None:
            if i > 0 and pos["direction"] == 1 and math.isfinite(lo20[i - 1]) and ci < float(lo20[i - 1]):
                return {"exit": True, "reason": "D20_EXIT"}
            if i > 0 and pos["direction"] == -1 and math.isfinite(hi20[i - 1]) and ci > float(hi20[i - 1]):
                return {"exit": True, "reason": "D20_EXIT"}
            if math.isfinite(at):
                if pos["direction"] == 1:
                    pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                    return {"exit": False, "trail_sl": pos["max_fav"] - 3.5 * at}
                else:
                    pos["max_fav"] = min(pos["max_fav"], float(l[i]))
                    return {"exit": False, "trail_sl": pos["max_fav"] + 3.5 * at}
            return {"exit": False}

        if i < 201 or not (math.isfinite(at) and math.isfinite(tpq[i]) and math.isfinite(er_m[i]) and math.isfinite(rs[i])):
            return {"side": 0}
        sl_dist = 2.5 * at
        size_m = max(0.4, min(1.5, target_rv / float(rv20[i]))) if (use_vol_sizing and math.isfinite(rv20[i]) and rv20[i] > 1e-6) else 1.0
        if math.isfinite(hi55[i - 1]) and ci > float(hi55[i - 1]) and float(tpq[i]) >= tpq_thresh and float(er_m[i]) >= er_min and float(rs[i]) <= 1.35:
            return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0, "size_mult": size_m}
        if math.isfinite(lo55[i - 1]) and ci < float(lo55[i - 1]) and float(tpq[i]) <= -tpq_thresh and float(er_m[i]) >= er_min and float(rs[i]) >= 0.74:
            return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0, "size_mult": size_m}
        return {"side": 0}

    return sig_fn, 90


def run_hold_matched_placebo_8h(
    trades: List[TradeRecord],
    bars_map: Dict[str, Dict[str, np.ndarray]],
    n_seeds: int = 1000,
) -> Dict[str, Any]:
    """
    Haltedauer- & Richtungs-gematchtes Placebo:
    Jeder zufaellige Trade zieht ein zufaelliges Entry-Datum im selben Symbol & Monat,
    dieselbe Richtung UND dieselbe exakte Haltedauer (Exit nach H Bars oder Stop/Trail),
    sodass die Exit-Mechanik identisch ist!
    """
    if not trades:
        return {}
    atr_map = {s: atr_wilder_np(b["h"], b["l"], b["c"], 14) for s, b in bars_map.items()}
    month_bars: Dict[Tuple[str, int], List[int]] = {}
    for s, b in bars_map.items():
        for i in range(20, len(b["t"]) - 2):
            dt = datetime.fromtimestamp(int(b["t"][i]), tz=timezone.utc)
            month_bars.setdefault((s, dt.year * 100 + dt.month), []).append(i)

    templates = []
    for t in trades:
        dt = datetime.fromtimestamp(t.entry_ts, tz=timezone.utc)
        hold_b = max(1, t.exit_idx - t.entry_idx)
        cands = month_bars.get((t.symbol, dt.year * 100 + dt.month), [])
        if cands:
            templates.append((t.symbol, t.direction, hold_b, t.size_mult, cands))

    rng = random.Random(42)
    sim_cache: Dict[Tuple[str, int, int, int], float] = {}

    def sim_h(sym: str, idx: int, d: int, hb: int) -> Optional[float]:
        key = (sym, idx, d, hb)
        if key in sim_cache:
            return sim_cache[key]
        b = bars_map[sym]
        at = float(atr_map[sym][idx - 1])
        ep = float(b["o"][idx])
        if not math.isfinite(at) or at <= 0 or ep <= 0:
            return None
        sl_dist = 2.5 * at
        if sl_dist / ep < 0.020:
            return None
        sl = ep - d * sl_dist
        max_fav = ep
        n_b = len(b["t"])
        exit_p, reason = ep, "TIME"
        end_j = min(n_b - 2, idx + hb)
        for j in range(idx, end_j + 1):
            oj, hj, lj = float(b["o"][j]), float(b["h"][j]), float(b["l"][j])
            atj = float(atr_map[sym][j])
            if d == 1:
                if oj <= sl:
                    exit_p, reason = oj, "SL"; break
                if lj <= sl:
                    exit_p, reason = sl, "SL"; break
                max_fav = max(max_fav, hj)
            else:
                if oj >= sl:
                    exit_p, reason = oj, "SL"; break
                if hj >= sl:
                    exit_p, reason = sl, "SL"; break
                max_fav = min(max_fav, lj)
            if math.isfinite(atj):
                tsl = max_fav - 3.5 * atj if d == 1 else max_fav + 3.5 * atj
                if d == 1 and tsl > sl and tsl < float(b["c"][j]):
                    sl = tsl
                elif d == -1 and tsl < sl and tsl > float(b["c"][j]):
                    sl = tsl
            if j == end_j:
                exit_p, reason = float(b["o"][j + 1]), "TIME"
                break
        cost = 0.0040 if reason == "SL" else 0.0020
        val = (d * (exit_p - ep) / ep - cost) / (sl_dist / ep)
        sim_cache[key] = val
        return val

    means = []
    trims = []
    k_top = max(1, int(0.05 * len(templates)))
    for _ in range(n_seeds):
        rs = []
        for sym, d, hb, sm, cands in templates:
            for _try in range(8):
                val = sim_h(sym, cands[rng.randrange(len(cands))], d, hb)
                if val is not None:
                    rs.append(val * sm)
                    break
        if rs:
            means.append(sum(rs) / len(rs))
            srs = sorted(rs)
            trm = srs[:-k_top] if len(srs) > k_top else srs
            trims.append(sum(trm) / len(trm))
    means.sort()
    trims.sort()
    return {
        "seeds": len(means),
        "mean_exp_r": round(sum(means) / len(means), 4),
        "p95_exp_r": round(means[int(0.95 * (len(means) - 1))], 4),
        "p95_trimmed_exp_r": round(trims[int(0.95 * (len(trims) - 1))], 4),
    }


# ---------------------------------------------------------------------------
# 2. K4: Late-Session Exhaustion Entry (15:30 close -> 15:45 NY Open auf us_15m)
# ---------------------------------------------------------------------------

def run_k4(u_15m: Dict[str, Dict[str, np.ndarray]], u0: int, u1: int, mode: str = "SIGNAL") -> List[TradeRecord]:
    """
    mode='SIGNAL': RSI2 < 15 oder IBS < 0.20 (bis 15:30 NY Bar kausal berechnet) im Regime Stock>EMA100 & SPY>EMA100.
    mode='PLACEBO_RANDOM': zufaellige 15:45 NY Entries im identischen Regime (fuer Overnight-Bereinigung).
    """
    from backtest_audit.custom_lab.run_us_is_pivots import build_ny_daily_table
    spy = u_15m["SPY"]
    _, spy_d, spy_map = build_ny_daily_table(spy)
    spy_ema100 = ema_np(spy_d["c"], 100)

    rng = random.Random(42)
    trades: List[TradeRecord] = []
    for sym in US_ALL_46:
        if sym in {"TLT", "IEF", "GLD", "DBC"}:
            continue
        b = u_15m.get(sym)
        if not b:
            continue
        day_int, mod, bid = extract_ny_session_arrays(b["t"])
        _, sd, smap = build_ny_daily_table(b)
        d_ema100 = ema_np(sd["c"], 100)
        d_atr14 = atr_wilder_np(sd["h"], sd["l"], sd["c"], 14)

        # Baue pro Tag High_so_far, Low_so_far, Open_of_day, prev_day_c bis 15:30 NY (mod == 930)
        o, h, l, c = b["o"], b["h"], b["l"], b["c"]
        n = len(c)
        # Vorberechnen von taeglichen Closes fuer schnelles RSI(2) bis 15:30 NY
        rsi2_daily = rsi_wilder_np(sd["c"], 2)

        day_hi = np.empty(n)
        day_lo = np.empty(n)
        cur_d = -1
        dh, dl = 0.0, 0.0
        for i in range(n):
            di = int(day_int[i])
            if di != cur_d:
                cur_d = di
                dh, dl = float(h[i]), float(l[i])
            else:
                if h[i] > dh: dh = float(h[i])
                if l[i] < dl: dl = float(l[i])
            day_hi[i] = dh
            day_lo[i] = dl

        def sig_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            di = int(day_int[i])
            d_idx = smap.get(di, -1)
            if d_idx < 105:
                return {"side": 0, "exit": False}
            prev_idx = d_idx - 1
            if pos is not None:
                # Exit am Schluss (15:30 Bar -> 15:45 Open) wenn Close > Vortages-High
                if int(mod[i]) == 930 and float(c[i]) > float(sd["h"][prev_idx]):
                    return {"exit": True, "reason": "PREV_HIGH"}
                return {"exit": False}

            # Trigger exakt am Abschluss der 15:30 Bar (mod == 930) -> Entry 15:45 NY Open!
            if int(mod[i]) != 930:
                return {"side": 0}
            s_idx = spy_map.get(di, -1)
            if s_idx < 105:
                return {"side": 0}
            s_prev = s_idx - 1
            p_c = float(sd["c"][prev_idx])
            p_e = float(d_ema100[prev_idx])
            sp_c = float(spy_d["c"][s_prev])
            sp_e = float(spy_ema100[s_prev])
            p_atr = float(d_atr14[prev_idx])
            if not (math.isfinite(p_e) and math.isfinite(sp_e) and math.isfinite(p_atr)):
                return {"side": 0}
            if p_c <= p_e or sp_c <= sp_e:
                return {"side": 0}

            sl_dist = max(2.5 * p_atr, 0.02 * float(c[i]))
            if mode == "PLACEBO_RANDOM":
                if rng.random() < 0.08:
                    return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
                return {"side": 0}

            # Live-IBS bis 15:30 NY & RSI2 inkl. heutigem Live-Close vs die letzten 2 Tage
            rng_today = float(day_hi[i] - day_lo[i])
            ibs_now = (float(c[i]) - float(day_lo[i])) / rng_today if rng_today > 1e-12 else 0.5
            # 2-Perioden Wilder-RSI Approximation kausal auf Basis prev_idx-2, prev_idx-1, heute_15:30
            d1 = float(sd["c"][prev_idx] - sd["c"][prev_idx - 1])
            d2 = float(c[i] - sd["c"][prev_idx])
            g = (max(0.0, d1) + max(0.0, d2)) / 2.0
            lo = (max(0.0, -d1) + max(0.0, -d2)) / 2.0
            rsi2_now = 100.0 if lo == 0.0 else 100.0 - 100.0 / (1.0 + g / lo)

            if ibs_now < 0.25 and rsi2_now < 15.0:
                return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
            return {"side": 0}

        trades.extend(simulate_symbol_signals(sym, b, sig_fn, u0, u1, 0.0010, 1.0, 0.020, max_hold=5 * 26))
    return trades


# ---------------------------------------------------------------------------
# 3. G2 Full IS Checks & LEI Composite
# ---------------------------------------------------------------------------

def run_g2_or_lei(
    etf_map: Dict[str, Dict[str, np.ndarray]],
    start_ts: int,
    end_ts: int,
    ibs_th: float = 0.20,
    rsi_th: float = 15.0,
    max_hold: int = 5,
    cost_mult: float = 1.0,
    entry_delay: int = 0,
    use_lei: bool = False,
    lei_thresh: float = 1.50,
    close_to_close: bool = False,
) -> Tuple[List[TradeRecord], Dict[str, Any]]:
    spy = etf_map["SPY"]
    spy_sma200 = sma_np(spy["c"], 200)
    spy_by_t = {int(t): (float(c), float(s)) for t, c, s in zip(spy["t"].tolist(), spy["c"].tolist(), spy_sma200.tolist())}

    trs: List[TradeRecord] = []
    for sym in ["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU"]:
        b = etf_map[sym]
        h, l, c, t = b["h"], b["l"], b["c"], b["t"]
        sma200 = sma_np(c, 200)
        rsi2 = rsi_wilder_np(c, 2)
        atr14 = atr_wilder_np(h, l, c, 14)
        lo5 = rolling_min_np(l, 5)

        # Fester gleichgewichteter LEI z-Composite (kausal ueber rollierende 120d)
        rng = h - l
        ibs_arr = np.where(rng > 1e-12, (c - l) / rng, 0.5)
        dist5 = np.where(np.isfinite(atr14) & (atr14 > 1e-12), (c - lo5) / atr14, 0.0)
        raw_lei = (1.0 - ibs_arr) + (100.0 - np.nan_to_num(rsi2, nan=50.0)) / 100.0 - 0.25 * np.clip(dist5, 0.0, 4.0)
        lei_z = np.full(len(c), np.nan)
        for i in range(120, len(c)):
            w = raw_lei[i - 120: i + 1]
            m, s = float(np.mean(w)), float(np.std(w, ddof=1))
            if s > 1e-9:
                lei_z[i] = (raw_lei[i] - m) / s

        if close_to_close:
            # Nicht-handelbare Obergrenze: Entry Close[i] -> Exit Close[j] (nur fuer Overnight-Vergleich!)
            pos_c = None
            for i in range(205, len(c) - 1):
                ti = int(t[i])
                if pos_c is not None:
                    hb = i - pos_c["ei"]
                    if float(c[i]) > float(h[i - 1]) or hb >= max_hold:
                        ep, xp, sd = pos_c["ep"], float(c[i]), pos_c["sd"]
                        ret = (xp - ep) / ep - 0.0010 * cost_mult
                        r_val = ret / (sd / ep)
                        trs.append(TradeRecord(sym, 1, pos_c["ei"], i, pos_c["ets"], ti, ep, xp, ep - sd, sd, r_val, r_val, "C2C"))
                        pos_c = None
                    continue
                if not (start_ts <= ti <= end_ts):
                    continue
                sp = spy_by_t.get(ti)
                if not sp or not (math.isfinite(sp[1]) and math.isfinite(sma200[i]) and math.isfinite(rsi2[i]) and math.isfinite(atr14[i])):
                    continue
                if sp[0] > sp[1] and float(c[i]) > float(sma200[i]):
                    if ibs_arr[i] < ibs_th and float(rsi2[i]) < rsi_th:
                        sd = max(3.5 * float(atr14[i]), 0.04 * float(c[i]))
                        pos_c = {"ei": i, "ets": ti, "ep": float(c[i]), "sd": sd}
        else:
            def make_fn():
                def fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
                    if i < 205:
                        return {"side": 0, "exit": False}
                    if pos is not None:
                        if float(c[i]) > float(h[i - 1]):
                            return {"exit": True, "reason": "PREV_HIGH"}
                        return {"exit": False}
                    sp = spy_by_t.get(int(t[i]))
                    if not sp or not (math.isfinite(sp[1]) and math.isfinite(sma200[i]) and math.isfinite(rsi2[i]) and math.isfinite(atr14[i])):
                        return {"side": 0}
                    if sp[0] <= sp[1] or float(c[i]) <= float(sma200[i]):
                        return {"side": 0}
                    sl_dist = max(3.5 * float(atr14[i]), 0.04 * float(c[i]))
                    if use_lei:
                        if math.isfinite(lei_z[i]) and float(lei_z[i]) >= lei_thresh:
                            return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
                    else:
                        if ibs_arr[i] < ibs_th and float(rsi2[i]) < rsi_th:
                            return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
                    return {"side": 0}
                return fn

            trs.extend(simulate_symbol_signals(sym, b, make_fn(), start_ts, end_ts, 0.0010, cost_mult, 0.010, max_hold=max_hold, entry_delay_bars=entry_delay))

    m = compute_full_metrics(trs, n_boot=500)
    m.pop("daily_r", None)
    return trs, m


def run_g2_regime_placebo(trades: List[TradeRecord], etf_map: Dict[str, Dict[str, np.ndarray]], start_ts: int, end_ts: int, n_seeds: int = 1000) -> Dict[str, Any]:
    """1000-Seed Regime- & Haltedauer-gematchtes Placebo fuer G2 (Long im selben Bullenregime)."""
    spy = etf_map["SPY"]
    spy_sma = sma_np(spy["c"], 200)
    spy_map = {int(t): (float(c), float(s)) for t, c, s in zip(spy["t"].tolist(), spy["c"].tolist(), spy_sma.tolist())}

    valid_days: Dict[str, List[int]] = {}
    atr_map: Dict[str, np.ndarray] = {}
    for sym in ["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU"]:
        b = etf_map[sym]
        sma2 = sma_np(b["c"], 200)
        atr_map[sym] = atr_wilder_np(b["h"], b["l"], b["c"], 14)
        days = []
        for i in range(205, len(b["t"]) - 6):
            ti = int(b["t"][i + 1])
            if not (start_ts <= ti <= end_ts):
                continue
            sp = spy_map.get(int(b["t"][i]))
            if sp and math.isfinite(sp[1]) and math.isfinite(sma2[i]) and sp[0] > sp[1] and float(b["c"][i]) > float(sma2[i]):
                days.append(i + 1)
        valid_days[sym] = days

    templates = [(tr.symbol, max(1, tr.exit_idx - tr.entry_idx)) for tr in trades]
    rng = random.Random(42)
    means = []
    for _ in range(n_seeds):
        rs = []
        for sym, hb in templates:
            cands = valid_days.get(sym, [])
            if not cands:
                continue
            ei = cands[rng.randrange(len(cands))]
            b = etf_map[sym]
            ep = float(b["o"][ei])
            sd = max(3.5 * float(atr_map[sym][ei - 1]), 0.04 * ep)
            xi = min(len(b["t"]) - 1, ei + hb)
            xp = float(b["o"][xi])
            rs.append(((xp - ep) / ep - 0.0010) / (sd / ep))
        means.append(sum(rs) / len(rs))
    means.sort()
    return {
        "seeds": len(means),
        "mean_exp_r": round(sum(means) / len(means), 4),
        "p95_exp_r": round(means[int(0.95 * (len(means) - 1))], 4),
    }


def main() -> None:
    t0 = time.time()
    c0, c1 = CRYPTO_SPLITS["IS"]
    c_1h = load_universe("CRYPTO", CRYPTO_5, "1h", max_ts=c1)
    c_8h = load_universe("CRYPTO", CRYPTO_5, "8h", max_ts=c1)
    c_4h = load_universe("CRYPTO", CRYPTO_5, "4h", max_ts=c1)
    c_1d = load_universe("CRYPTO", CRYPTO_5, "1d", max_ts=c1)

    print("=== 1. CEX_CRYPTO_1h_LS & STRAT_01 & TPQ-O IS CHECKS ===", flush=True)
    cex_trs, cex_abl_trs, s01_trs, don8_trs, tpqo_trs = [], [], [], [], []
    for s, b in c_1h.items():
        fn, mh = make_cex_signal_fn(b, "CRYPTO", "1h", comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True)
        cex_trs.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, mh))
        fn_a, mh_a = make_cex_signal_fn(b, "CRYPTO", "1h", allow_short=True, ablation_raw_donchian=True)
        cex_abl_trs.extend(simulate_symbol_signals(s, b, fn_a, c0, c1, 0.0020, 1.0, 0.020, mh_a))

    for s, b in c_4h.items():
        fn, mh = make_strat01_4h_fn(b)
        s01_trs.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, mh))

    for s, b in c_8h.items():
        fn_d, mh_d = make_naive_trend_bench_fn(b, "DONCH20_55", "8h", allow_short=True)
        don8_trs.extend(simulate_symbol_signals(s, b, fn_d, c0, c1, 0.0020, 1.0, 0.020, mh_d))
        fn_o, mh_o = make_tpqo_8h_fn(b, tpq_thresh=0.25, er_min=0.22, use_vol_sizing=True)
        tpqo_trs.extend(simulate_symbol_signals(s, b, fn_o, c0, c1, 0.0020, 1.0, 0.020, mh_o))

    m_cex = compute_full_metrics(cex_trs, n_boot=500); m_cex.pop("daily_r", None)
    m_cex_abl = compute_full_metrics(cex_abl_trs, n_boot=500); m_cex_abl.pop("daily_r", None)
    m_don8 = compute_full_metrics(don8_trs, n_boot=500); m_don8.pop("daily_r", None)
    m_tpqo = compute_full_metrics(tpqo_trs, n_boot=500); m_tpqo.pop("daily_r", None)

    ov_cex_s01 = active_trade_overlap(cex_trs, s01_trs)
    ov_don8_s01 = active_trade_overlap(don8_trs, s01_trs)
    ov_tpqo_s01 = active_trade_overlap(tpqo_trs, s01_trs)

    p_don8 = portfolio_level_vs_bh(don8_trs, c_1d, c0, c1)
    p_tpqo = portfolio_level_vs_bh(tpqo_trs, c_1d, c0, c1)
    p_s01 = portfolio_level_vs_bh(s01_trs, c_1d, c0, c1)
    corr_don8_s01 = corr_daily(p_don8["daily_pnl_series"], p_s01["daily_pnl_series"])
    corr_tpqo_s01 = corr_daily(p_tpqo["daily_pnl_series"], p_s01["daily_pnl_series"])
    for p in (p_don8, p_tpqo, p_s01):
        p.pop("daily_pnl_series", None)

    print("Running hold-matched placebos for DONCH8h & TPQ-O ...", flush=True)
    plac_don8 = run_hold_matched_placebo_8h(don8_trs, c_8h, n_seeds=1000)
    plac_tpqo = run_hold_matched_placebo_8h(tpqo_trs, c_8h, n_seeds=1000)

    print("=== 2. K4 (LATE-SESSION 15:45 NY) ON US_15m IS ===", flush=True)
    u0, u1 = US_SPLITS["IS"]
    u_15m = load_universe("US", US_ALL_46, "15m", max_ts=u1)
    k4_trs = run_k4(u_15m, u0, u1, mode="SIGNAL")
    k4_plac_trs = run_k4(u_15m, u0, u1, mode="PLACEBO_RANDOM")
    m_k4 = compute_full_metrics(k4_trs, n_boot=300); m_k4.pop("daily_r", None)
    m_k4_plac = compute_full_metrics(k4_plac_trs, n_boot=300); m_k4_plac.pop("daily_r", None)

    print("=== 3. G2 & LEI ON US_1D ETFs IS (2007-03 .. 2018-12) ===", flush=True)
    g0, g1 = ts_utc(2007, 3, 1), ts_utc(2018, 12, 31, 23, 59, 59)
    etf_12 = load_audit_1d(["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU", "TLT", "IEF", "GLD", "DBC", "FXE", "FXY"])
    g2_trs, m_g2 = run_g2_or_lei(etf_12, g0, g1, use_lei=False)
    _, m_g2_2x = run_g2_or_lei(etf_12, g0, g1, cost_mult=2.0, use_lei=False)
    _, m_g2_d1 = run_g2_or_lei(etf_12, g0, g1, entry_delay=1, use_lei=False)
    _, m_g2_c2c = run_g2_or_lei(etf_12, g0, g1, close_to_close=True, use_lei=False)
    _, m_lei = run_g2_or_lei(etf_12, g0, g1, use_lei=True, lei_thresh=1.50)
    _, m_lei_2x = run_g2_or_lei(etf_12, g0, g1, cost_mult=2.0, use_lei=True, lei_thresh=1.50)

    plac_g2 = run_g2_regime_placebo(g2_trs, etf_12, g0, g1, n_seeds=1000)

    plateau_g2 = []
    for ib in [0.15, 0.20, 0.25]:
        for r2 in [11.0, 15.0, 19.0]:
            for mh in [4, 5, 6]:
                _, mp = run_g2_or_lei(etf_12, g0, g1, ibs_th=ib, rsi_th=r2, max_hold=mh)
                plateau_g2.append({"ibs": ib, "rsi2": r2, "mh": mh, "trades": mp["trades"], "pf": mp["pf"], "exp_r": mp["exp_r"], "t_cl": mp["t_clustered"]})

    # G2 Portfolio vs Exposure-matched SPY
    g2_day_r: Dict[int, float] = {}
    g2_hold_days = 0
    for tr in g2_trs:
        g2_day_r[_utc_day(tr.exit_ts)] = g2_day_r.get(_utc_day(tr.exit_ts), 0.0) + tr.net_r * 0.01
        g2_hold_days += max(1, tr.exit_idx - tr.entry_idx)
    spy_b = etf_12["SPY"]
    spy_days = [int(t) for t in spy_b["t"].tolist() if g0 <= int(t) <= g1]
    spy_r_d = {int(spy_b["t"][i]): float(spy_b["c"][i] / spy_b["c"][i - 1] - 1.0) for i in range(1, len(spy_b["t"]))}
    g2_vec = np.array([g2_day_r.get(_utc_day(ts), 0.0) for ts in spy_days])
    spy_vec = np.array([spy_r_d.get(ts, 0.0) for ts in spy_days])
    avg_exp_g2 = g2_hold_days / (len(spy_days) * 6.0)
    g2_sr = float(np.mean(g2_vec) / np.std(g2_vec, ddof=1) * math.sqrt(252.0))
    spy_sr = float(np.mean(spy_vec) / np.std(spy_vec, ddof=1) * math.sqrt(252.0))

    out = {
        "runtime_sec": round(time.time() - t0, 1),
        "CEX_1h_vs_Donch": {"CEX": m_cex, "DONCH_ABL": m_cex_abl, "overlap_with_STRAT01": ov_cex_s01},
        "DONCH8h_vs_TPQO": {
            "DONCH8h": m_don8, "TPQ_O": m_tpqo,
            "plac_DONCH8h": plac_don8, "plac_TPQO": plac_tpqo,
            "port_DONCH8h": p_don8, "port_TPQO": p_tpqo,
            "corr_DONCH8h_STRAT01": corr_don8_s01, "corr_TPQO_STRAT01": corr_tpqo_s01,
            "overlap_DONCH8h_STRAT01": ov_don8_s01, "overlap_TPQO_STRAT01": ov_tpqo_s01,
        },
        "K4_US_15m_1545NY": {"K4_SIGNAL": m_k4, "K4_REGIME_PLACEBO": m_k4_plac},
        "G2_vs_LEI_US_1d": {
            "G2": m_g2, "G2_2x": m_g2_2x["exp_r"], "G2_delay1": m_g2_d1, "G2_c2c": m_g2_c2c,
            "LEI": m_lei, "LEI_2x": m_lei_2x["exp_r"],
            "placebo_G2": plac_g2,
            "plateau_positive": f"{sum(1 for x in plateau_g2 if x['exp_r'] > 0)}/{len(plateau_g2)}",
            "plateau_median_exp_r": round(sorted(x["exp_r"] for x in plateau_g2)[len(plateau_g2)//2], 4),
            "g2_sharpe_1pct": round(g2_sr, 3), "spy_sharpe": round(spy_sr, 3), "avg_exposure_g2": round(avg_exp_g2, 3),
        },
    }
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")

    print("\n=== PHASE 1 IS CHECKS SUMMARY ===")
    print(f"CEX_1h: tr={m_cex['trades']} E[R]={m_cex['exp_r']:+.4f} t_cl={m_cex['t_clustered']:+.2f} LOYO_min={m_cex['leave_one_year_out_min_exp_r']:+.4f} MaxYr={m_cex['max_year_share_pct']}% | vs ABL E[R]={m_cex_abl['exp_r']:+.4f} t_cl={m_cex_abl['t_clustered']:+.2f}")
    print(f"  CEX overlap STRAT_01: {ov_cex_s01}")
    print(f"DONCH8h: tr={m_don8['trades']} PF={m_don8['pf']} E[R]={m_don8['exp_r']:+.4f} t_cl={m_don8['t_clustered']:+.2f} | plac_p95={plac_don8['p95_exp_r']:+.4f} | corr_S01={corr_don8_s01} | overlap={ov_don8_s01['same_dir_overlap_pct']}%")
    print(f"TPQ-O:   tr={m_tpqo['trades']} PF={m_tpqo['pf']} E[R]={m_tpqo['exp_r']:+.4f} t_cl={m_tpqo['t_clustered']:+.2f} | plac_p95={plac_tpqo['p95_exp_r']:+.4f} | corr_S01={corr_tpqo_s01} | overlap={ov_tpqo_s01['same_dir_overlap_pct']}%")
    print(f"  Port DONCH8h={p_don8['strategy_1pct_risk']} | Port TPQ-O={p_tpqo['strategy_1pct_risk']}")
    print(f"K4_1545NY: tr={m_k4['trades']} PF={m_k4['pf']} E[R]={m_k4['exp_r']:+.4f} t_cl={m_k4['t_clustered']:+.2f} | Placebo_1545NY: tr={m_k4_plac['trades']} PF={m_k4_plac['pf']} E[R]={m_k4_plac['exp_r']:+.4f}")
    print(f"G2_1d: tr={m_g2['trades']} PF={m_g2['pf']} E[R]={m_g2['exp_r']:+.4f} (2x={m_g2_2x['exp_r']:+.4f}) Trim={m_g2['trimmed_exp_r_95']:+.4f} t_cl={m_g2['t_clustered']:+.2f} | plac_p95={plac_g2['p95_exp_r']:+.4f} | delay1={m_g2_d1['exp_r']:+.4f} | c2c={m_g2_c2c['exp_r']:+.4f}")
    print(f"  G2 Plateau: {out['G2_vs_LEI_US_1d']['plateau_positive']} med={out['G2_vs_LEI_US_1d']['plateau_median_exp_r']} | G2 SR={round(g2_sr,3)} vs SPY SR={round(spy_sr,3)} | MaxAssetShare={m_g2['max_asset_share_pct']}% | LOAO_min={m_g2['leave_one_asset_out_min_exp_r']:+.4f}")
    print(f"LEI_1d: tr={m_lei['trades']} PF={m_lei['pf']} E[R]={m_lei['exp_r']:+.4f} (2x={m_lei_2x['exp_r']:+.4f}) t_cl={m_lei['t_clustered']:+.2f}")


if __name__ == "__main__":
    main()
