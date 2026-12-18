#!/usr/bin/env python3
"""
run_phase5_holdouts.py
======================
Fuehrt gemaess Amendment #5 in exakt dieser Reihenfolge aus:
  1) R2 Vorchecks (IS+Val):
     - Newey-West-Lag-Sensitivitaet (lag=0..5)
     - Dividendenbereinigung SPY & TLT an Ex-Dividenden-Tagen
     - 16d-Lookback Mid-Month Placebo auf IS+Val
  2) R2 Einmaliger Blind-Holdout (2024-07-01 .. 2026-10-30, 28 volle Monate) + IS+Val+HO (236 Monate)
  3) R1_RESID Asset-Holdout auf 12 unberuehrten Binance-Altcoins (2018-01-01 .. 2022-12-31)
     mit 1000-Seed Fair Placebo (inkl. Trimmed p95) und vollen Gate-4-Checks!
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import CRYPTO_SPLITS, ts_utc
from backtest_audit.custom_lab.engine import TradeRecord, _utc_day, compute_full_metrics
from backtest_audit.custom_lab.indicators import kaufman_er_np
from backtest_audit.custom_lab.run_phase3_effect_diagnoses import newey_west_ols_slope
from backtest_audit.custom_lab.run_phase4_r2_val_and_r1_is import eval_r2_window
from backtest_audit.custom_lab.run_us_is_pivots import load_audit_1d

BASE_DIR = Path(__file__).resolve().parent.parent.parent
AUDIT_CACHE = BASE_DIR / "knowledge_base" / "audit_cache"
BACKTEST_CACHE = BASE_DIR / "knowledge_base" / "backtest_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase5_holdouts.json"

BLIND_12_ALTS = [
    "AAVEUSDT", "AVAXUSDT", "BATUSDT", "BCHUSDT", "CRVUSDT", "DOTUSDT",
    "KSMUSDT", "LINKUSDT", "LTCUSDT", "NEARUSDT", "TRXUSDT", "ZECUSDT",
]


# ---------------------------------------------------------------------------
# 1. R2 Vorchecks & Holdout
# ---------------------------------------------------------------------------

def r2_prechecks_and_holdout() -> Dict[str, Any]:
    etf_map = load_audit_1d(["SPY", "TLT"])
    spy = etf_map["SPY"]
    tlt = etf_map["TLT"]
    st, so, sc = spy["t"], spy["o"], spy["c"]
    tlt_map = {int(t): (float(o), float(c)) for t, o, c in zip(tlt["t"].tolist(), tlt["o"].tolist(), tlt["c"].tolist())}
    bo = np.array([tlt_map[int(t)][0] for t in st.tolist()], dtype=np.float64)
    bc = np.array([tlt_map[int(t)][1] for t in st.tolist()], dtype=np.float64)

    # 1a. Dividendenbereinigung pruefen: SPY Ex-Date ~ 3. Freitag Maerz/Jun/Sep/Dez (z.B. 2024-03-15, 2024-06-21)
    # TLT Ex-Date = 1. Handelstag des Monats (z.B. 2024-04-01, 2024-05-01)
    div_samples = []
    for i in range(1, len(st)):
        ds = datetime.fromtimestamp(int(st[i]), tz=timezone.utc).strftime("%Y-%m-%d")
        if ds in ("2024-03-15", "2024-06-21", "2024-04-01", "2024-05-01"):
            div_samples.append({
                "date": ds,
                "spy_prev_c": round(float(sc[i - 1]), 4),
                "spy_o": round(float(so[i]), 4),
                "spy_c": round(float(sc[i]), 4),
                "tlt_prev_c": round(float(bc[i - 1]), 4),
                "tlt_o": round(float(bo[i]), 4),
                "tlt_c": round(float(bc[i]), 4),
            })

    # 1b. Newey-West-Lag Sensitivitaet (lag=0..5) auf IS+Val (2007-03 .. 2024-06)
    g_isval_0, g_isval_1 = ts_utc(2007, 3, 1), ts_utc(2024, 6, 30, 23, 59, 59)
    r_spy = np.zeros(len(st)); r_tlt = np.zeros(len(st))
    r_spy[1:] = sc[1:] / sc[:-1] - 1.0
    r_tlt[1:] = bc[1:] / bc[:-1] - 1.0
    diff_r = r_spy - r_tlt
    months: Dict[tuple, List[int]] = {}
    for i, ts in enumerate(st.tolist()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        months.setdefault((dt.year, dt.month), []).append(i)

    x_iv, y_iv = [], []
    for (yr, mo), idxs in sorted(months.items()):
        if len(idxs) < 16: continue
        i_sig, i_ent, i_end, i_pm = idxs[-6], idxs[-5], idxs[-1], idxs[0] - 1
        if i_sig < 70 or not (g_isval_0 <= int(st[i_ent]) <= g_isval_1): continue
        sd = float(np.std(diff_r[i_sig - 59: i_sig + 1], ddof=1)) * math.sqrt(max(1, len(idxs) - 5))
        if sd <= 1e-9: continue
        rpi = ((sc[i_sig] / sc[i_pm] - 1.0) - (bc[i_sig] / bc[i_pm] - 1.0)) / sd
        spr = 0.5 * ((sc[i_end] / so[i_ent] - 1.0) - (bc[i_end] / bo[i_ent] - 1.0))
        x_iv.append(-rpi); y_iv.append(spr)

    nw_sens = {f"lag_{lg}": newey_west_ols_slope(np.array(x_iv), np.array(y_iv), lag=lg)["t_hac"] for lg in range(6)}

    # 1c. 16d Mid-Month Placebo auf IS+Val (k=5 vs k=15 mit 16d Lookback)
    mid_x, mid_y = [], []
    for (yr, mo), idxs in sorted(months.items()):
        if len(idxs) < 18: continue
        i_sig = idxs[-1] - 15
        i_ent, i_ex = i_sig + 1, i_sig + 5
        if i_sig < 70 or not (g_isval_0 <= int(st[i_ent]) <= g_isval_1): continue
        sd16 = float(np.std(diff_r[i_sig - 59: i_sig + 1], ddof=1)) * math.sqrt(16.0)
        if sd16 <= 1e-9: continue
        rpi16 = ((sc[i_sig] / sc[i_sig - 16] - 1.0) - (bc[i_sig] / bc[i_sig - 16] - 1.0)) / sd16
        spr16 = 0.5 * ((sc[i_ex] / so[i_ent] - 1.0) - (bc[i_ex] / bo[i_ent] - 1.0))
        mid_x.append(-rpi16); mid_y.append(spr16)
    mid16_iv = newey_west_ols_slope(np.array(mid_x), np.array(mid_y), lag=3)

    # 2. EINMALIGER R2 BLIND-HOLDOUT (2024-07-01 .. 2026-10-30, 28 volle Monate)
    ho_0, ho_1 = ts_utc(2024, 7, 1), ts_utc(2026, 10, 30, 23, 59, 59)
    r2_ho = eval_r2_window(etf_map, ho_0, ho_1)
    r2_full = eval_r2_window(etf_map, g_isval_0, ho_1)

    # 4x Kosten (40 bp pro Bein) Bericht im Holdout
    ho_4x_rets = []
    for (yr, mo), idxs in sorted(months.items()):
        if len(idxs) < 16: continue
        i_sig, i_ent, i_end, i_pm = idxs[-6], idxs[-5], idxs[-1], idxs[0] - 1
        if i_sig < 70 or not (ho_0 <= int(st[i_ent]) <= ho_1): continue
        sd = float(np.std(diff_r[i_sig - 59: i_sig + 1], ddof=1)) * math.sqrt(max(1, len(idxs) - 5))
        if sd <= 1e-9: continue
        rpi = ((sc[i_sig] / sc[i_pm] - 1.0) - (bc[i_sig] / bc[i_pm] - 1.0)) / sd
        spr = 0.5 * ((sc[i_end] / so[i_ent] - 1.0) - (bc[i_end] / bo[i_ent] - 1.0))
        w = max(-1.0, min(1.0, -rpi))
        ho_4x_rets.append(w * spr - abs(w) * 0.0040 - abs(w) * 0.00005)
    ho_4x_mean_bps = round(float(np.mean(ho_4x_rets) * 10000.0), 1)

    ho_beta = r2_ho["regression"]["beta_bps_per_z"]
    ho_2x_mean = r2_ho["trade_2x_20bp"]["mean_bps"]
    full_t_hac = r2_full["regression"]["t_hac"]
    prim_pass = bool(ho_beta > 0.0 and ho_2x_mean > 0.0)
    sec_pass = bool(full_t_hac >= 3.0)

    return {
        "prechecks": {
            "nw_lag_sensitivity_isval": nw_sens,
            "div_adjustment_samples": div_samples,
            "mid_month_16d_placebo_isval": mid16_iv,
        },
        "holdout_2024_07_to_2026_10": r2_ho,
        "holdout_4x_40bp_mean_bps": ho_4x_mean_bps,
        "pooled_is_val_ho_236mo": r2_full,
        "gates": {
            "primary_pass": prim_pass,
            "secondary_pass_t_ge_3": sec_pass,
            "verdict": ("FULL_GO" if (prim_pass and sec_pass) else ("WEAK_PASS_PAPER_ONLY" if prim_pass else "FAILED")),
        },
    }


# ---------------------------------------------------------------------------
# 2. R1_RESID Asset-Holdout (12 unberuehrte Binance-Altcoins, 2018-01 .. 2022-12)
# ---------------------------------------------------------------------------

def load_binance_json_1d(sym: str, max_ts: int) -> Dict[str, np.ndarray]:
    p = BACKTEST_CACHE / f"binance_{sym}_1d.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
    bars = [b for b in bars if int(b["t"]) <= max_ts]
    return {
        "t": np.array([int(b["t"]) for b in bars], dtype=np.int64),
        "o": np.array([float(b["o"]) for b in bars], dtype=np.float64),
        "h": np.array([float(b["h"]) for b in bars], dtype=np.float64),
        "l": np.array([float(b["l"]) for b in bars], dtype=np.float64),
        "c": np.array([float(b["c"]) for b in bars], dtype=np.float64),
    }


def run_r1_asset_holdout() -> Dict[str, Any]:
    start_ts = ts_utc(2018, 1, 1)
    end_ts = ts_utc(2022, 12, 31, 23, 59, 59)  # strikt <= 2022-12-31!

    btc = load_binance_json_1d("BTCUSDT", max_ts=end_ts)
    btc_idx = {int(t): i for i, t in enumerate(btc["t"].tolist())}
    bo, bc = btc["o"], btc["c"]

    L = 20
    win_beta = 90
    max_hold = 60
    rti_thresh = 0.50
    base_cost_rt = 0.0040
    carry_per_bar = 0.10 / 365.0

    def sim_universe(cost_mult: float) -> Tuple[List[TradeRecord], Dict[str, Any]]:
        eff_cost = base_cost_rt * cost_mult
        trades: List[TradeRecord] = []
        prep: Dict[str, Any] = {}
        for alt in BLIND_12_ALTS:
            ab = load_binance_json_1d(alt, max_ts=end_ts)
            at, ao, ac = ab["t"], ab["o"], ab["c"]
            pairs = [(i, btc_idx.get(int(at[i]), -1), int(at[i])) for i in range(len(at))]
            pairs = [p for p in pairs if p[1] >= 0 and ao[p[0]] > 0 and ac[p[0]] > 0 and bo[p[1]] > 0 and bc[p[1]] > 0]
            m = len(pairs)
            if m < win_beta + L + 20:
                continue
            ts_a = np.array([p[2] for p in pairs], dtype=np.int64)
            a_o = np.array([float(ao[p[0]]) for p in pairs])
            a_c = np.array([float(ac[p[0]]) for p in pairs])
            b_o = np.array([float(bo[p[1]]) for p in pairs])
            b_c = np.array([float(bc[p[1]]) for p in pairs])
            ra = np.zeros(m); rb = np.zeros(m)
            ra[1:] = a_c[1:] / a_c[:-1] - 1.0
            rb[1:] = b_c[1:] / b_c[:-1] - 1.0
            betas = np.ones(m); eps = np.zeros(m); p_res = np.ones(m)
            for i in range(win_beta, m):
                rw, bw = ra[i - win_beta: i], rb[i - win_beta: i]
                vb = float(np.var(bw))
                beta = max(0.3, min(2.5, float(np.mean((rw - np.mean(rw)) * (bw - np.mean(bw)))) / vb if vb > 1e-14 else 1.0))
                betas[i] = beta
                eps[i] = (ra[i] - beta * rb[i]) / (1.0 + beta)
                p_res[i] = p_res[i - 1] * max(0.2, 1.0 + eps[i])
            er_res = kaufman_er_np(p_res, L)
            rti = np.full(m, np.nan); vol_1d = np.full(m, np.nan)
            for i in range(win_beta + L, m):
                sd = float(np.std(eps[i - L + 1: i + 1], ddof=1))
                if sd > 1e-9 and math.isfinite(er_res[i]):
                    rti[i] = (math.log(p_res[i] / p_res[i - L]) / (sd * math.sqrt(L))) * float(er_res[i])
                    vol_1d[i] = sd

            cands = [i for i in range(win_beta + L + 5, m - 2) if start_ts <= int(ts_a[i + 1]) <= end_ts and math.isfinite(vol_1d[i])]
            prep[alt] = {"ts": ts_a, "ao": a_o, "ac": a_c, "bo": b_o, "bc": b_c, "betas": betas, "rti": rti, "vol_1d": vol_1d, "cands": cands}

            pos = None
            for i in range(win_beta + L + 5, m - 1):
                ti_next = int(ts_a[i + 1])
                if pos is not None:
                    ra_b = (a_c[i] / a_o[i] - 1.0) if i == pos["ei"] else (a_c[i] / a_c[i - 1] - 1.0)
                    rb_b = (b_c[i] / b_o[i] - 1.0) if i == pos["ei"] else (b_c[i] / b_c[i - 1] - 1.0)
                    sp = pos["d"] * (ra_b - pos["beta"] * rb_b) / (1.0 + pos["beta"]) - carry_per_bar
                    pos["cum"] += sp
                    pos["pk"] = max(pos["pk"], pos["cum"])
                    ex = None
                    if pos["cum"] <= -pos["sl"]: ex = "SL"
                    elif (pos["pk"] - pos["cum"]) >= pos["tr"]: ex = "TRAIL"
                    elif math.isfinite(rti[i]) and pos["d"] * float(rti[i]) < 0.0: ex = "FLIP"
                    elif (i - pos["ei"] + 1) >= max_hold: ex = "TIME"
                    if ex is not None:
                        ra_o = a_o[i + 1] / a_c[i] - 1.0
                        rb_o = b_o[i + 1] / b_c[i] - 1.0
                        gross = pos["cum"] + pos["d"] * (ra_o - pos["beta"] * rb_o) / (1.0 + pos["beta"])
                        cost = (eff_cost + base_cost_rt) if ex == "SL" else eff_cost
                        net = gross - cost
                        trades.append(TradeRecord(
                            symbol=f"{alt}/BTC", direction=pos["d"], entry_idx=pos["ei"], exit_idx=i + 1,
                            entry_ts=pos["ets"], exit_ts=int(ts_a[i + 1]),
                            entry_price=1.0, exit_price=1.0 + net, sl_price=1.0 - pos["sl"], sl_dist=pos["sl"],
                            gross_r=gross / pos["sl"], net_r=net / pos["sl"], exit_reason=ex,
                        ))
                        pos = None
                    continue

                if not (start_ts <= ti_next <= end_ts): continue
                if not (math.isfinite(rti[i]) and math.isfinite(vol_1d[i])): continue
                if abs(float(rti[i])) >= rti_thresh:
                    d = 1 if float(rti[i]) > 0 else -1
                    pos = {"d": d, "ei": i + 1, "ets": ti_next, "beta": float(betas[i]),
                           "sl": max(3.0 * float(vol_1d[i]), 0.04), "tr": max(4.0 * float(vol_1d[i]), 0.05),
                           "cum": 0.0, "pk": 0.0}
        return trades, prep

    trs_1x, prep = sim_universe(1.0)
    trs_2x, _ = sim_universe(2.0)
    m1 = compute_full_metrics(trs_1x, n_boot=1000); m1.pop("daily_r", None)
    m2 = compute_full_metrics(trs_2x, n_boot=0); m2.pop("daily_r", None)

    # 1000-Seed Fair Placebo (unbedingte Long-Quote, identischer Exit, inkl. Trimmed p95)
    long_prob = sum(1 for t in trs_1x if t.direction == 1) / max(1, len(trs_1x))
    counts: Dict[str, int] = {}
    for t in trs_1x:
        counts[t.symbol.replace("/BTC", "")] = counts.get(t.symbol.replace("/BTC", ""), 0) + 1

    sim_cache: Dict[tuple, float] = {}

    def sim_plac(alt: str, si: int, d: int) -> float:
        key = (alt, si, d)
        if key in sim_cache: return sim_cache[key]
        p = prep[alt]
        m = len(p["ts"])
        ei = si + 1
        beta = float(p["betas"][si])
        sl = max(3.0 * float(p["vol_1d"][si]), 0.04)
        tr = max(4.0 * float(p["vol_1d"][si]), 0.05)
        cum, pk = 0.0, 0.0
        ex = "TIME"
        last_i = min(m - 2, ei + max_hold - 1)
        for i in range(ei, last_i + 1):
            ra_b = (p["ac"][i] / p["ao"][i] - 1.0) if i == ei else (p["ac"][i] / p["ac"][i - 1] - 1.0)
            rb_b = (p["bc"][i] / p["bo"][i] - 1.0) if i == ei else (p["bc"][i] / p["bc"][i - 1] - 1.0)
            sp = d * (ra_b - beta * rb_b) / (1.0 + beta) - carry_per_bar
            cum += sp; pk = max(pk, cum)
            if cum <= -sl: ex = "SL"; last_i = i; break
            if (pk - cum) >= tr: ex = "TRAIL"; last_i = i; break
            if math.isfinite(p["rti"][i]) and d * float(p["rti"][i]) < 0.0: ex = "FLIP"; last_i = i; break
        ra_o = p["ao"][last_i + 1] / p["ac"][last_i] - 1.0
        rb_o = p["bo"][last_i + 1] / p["bc"][last_i] - 1.0
        gross = cum + d * (ra_o - beta * rb_o) / (1.0 + beta)
        cost = 2.0 * base_cost_rt if ex == "SL" else base_cost_rt
        val = (gross - cost) / sl
        sim_cache[key] = val
        return val

    rng = random.Random(42)
    p_means, p_trims = [], []
    k_top = max(1, int(0.05 * len(trs_1x)))
    for _ in range(1000):
        rs = []
        for alt, cnt in counts.items():
            cands = prep[alt]["cands"]
            for _k in range(cnt):
                si = cands[rng.randrange(len(cands))]
                d = 1 if rng.random() < long_prob else -1
                rs.append(sim_plac(alt, si, d))
        p_means.append(sum(rs) / len(rs))
        srs = sorted(rs)
        trm = srs[:-k_top] if len(srs) > k_top else srs
        p_trims.append(sum(trm) / len(trm))
    p_means.sort(); p_trims.sort()

    plac = {
        "seeds": 1000,
        "mean_exp_r": round(sum(p_means) / len(p_means), 4),
        "p95_exp_r": round(p_means[int(0.95 * (len(p_means) - 1))], 4),
        "p95_trimmed_exp_r": round(p_trims[int(0.95 * (len(p_trims) - 1))], 4),
    }

    passed = bool(
        m1["trades"] >= 120
        and m1["exp_r"] > plac["p95_exp_r"]
        and m1["trimmed_exp_r_95"] >= plac["p95_trimmed_exp_r"]
        and m2["exp_r"] > 0.0
        and m1["max_year_share_pct"] <= 40.0
        and m1["max_asset_share_pct"] <= 40.0
        and m1["t_clustered"] >= 2.5
    )

    return {"metrics_1x": m1, "metrics_2x_80bp": m2, "fair_placebo_1000": plac, "asset_holdout_pass": passed}


def main() -> None:
    t0 = time.time()
    print("=== 1. R2 VORCHECKS & EINMALIGER BLIND-HOLDOUT (2024-07 .. 2026-10) ===", flush=True)
    r2_res = r2_prechecks_and_holdout()

    print("=== 2. R1_RESID 12-COIN BLIND ASSET-HOLDOUT (2018-01 .. 2022-12) ===", flush=True)
    r1_res = run_r1_asset_holdout()

    out = {"runtime_sec": round(time.time() - t0, 1), "R2": r2_res, "R1_asset_holdout_12coins": r1_res}
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")

    print("\n=== R2 PRECHECKS & HOLDOUT RESULT ===")
    print("  NW lag sens (IS+Val):", r2_res["prechecks"]["nw_lag_sensitivity_isval"])
    print("  Mid-Month 16d Placebo (IS+Val):", r2_res["prechecks"]["mid_month_16d_placebo_isval"])
    print("  Div samples:", r2_res["prechecks"]["div_adjustment_samples"][:2])
    ho = r2_res["holdout_2024_07_to_2026_10"]
    print(f"  HOLDOUT (28 Mo): reg={ho['regression']} | 1x={ho['trade_1x_10bp']} | 2x={ho['trade_2x_20bp']} | 4x_mean={r2_res['holdout_4x_40bp_mean_bps']}bps")
    print(f"  POOLED (236 Mo): reg={r2_res['pooled_is_val_ho_236mo']['regression']} | 2x={r2_res['pooled_is_val_ho_236mo']['trade_2x_20bp']}")
    print("  GATES:", r2_res["gates"])

    print("\n=== R1_RESID 12-COIN ASSET HOLDOUT (2018-2022) ===")
    m1 = r1_res["metrics_1x"]; m2 = r1_res["metrics_2x_80bp"]; pl = r1_res["fair_placebo_1000"]
    print(f"  1x(40bp): tr={m1['trades']} WR={m1['wr']}% PF={m1['pf']} E[R]={m1['exp_r']:+.4f} Trim={m1['trimmed_exp_r_95']:+.4f} t_cl={m1['t_clustered']:+.2f} boot_p={m1['boot_p']}")
    print(f"  2x(80bp): PF={m2['pf']} E[R]={m2['exp_r']:+.4f} | MaxYr={m1['max_year_share_pct']}% MaxAsset={m1['max_asset_share_pct']}% LOYO_min={m1['leave_one_year_out_min_exp_r']:+.4f} LOAO_min={m1['leave_one_asset_out_min_exp_r']:+.4f}")
    print(f"  Long: {m1['long_stats']} | Short: {m1['short_stats']}")
    print(f"  Per Year: {m1['per_year']}")
    print(f"  Placebo(1000): {pl} | PASS={r1_res['asset_holdout_pass']}")


if __name__ == "__main__":
    main()
