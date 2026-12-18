#!/usr/bin/env python3
"""
run_phase2_val.py
=================
Phase 2: Einmalige Validation (Val) fuer die beiden Phase-1-Gewinner:
  1) CEX_CRYPTO_1h_LS (+ 2h nur als Sensitivitaet): Val 2021-07-01 .. 2022-12-31
  2) G2_US_1d_ETF: Val-1 (2019-01-01 .. 2022-12-31) & Val-2 (2023-01-01 .. 2024-06-30)
Holdout-Daten (> 2022-12-31 Crypto bzw. > 2024-06-30 US) werden NICHT geladen!
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import CRYPTO_5, CRYPTO_SPLITS, load_universe, ts_utc
from backtest_audit.custom_lab.engine import compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.run_crypto_is_audit import aggregate_from_15m, make_strat01_4h_fn, portfolio_level_vs_bh, run_beta_matched_placebo
from backtest_audit.custom_lab.run_phase1_is_checks import active_trade_overlap, run_g2_or_lei, run_g2_regime_placebo
from backtest_audit.custom_lab.run_us_is_pivots import load_audit_1d
from backtest_audit.custom_lab.strategies import make_cex_signal_fn

AUDIT_CACHE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_phase2_val.json"


def main() -> None:
    t0 = time.time()

    # =======================================================================
    # 1. CRYPTO VAL: CEX_1h_LS (2021-07-01 .. 2022-12-31, Holdout gesperrt!)
    # =======================================================================
    c_is_0, c_is_1 = CRYPTO_SPLITS["IS"]
    c_val_0, c_val_1 = CRYPTO_SPLITS["VAL"]

    c_1h = load_universe("CRYPTO", CRYPTO_5, "1h", max_ts=c_val_1)
    c_4h = load_universe("CRYPTO", CRYPTO_5, "4h", max_ts=c_val_1)
    c_1d = load_universe("CRYPTO", CRYPTO_5, "1d", max_ts=c_val_1)
    c_15m = load_universe("CRYPTO", CRYPTO_5, "15m", max_ts=c_val_1)
    c_2h = {s: aggregate_from_15m(b, 8) for s, b in c_15m.items()}

    def run_cex(bmap, tf_label, s_ts, e_ts, cost_mult=1.0):
        trs = []
        for s, b in bmap.items():
            fn, mh = make_cex_signal_fn(b, "CRYPTO", "1h", comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True)
            if tf_label == "2h":
                mh = 7 * 12
            trs.extend(simulate_symbol_signals(s, b, fn, s_ts, e_ts, 0.0020, cost_mult, 0.020, mh))
        return trs

    print("=== RUNNING CEX_CRYPTO_1h VAL (2021-07 .. 2022-12) ===", flush=True)
    cex_val_1x = run_cex(c_1h, "1h", c_val_0, c_val_1, 1.0)
    cex_val_2x = run_cex(c_1h, "1h", c_val_0, c_val_1, 2.0)
    cex_isval_1x = run_cex(c_1h, "1h", c_is_0, c_val_1, 1.0)
    cex_isval_2x = run_cex(c_1h, "1h", c_is_0, c_val_1, 2.0)

    # 2h Sensitivitaet nur informativ
    cex_2h_val = run_cex(c_2h, "2h", c_val_0, c_val_1, 1.0)

    # STRAT_01 in Val fuer Ueberlappung
    s01_val = []
    for s, b in c_4h.items():
        fn, mh = make_strat01_4h_fn(b)
        s01_val.extend(simulate_symbol_signals(s, b, fn, c_val_0, c_val_1, 0.0020, 1.0, 0.020, mh))

    m_cex_val = compute_full_metrics(cex_val_1x, n_boot=1000); m_cex_val.pop("daily_r", None)
    m_cex_val_2x = compute_full_metrics(cex_val_2x, n_boot=0); m_cex_val_2x.pop("daily_r", None)
    m_cex_isval = compute_full_metrics(cex_isval_1x, n_boot=1000); m_cex_isval.pop("daily_r", None)
    m_cex_isval_2x = compute_full_metrics(cex_isval_2x, n_boot=0); m_cex_isval_2x.pop("daily_r", None)
    m_cex_2h_val = compute_full_metrics(cex_2h_val, n_boot=0); m_cex_2h_val.pop("daily_r", None)

    ov_val = active_trade_overlap(cex_val_1x, s01_val)
    port_cex_val = portfolio_level_vs_bh(cex_val_1x, c_1d, c_val_0, c_val_1)
    port_cex_val.pop("daily_pnl_series", None)
    plac_cex_val = run_beta_matched_placebo(cex_val_1x, c_1h, 3.0, 2.5, 7 * 24, 0.0020, 0.020, n_seeds=1000)

    # =======================================================================
    # 2. US GROSS-TF VAL: G2_US_1d_ETF (Val-1: 2019-2022, Val-2: 2023-2024H1)
    # =======================================================================
    print("=== RUNNING G2_US_1d_ETF VAL-1 (2019-2022) & VAL-2 (2023-2024H1) ===", flush=True)
    g_is_0, g_is_1 = ts_utc(2007, 3, 1), ts_utc(2018, 12, 31, 23, 59, 59)
    g_v1_0, g_v1_1 = ts_utc(2019, 1, 1), ts_utc(2022, 12, 31, 23, 59, 59)
    g_v2_0, g_v2_1 = ts_utc(2023, 1, 1), ts_utc(2024, 6, 30, 23, 59, 59)

    etf_6 = load_audit_1d(["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU"])
    # Kappe alle Bars > g_v2_1 technisch, damit Holdout >= 2024-07 nicht geladen/gesehen wird
    for s in etf_6:
        mask = etf_6[s]["t"] <= g_v2_1
        for k in etf_6[s]:
            etf_6[s][k] = etf_6[s][k][mask]

    trs_g2_v1, m_g2_v1 = run_g2_or_lei(etf_6, g_v1_0, g_v1_1, cost_mult=1.0)
    _, m_g2_v1_2x = run_g2_or_lei(etf_6, g_v1_0, g_v1_1, cost_mult=2.0)
    trs_g2_v2, m_g2_v2 = run_g2_or_lei(etf_6, g_v2_0, g_v2_1, cost_mult=1.0)
    _, m_g2_v2_2x = run_g2_or_lei(etf_6, g_v2_0, g_v2_1, cost_mult=2.0)
    trs_g2_val_all, m_g2_val_all = run_g2_or_lei(etf_6, g_v1_0, g_v2_1, cost_mult=1.0)
    _, m_g2_val_all_2x = run_g2_or_lei(etf_6, g_v1_0, g_v2_1, cost_mult=2.0)
    trs_g2_isval, m_g2_isval = run_g2_or_lei(etf_6, g_is_0, g_v2_1, cost_mult=1.0)
    _, m_g2_isval_2x = run_g2_or_lei(etf_6, g_is_0, g_v2_1, cost_mult=2.0)

    plac_g2_val = run_g2_regime_placebo(trs_g2_val_all, etf_6, g_v1_0, g_v2_1, n_seeds=1000)

    out = {
        "runtime_sec": round(time.time() - t0, 1),
        "CEX_CRYPTO_1h": {
            "val_1x": m_cex_val, "val_2x": m_cex_val_2x,
            "is_plus_val_1x": m_cex_isval, "is_plus_val_2x": m_cex_isval_2x,
            "val_2h_sensitivity": m_cex_2h_val,
            "val_overlap_STRAT01": ov_val,
            "val_portfolio_vs_bh": port_cex_val,
            "val_placebo": plac_cex_val,
        },
        "G2_US_1d_ETF": {
            "val1_2019_2022_1x": m_g2_v1, "val1_2x_exp_r": m_g2_v1_2x["exp_r"],
            "val2_2023_2024H1_1x": m_g2_v2, "val2_2x_exp_r": m_g2_v2_2x["exp_r"],
            "val_all_1x": m_g2_val_all, "val_all_2x_exp_r": m_g2_val_all_2x["exp_r"],
            "is_plus_val_1x": m_g2_isval, "is_plus_val_2x_exp_r": m_g2_isval_2x["exp_r"],
            "val_placebo": plac_g2_val,
        },
    }
    OUT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")

    print("\n=== PHASE 2 VALIDATION SUMMARY ===")
    print(f"CEX_1h VAL (21H2-22): tr={m_cex_val['trades']} WR={m_cex_val['wr']}% PF={m_cex_val['pf']} E[R]={m_cex_val['exp_r']:+.4f} (2x={m_cex_val_2x['exp_r']:+.4f}) Trim={m_cex_val['trimmed_exp_r_95']:+.4f} t_cl={m_cex_val['t_clustered']:+.2f} boot_p={m_cex_val['boot_p']}")
    print(f"  CEX VAL L: {m_cex_val['long_stats']} | S: {m_cex_val['short_stats']}")
    print(f"  CEX VAL Placebo p95={plac_cex_val['p95_exp_r']:+.4f} (mean={plac_cex_val['mean_exp_r']:+.4f}) | Overlap S01={ov_val}")
    print(f"  CEX VAL Port: {port_cex_val}")
    print(f"  CEX IS+VAL: tr={m_cex_isval['trades']} PF={m_cex_isval['pf']} E[R]={m_cex_isval['exp_r']:+.4f} (2x={m_cex_isval_2x['exp_r']:+.4f}) t_cl={m_cex_isval['t_clustered']:+.2f} boot_p={m_cex_isval['boot_p']}")
    print(f"  CEX 2h VAL sens: tr={m_cex_2h_val['trades']} PF={m_cex_2h_val['pf']} E[R]={m_cex_2h_val['exp_r']:+.4f} t_cl={m_cex_2h_val['t_clustered']:+.2f}")
    print("---")
    print(f"G2 VAL-1 (19-22):  tr={m_g2_v1['trades']} WR={m_g2_v1['wr']}% PF={m_g2_v1['pf']} E[R]={m_g2_v1['exp_r']:+.4f} (2x={m_g2_v1_2x['exp_r']:+.4f}) Trim={m_g2_v1['trimmed_exp_r_95']:+.4f} CVaR5={m_g2_v1['cvar_5_r']:+.2f} t_cl={m_g2_v1['t_clustered']:+.2f}")
    print(f"G2 VAL-2 (23-24H1):tr={m_g2_v2['trades']} WR={m_g2_v2['wr']}% PF={m_g2_v2['pf']} E[R]={m_g2_v2['exp_r']:+.4f} (2x={m_g2_v2_2x['exp_r']:+.4f}) Trim={m_g2_v2['trimmed_exp_r_95']:+.4f} CVaR5={m_g2_v2['cvar_5_r']:+.2f} t_cl={m_g2_v2['t_clustered']:+.2f}")
    print(f"G2 VAL ALL:        tr={m_g2_val_all['trades']} PF={m_g2_val_all['pf']} E[R]={m_g2_val_all['exp_r']:+.4f} (plac_p95={plac_g2_val['p95_exp_r']:+.4f})")
    print(f"G2 IS+VAL (07-24H1): tr={m_g2_isval['trades']} PF={m_g2_isval['pf']} E[R]={m_g2_isval['exp_r']:+.4f} (2x={m_g2_isval_2x['exp_r']:+.4f}) Trim={m_g2_isval['trimmed_exp_r_95']:+.4f} CVaR5={m_g2_isval['cvar_5_r']:+.2f} t_cl={m_g2_isval['t_clustered']:+.2f} boot_p={m_g2_isval['boot_p']}")


if __name__ == "__main__":
    main()
