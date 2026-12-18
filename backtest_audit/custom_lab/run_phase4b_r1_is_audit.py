#!/usr/bin/env python3
"""
run_phase4b_r1_is_audit.py
===========================
Tiefe IS-Pruefung fuer R1_RESID (4h & 1d, Crypto IS 2018-01 .. 2021-06) vor Val:
  - Long vs Short getrennt (Alt-Outperformance vs BTC-Outperformance)
  - Jahres- und Asset-Breakdown, Leave-One-Year-Out
  - +1 Bar Verzoegerung (Entry Open[i+2])
  - Fairer 500-Seed Placebo auf denselben Residuen-Spreads (unbedingte Long-Quote, identischer Exit)
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import CRYPTO_5, CRYPTO_SPLITS, load_universe
from backtest_audit.custom_lab.engine import compute_full_metrics
from backtest_audit.custom_lab.indicators import kaufman_er_np
from backtest_audit.custom_lab.run_phase4_r2_val_and_r1_is import simulate_r1_resid

AUDIT_CACHE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase4b_r1_is_audit.json"


def simulate_r1_delay_and_placebo(tf: str, start_ts: int, end_ts: int, rti_thresh: float = 0.50) -> Dict[str, Any]:
    alts = ["ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
    bpd = 1 if tf == "1d" else 6
    L = 20 * bpd
    win_beta = 90 * bpd
    max_hold = 60 * bpd
    base_cost_rt = 0.0040
    carry_per_bar = 0.10 / (365.0 * bpd)

    bmap = load_universe("CRYPTO", ["BTCUSDT"] + alts, tf, max_ts=end_ts)
    btc = bmap["BTCUSDT"]
    btc_idx = {int(t): i for i, t in enumerate(btc["t"].tolist())}
    bo, bc = btc["o"], btc["c"]

    prep = {}
    for alt in alts:
        ab = bmap[alt]
        at, ao, ac = ab["t"], ab["o"], ab["c"]
        pairs = [(i, btc_idx.get(int(at[i]), -1), int(at[i])) for i in range(len(at))]
        pairs = [p for p in pairs if p[1] >= 0 and ao[p[0]] > 0 and ac[p[0]] > 0 and bo[p[1]] > 0 and bc[p[1]] > 0]
        m = len(pairs)
        ts_a = np.array([p[2] for p in pairs], dtype=np.int64)
        a_o = np.array([float(ao[p[0]]) for p in pairs])
        a_c = np.array([float(ac[p[0]]) for p in pairs])
        b_o = np.array([float(bo[p[1]]) for p in pairs])
        b_c = np.array([float(bc[p[1]]) for p in pairs])
        ra = np.zeros(m); rb = np.zeros(m)
        ra[1:] = a_c[1:] / a_c[:-1] - 1.0
        rb[1:] = b_c[1:] / b_c[:-1] - 1.0
        betas = np.ones(m)
        eps = np.zeros(m)
        p_res = np.ones(m)
        for i in range(win_beta, m):
            rw, bw = ra[i - win_beta: i], rb[i - win_beta: i]
            vb = float(np.var(bw))
            beta = max(0.3, min(2.5, float(np.mean((rw - np.mean(rw)) * (bw - np.mean(bw)))) / vb if vb > 1e-14 else 1.0))
            betas[i] = beta
            eps[i] = (ra[i] - beta * rb[i]) / (1.0 + beta)
            p_res[i] = p_res[i - 1] * max(0.2, 1.0 + eps[i])
        er_res = kaufman_er_np(p_res, L)
        rti = np.full(m, np.nan)
        vol_1d = np.full(m, np.nan)
        for i in range(win_beta + L, m):
            sd = float(np.std(eps[i - L + 1: i + 1], ddof=1))
            if sd > 1e-9 and math.isfinite(er_res[i]):
                rti[i] = (math.log(p_res[i] / p_res[i - L]) / (sd * math.sqrt(L))) * float(er_res[i])
                vol_1d[i] = sd * math.sqrt(bpd)
        cands = [i for i in range(win_beta + L + 5, m - 2) if start_ts <= int(ts_a[i + 1]) <= end_ts and math.isfinite(vol_1d[i])]
        prep[alt] = {"ts": ts_a, "ao": a_o, "ac": a_c, "bo": b_o, "bc": b_c, "betas": betas, "rti": rti, "vol_1d": vol_1d, "cands": cands}

    # +1 Bar Delay Simulation
    delay1_r: List[float] = []
    for alt, p in prep.items():
        m = len(p["ts"])
        pos = None
        pending = None
        for i in range(win_beta + L + 5, m - 2):
            if pos is not None:
                ra_b = (p["ac"][i] / p["ao"][i] - 1.0) if i == pos["ei"] else (p["ac"][i] / p["ac"][i - 1] - 1.0)
                rb_b = (p["bc"][i] / p["bo"][i] - 1.0) if i == pos["ei"] else (p["bc"][i] / p["bc"][i - 1] - 1.0)
                sp = pos["d"] * (ra_b - pos["beta"] * rb_b) / (1.0 + pos["beta"]) - carry_per_bar
                pos["cum"] += sp
                pos["pk"] = max(pos["pk"], pos["cum"])
                ex = None
                if pos["cum"] <= -pos["sl"]: ex = "SL"
                elif (pos["pk"] - pos["cum"]) >= pos["tr"]: ex = "TRAIL"
                elif math.isfinite(p["rti"][i]) and pos["d"] * float(p["rti"][i]) < 0.0: ex = "FLIP"
                elif (i - pos["ei"] + 1) >= max_hold: ex = "TIME"
                if ex is not None:
                    ra_o = p["ao"][i + 1] / p["ac"][i] - 1.0
                    rb_o = p["bo"][i + 1] / p["bc"][i] - 1.0
                    gross = pos["cum"] + pos["d"] * (ra_o - pos["beta"] * rb_o) / (1.0 + pos["beta"])
                    cost = 2.0 * base_cost_rt if ex == "SL" else base_cost_rt
                    delay1_r.append((gross - cost) / pos["sl"])
                    pos = None
                continue
            if pending is not None and i + 1 == pending["exec"]:
                pos = {**pending, "ei": i + 1, "cum": 0.0, "pk": 0.0}
                pending = None
            elif pending is None and start_ts <= int(p["ts"][i + 2]) <= end_ts and math.isfinite(p["rti"][i]) and abs(float(p["rti"][i])) >= rti_thresh:
                d = 1 if float(p["rti"][i]) > 0 else -1
                pending = {"exec": i + 2, "d": d, "beta": float(p["betas"][i]), "sl": max(3.0 * float(p["vol_1d"][i]), 0.04), "tr": max(4.0 * float(p["vol_1d"][i]), 0.05)}

    # Fair Placebo auf Residuen-Spreads (unbedingte Long-Quote, identischer Exit)
    real_res = simulate_r1_resid(tf, start_ts, end_ts, 1.0, rti_thresh)
    real_trs = real_res["trades"]
    long_prob = sum(1 for t in real_trs if t.direction == 1) / max(1, len(real_trs))
    counts = {}
    for t in real_trs:
        counts[t.symbol.replace("/BTC", "")] = counts.get(t.symbol.replace("/BTC", ""), 0) + 1

    def sim_plac(alt: str, si: int, d: int) -> float:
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
            cum += sp
            pk = max(pk, cum)
            if cum <= -sl: ex = "SL"; last_i = i; break
            if (pk - cum) >= tr: ex = "TRAIL"; last_i = i; break
            if math.isfinite(p["rti"][i]) and d * float(p["rti"][i]) < 0.0: ex = "FLIP"; last_i = i; break
        ra_o = p["ao"][last_i + 1] / p["ac"][last_i] - 1.0
        rb_o = p["bo"][last_i + 1] / p["bc"][last_i] - 1.0
        gross = cum + d * (ra_o - beta * rb_o) / (1.0 + beta)
        cost = 2.0 * base_cost_rt if ex == "SL" else base_cost_rt
        return (gross - cost) / sl

    rng = random.Random(42)
    plac_means = []
    for _ in range(400):
        rs = []
        for alt, cnt in counts.items():
            cands = prep[alt]["cands"]
            for _k in range(cnt):
                si = cands[rng.randrange(len(cands))]
                d = 1 if rng.random() < long_prob else -1
                rs.append(sim_plac(alt, si, d))
        plac_means.append(sum(rs) / len(rs))
    plac_means.sort()

    m_real = real_res["metrics"]
    return {
        "real": m_real,
        "delay1": {"trades": len(delay1_r), "exp_r": round(sum(delay1_r) / len(delay1_r), 4) if delay1_r else 0.0},
        "fair_placebo": {
            "seeds": len(plac_means),
            "long_prob": round(long_prob, 3),
            "mean_exp_r": round(sum(plac_means) / len(plac_means), 4),
            "p95_exp_r": round(plac_means[int(0.95 * (len(plac_means) - 1))], 4),
        },
    }


def main() -> None:
    t0 = time.time()
    c0, c1 = CRYPTO_SPLITS["IS"]
    out = {
        "R1_4h": simulate_r1_delay_and_placebo("4h", c0, c1),
        "R1_1d": simulate_r1_delay_and_placebo("1d", c0, c1),
        "runtime_sec": round(time.time() - t0, 1),
    }
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")
    for tf in ("R1_4h", "R1_1d"):
        d = out[tf]
        m = d["real"]
        print(f"=== {tf} ===")
        print(f"  Real: tr={m['trades']} E[R]={m['exp_r']:+.4f} PF={m['pf']} t_cl={m['t_clustered']:+.2f} LOYO_min={m['leave_one_year_out_min_exp_r']:+.4f} MaxYr={m['max_year_share_pct']}% MaxAsset={m['max_asset_share_pct']}%")
        print(f"  Long: {m['long_stats']} | Short: {m['short_stats']}")
        print(f"  Per Year: {m['per_year']}")
        print(f"  Per Asset: {m['per_asset']}")
        print(f"  Delay1: {d['delay1']} | Fair Placebo: {d['fair_placebo']}")


if __name__ == "__main__":
    main()
