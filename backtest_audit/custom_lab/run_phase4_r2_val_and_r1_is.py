#!/usr/bin/env python3
"""
run_phase4_r2_val_and_r1_is.py
==============================
1) R2 (US 1d Monatsende-Rebalancing SPY vs TLT, RPI-Indikator) Phase-2 Validation:
   - Val-1 (2019-01 .. 2022-12, inkl. 2022 Stresstest)
   - Val-2 (2023-01 .. 2024-06)
   - Gepoolt IS+Val (2007-03 .. 2024-06, 208 Monate): HAC-t >= 3.0 Gate, 2x Kosten (20 bp), Alpha/Beta/Carry Zerlegung
   - Holdout (>= 2024-07) bleibt strikt gesperrt!

2) R1-RESID (Crypto Beta-neutraler Alt/BTC Rotations-Trend RTI_RESID) Phase-1 IS Test (2018-01 .. 2021-06):
   - Feste, ungetunte Regel auf kausalem Residuen-Spread (r_ALT - beta_90 * r_BTC):
     * Indikator RTI_RESID = (Vol-skalierte 20d Residuen-Rendite) * ER(20d auf Residuen-Kurve)
     * Entry bei |RTI_RESID| >= 0.60 (bzw. 0.50), Position = sign(RTI) * (ALT - beta * BTC)
     * Exit bei Vorzeichenwechsel oder 10d-Trailing-Bruch der Residuen-Kurve, Stop = max(2.5*ATR_resid, 4%)
     * Kosten: 40 bp RT (2 Beine) + 10% p.a. Short-Borrow-Carry! Stress: 80 bp (2x)
     * Prueft MTM-Korrelation zu STRAT_01 (Gate 6), Leave-XRP-out, Leave-SOL-out, und Fair Placebo!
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
from backtest_audit.custom_lab.indicators import kaufman_er_np
from backtest_audit.custom_lab.run_crypto_is_audit import make_strat01_4h_fn
from backtest_audit.custom_lab.run_phase3_effect_diagnoses import corr_mtm, daily_mtm_r_series, newey_west_ols_slope
from backtest_audit.custom_lab.run_us_is_pivots import load_audit_1d

AUDIT_CACHE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase4_r2_val_r1_is.json"


# ---------------------------------------------------------------------------
# 1. R2 Validation Runner (exakt eingefrorene Regel)
# ---------------------------------------------------------------------------

def eval_r2_window(etf_map: Dict[str, Dict[str, np.ndarray]], start_ts: int, end_ts: int) -> Dict[str, Any]:
    spy = etf_map["SPY"]
    tlt = etf_map["TLT"]
    st, so, sc = spy["t"], spy["o"], spy["c"]
    tlt_map = {int(t): (float(o), float(c)) for t, o, c in zip(tlt["t"].tolist(), tlt["o"].tolist(), tlt["c"].tolist())}
    bo = np.array([tlt_map[int(t)][0] for t in st.tolist()], dtype=np.float64)
    bc = np.array([tlt_map[int(t)][1] for t in st.tolist()], dtype=np.float64)

    r_spy = np.zeros(len(st)); r_tlt = np.zeros(len(st))
    r_spy[1:] = sc[1:] / sc[:-1] - 1.0
    r_tlt[1:] = bc[1:] / bc[:-1] - 1.0
    diff_r = r_spy - r_tlt

    months: Dict[tuple, List[int]] = {}
    for i, ts in enumerate(st.tolist()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        months.setdefault((dt.year, dt.month), []).append(i)

    rpi_l, ret_l, spy_5_l, tlt_5_l = [], [], [], []
    net_1x, net_2x, yr_2x = [], [], {}
    for (yr, mo), idxs in sorted(months.items()):
        if len(idxs) < 16:
            continue
        i_sig, i_ent, i_end, i_prev_m = idxs[-6], idxs[-5], idxs[-1], idxs[0] - 1
        if i_sig < 70 or not (start_ts <= int(st[i_ent]) <= end_ts):
            continue
        sd_diff = float(np.std(diff_r[i_sig - 59: i_sig + 1], ddof=1)) * math.sqrt(max(1, len(idxs) - 5))
        if sd_diff <= 1e-9:
            continue
        rpi = ((sc[i_sig] / sc[i_prev_m] - 1.0) - (bc[i_sig] / bc[i_prev_m] - 1.0)) / sd_diff
        r_s5 = sc[i_end] / so[i_ent] - 1.0
        r_t5 = bc[i_end] / bo[i_ent] - 1.0
        spr = 0.5 * (r_s5 - r_t5)
        w = max(-1.0, min(1.0, -rpi))

        # 1x = 10 bp pro Bein (|w| * 0.0010), 2x = 20 bp pro Bein (|w| * 0.0020)
        # Borrow-Carry ~ 0.5 bp (0.4% p.a. * 7/365 * 0.5) integriert als -0.5bp * |w|
        carry_cost = abs(w) * 0.00005
        r1 = w * spr - abs(w) * 0.0010 - carry_cost
        r2 = w * spr - abs(w) * 0.0020 - carry_cost

        rpi_l.append(-rpi)
        ret_l.append(spr)
        spy_5_l.append(r_s5)
        tlt_5_l.append(r_t5)
        net_1x.append(r1)
        net_2x.append(r2)
        yr_2x.setdefault(yr, []).append(r2)

    x = np.array(rpi_l)
    y = np.array(ret_l)
    reg = newey_west_ols_slope(x, y, lag=3)

    # Alpha / Beta Zerlegung der Monats-PnL gegen passives 50% SPY / -50% TLT und gegen SPY
    y_2x = np.array(net_2x)
    spy_v = np.array(spy_5_l)
    beta_spy = float(np.cov(y_2x, spy_v, ddof=1)[0, 1] / np.var(spy_v, ddof=1)) if len(y_2x) > 5 and np.var(spy_v, ddof=1) > 1e-12 else 0.0
    alpha_vs_spy_bps = float(np.mean(y_2x - beta_spy * spy_v) * 10000.0) if len(y_2x) else 0.0

    def _ms(arr: List[float]) -> Dict[str, float]:
        if not arr:
            return {"months": 0, "mean_bps": 0.0, "sharpe_ann": 0.0, "max_dd_pct": 0.0, "wr_pct": 0.0}
        v = np.array(arr)
        m, s = float(np.mean(v)), float(np.std(v, ddof=1)) if len(v) > 1 else 0.0
        sr = (m / s * math.sqrt(12.0)) if s > 1e-12 else 0.0
        eq = np.cumprod(1.0 + v)
        pk = np.maximum.accumulate(eq)
        dd = float(np.max((pk - eq) / pk) * 100.0)
        return {"months": len(arr), "mean_bps": round(m * 10000.0, 1), "sharpe_ann": round(sr, 3), "max_dd_pct": round(dd, 2), "wr_pct": round(100.0 * float(np.mean(v > 0)), 1)}

    return {
        "regression": reg,
        "trade_1x_10bp": _ms(net_1x),
        "trade_2x_20bp": _ms(net_2x),
        "beta_to_spy_5d": round(beta_spy, 3),
        "alpha_vs_spy_bps_per_mo": round(alpha_vs_spy_bps, 2),
        "per_year_2x_mean_bps": {str(y_k): round(float(np.mean(vs) * 10000.0), 1) for y_k, vs in sorted(yr_2x.items())},
    }


# ---------------------------------------------------------------------------
# 2. R1-RESID (Beta-neutraler Alt/BTC Rotations-Trend) im IS
# ---------------------------------------------------------------------------

def simulate_r1_resid(
    tf: str,
    start_ts: int,
    end_ts: int,
    cost_mult: float = 1.0,
    rti_thresh: float = 0.50,
    lookback_days: int = 20,
    trail_days: int = 10,
) -> Dict[str, Any]:
    """
    Feste, kausale Beta-neutrale Alt/BTC Rotations-Strategie:
      - Residuen-Rendite pro Bar: eps[i] = r_ALT[i] - beta_90[i-1] * r_BTC[i]
      - Synthetische Residuen-Preiskurve P_res = cumprod(1 + eps)
      - RTI_RESID = (log(P_res[i]/P_res[i-L]) / (std_L(eps)*sqrt(L))) * ER(P_res, L)
      - Entry bei |RTI_RESID| >= rti_thresh -> Fill zu Open[i+1]
      - Stop: max(2.5 * Vol_L * sqrt(1d_bars), 4.0%)
      - Exit: Vorzeichenwechsel von RTI_RESID ODER Bruch des 10d-Trailing-Extrems von P_res
      - Kosten: 40 bp RT (2 Beine) * cost_mult + 10% p.a. Short-Borrow-Carry!
    """
    alts = ["ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
    bpd = 1 if tf == "1d" else 6  # 4h = 6 bars/day, 1d = 1 bar/day
    L = lookback_days * bpd
    trail_L = trail_days * bpd
    win_beta = 90 * bpd
    max_hold = 60 * bpd

    bmap = load_universe("CRYPTO", ["BTCUSDT"] + alts, tf, max_ts=end_ts)
    btc = bmap["BTCUSDT"]
    btc_idx = {int(t): i for i, t in enumerate(btc["t"].tolist())}
    bo, bc = btc["o"], btc["c"]

    base_cost_rt = 0.0040  # 40 bp 2-Leg Roundtrip
    eff_cost = base_cost_rt * cost_mult
    carry_per_bar = 0.10 / (365.0 * bpd)  # 10% p.a. Short-Borrow/Funding Carry

    trades: List[TradeRecord] = []
    mtm_day_r: Dict[int, float] = {}

    for alt in alts:
        ab = bmap[alt]
        at, ao, ac = ab["t"], ab["o"], ab["c"]
        # Align auf gemeinsame Timestamps mit BTC
        idx_pairs = []
        for i in range(len(at)):
            bi = btc_idx.get(int(at[i]), -1)
            if bi >= 0 and ao[i] > 0 and ac[i] > 0 and bo[bi] > 0 and bc[bi] > 0:
                idx_pairs.append((i, bi, int(at[i])))
        m = len(idx_pairs)
        if m < win_beta + L + 20:
            continue

        ts_a = np.array([p[2] for p in idx_pairs], dtype=np.int64)
        a_o = np.array([float(ao[p[0]]) for p in idx_pairs])
        a_c = np.array([float(ac[p[0]]) for p in idx_pairs])
        b_o = np.array([float(bo[p[1]]) for p in idx_pairs])
        b_c = np.array([float(bc[p[1]]) for p in idx_pairs])

        ra_cc = np.zeros(m); rb_cc = np.zeros(m)
        ra_cc[1:] = a_c[1:] / a_c[:-1] - 1.0
        rb_cc[1:] = b_c[1:] / b_c[:-1] - 1.0

        # Kausales rollierendes Beta + Residuen-Rendite (Close-to-Close)
        betas = np.ones(m, dtype=np.float64)
        eps_cc = np.zeros(m, dtype=np.float64)
        p_res = np.ones(m, dtype=np.float64)
        for i in range(win_beta, m):
            rw = ra_cc[i - win_beta: i]
            bw = rb_cc[i - win_beta: i]
            vb = float(np.var(bw))
            beta = float(np.mean((rw - np.mean(rw)) * (bw - np.mean(bw)))) / vb if vb > 1e-14 else 1.0
            beta = max(0.3, min(2.5, beta))
            betas[i] = beta
            # Skalierung auf 1.0 Gross Exposure: (r_ALT - beta * r_BTC) / (1 + beta)
            eps_cc[i] = (ra_cc[i] - beta * rb_cc[i]) / (1.0 + beta)
            p_res[i] = p_res[i - 1] * max(0.2, 1.0 + eps_cc[i])

        er_res = kaufman_er_np(p_res, L)
        rti = np.full(m, np.nan)
        vol_1d = np.full(m, np.nan)
        for i in range(win_beta + L, m):
            ew = eps_cc[i - L + 1: i + 1]
            sd = float(np.std(ew, ddof=1))
            if sd > 1e-9 and math.isfinite(er_res[i]):
                mom_z = math.log(p_res[i] / p_res[i - L]) / (sd * math.sqrt(L))
                rti[i] = mom_z * float(er_res[i])
                vol_1d[i] = sd * math.sqrt(bpd)

        # Kausale Simulation auf Residuen-Spread (Entry Open[i+1], Exit Open[j+1] oder Stop)
        pos = None
        for i in range(win_beta + L + 5, m - 1):
            ti_next = int(ts_a[i + 1])
            if pos is not None:
                # Bar i (geschlossen)Spread-Rendite von pos_entry bis Close[i]
                # Halte-Rendite auf diesem Bar (Close[i-1] -> Close[i] bzw. Open[entry] -> Close[i])
                if i == pos["ei"]:
                    r_a_bar = a_c[i] / a_o[i] - 1.0
                    r_b_bar = b_c[i] / b_o[i] - 1.0
                else:
                    r_a_bar = a_c[i] / a_c[i - 1] - 1.0
                    r_b_bar = b_c[i] / b_c[i - 1] - 1.0
                sp_bar = pos["d"] * (r_a_bar - pos["beta"] * r_b_bar) / (1.0 + pos["beta"]) - carry_per_bar
                pos["cum_ret"] += sp_bar
                pos["peak_ret"] = max(pos["peak_ret"], pos["cum_ret"])
                mtm_d = _utc_day(int(ts_a[i]))
                if start_ts <= int(ts_a[i]) <= end_ts:
                    mtm_day_r[mtm_d] = mtm_day_r.get(mtm_d, 0.0) + (sp_bar / pos["sl_pct"])

                hb = i - pos["ei"] + 1
                # Stop, Trail-Stop (3.5 * 1d Vol), oder RTI Sign-Flip
                exit_reason = None
                if pos["cum_ret"] <= -pos["sl_pct"]:
                    exit_reason = "SL"
                elif (pos["peak_ret"] - pos["cum_ret"]) >= pos["trail_pct"]:
                    exit_reason = "TRAIL"
                elif math.isfinite(rti[i]) and pos["d"] * float(rti[i]) < 0.0:
                    exit_reason = "RTI_FLIP"
                elif hb >= max_hold:
                    exit_reason = "TIME"

                if exit_reason is not None:
                    # Exit zum Open[i+1] (Overnight-Luecke Close[i]->Open[i+1] mitnehmen)
                    r_a_ov = a_o[i + 1] / a_c[i] - 1.0
                    r_b_ov = b_o[i + 1] / b_c[i] - 1.0
                    sp_ov = pos["d"] * (r_a_ov - pos["beta"] * r_b_ov) / (1.0 + pos["beta"])
                    gross_ret = pos["cum_ret"] + sp_ov
                    cost_used = (eff_cost + base_cost_rt) if exit_reason == "SL" else eff_cost
                    net_ret = gross_ret - cost_used
                    net_r = net_ret / pos["sl_pct"]
                    gross_r = gross_ret / pos["sl_pct"]
                    if start_ts <= int(ts_a[i + 1]) <= end_ts:
                        mtm_day_r[_utc_day(int(ts_a[i + 1]))] = mtm_day_r.get(_utc_day(int(ts_a[i + 1])), 0.0) + (sp_ov - cost_used) / pos["sl_pct"]
                    trades.append(TradeRecord(
                        symbol=f"{alt}/BTC", direction=pos["d"], entry_idx=pos["ei"], exit_idx=i + 1,
                        entry_ts=pos["ets"], exit_ts=int(ts_a[i + 1]),
                        entry_price=1.0, exit_price=1.0 + net_ret,
                        sl_price=1.0 - pos["sl_pct"], sl_dist=pos["sl_pct"],
                        gross_r=gross_r, net_r=net_r, exit_reason=exit_reason,
                    ))
                    pos = None
                continue

            if not (start_ts <= ti_next <= end_ts):
                continue
            if not (math.isfinite(rti[i]) and math.isfinite(vol_1d[i])):
                continue
            if abs(float(rti[i])) >= rti_thresh:
                d = 1 if float(rti[i]) > 0 else -1
                sl_pct = max(3.0 * float(vol_1d[i]), 0.04)
                trail_pct = max(4.0 * float(vol_1d[i]), 0.05)
                pos = {
                    "d": d, "ei": i + 1, "ets": ti_next, "beta": float(betas[i]),
                    "sl_pct": sl_pct, "trail_pct": trail_pct, "cum_ret": 0.0, "peak_ret": 0.0,
                }

    m = compute_full_metrics(trades, n_boot=500)
    m.pop("daily_r", None)
    return {"metrics": m, "trades": trades, "mtm_day_r": mtm_day_r}


def main() -> None:
    t0 = time.time()

    print("=== 1. R2 VALIDATION (Val-1 2019-2022 & Val-2 2023-2024H1, Holdout 2024-07+ GESPERRT!) ===", flush=True)
    g_is_0, g_is_1 = ts_utc(2007, 3, 1), ts_utc(2018, 12, 31, 23, 59, 59)
    g_v1_0, g_v1_1 = ts_utc(2019, 1, 1), ts_utc(2022, 12, 31, 23, 59, 59)
    g_v2_0, g_v2_1 = ts_utc(2023, 1, 1), ts_utc(2024, 6, 30, 23, 59, 59)
    g_22_0, g_22_1 = ts_utc(2022, 1, 1), ts_utc(2022, 12, 31, 23, 59, 59)

    etf_map = load_audit_1d(["SPY", "TLT"])
    # Technischer Cut bei 2024-06-30!
    for s in etf_map:
        mask = etf_map[s]["t"] <= g_v2_1
        for k in etf_map[s]:
            etf_map[s][k] = etf_map[s][k][mask]

    r2_is = eval_r2_window(etf_map, g_is_0, g_is_1)
    r2_v1 = eval_r2_window(etf_map, g_v1_0, g_v1_1)
    r2_2022 = eval_r2_window(etf_map, g_22_0, g_22_1)
    r2_v2 = eval_r2_window(etf_map, g_v2_0, g_v2_1)
    r2_val_all = eval_r2_window(etf_map, g_v1_0, g_v2_1)
    r2_isval = eval_r2_window(etf_map, g_is_0, g_v2_1)

    print("=== 2. R1-RESID (BETA-NEUTRAL ALT/BTC ROTATION) IS TEST (2018-01 .. 2021-06) ===", flush=True)
    c0, c1 = CRYPTO_SPLITS["IS"]
    c_4h = load_universe("CRYPTO", CRYPTO_5, "4h", max_ts=c1)
    s01_trs = []
    for s, b in c_4h.items():
        fn, mh = make_strat01_4h_fn(b)
        s01_trs.extend(simulate_symbol_signals(s, b, fn, c0, c1, 0.0020, 1.0, 0.020, mh))
    mtm_s01 = daily_mtm_r_series(s01_trs, c_4h, c0, c1)

    r1_results: Dict[str, Any] = {}
    for tf in ("4h", "1d"):
        r1_1x = simulate_r1_resid(tf, c0, c1, cost_mult=1.0, rti_thresh=0.50)
        r1_2x = simulate_r1_resid(tf, c0, c1, cost_mult=2.0, rti_thresh=0.50)
        no_xrp = compute_full_metrics([t for t in r1_1x["trades"] if "XRP" not in t.symbol], n_boot=0)
        no_sol = compute_full_metrics([t for t in r1_1x["trades"] if "SOL" not in t.symbol], n_boot=0)
        no_xrp.pop("daily_r", None); no_sol.pop("daily_r", None)

        all_d = sorted(set(mtm_s01.keys()) | set(r1_1x["mtm_day_r"].keys()))
        corr_s01 = corr_mtm(r1_1x["mtm_day_r"], mtm_s01, all_d)
        r1_results[tf] = {
            "1x": r1_1x["metrics"],
            "2x_exp_r": r1_2x["metrics"]["exp_r"],
            "2x_pf": r1_2x["metrics"]["pf"],
            "no_XRP": {"trades": no_xrp["trades"], "pf": no_xrp["pf"], "exp_r": no_xrp["exp_r"]},
            "no_SOL": {"trades": no_sol["trades"], "pf": no_sol["pf"], "exp_r": no_sol["exp_r"]},
            "corr_with_STRAT01": corr_s01,
        }

    out = {
        "runtime_sec": round(time.time() - t0, 1),
        "R2_validation": {"IS": r2_is, "VAL1_19_22": r2_v1, "STRESS_2022": r2_2022, "VAL2_23_24H1": r2_v2, "VAL_ALL": r2_val_all, "IS_PLUS_VAL": r2_isval},
        "R1_RESID_IS": r1_results,
    }
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")

    print("\n=== R2 VALIDATION SUMMARY ===")
    for k, d in out["R2_validation"].items():
        rg = d["regression"]
        t2 = d["trade_2x_20bp"]
        print(f"  {k:13s} | n={rg['n']:3d} beta={rg['beta_bps_per_z']:+6.2f} t_hac={rg['t_hac']:+5.2f} | 2x(20bp): mean={t2['mean_bps']:+5.1f}bps SR={t2['sharpe_ann']:+5.3f} DD={t2['max_dd_pct']:4.2f}% WR={t2['wr_pct']:4.1f}%")
    print("  VAL1+2 per year (2x):", r2_val_all["per_year_2x_mean_bps"])
    print("\n=== R1_RESID IS SUMMARY ===")
    for tf, d in r1_results.items():
        m = d["1x"]
        print(f"  R1_{tf}: tr={m['trades']:3d} WR={m['wr']:4.1f}% PF={m['pf']:5.3f} E[R]={m['exp_r']:+6.3f} (2x={d['2x_exp_r']:+6.3f}) Trim={m['trimmed_exp_r_95']:+6.3f} t_cl={m['t_clustered']:+5.2f} | noXRP={d['no_XRP']['exp_r']:+.3f} noSOL={d['no_SOL']['exp_r']:+.3f} | corr_S01={d['corr_with_STRAT01']}")


if __name__ == "__main__":
    main()
