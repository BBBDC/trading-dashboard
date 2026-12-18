#!/usr/bin/env python3
"""
run_crypto_is_audit.py
======================
Vollstaendiges IS-Audit fuer die Crypto-Kandidaten (CEX_CRYPTO_1h_LS, TPQ_CRYPTO_8h_LS,
TPQ_CRYPTO_4h_LS, TPQ_CRYPTO_1d_LONG) gemaess Opus-Pruefliste vor Oeffnung von Val:
  1) Fix von t_clustered (Petersen) + Re-Check
  2) +1-Bar-Delay-Test
  3) Naive Trend-Benchmark Ablation (EMA50/200 & Donchian20/55 mit identischem Exit)
  4) 1.000-Seed Beta-gematchtes Placebo (gleiches Asset, Richtung, Monat, Stop/Exit)
  5) Portfolio-Level Sharpe & MaxDD vs Equal-Weight B&H & Exposure-Matched B&H
  6) Korrelation der taeglichen PnL zu STRAT_01 (Regime-Donchian-20/10 4h) & untereinander
  7) Aufschluesselung Shorts nach Jahr, Leave-One-Asset-Out (inkl. ohne SOL), CEX_1h Plateau & TF-Glaette (45m/1h/2h)
  8) Reine Diagnostik fuer CEX_US_1h (Overnight vs Intraday PnL-Anteil)
"""

from __future__ import annotations

import json
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import CRYPTO_5, CRYPTO_SPLITS, US_ALL_46, US_SPLITS, load_universe
from backtest_audit.custom_lab.engine import TradeRecord, _utc_day, compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.indicators import atr_wilder_np, ema_np, rolling_max_np, rolling_min_np, sma_np
from backtest_audit.custom_lab.strategies import make_cex_signal_fn, make_reg_signal_fn, make_tpq_signal_fn

OUT_FILE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache" / "custom_lab_crypto_is_audit.json"


def aggregate_from_15m(bars: Dict[str, np.ndarray], mult: int) -> Dict[str, np.ndarray]:
    """Aggregiert 15m-Bars kausal nach exakt ausgerichteten UTC-Zeitfenstern (mult * 900s)."""
    t = bars["t"]
    sec = mult * 900
    buckets = (t // sec) * sec
    # Finde Bucket-Grenzen
    changes = np.where(np.diff(buckets) != 0)[0] + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [len(t)]))
    m = len(starts)
    out_t = np.empty(m, dtype=np.int64)
    out_o = np.empty(m, dtype=np.float64)
    out_h = np.empty(m, dtype=np.float64)
    out_l = np.empty(m, dtype=np.float64)
    out_c = np.empty(m, dtype=np.float64)
    out_v = np.empty(m, dtype=np.float64)
    out_qv = np.empty(m, dtype=np.float64)
    out_tr = np.empty(m, dtype=np.float64)
    for idx, (s, e) in enumerate(zip(starts, ends)):
        out_t[idx] = buckets[s]
        out_o[idx] = bars["o"][s]
        out_h[idx] = np.max(bars["h"][s:e])
        out_l[idx] = np.min(bars["l"][s:e])
        out_c[idx] = bars["c"][e - 1]
        out_v[idx] = np.sum(bars["v"][s:e])
        out_qv[idx] = np.sum(bars["qv"][s:e])
        out_tr[idx] = np.sum(bars["trades"][s:e])
    return {"t": out_t, "o": out_o, "h": out_h, "l": out_l, "c": out_c, "v": out_v, "qv": out_qv, "trades": out_tr}


def make_naive_trend_bench_fn(
    bars: Dict[str, np.ndarray],
    kind: str,  # "EMA50_200" or "DONCH20_55"
    tf: str,
    sl_atr_mult: float = 2.5,
    trail_atr_mult: float = 3.5,
    allow_short: bool = True,
):
    h, l, c = bars["h"], bars["l"], bars["c"]
    atr14 = atr_wilder_np(h, l, c, 14)
    ema50 = ema_np(c, 50)
    ema200 = ema_np(c, 200)
    hi55 = rolling_max_np(h, 55)
    lo55 = rolling_min_np(l, 55)
    lo20 = rolling_min_np(l, 20)
    hi20 = rolling_max_np(h, 20)
    max_hold = 90 if tf != "1d" else 60

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        at = float(atr14[i])
        ci = float(c[i])
        if pos is not None:
            if kind == "EMA50_200":
                if pos["direction"] == 1 and float(ema50[i]) < float(ema200[i]):
                    return {"exit": True, "reason": "EMA_DECAY"}
                if pos["direction"] == -1 and float(ema50[i]) > float(ema200[i]):
                    return {"exit": True, "reason": "EMA_DECAY"}
            else:
                if i > 0 and pos["direction"] == 1 and math.isfinite(lo20[i - 1]) and ci < float(lo20[i - 1]):
                    return {"exit": True, "reason": "D20_EXIT"}
                if i > 0 and pos["direction"] == -1 and math.isfinite(hi20[i - 1]) and ci > float(hi20[i - 1]):
                    return {"exit": True, "reason": "D20_EXIT"}
            if math.isfinite(at):
                if pos["direction"] == 1:
                    pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                    return {"exit": False, "trail_sl": pos["max_fav"] - trail_atr_mult * at}
                else:
                    pos["max_fav"] = min(pos["max_fav"], float(l[i]))
                    return {"exit": False, "trail_sl": pos["max_fav"] + trail_atr_mult * at}
            return {"exit": False}

        if not math.isfinite(at) or i < 201:
            return {"side": 0}
        sl_dist = sl_atr_mult * at
        if kind == "EMA50_200":
            if float(ema50[i]) > float(ema200[i]) and ci > float(ema50[i]):
                return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
            if allow_short and float(ema50[i]) < float(ema200[i]) and ci < float(ema50[i]):
                return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0}
        else:
            if math.isfinite(hi55[i - 1]) and ci > float(hi55[i - 1]) and ci > float(ema200[i]):
                return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
            if allow_short and math.isfinite(lo55[i - 1]) and ci < float(lo55[i - 1]) and ci < float(ema200[i]):
                return {"side": -1, "sl_dist": sl_dist, "tp_dist": 0.0}
        return {"side": 0}

    return signal_fn, max_hold


def make_strat01_4h_fn(bars: Dict[str, np.ndarray]):
    """Exakte Nachbildung von STRAT_01 (Regime-Donchian-20/10 4h) fuer Korrelations-Gate 6."""
    h, l, c = bars["h"], bars["l"], bars["c"]
    atr14 = atr_wilder_np(h, l, c, 14)
    sma200 = sma_np(c, 200)
    hi20 = rolling_max_np(h, 20)
    lo10 = rolling_min_np(l, 10)

    def signal_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        at = float(atr14[i])
        ci = float(c[i])
        if pos is not None:
            if i > 0 and math.isfinite(lo10[i - 1]) and ci < float(lo10[i - 1]):
                return {"exit": True, "reason": "D10_EXIT"}
            if math.isfinite(at):
                pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                return {"exit": False, "trail_sl": pos["max_fav"] - 3.0 * at}
            return {"exit": False}
        if i < 201 or not (math.isfinite(at) and math.isfinite(sma200[i]) and math.isfinite(hi20[i - 1])):
            return {"side": 0}
        if ci > float(sma200[i]) and float(sma200[i]) > float(sma200[i - 10]) and ci > float(hi20[i - 1]):
            return {"side": 1, "sl_dist": 2.0 * at, "tp_dist": 0.0}
        return {"side": 0}

    return signal_fn, 120


def run_beta_matched_placebo(
    trades: List[TradeRecord],
    bars_map: Dict[str, Dict[str, np.ndarray]],
    trail_atr_mult: float,
    sl_atr_mult: float,
    max_hold: int,
    base_cost_rt: float,
    min_stop_pct: float,
    n_seeds: int = 1000,
) -> Dict[str, Any]:
    """
    Beta-gematchtes Placebo (1000 Seeds):
    Fuer jeden echten Trade wird im selben Symbol und im selben Kalendermonat (YYYY-MM)
    mit identischer Richtung (+1/-1), identischer Stop/Trail-Mechanik und identischen Kosten
    ein zufaelliger Entry-Zeitpunkt gewuerfelt.
    """
    if not trades:
        return {"p95_exp_r": 0.0, "p95_trimmed_exp_r": 0.0, "mean_exp_r": 0.0}

    # Indexiere valide Einstiegs-Kandidaten nach (symbol, yyyy-mm) und berechne ATR14 einmal
    atr_map: Dict[str, np.ndarray] = {}
    month_bars: Dict[Tuple[str, int], List[int]] = {}
    for sym, b in bars_map.items():
        atr_map[sym] = atr_wilder_np(b["h"], b["l"], b["c"], 14)
        ts = b["t"]
        for i in range(20, len(ts) - 2):
            dt = datetime.fromtimestamp(int(ts[i]), tz=timezone.utc)
            ym = dt.year * 100 + dt.month
            month_bars.setdefault((sym, ym), []).append(i)

    # Pre-simuliere pro (sym, idx, direction) die R-Auszahlung nicht noetig, wir cachen pro (sym, entry_idx, direction)
    sim_cache: Dict[Tuple[str, int, int], float] = {}

    def sim_one(sym: str, entry_idx: int, direction: int) -> Optional[float]:
        key = (sym, entry_idx, direction)
        if key in sim_cache:
            return sim_cache[key]
        b = bars_map[sym]
        at = float(atr_map[sym][entry_idx - 1])
        ep = float(b["o"][entry_idx])
        if not math.isfinite(at) or at <= 0 or ep <= 0:
            return None
        sl_dist = sl_atr_mult * at
        if sl_dist / ep < min_stop_pct:
            return None
        sl = ep - direction * sl_dist
        max_fav = ep
        n_b = len(b["t"])
        exit_p = ep
        reason = "TIME"
        for j in range(entry_idx, min(n_b - 1, entry_idx + max_hold)):
            oj, hj, lj = float(b["o"][j]), float(b["h"][j]), float(b["l"][j])
            atj = float(atr_map[sym][j])
            if direction == 1:
                if oj <= sl:
                    exit_p, reason = oj, "SL"
                    break
                if lj <= sl:
                    exit_p, reason = sl, "SL"
                    break
                max_fav = max(max_fav, hj)
            else:
                if oj >= sl:
                    exit_p, reason = oj, "SL"
                    break
                if hj >= sl:
                    exit_p, reason = sl, "SL"
                    break
                max_fav = min(max_fav, lj)
            if math.isfinite(atj):
                tsl = max_fav - trail_atr_mult * atj if direction == 1 else max_fav + trail_atr_mult * atj
                if direction == 1 and tsl > sl and tsl < float(b["c"][j]):
                    sl = tsl
                elif direction == -1 and tsl < sl and tsl > float(b["c"][j]):
                    sl = tsl
            if j == min(n_b - 2, entry_idx + max_hold - 1):
                exit_p, reason = float(b["o"][j + 1]), "TIME"
                break

        gross_ret = direction * (exit_p - ep) / ep
        cost = base_cost_rt * 2.0 if reason == "SL" else base_cost_rt
        r_val = (gross_ret - cost) / (sl_dist / ep)
        sim_cache[key] = r_val
        return r_val

    # Baue Template-Liste fuer jeden realen Trade
    templates: List[Tuple[str, int, int, List[int]]] = []
    for tr in trades:
        dt = datetime.fromtimestamp(tr.entry_ts, tz=timezone.utc)
        ym = dt.year * 100 + dt.month
        cand = month_bars.get((tr.symbol, ym), [])
        if cand:
            templates.append((tr.symbol, tr.direction, ym, cand))

    rng = random.Random(42)
    exp_list: List[float] = []
    trim_list: List[float] = []
    k_top = max(1, int(0.05 * len(templates)))
    for _ in range(n_seeds):
        rs: List[float] = []
        for sym, d, _, cand in templates:
            for _try in range(10):
                idx = cand[rng.randrange(len(cand))]
                val = sim_one(sym, idx, d)
                if val is not None:
                    rs.append(val)
                    break
        if rs:
            exp_list.append(sum(rs) / len(rs))
            srs = sorted(rs)
            trm = srs[:-k_top] if len(srs) > k_top else srs
            trim_list.append(sum(trm) / len(trm))

    exp_list.sort()
    trim_list.sort()
    return {
        "seeds": len(exp_list),
        "mean_exp_r": round(sum(exp_list) / len(exp_list), 4),
        "p95_exp_r": round(exp_list[int(0.95 * (len(exp_list) - 1))], 4),
        "mean_trimmed_exp_r": round(sum(trim_list) / len(trim_list), 4),
        "p95_trimmed_exp_r": round(trim_list[int(0.95 * (len(trim_list) - 1))], 4),
    }


def portfolio_level_vs_bh(
    trades: List[TradeRecord],
    bars_1d: Dict[str, Dict[str, np.ndarray]],
    start_ts: int,
    end_ts: int,
    risk_per_trade: float = 0.01,
) -> Dict[str, Any]:
    """Vergleicht taegliche Equity-Kurve (1% Risiko pro Trade) gegen Equal-Weight B&H und Exposure-matched B&H."""
    # Baue taegliche B&H Renditen fuer CRYPTO_5
    day_rets_bh: Dict[int, List[float]] = {}
    for sym, b in bars_1d.items():
        t, c = b["t"], b["c"]
        for i in range(1, len(t)):
            ti = int(t[i])
            if start_ts <= ti <= end_ts and c[i - 1] > 0:
                day_rets_bh.setdefault(_utc_day(ti), []).append(float(c[i] / c[i - 1] - 1.0))

    strat_day_r: Dict[int, float] = {}
    total_bars_held = 0
    for tr in trades:
        strat_day_r[_utc_day(tr.exit_ts)] = strat_day_r.get(_utc_day(tr.exit_ts), 0.0) + tr.net_r * risk_per_trade
        total_bars_held += max(1, (tr.exit_ts - tr.entry_ts) // 86400)

    days = sorted(day_rets_bh.keys())
    if not days:
        return {}
    sr_vec = np.array([strat_day_r.get(d, 0.0) for d in days], dtype=np.float64)
    bh_vec = np.array([sum(day_rets_bh[d]) / len(day_rets_bh[d]) for d in days], dtype=np.float64)
    # Exposure-matched B&H: mittlere gleichzeitige Risiko-Exposure bzw. Zeit im Markt
    avg_exp = min(1.0, total_bars_held / (len(days) * len(bars_1d)))
    bh_exp_vec = bh_vec * avg_exp

    def _stats(vec: np.ndarray) -> Dict[str, float]:
        m, s = float(np.mean(vec)), float(np.std(vec, ddof=1))
        sharpe = (m / s * math.sqrt(365.0)) if s > 1e-12 else 0.0
        eq = np.cumprod(1.0 + vec)
        pk = np.maximum.accumulate(eq)
        dd = float(np.max((pk - eq) / pk) * 100.0)
        tot = float((eq[-1] - 1.0) * 100.0)
        return {"sharpe": round(sharpe, 3), "max_dd_pct": round(dd, 2), "total_ret_pct": round(tot, 1)}

    return {
        "days": len(days),
        "avg_market_exposure": round(avg_exp, 3),
        "strategy_1pct_risk": _stats(sr_vec),
        "bh_equal_weight": _stats(bh_vec),
        "bh_exposure_matched": _stats(bh_exp_vec),
        "daily_pnl_series": {d: float(strat_day_r.get(d, 0.0)) for d in days},
    }


def corr_daily(d1: Dict[int, float], d2: Dict[int, float]) -> float:
    keys = sorted(set(d1.keys()) | set(d2.keys()))
    if len(keys) < 10:
        return 0.0
    a = np.array([d1.get(k, 0.0) for k in keys], dtype=np.float64)
    b = np.array([d2.get(k, 0.0) for k in keys], dtype=np.float64)
    sa, sb = float(np.std(a)), float(np.std(b))
    if sa < 1e-12 or sb < 1e-12:
        return 0.0
    return round(float(np.corrcoef(a, b)[0, 1]), 3)


def main() -> None:
    c0, c1 = CRYPTO_SPLITS["IS"]
    report: Dict[str, Any] = {}

    c_1d = load_universe("CRYPTO", CRYPTO_5, "1d", max_ts=c1)
    c_8h = load_universe("CRYPTO", CRYPTO_5, "8h", max_ts=c1)
    c_4h = load_universe("CRYPTO", CRYPTO_5, "4h", max_ts=c1)
    c_1h = load_universe("CRYPTO", CRYPTO_5, "1h", max_ts=c1)
    c_15m = load_universe("CRYPTO", CRYPTO_5, "15m", max_ts=c1)

    # 1. Kandidaten-Simulation + +1-Bar-Delay + Benchmarks + STRAT_01
    def run_set(bmap, fn_maker, delay=0):
        trs = []
        for s, b in bmap.items():
            fn, mh = fn_maker(s, b)
            trs.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, mh, entry_delay_bars=delay))
        return trs

    tpq8_trs = run_set(c_8h, lambda s, b: make_tpq_signal_fn(b, "8h", tpq_thresh=0.25, er_min=0.22, allow_short=True))
    tpq8_d1 = run_set(c_8h, lambda s, b: make_tpq_signal_fn(b, "8h", tpq_thresh=0.25, er_min=0.22, allow_short=True), delay=1)
    tpq8_nosol = [t for t in tpq8_trs if t.symbol != "SOLUSDT"]
    ema8_trs = run_set(c_8h, lambda s, b: make_naive_trend_bench_fn(b, "EMA50_200", "8h", allow_short=True))
    don8_trs = run_set(c_8h, lambda s, b: make_naive_trend_bench_fn(b, "DONCH20_55", "8h", allow_short=True))
    reg8_trs = run_set(c_8h, lambda s, b: make_reg_signal_fn(b, allow_short=True, mode="TREND_ONLY"))
    s01_trs = run_set(c_4h, lambda s, b: make_strat01_4h_fn(b))

    tpq1d_trs = run_set(c_1d, lambda s, b: make_tpq_signal_fn(b, "1d", tpq_thresh=0.25, er_min=0.22, allow_short=False))
    tpq1d_d1 = run_set(c_1d, lambda s, b: make_tpq_signal_fn(b, "1d", tpq_thresh=0.25, er_min=0.22, allow_short=False), delay=1)

    cex1h_trs = run_set(c_1h, lambda s, b: make_cex_signal_fn(b, "CRYPTO", "1h", comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True))
    cex1h_d1 = run_set(c_1h, lambda s, b: make_cex_signal_fn(b, "CRYPTO", "1h", comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True), delay=1)
    cex1h_nosol = [t for t in cex1h_trs if t.symbol != "SOLUSDT"]

    # Shorts nach Jahr fuer TPQ_8h & CEX_1h
    def shorts_by_year(trs: List[TradeRecord]) -> Dict[str, Any]:
        by_y: Dict[int, List[float]] = {}
        for t in trs:
            if t.direction == -1:
                yr = datetime.fromtimestamp(t.entry_ts, tz=timezone.utc).year
                by_y.setdefault(yr, []).append(t.net_r)
        return {str(y): {"trades": len(v), "exp_r": round(sum(v)/len(v), 4)} for y, v in sorted(by_y.items())}

    # Portfolio & Korrelationen
    p_tpq8 = portfolio_level_vs_bh(tpq8_trs, c_1d, c0, c1)
    p_cex1h = portfolio_level_vs_bh(cex1h_trs, c_1d, c0, c1)
    p_reg8 = portfolio_level_vs_bh(reg8_trs, c_1d, c0, c1)
    p_s01 = portfolio_level_vs_bh(s01_trs, c_1d, c0, c1)

    corrs = {
        "TPQ_8h_vs_STRAT_01": corr_daily(p_tpq8["daily_pnl_series"], p_s01["daily_pnl_series"]),
        "TPQ_8h_vs_REG_8h_TREND": corr_daily(p_tpq8["daily_pnl_series"], p_reg8["daily_pnl_series"]),
        "CEX_1h_vs_TPQ_8h": corr_daily(p_cex1h["daily_pnl_series"], p_tpq8["daily_pnl_series"]),
        "CEX_1h_vs_STRAT_01": corr_daily(p_cex1h["daily_pnl_series"], p_s01["daily_pnl_series"]),
    }
    for p in (p_tpq8, p_cex1h, p_reg8, p_s01):
        p.pop("daily_pnl_series", None)

    print("Running 1000-seed beta-matched placebos ...", flush=True)
    plac_tpq8 = run_beta_matched_placebo(tpq8_trs, c_8h, 3.5, 2.5, 90, 0.0020, 0.020, n_seeds=1000)
    plac_cex1h = run_beta_matched_placebo(cex1h_trs, c_1h, 3.0, 2.5, 7 * 24, 0.0020, 0.020, n_seeds=1000)

    # CEX Timeframe-Glaette (45m, 1h, 2h aus 15m) & Parameter-Plateau (+-25%)
    print("Running CEX TF smoothness (45m/1h/2h) & parameter plateau ...", flush=True)
    c_45m = {s: aggregate_from_15m(b, 3) for s, b in c_15m.items()}
    c_60m = {s: aggregate_from_15m(b, 4) for s, b in c_15m.items()}
    c_2h = {s: aggregate_from_15m(b, 8) for s, b in c_15m.items()}
    tf_smooth = {}
    for label, bmap, bpd in [("45m", c_45m, 32), ("60m", c_60m, 24), ("120m", c_2h, 12)]:
        trs_tf = []
        for s, b in bmap.items():
            # Nutze exaktes CEX mit bpd-Skalierung (via "1h" wrapper oder direkter bpd)
            fn, _ = make_cex_signal_fn(b, "CRYPTO", "1h" if label != "45m" else "30m", comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True)
            trs_tf.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, 7 * bpd))
        m_tf = compute_full_metrics(trs_tf, n_boot=0)
        m_tf.pop("daily_r", None)
        tf_smooth[label] = {"trades": m_tf["trades"], "pf": m_tf["pf"], "exp_r": m_tf["exp_r"], "t_cl": m_tf["t_clustered"]}

    # CEX Parameter-Plateau (+-25% auf comp_rank_max, rvol_min, er_min)
    plateau_cex = []
    cex_cache: Dict[str, Dict[str, Any]] = {s: {} for s in c_1h}
    for cr in [0.26, 0.35, 0.44]:
        for rv in [1.10, 1.25, 1.40]:
            for er in [0.34, 0.45, 0.56]:
                trs_p = []
                for s, b in c_1h.items():
                    fn, mh = make_cex_signal_fn(b, "CRYPTO", "1h", comp_rank_max=cr, rvol_min=rv, er_min=er, allow_short=True, precomputed=cex_cache[s])
                    trs_p.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, mh))
                mp = compute_full_metrics(trs_p, n_boot=0)
                plateau_cex.append({"comp": cr, "rvol": rv, "er": er, "trades": mp["trades"], "pf": mp["pf"], "exp_r": mp["exp_r"], "t_cl": mp["t_clustered"]})

    # CEX_US_1h reine Diagnostik: Overnight vs Intraday PnL-Anteil
    print("Running CEX_US_1h overnight vs intraday diagnostic ...", flush=True)
    u0, u1 = US_SPLITS["IS"]
    u_1h = load_universe("US", US_ALL_46, "1h", max_ts=u1)
    cex_us_trs = []
    for s, b in u_1h.items():
        fn, mh = make_cex_signal_fn(b, "US", "1h", comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True)
        cex_us_trs.extend(simulate_symbol_signals(s, b, fn, u0, u1, 0.0010, 1.0, 0.010, mh))
    # Zerlege jeden Trade in Overnight-Gaps (t[k] - t[k-1] > 7200s) vs Intraday-Bars
    on_ret_sum = 0.0
    id_ret_sum = 0.0
    for tr in cex_us_trs:
        b = u_1h[tr.symbol]
        bt, bo, bc = b["t"], b["o"], b["c"]
        # Entry zu Open[entry_idx] -> erst Intraday bar entry_idx
        for k in range(tr.entry_idx, tr.exit_idx + 1):
            p_start = tr.entry_price if k == tr.entry_idx else float(bc[k - 1])
            p_open = float(bo[k])
            p_end = tr.exit_price if k == tr.exit_idx else float(bc[k])
            if k > tr.entry_idx and (int(bt[k]) - int(bt[k - 1])) > 7200:
                # Overnight Gap: bc[k-1] -> bo[k]
                on_ret_sum += tr.direction * (p_open - p_start) / tr.entry_price / (tr.sl_dist / tr.entry_price)
                id_ret_sum += tr.direction * (p_end - p_open) / tr.entry_price / (tr.sl_dist / tr.entry_price)
            else:
                id_ret_sum += tr.direction * (p_end - p_start) / tr.entry_price / (tr.sl_dist / tr.entry_price)

    def summarize(trs: List[TradeRecord]) -> Dict[str, Any]:
        m = compute_full_metrics(trs, n_boot=1000)
        m.pop("daily_r", None)
        return m

    report = {
        "TPQ_8h_LS": summarize(tpq8_trs),
        "TPQ_8h_LS_delay1": summarize(tpq8_d1),
        "TPQ_8h_LS_noSOL": summarize(tpq8_nosol),
        "TPQ_8h_shorts_by_year": shorts_by_year(tpq8_trs),
        "BENCH_EMA50_200_8h": summarize(ema8_trs),
        "BENCH_DONCH20_55_8h": summarize(don8_trs),
        "REG_8h_TREND_ABL": summarize(reg8_trs),
        "STRAT_01_4h_REF": summarize(s01_trs),
        "TPQ_1d_LONG": summarize(tpq1d_trs),
        "TPQ_1d_LONG_delay1": summarize(tpq1d_d1),
        "CEX_1h_LS": summarize(cex1h_trs),
        "CEX_1h_LS_delay1": summarize(cex1h_d1),
        "CEX_1h_LS_noSOL": summarize(cex1h_nosol),
        "CEX_1h_shorts_by_year": shorts_by_year(cex1h_trs),
        "placebo_TPQ_8h": plac_tpq8,
        "placebo_CEX_1h": plac_cex1h,
        "portfolio_TPQ_8h": p_tpq8,
        "portfolio_CEX_1h": p_cex1h,
        "daily_correlations": corrs,
        "CEX_tf_smoothness": tf_smooth,
        "CEX_parameter_plateau": plateau_cex,
        "CEX_US_1h_overnight_vs_intraday_gross_R": {
            "trades": len(cex_us_trs),
            "overnight_gross_R": round(on_ret_sum, 2),
            "intraday_gross_R": round(id_ret_sum, 2),
        },
    }

    OUT_FILE.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n=== CRYPTO IS DEEP-DIVE SUMMARY ===")
    for k in ["TPQ_8h_LS", "TPQ_8h_LS_delay1", "TPQ_8h_LS_noSOL", "BENCH_EMA50_200_8h", "BENCH_DONCH20_55_8h", "REG_8h_TREND_ABL", "STRAT_01_4h_REF", "TPQ_1d_LONG", "TPQ_1d_LONG_delay1", "CEX_1h_LS", "CEX_1h_LS_delay1", "CEX_1h_LS_noSOL"]:
        m = report[k]
        print(f"  {k:22s} | tr={m['trades']:4d} PF={m['pf']:5.3f} E[R]={m['exp_r']:+6.3f} Trim={m['trimmed_exp_r_95']:+6.3f} t_cl={m['t_clustered']:+5.2f} (t_dm={m['t_daymean']:+5.2f}) boot_p={m['boot_p']:.4f}")
    print("  Placebo TPQ_8h:", plac_tpq8)
    print("  Placebo CEX_1h:", plac_cex1h)
    print("  Correlations:", corrs)
    print("  Portfolio TPQ_8h:", p_tpq8)
    print("  Portfolio CEX_1h:", p_cex1h)
    print("  CEX TF Smoothness:", tf_smooth)
    print("  CEX Plateau positive:", sum(1 for x in plateau_cex if x["exp_r"] > 0), "/", len(plateau_cex), "median E[R]:", round(sorted(x["exp_r"] for x in plateau_cex)[len(plateau_cex)//2], 4))
    print("  CEX_US_1h Overnight vs Intraday:", report["CEX_US_1h_overnight_vs_intraday_gross_R"])


if __name__ == "__main__":
    main()
