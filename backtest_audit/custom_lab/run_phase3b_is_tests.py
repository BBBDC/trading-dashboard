#!/usr/bin/env python3
"""
run_phase3b_is_tests.py
========================
Fuehrt gemaess Amendment #4 (strikt IS only!) aus:
  1) R2 Daten-Check + Offset-Profil-Placebo (k=0..15 mit festem 16d Lookback) + Bein-Zerlegung (SPY vs TLT)
  2) C-K1 Event-Studie auf 1h log(ALT/BTC) |z| >= 2.0 (1,3,6,12,24h Horizonte, Cluster-t, BTC-vs-Alt Zerlegung)
  3) R1-RTI Gepooltes Block-Bootstrap Variance Ratio + Beta-neutrales Residuen-VR (90d kausales Beta)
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

from backtest_audit.custom_lab.data_loader import CRYPTO_5, CRYPTO_SPLITS, load_universe, ts_utc
from backtest_audit.custom_lab.run_phase3_effect_diagnoses import lo_mackinlay_vr_het, newey_west_ols_slope
from backtest_audit.custom_lab.run_us_is_pivots import load_audit_1d

AUDIT_CACHE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase3b_is.json"


# ---------------------------------------------------------------------------
# 1. R2 Falsifikationspruefungen im IS (2007-03 .. 2018-12)
# ---------------------------------------------------------------------------

def run_r2_falsification(etf_map: Dict[str, Dict[str, np.ndarray]], start_ts: int, end_ts: int) -> Dict[str, Any]:
    spy = etf_map["SPY"]
    tlt = etf_map["TLT"]
    st, so, sc = spy["t"], spy["o"], spy["c"]

    # Datenbereinigungs-Check (2008-01-02)
    tlt_map = {int(t): (float(o), float(c)) for t, o, c in zip(tlt["t"].tolist(), tlt["o"].tolist(), tlt["c"].tolist())}
    bo = np.array([tlt_map[int(t)][0] for t in st.tolist()], dtype=np.float64)
    bc = np.array([tlt_map[int(t)][1] for t in st.tolist()], dtype=np.float64)

    spy_2008_01_02 = None
    for idx, ts in enumerate(st.tolist()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        if dt == "2008-01-02":
            spy_2008_01_02 = {"o": round(float(so[idx]), 4), "c": round(float(sc[idx]), 4)}
            break

    r_spy = np.zeros(len(st))
    r_tlt = np.zeros(len(st))
    r_spy[1:] = sc[1:] / sc[:-1] - 1.0
    r_tlt[1:] = bc[1:] / bc[:-1] - 1.0
    diff_r = r_spy - r_tlt

    months: Dict[tuple, List[int]] = {}
    for i, ts in enumerate(st.tolist()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        months.setdefault((dt.year, dt.month), []).append(i)

    # A) Offset-Profil k = 0..15 Handelstage vor Monatsende mit FESTEM 16-Tage-Lookback!
    # k = 5 entspricht exakt t_end - 5 Signal -> Entry Open[t_end-4] -> Exit Close[t_end]
    offset_profile: List[Dict[str, Any]] = []
    for k in range(0, 16):
        x_vals, y_vals = [], []
        spy_only_y, tlt_only_y = [], []
        for (yr, mo), idxs in sorted(months.items()):
            if len(idxs) < 18:
                continue
            i_sig = idxs[-1] - k
            i_ent = i_sig + 1
            i_exit = i_sig + 5
            if i_sig < 70 or i_exit >= len(st):
                continue
            if not (start_ts <= int(st[i_ent]) <= end_ts):
                continue
            # Fester 16-Tage-Lookback: [i_sig - 16 -> i_sig]
            r16_spy = sc[i_sig] / sc[i_sig - 16] - 1.0
            r16_tlt = bc[i_sig] / bc[i_sig - 16] - 1.0
            sd60 = float(np.std(diff_r[i_sig - 59: i_sig + 1], ddof=1)) * math.sqrt(16.0)
            if sd60 <= 1e-9:
                continue
            rpi16 = (r16_spy - r16_tlt) / sd60
            ret_s5 = sc[i_exit] / so[i_ent] - 1.0
            ret_t5 = bc[i_exit] / bo[i_ent] - 1.0
            x_vals.append(-rpi16)
            y_vals.append(0.5 * (ret_s5 - ret_t5))
            spy_only_y.append(ret_s5)
            tlt_only_y.append(ret_t5)
        reg = newey_west_ols_slope(np.array(x_vals), np.array(y_vals), lag=3)
        row = {"k_days_before_eom": k, **reg}
        if k == 5:
            row["leg_spy_on_neg_rpi"] = newey_west_ols_slope(np.array(x_vals), np.array(spy_only_y), lag=3)
            row["leg_tlt_on_neg_rpi"] = newey_west_ols_slope(np.array(x_vals), np.array(tlt_only_y), lag=3)
        offset_profile.append(row)

    # B) Bein-Zerlegung auf exakter MTD-RPI-Regel (k=5)
    mtd_x, mtd_spy_y, mtd_tlt_y = [], [], []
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
        mtd_x.append(-rpi)
        mtd_spy_y.append(sc[i_end] / so[i_ent] - 1.0)
        mtd_tlt_y.append(bc[i_end] / bo[i_ent] - 1.0)

    non_eom_betas = sorted([r["beta_bps_per_z"] for r in offset_profile if r["k_days_before_eom"] != 5])
    k5_beta = [r["beta_bps_per_z"] for r in offset_profile if r["k_days_before_eom"] == 5][0]
    p90_non_eom = non_eom_betas[int(0.90 * (len(non_eom_betas) - 1))]

    return {
        "spy_2008_01_02": spy_2008_01_02,
        "offset_profile_fixed_16d": offset_profile,
        "k5_beta_16d": k5_beta,
        "non_eom_p90_beta_16d": p90_non_eom,
        "passes_offset_placebo": bool(k5_beta > p90_non_eom),
        "mtd_leg_decomposition": {
            "spy_on_neg_rpi": newey_west_ols_slope(np.array(mtd_x), np.array(mtd_spy_y), lag=3),
            "tlt_on_neg_rpi": newey_west_ols_slope(np.array(mtd_x), np.array(mtd_tlt_y), lag=3),
        },
    }


# ---------------------------------------------------------------------------
# 2. C-K1 Event-Studie: 1h ALT/BTC |z| >= 2.0 (Crypto IS 2018-01 .. 2021-06)
# ---------------------------------------------------------------------------

def run_ck1_event_study(c0: int, c1: int) -> Dict[str, Any]:
    alts = ["ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
    bmap = load_universe("CRYPTO", ["BTCUSDT"] + alts, "1h", max_ts=c1)
    btc = bmap["BTCUSDT"]
    btc_idx = {int(t): i for i, t in enumerate(btc["t"].tolist())}
    bo, bc = btc["o"], btc["c"]

    horizons = [1, 3, 6, 12, 24]
    events_by_k: Dict[int, List[Dict[str, Any]]] = {6: [], 3: []}

    for k in (6, 3):
        for alt in alts:
            ab = bmap[alt]
            at, ao, ac = ab["t"], ab["o"], ab["c"]
            n = len(at)
            b_pos = [btc_idx.get(int(t), -1) for t in at.tolist()]
            # Synchronisierte Log-Ratio & Komponenten
            ratio_o = np.full(n, np.nan)
            ratio_c = np.full(n, np.nan)
            alt_c = np.full(n, np.nan)
            btc_c = np.full(n, np.nan)
            for i in range(n):
                bi = b_pos[i]
                if bi >= 0 and ao[i] > 0 and ac[i] > 0 and bo[bi] > 0 and bc[bi] > 0:
                    ratio_o[i] = math.log(float(ao[i]) / float(bo[bi]))
                    ratio_c[i] = math.log(float(ac[i]) / float(bc[bi]))
                    alt_c[i] = float(ac[i])
                    btc_c[i] = float(bc[bi])

            rk = np.full(n, np.nan)
            if n > k:
                rk[k:] = ratio_c[k:] - ratio_c[:-k]

            cooldown_until = -1
            for i in range(730, n - 25):
                ti = int(at[i + 1])
                if not (c0 <= ti <= c1):
                    continue
                if i < cooldown_until:
                    continue
                if not math.isfinite(rk[i]):
                    continue
                win = rk[i - 720 + 1: i + 1]
                fin = win[np.isfinite(win)]
                if len(fin) < 400:
                    continue
                sd = float(np.std(fin, ddof=1))
                if sd <= 1e-12:
                    continue
                z = float(rk[i]) / sd
                if abs(z) < 2.0:
                    continue
                # Pruefe ob Open[i+1] & Exits valide
                if not (math.isfinite(ratio_o[i + 1]) and all(math.isfinite(ratio_c[i + h]) for h in horizons)):
                    continue

                side = -1 if z > 0 else 1  # Reversion
                d_alt = math.log(alt_c[i] / alt_c[i - k]) if (alt_c[i - k] > 0) else 0.0
                d_btc = math.log(btc_c[i] / btc_c[i - k]) if (btc_c[i - k] > 0) else 0.0
                btc_driven = abs(d_btc) > abs(d_alt)
                rets_bps = {
                    h: side * (float(ratio_c[i + h]) - float(ratio_o[i + 1])) * 10000.0
                    for h in horizons
                }
                yr = datetime.fromtimestamp(ti, tz=timezone.utc).year
                events_by_k[k].append({
                    "alt": alt,
                    "ts": ti,
                    "day": ti // 86400,
                    "year": yr,
                    "z": z,
                    "btc_driven": btc_driven,
                    "rets_bps": rets_bps,
                })
                cooldown_until = i + 6

    def summarize_events(evs: List[Dict[str, Any]], h: int, filter_fn=None) -> Dict[str, Any]:
        sub = [e for e in evs if (filter_fn is None or filter_fn(e))]
        if len(sub) < 5:
            return {"n": len(sub), "gross_bps": 0.0, "net40_bps": 0.0, "t_cl": 0.0}
        vals = [e["rets_bps"][h] for e in sub]
        mean_b = sum(vals) / len(vals)
        net40 = [v - 40.0 for v in vals]
        mean_n40 = sum(net40) / len(net40)
        # Timestamp-Clusterung (Tag)
        by_d: Dict[int, List[float]] = {}
        for e, v in zip(sub, net40):
            by_d.setdefault(e["day"], []).append(v)
        nb = len(by_d)
        if nb >= 3:
            c_sq = sum((sum(x - mean_n40 for x in vs)) ** 2 for vs in by_d.values())
            se_n40 = math.sqrt((nb / (nb - 1)) * c_sq / (len(net40) ** 2))
            t_n40 = mean_n40 / se_n40 if se_n40 > 1e-12 else 0.0
            c_sq_g = sum((sum((x + 40.0) - mean_b for x in vs)) ** 2 for vs in by_d.values())
            se_g = math.sqrt((nb / (nb - 1)) * c_sq_g / (len(vals) ** 2))
            t_gross = mean_b / se_g if se_g > 1e-12 else 0.0
        else:
            t_n40 = t_gross = 0.0
        return {
            "n": len(sub),
            "gross_bps": round(mean_b, 2),
            "t_cl_gross": round(t_gross, 2),
            "net40_bps": round(mean_n40, 2),
            "t_cl_net40": round(t_n40, 2),
        }

    evs6 = events_by_k[6]
    by_horizon_k6 = {f"h{h}": summarize_events(evs6, h) for h in horizons}
    by_horizon_k3 = {f"h{h}": summarize_events(events_by_k[3], h) for h in horizons}
    best_h = max(horizons, key=lambda h: by_horizon_k6[f"h{h}"]["gross_bps"])

    # Details fuer best_h bei k=6
    by_pair = {alt: summarize_events(evs6, best_h, lambda e, a=alt: e["alt"] == a) for alt in alts}
    by_year = {str(y): summarize_events(evs6, best_h, lambda e, yr=y: e["year"] == yr) for y in sorted({e["year"] for e in evs6})}
    btc_vs_alt = {
        "btc_driven": summarize_events(evs6, best_h, lambda e: e["btc_driven"]),
        "alt_driven": summarize_events(evs6, best_h, lambda e: not e["btc_driven"]),
        "leave_XRP_out": summarize_events(evs6, best_h, lambda e: e["alt"] != "XRPUSDT"),
        "leave_SOL_out": summarize_events(evs6, best_h, lambda e: e["alt"] != "SOLUSDT"),
    }
    # Dezile der Monotonie (auf |z| >= 2.0: 2..2.5, 2.5..3, >3)
    z_profile = {
        "2.0_to_2.5": summarize_events(evs6, best_h, lambda e: 2.0 <= abs(e["z"]) < 2.5),
        "2.5_to_3.0": summarize_events(evs6, best_h, lambda e: 2.5 <= abs(e["z"]) < 3.0),
        "gt_3.0": summarize_events(evs6, best_h, lambda e: abs(e["z"]) >= 3.0),
    }

    return {
        "k6_by_horizon": by_horizon_k6,
        "k3_by_horizon": by_horizon_k3,
        "best_h_k6": best_h,
        "k6_by_pair": by_pair,
        "k6_by_year": by_year,
        "k6_mechanism": btc_vs_alt,
        "k6_z_monotonicity": z_profile,
    }


# ---------------------------------------------------------------------------
# 3. R1-RTI Gepooltes Block-Bootstrap VR + Beta-neutrales Residuen-VR
# ---------------------------------------------------------------------------

def pooled_vr_bootstrap(log_series_list: List[np.ndarray], q: int, mean_block: int, n_boot: int = 1000) -> Dict[str, Any]:
    """
    Berechnet gleichgewichtetes gepooltes VR ueber die 4 Ratios +
    Stationary Block-Bootstrap auf den synchronisierten End-Renditen.
    """
    vrs = [lo_mackinlay_vr_het(s, q)["vr"] for s in log_series_list]
    mean_vr = sum(vrs) / len(vrs)

    # Synchronisierte 1-Bar-Renditen (auf laengste gemeinsame Laenge tail-aligned fuer synchrone Bloecke)
    r_lists = [np.diff(s) for s in log_series_list]
    min_len = min(len(r) for r in r_lists)
    # Wir nutzen alle Laengen via gepooltem Block-Resampling der kuerzeren bzw. synchron auf gemeinsames Ende
    mat = np.column_stack([r[-min_len:] for r in r_lists])
    rng = random.Random(42)
    p_stop = 1.0 / max(1, mean_block)
    boot_vrs = []
    for _ in range(n_boot):
        idxs = []
        idx = rng.randrange(min_len)
        for _step in range(min_len):
            idxs.append(idx)
            idx = rng.randrange(min_len) if rng.random() < p_stop else (idx + 1) % min_len
        b_mat = mat[idxs]
        # VR auf zentrierter Block-Stichprobe (unter H0: Random Walk -> Mittel VR ~ 1)
        b_vrs = []
        for col in range(b_mat.shape[1]):
            r1 = b_mat[:, col]
            lp = np.concatenate(([0.0], np.cumsum(r1)))
            b_vrs.append(lo_mackinlay_vr_het(lp, q)["vr"])
        boot_vrs.append(sum(b_vrs) / len(b_vrs))

    sd_b = float(np.std(boot_vrs, ddof=1))
    z_pool = (mean_vr - 1.0) / sd_b if sd_b > 1e-12 else 0.0
    return {
        "vrs": [round(v, 4) for v in vrs],
        "pooled_vr": round(mean_vr, 4),
        "boot_se": round(sd_b, 4),
        "z_pooled_boot": round(z_pool, 2),
    }


def run_r1_residual_diagnosis(c0: int, c1: int) -> Dict[str, Any]:
    alts = ["ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
    out: Dict[str, Any] = {}
    for tf, qs, blk, win_beta in [("4h", [6, 18], 30, 540), ("1d", [5, 20], 5, 90)]:
        bmap = load_universe("CRYPTO", ["BTCUSDT"] + alts, tf, max_ts=c1)
        btc = bmap["BTCUSDT"]
        btc_map = {int(t): float(c) for t, c in zip(btc["t"].tolist(), btc["c"].tolist()) if c0 <= int(t) <= c1}

        raw_logs: Dict[str, np.ndarray] = {}
        resid_logs: Dict[str, np.ndarray] = {}
        resid_individual: Dict[str, Any] = {}

        for alt in alts:
            ab = bmap[alt]
            ts_list, a_c, b_c = [], [], []
            for t_i, c_i in zip(ab["t"].tolist(), ab["c"].tolist()):
                ti = int(t_i)
                if c0 <= ti <= c1 and ti in btc_map and btc_map[ti] > 0 and c_i > 0:
                    ts_list.append(ti)
                    a_c.append(float(c_i))
                    b_c.append(btc_map[ti])
            ac = np.array(a_c, dtype=np.float64)
            bc = np.array(b_c, dtype=np.float64)
            raw_logs[alt] = np.log(ac / bc)

            # Kausales rollierendes Beta (90d) -> Residuum eps_t = r_ALT,t - beta_{t-1} * r_BTC,t
            ra = np.diff(np.log(ac))
            rb = np.diff(np.log(bc))
            eps = []
            for i in range(win_beta, len(ra)):
                rw = ra[i - win_beta: i]
                bw = rb[i - win_beta: i]
                vb = float(np.var(bw))
                beta = float(np.mean((rw - np.mean(rw)) * (bw - np.mean(bw)))) / vb if vb > 1e-14 else 1.0
                beta = max(0.0, min(3.0, beta))
                eps.append(ra[i] - beta * rb[i])
            res_lp = np.concatenate(([0.0], np.cumsum(np.array(eps, dtype=np.float64))))
            resid_logs[alt] = res_lp
            resid_individual[alt] = {f"q{q}": lo_mackinlay_vr_het(res_lp, q) for q in qs}

        tf_out: Dict[str, Any] = {"resid_individual": resid_individual}
        for q in qs:
            tf_out[f"raw_pooled_q{q}"] = pooled_vr_bootstrap(list(raw_logs.values()), q, blk, n_boot=600)
            tf_out[f"raw_noXRP_q{q}"] = pooled_vr_bootstrap([v for k, v in raw_logs.items() if k != "XRPUSDT"], q, blk, n_boot=600)
            tf_out[f"raw_noSOL_q{q}"] = pooled_vr_bootstrap([v for k, v in raw_logs.items() if k != "SOLUSDT"], q, blk, n_boot=600)
            tf_out[f"resid_pooled_q{q}"] = pooled_vr_bootstrap(list(resid_logs.values()), q, blk, n_boot=600)
        out[tf] = tf_out
    return out


def main() -> None:
    t0 = time.time()
    print("=== 1. R2 FALSIFICATION CHECKS (IS 2007-03 .. 2018-12) ===", flush=True)
    g0, g1 = ts_utc(2007, 3, 1), ts_utc(2018, 12, 31, 23, 59, 59)
    etf_map = load_audit_1d(["SPY", "TLT"])
    r2_fals = run_r2_falsification(etf_map, g0, g1)

    c0, c1 = CRYPTO_SPLITS["IS"]
    print("=== 2. C-K1 EVENT STUDY (1h ALT/BTC, IS 2018-01 .. 2021-06) ===", flush=True)
    ck1_res = run_ck1_event_study(c0, c1)

    print("=== 3. R1 POOLED & RESIDUAL VR DIAGNOSIS (4h & 1d, IS 2018-01 .. 2021-06) ===", flush=True)
    r1_res = run_r1_residual_diagnosis(c0, c1)

    out = {"runtime_sec": round(time.time() - t0, 1), "R2_falsification": r2_fals, "CK1_event_study": ck1_res, "R1_residual_vr": r1_res}
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")

    print("\n=== PHASE 3B IS RESULTS SUMMARY ===")
    print("R2 SPY 2008-01-02:", r2_fals["spy_2008_01_02"])
    print(f"R2 Offset Placebo (16d lookback): k=5 beta={r2_fals['k5_beta_16d']} vs non-EOM p90={r2_fals['non_eom_p90_beta_16d']} -> PASS={r2_fals['passes_offset_placebo']}")
    print("R2 MTD Leg Decomposition:", r2_fals["mtd_leg_decomposition"])
    print("\nC-K1 Event Study (k=6h):", ck1_res["k6_by_horizon"])
    print(f"C-K1 best_h={ck1_res['best_h_k6']} by_pair={ck1_res['k6_by_pair']}")
    print(f"C-K1 by_year={ck1_res['k6_by_year']} | mechanism={ck1_res['k6_mechanism']}")
    print(f"C-K1 z_monotonicity={ck1_res['k6_z_monotonicity']}")
    print("\nR1 Pooled & Residual VR:")
    for tf, d in r1_res.items():
        for k, v in d.items():
            if k != "resid_individual":
                print(f"  {tf} {k}: {v}")
        print(f"  {tf} resid_individual:", d["resid_individual"])


if __name__ == "__main__":
    main()
