#!/usr/bin/env python3
"""
run_phase3_effect_diagnoses.py
==============================
Fuehrt gemaess Amendment #3 aus (strikt IS only):
  1) Reparatur des 8h-Placebos (ohne Monats- & Haltedauer-Leck) + Naives-Momentum-Nullmodell
     sowie echte taegliche Mark-to-Market-Korrelation zwischen TPQ-O, DONCH8h und STRAT_01.
  2) R1 Effekt-Diagnose: Heteroskedastizitaetsrobustes Variance Ratio (Lo-MacKinlay)
     auf log(ALT/BTC) fuer 15m, 1h, 4h, 1d in Crypto IS (2018-01 .. 2021-06).
  3) R2 Effekt-Diagnose: Monatsende-Rebalancing-Druck (SPY vs TLT/IEF) Regression mit
     Newey-West HAC-t, Quartalsende-Interaktion und Nicht-Monatsende-Placebo in US IS (2007-03 .. 2018-12).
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

from backtest_audit.custom_lab.data_loader import CRYPTO_5, CRYPTO_SPLITS, load_universe, ts_utc
from backtest_audit.custom_lab.engine import TradeRecord, _utc_day, compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.indicators import atr_wilder_np, rolling_max_np, rolling_min_np
from backtest_audit.custom_lab.run_crypto_is_audit import make_naive_trend_bench_fn, make_strat01_4h_fn
from backtest_audit.custom_lab.run_phase1_is_checks import make_tpqo_8h_fn
from backtest_audit.custom_lab.run_us_is_pivots import load_audit_1d

AUDIT_CACHE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase3_diagnoses.json"


# ---------------------------------------------------------------------------
# 1. Mark-to-Market Tages-PnL-Korrelation & Reparierter Placebo
# ---------------------------------------------------------------------------

def daily_mtm_r_series(
    trades: List[TradeRecord],
    bars_map: Dict[str, Dict[str, np.ndarray]],
    start_ts: int,
    end_ts: int,
) -> Dict[int, float]:
    """
    Berechnet taegliche Mark-to-Market PnL in R ueber alle offenen Positionen,
    aufgeloest auf UTC-Kalendertage. Loest Asynchronitaet 4h vs 8h sauber auf.
    """
    day_r: Dict[int, float] = {}
    for tr in trades:
        b = bars_map[tr.symbol]
        o, c, t = b["o"], b["c"], b["t"]
        risk_pct = tr.sl_dist / tr.entry_price
        if risk_pct <= 0:
            continue
        prev_p = tr.entry_price
        for j in range(tr.entry_idx, tr.exit_idx + 1):
            p_end = tr.exit_price if j == tr.exit_idx else float(c[j])
            bar_ret = tr.direction * (p_end - prev_p) / tr.entry_price
            bar_r = (bar_ret / risk_pct) * tr.size_mult
            # Kosten auf Exit-Bar verbuchen
            if j == tr.exit_idx:
                cost_r = (tr.gross_r - tr.net_r)
                bar_r -= cost_r
            d = _utc_day(int(t[j]))
            if start_ts <= int(t[j]) <= end_ts:
                day_r[d] = day_r.get(d, 0.0) + bar_r
            prev_p = p_end
    return day_r


def corr_mtm(m1: Dict[int, float], m2: Dict[int, float], all_days: List[int]) -> Dict[str, float]:
    a = np.array([m1.get(d, 0.0) for d in all_days], dtype=np.float64)
    b = np.array([m2.get(d, 0.0) for d in all_days], dtype=np.float64)
    c_all = float(np.corrcoef(a, b)[0, 1]) if np.std(a) > 1e-12 and np.std(b) > 1e-12 else 0.0
    nz = (np.abs(a) > 1e-9) & (np.abs(b) > 1e-9)
    c_act = float(np.corrcoef(a[nz], b[nz])[0, 1]) if np.sum(nz) >= 15 else 0.0
    return {"mtm_corr_all_days": round(c_all, 3), "mtm_corr_active_days": round(c_act, 3), "active_days": int(np.sum(nz))}


def run_fair_placebo(
    trades: List[TradeRecord],
    bars_map: Dict[str, Dict[str, np.ndarray]],
    start_ts: int,
    end_ts: int,
    trail_atr_mult: float = 3.0,
    sl_atr_mult: float = 2.0,
    d_exit_len: int = 10,
    max_hold: int = 120,
    base_cost_rt: float = 0.0020,
    min_stop_pct: float = 0.020,
    n_seeds: int = 500,
    mode: str = "RANDOM_UNCOND",  # "RANDOM_UNCOND" oder "NAIVE_MOM55"
) -> Dict[str, Any]:
    """
    Reparierter Placebo ohne Monats- & Haltedauer-Leck:
    - Zufällige Einstiegsbars gleichmäßig über die gesamte IS-Periode (gleiche Anzahl & Symbole)
    - Unbedingte Long-Quote der Strategie (bei RANDOM_UNCOND) bzw. sign(55-Bar-Return) (bei NAIVE_MOM55)
    - Identische Exit-Mechanik (Donchian-Exit d_exit_len + Chandelier-Trail + max_hold)
    """
    if not trades:
        return {}
    long_prob = sum(1 for t in trades if t.direction == 1) / len(trades)
    counts_by_sym: Dict[str, int] = {}
    for t in trades:
        counts_by_sym[t.symbol] = counts_by_sym.get(t.symbol, 0) + 1

    prep: Dict[str, Dict[str, Any]] = {}
    for sym, b in bars_map.items():
        h, l, c, t = b["h"], b["l"], b["c"], b["t"]
        atr14 = atr_wilder_np(h, l, c, 14)
        hi_x = rolling_max_np(h, d_exit_len)
        lo_x = rolling_min_np(l, d_exit_len)
        cands = [i for i in range(205, len(t) - 2) if start_ts <= int(t[i + 1]) <= end_ts]
        prep[sym] = {"b": b, "atr14": atr14, "hi_x": hi_x, "lo_x": lo_x, "cands": cands}

    sim_cache: Dict[Tuple[str, int, int], Optional[float]] = {}

    def sim_entry(sym: str, sig_i: int, d: int) -> Optional[float]:
        key = (sym, sig_i, d)
        if key in sim_cache:
            return sim_cache[key]
        p = prep[sym]
        b = p["b"]
        ei = sig_i + 1
        ep = float(b["o"][ei])
        at = float(p["atr14"][sig_i])
        if not math.isfinite(at) or at <= 0 or ep <= 0:
            sim_cache[key] = None
            return None
        sl_dist = sl_atr_mult * at
        if sl_dist / ep < min_stop_pct:
            sim_cache[key] = None
            return None
        sl = ep - d * sl_dist
        max_fav = ep
        exit_p, reason = ep, "TIME"
        n_b = len(b["t"])
        end_j = min(n_b - 2, ei + max_hold - 1)
        for j in range(ei, end_j + 1):
            oj, hj, lj, cj = float(b["o"][j]), float(b["h"][j]), float(b["l"][j]), float(b["c"][j])
            atj = float(p["atr14"][j])
            if d == 1:
                if oj <= sl: exit_p, reason = oj, "SL"; break
                if lj <= sl: exit_p, reason = sl, "SL"; break
                if math.isfinite(p["lo_x"][j - 1]) and cj < float(p["lo_x"][j - 1]):
                    exit_p, reason = float(b["o"][j + 1]), "D_EXIT"; break
                max_fav = max(max_fav, hj)
            else:
                if oj >= sl: exit_p, reason = oj, "SL"; break
                if hj >= sl: exit_p, reason = sl, "SL"; break
                if math.isfinite(p["hi_x"][j - 1]) and cj > float(p["hi_x"][j - 1]):
                    exit_p, reason = float(b["o"][j + 1]), "D_EXIT"; break
                max_fav = min(max_fav, lj)
            if math.isfinite(atj):
                tsl = max_fav - trail_atr_mult * atj if d == 1 else max_fav + trail_atr_mult * atj
                if d == 1 and tsl > sl and tsl < cj: sl = tsl
                elif d == -1 and tsl < sl and tsl > cj: sl = tsl
            if j == end_j:
                exit_p, reason = float(b["o"][j + 1]), "TIME"; break
        cost = base_cost_rt * 2.0 if reason == "SL" else base_cost_rt
        val = (d * (exit_p - ep) / ep - cost) / (sl_dist / ep)
        sim_cache[key] = val
        return val

    rng = random.Random(42)
    means = []
    for _ in range(n_seeds):
        rs = []
        for sym, cnt in counts_by_sym.items():
            p = prep[sym]
            cands = p["cands"]
            c_arr = p["b"]["c"]
            for _k in range(cnt):
                for _try in range(10):
                    si = cands[rng.randrange(len(cands))]
                    if mode == "NAIVE_MOM55":
                        d = 1 if c_arr[si] > c_arr[si - 55] else (-1 if long_prob < 0.99 else 1)
                    else:
                        d = 1 if rng.random() < long_prob else -1
                    val = sim_entry(sym, si, d)
                    if val is not None:
                        rs.append(val)
                        break
        if rs:
            means.append(sum(rs) / len(rs))
    means.sort()
    return {
        "mode": mode,
        "seeds": len(means),
        "mean_exp_r": round(sum(means) / len(means), 4),
        "p95_exp_r": round(means[int(0.95 * (len(means) - 1))], 4),
    }


# ---------------------------------------------------------------------------
# 2. R1 Effekt-Diagnose: Heteroskedastic Variance Ratio auf log(ALT/BTC)
# ---------------------------------------------------------------------------

def lo_mackinlay_vr_het(log_p: np.ndarray, q: int) -> Dict[str, Any]:
    """
    Lo & MacKinlay (1988) heteroskedastizitaetsrobuster Variance-Ratio-Test.
    Gibt (vr, z_het, p_two_sided, mean_abs_q_ret_bps) zurueck.
    """
    r1 = np.diff(log_p)
    nq = len(r1)
    if nq < q * 10:
        return {"vr": 1.0, "z_het": 0.0, "p_val": 1.0, "n": nq}
    mu = float(np.mean(r1))
    e1 = r1 - mu
    var1 = float(np.sum(e1 * e1) / (nq - 1))
    if var1 <= 1e-16:
        return {"vr": 1.0, "z_het": 0.0, "p_val": 1.0, "n": nq}

    rq = log_p[q:] - log_p[:-q]
    eq = rq - q * mu
    m = q * (nq - q + 1) * (1.0 - q / nq)
    varq = float(np.sum(eq * eq) / m)
    vr = varq / var1

    # Heteroskedastizitaets-konsistente Varianz theta(q)
    e1_sq = e1 * e1
    denom = (np.sum(e1_sq) ** 2)
    theta = 0.0
    for j in range(1, q):
        delta_j = float(nq * np.sum(e1_sq[j:] * e1_sq[:-j]) / denom)
        theta += ((2.0 * (q - j) / q) ** 2) * delta_j

    z_het = (vr - 1.0) / math.sqrt(theta / nq) if theta > 1e-16 else 0.0
    p_two = math.erfc(abs(z_het) / math.sqrt(2.0))
    return {
        "n": int(nq),
        "vr": round(vr, 4),
        "z_het": round(z_het, 2),
        "p_two": round(p_two, 5),
        "mean_abs_q_bps": round(float(np.mean(np.abs(rq)) * 10000.0), 1),
    }


def run_r1_diagnosis(c0: int, c1: int) -> Dict[str, Any]:
    alts = ["ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
    out: Dict[str, Any] = {}
    for tf, qs in [("1h", [6, 24]), ("4h", [6, 18]), ("1d", [5, 20])]:
        bmap = load_universe("CRYPTO", ["BTCUSDT"] + alts, tf, max_ts=c1)
        btc = bmap["BTCUSDT"]
        btc_map = {int(t): float(c) for t, c in zip(btc["t"].tolist(), btc["c"].tolist()) if c0 <= int(t) <= c1}
        tf_res: Dict[str, Any] = {}
        for alt in alts:
            ab = bmap.get(alt)
            if not ab:
                continue
            ratios = []
            for t_i, c_i in zip(ab["t"].tolist(), ab["c"].tolist()):
                if c0 <= int(t_i) <= c1 and int(t_i) in btc_map and btc_map[int(t_i)] > 0 and c_i > 0:
                    ratios.append(math.log(float(c_i) / btc_map[int(t_i)]))
            arr = np.array(ratios, dtype=np.float64)
            tf_res[alt] = {f"q{q}": lo_mackinlay_vr_het(arr, q) for q in qs}
        out[tf] = tf_res
    return out


# ---------------------------------------------------------------------------
# 3. R2 Effekt-Diagnose: US Monatsende-Rebalancing-Druck (SPY vs TLT/IEF)
# ---------------------------------------------------------------------------

def newey_west_ols_slope(x: np.ndarray, y: np.ndarray, lag: int = 3) -> Dict[str, float]:
    """OLS y = a + b*x mit Newey-West HAC Standardfehler fuer b."""
    n = len(x)
    if n < 10:
        return {"n": n, "alpha_bps": 0.0, "beta": 0.0, "t_hac": 0.0}
    X = np.column_stack([np.ones(n), x])
    beta_hat = np.linalg.lstsq(X, y, rcond=None)[0]
    u = y - X @ beta_hat
    XtX_inv = np.linalg.inv(X.T @ X)
    # Meat S = sum u_i^2 x_i x_i' + sum_{l=1..lag} w_l sum (u_i u_{i-l} (x_i x_{i-l}' + x_{i-l} x_i'))
    S = np.zeros((2, 2))
    for i in range(n):
        xi = X[i:i+1].T
        S += (u[i] ** 2) * (xi @ xi.T)
    for l in range(1, min(lag, n - 1) + 1):
        w = 1.0 - l / (lag + 1.0)
        for i in range(l, n):
            xi = X[i:i+1].T
            xl = X[i-l:i-l+1].T
            S += w * u[i] * u[i - l] * (xi @ xl.T + xl @ xi.T)
    V = XtX_inv @ S @ XtX_inv
    se_b = math.sqrt(max(1e-18, float(V[1, 1])))
    t_b = float(beta_hat[1]) / se_b
    return {
        "n": int(n),
        "alpha_bps": round(float(beta_hat[0]) * 10000.0, 2),
        "beta_bps_per_z": round(float(beta_hat[1]) * 10000.0, 2),
        "t_hac": round(t_b, 2),
    }


def run_r2_diagnosis(etf_map: Dict[str, Dict[str, np.ndarray]], start_ts: int, end_ts: int, bond_sym: str = "TLT") -> Dict[str, Any]:
    spy = etf_map["SPY"]
    bnd = etf_map[bond_sym]
    # Align auf SPY-Handelstage
    st = spy["t"]
    sc, so = spy["c"], spy["o"]
    bt_map = {int(t): (float(o), float(c)) for t, o, c in zip(bnd["t"].tolist(), bnd["o"].tolist(), bnd["c"].tolist())}
    bo = np.array([bt_map[int(t)][0] for t in st.tolist()], dtype=np.float64)
    bc = np.array([bt_map[int(t)][1] for t in st.tolist()], dtype=np.float64)

    r_spy = np.zeros(len(st))
    r_bnd = np.zeros(len(st))
    r_spy[1:] = sc[1:] / sc[:-1] - 1.0
    r_bnd[1:] = bc[1:] / bc[:-1] - 1.0
    diff_r = r_spy - r_bnd

    # Finde alle Monats-Bloecke (YYYY-MM)
    months: Dict[Tuple[int, int], List[int]] = {}
    for i, ts in enumerate(st.tolist()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        months.setdefault((dt.year, dt.month), []).append(i)

    rpi_list, ret5_list, is_qend_list = [], [], []
    mid_rpi_list, mid_ret5_list = [], []
    # Kosten- & Sharpe-Check eines einfachen unparametrierten Proportional-Trades:
    # Position = clip(-RPI, -1, +1) in (SPY - Bond)/2 ueber letzte 5 Handelstage (Entry Open[t_end-4] -> Exit Close[t_end])
    port_rets_1x: List[float] = []
    port_rets_2x: List[float] = []

    for (yr, mo), idxs in sorted(months.items()):
        if len(idxs) < 16:
            continue
        i_sig = idxs[-6]  # 6 Handelstage vor Monatsende (Signal am Close[i_sig], 5 Tage übrig!)
        i_ent = idxs[-5]
        i_end = idxs[-1]
        if i_sig < 70:
            continue
        t_ent = int(st[i_ent])
        if not (start_ts <= t_ent <= end_ts):
            continue

        # MTD Return bis i_sig (ab letztem Close des Vormonats = idxs[0]-1)
        i_prev_m = idxs[0] - 1
        mtd_spy = sc[i_sig] / sc[i_prev_m] - 1.0
        mtd_bnd = bc[i_sig] / bc[i_prev_m] - 1.0
        sd_diff = float(np.std(diff_r[i_sig - 59: i_sig + 1], ddof=1)) * math.sqrt(max(1, len(idxs) - 5))
        if sd_diff <= 1e-9:
            continue
        rpi = (mtd_spy - mtd_bnd) / sd_diff

        # Handelbare 5-Tages-Spread-Rendite (Open[i_ent] -> Close[i_end])
        ret_spy_5 = sc[i_end] / so[i_ent] - 1.0
        ret_bnd_5 = bc[i_end] / bo[i_ent] - 1.0
        spread_5 = 0.5 * (ret_spy_5 - ret_bnd_5)

        rpi_list.append(rpi)
        ret5_list.append(spread_5)
        is_qend_list.append(mo in (3, 6, 9, 12))

        w = max(-1.0, min(1.0, -rpi))
        # Kosten: 10 bp RT pro Bein (= 10 bp auf 0.5*SPY + 0.5*TLT Summe |w| = 10 bp * |w|)
        port_rets_1x.append(w * spread_5 - abs(w) * 0.0010)
        port_rets_2x.append(w * spread_5 - abs(w) * 0.0020)

        # Nicht-Monatsende Placebo-Fenster (idxs[-16] Signal -> idxs[-15]..idxs[-11])
        im_sig = idxs[-16]
        if im_sig > idxs[0] and im_sig >= 70:
            mtd_s_m = sc[im_sig] / sc[i_prev_m] - 1.0
            mtd_b_m = bc[im_sig] / bc[i_prev_m] - 1.0
            sd_m = float(np.std(diff_r[im_sig - 59: im_sig + 1], ddof=1)) * math.sqrt(max(1, im_sig - i_prev_m))
            if sd_m > 1e-9:
                mid_rpi_list.append((mtd_s_m - mtd_b_m) / sd_m)
                mid_ret5_list.append(0.5 * ((sc[idxs[-11]] / so[idxs[-15]] - 1.0) - (bc[idxs[-11]] / bo[idxs[-15]] - 1.0)))

    x = -np.array(rpi_list)
    y = np.array(ret5_list)
    qmask = np.array(is_qend_list)

    def _sr(arr: List[float]) -> Dict[str, float]:
        v = np.array(arr)
        m, s = float(np.mean(v)), float(np.std(v, ddof=1))
        sr = (m / s * math.sqrt(12.0)) if s > 1e-12 else 0.0
        eq = np.cumprod(1.0 + v)
        pk = np.maximum.accumulate(eq)
        dd = float(np.max((pk - eq) / pk) * 100.0)
        return {"months": len(arr), "mean_bps": round(m * 10000.0, 1), "sharpe_ann": round(sr, 3), "max_dd_pct": round(dd, 2), "wr_pct": round(100.0 * float(np.mean(v > 0)), 1)}

    return {
        "bond_sym": bond_sym,
        "reg_all_months": newey_west_ols_slope(x, y, lag=3),
        "reg_quarter_end": newey_west_ols_slope(x[qmask], y[qmask], lag=2),
        "reg_non_quarter_end": newey_west_ols_slope(x[~qmask], y[~qmask], lag=3),
        "placebo_mid_month": newey_west_ols_slope(-np.array(mid_rpi_list), np.array(mid_ret5_list), lag=3),
        "simple_trade_1x": _sr(port_rets_1x),
        "simple_trade_2x": _sr(port_rets_2x),
    }


def main() -> None:
    t0 = time.time()
    c0, c1 = CRYPTO_SPLITS["IS"]
    c_8h = load_universe("CRYPTO", CRYPTO_5, "8h", max_ts=c1)
    c_4h = load_universe("CRYPTO", CRYPTO_5, "4h", max_ts=c1)

    print("=== 1. FAIR PLACEBO & MTM CORRELATION CHECK ===", flush=True)
    s01_trs, don8_trs, tpqo_trs = [], [], []
    for s, b in c_4h.items():
        fn, mh = make_strat01_4h_fn(b)
        s01_trs.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, mh))
    for s, b in c_8h.items():
        fn_d, mh_d = make_naive_trend_bench_fn(b, "DONCH20_55", "8h", allow_short=True)
        don8_trs.extend(simulate_symbol_signals(s, b, fn_d, c0, c1, 0.0020, 1.0, 0.020, mh_d))
        fn_o, mh_o = make_tpqo_8h_fn(b, tpq_thresh=0.25, er_min=0.22, use_vol_sizing=True)
        tpqo_trs.extend(simulate_symbol_signals(s, b, fn_o, c0, c1, 0.0020, 1.0, 0.020, mh_o))

    mtm_s01 = daily_mtm_r_series(s01_trs, c_4h, c0, c1)
    mtm_don8 = daily_mtm_r_series(don8_trs, c_8h, c0, c1)
    mtm_tpqo = daily_mtm_r_series(tpqo_trs, c_8h, c0, c1)
    all_days = sorted(set(mtm_s01.keys()) | set(mtm_don8.keys()) | set(mtm_tpqo.keys()))

    corr_d8_s01 = corr_mtm(mtm_don8, mtm_s01, all_days)
    corr_to_s01 = corr_mtm(mtm_tpqo, mtm_s01, all_days)

    plac_s01_rand = run_fair_placebo(s01_trs, c_4h, c0, c1, 3.0, 2.0, 10, 120, n_seeds=300, mode="RANDOM_UNCOND")
    plac_s01_mom = run_fair_placebo(s01_trs, c_4h, c0, c1, 3.0, 2.0, 10, 120, n_seeds=300, mode="NAIVE_MOM55")
    plac_d8_rand = run_fair_placebo(don8_trs, c_8h, c0, c1, 3.5, 2.5, 20, 90, n_seeds=300, mode="RANDOM_UNCOND")
    plac_d8_mom = run_fair_placebo(don8_trs, c_8h, c0, c1, 3.5, 2.5, 20, 90, n_seeds=300, mode="NAIVE_MOM55")

    print("=== 2. R1 EFFECT DIAGNOSIS (ALT/BTC VARIANCE RATIO) ===", flush=True)
    r1_res = run_r1_diagnosis(c0, c1)

    print("=== 3. R2 EFFECT DIAGNOSIS (US MONTH-END REBALANCING) ===", flush=True)
    g0, g1 = ts_utc(2007, 3, 1), ts_utc(2018, 12, 31, 23, 59, 59)
    etf_map = load_audit_1d(["SPY", "TLT", "IEF"])
    r2_tlt = run_r2_diagnosis(etf_map, g0, g1, bond_sym="TLT")
    r2_ief = run_r2_diagnosis(etf_map, g0, g1, bond_sym="IEF")

    out = {
        "runtime_sec": round(time.time() - t0, 1),
        "mtm_correlations": {"DONCH8h_vs_STRAT01": corr_d8_s01, "TPQO_vs_STRAT01": corr_to_s01},
        "fair_placebos": {"STRAT01_rand": plac_s01_rand, "STRAT01_mom55": plac_s01_mom, "DONCH8h_rand": plac_d8_rand, "DONCH8h_mom55": plac_d8_mom},
        "R1_alt_btc_vr": r1_res,
        "R2_month_end_rebal_TLT": r2_tlt,
        "R2_month_end_rebal_IEF": r2_ief,
    }
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")

    print("\n=== STEP 1-3 DIAGNOSTICS SUMMARY ===")
    print("MTM Corr DONCH8h vs STRAT01:", corr_d8_s01)
    print("MTM Corr TPQ-O   vs STRAT01:", corr_to_s01)
    print("Fair Placebo STRAT01:", plac_s01_rand, "| Mom55:", plac_s01_mom)
    print("Fair Placebo DONCH8h:", plac_d8_rand, "| Mom55:", plac_d8_mom)
    print("\nR1 (ALT/BTC Variance Ratio IS 2018-2021H1):")
    for tf, d in r1_res.items():
        print(f"  TF {tf}:", d)
    print("\nR2 (US Month-End Rebalancing IS 2007-2018):")
    print("  SPY vs TLT:", r2_tlt)
    print("  SPY vs IEF:", r2_ief)


if __name__ == "__main__":
    main()
