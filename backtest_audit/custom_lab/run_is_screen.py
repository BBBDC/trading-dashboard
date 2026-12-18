#!/usr/bin/env python3
"""
run_is_screen.py
================
Stufe 1: Reines In-Sample (IS) Screening aller 6 orthogonalen Richtungen
(3 Kurz-TF x Crypto/US + 3 Groß-TF x Crypto/US) inkl. Ablationen & 2x-Kosten.
Validation und Holdout werden in diesem Skript NICHT angeruehrt!
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import (
    CRYPTO_5,
    CRYPTO_SPLITS,
    US_ALL_46,
    US_EQUITIES_39,
    US_SPLITS,
    load_universe,
)
from backtest_audit.custom_lab.engine import apply_bh_fdr, compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.strategies import (
    make_cex_signal_fn,
    make_ffx_signal_fn,
    make_orax_signal_fn,
    make_reg_signal_fn,
    make_tpq_signal_fn,
    run_xsm_portfolio,
)

OUT_FILE = Path(__file__).resolve().parent.parent.parent / "knowledge_base" / "audit_cache" / "custom_lab_is_screen.json"


def eval_signal_strategy(
    name: str,
    direction: str,
    bucket: str,
    asset_class: str,
    tf: str,
    bars_map: Dict[str, Any],
    builder_fn,
    start_ts: int,
    end_ts: int,
    base_cost_rt: float,
    min_stop_pct: float,
) -> Dict[str, Any]:
    trades_1x = []
    trades_2x = []
    for sym, bars in bars_map.items():
        cache: Dict[str, Any] = {}
        sig_fn, max_hold = builder_fn(sym, bars, cache)
        trades_1x.extend(simulate_symbol_signals(
            sym, bars, sig_fn, start_ts, end_ts,
            base_cost_rt=base_cost_rt, cost_mult=1.0,
            min_stop_pct=min_stop_pct, max_hold=max_hold,
        ))
        sig_fn2, _ = builder_fn(sym, bars, cache)
        trades_2x.extend(simulate_symbol_signals(
            sym, bars, sig_fn2, start_ts, end_ts,
            base_cost_rt=base_cost_rt, cost_mult=2.0,
            min_stop_pct=min_stop_pct, max_hold=max_hold,
        ))

    m1 = compute_full_metrics(trades_1x, n_boot=300)
    m2 = compute_full_metrics(trades_2x, n_boot=0)
    # Entferne daily_r fuer kompaktes JSON
    m1.pop("daily_r", None)
    return {
        "name": name,
        "direction": direction,
        "bucket": bucket,
        "asset_class": asset_class,
        "tf": tf,
        **m1,
        "exp_r_2x_cost": m2["exp_r"],
        "pf_2x_cost": m2["pf"],
        "gate1_is_pass": bool(
            m1["trades"] >= (100 if bucket == "SHORT_TF" else 50)
            and m1["gross_exp_r"] >= 0.15
            and m1["gross_pf"] >= 1.15
            and m1["exp_r"] > 0.0
            and m2["exp_r"] > 0.0
        ),
    }


def main() -> None:
    t0 = time.time()
    results: List[Dict[str, Any]] = []
    xsm_results: List[Dict[str, Any]] = []

    c_start, c_end = CRYPTO_SPLITS["IS"]
    u_start, u_end = US_SPLITS["IS"]

    # =======================================================================
    # TEIL 1: KURZ-TIMEFRAME IS SCREENING (15m, 30m, 1h)
    # =======================================================================
    print("=== LOADING & SCREENING KURZ-TF CRYPTO (IS 2018-01 .. 2021-06) ===")
    for tf in ["15m", "30m", "1h"]:
        print(f"  -> Crypto {tf} ...", flush=True)
        c_bars = load_universe("CRYPTO", CRYPTO_5, tf, max_ts=c_end)
        btc = c_bars.get("BTCUSDT")

        # Richtung A: ORAX (nur 15m/30m sinnvoll)
        if tf in ("15m", "30m"):
            results.append(eval_signal_strategy(
                f"ORAX_CRYPTO_{tf}_LS", "A_ORAX", "SHORT_TF", "CRYPTO", tf, c_bars,
                lambda sym, b, ca, _tf=tf, _btc=btc: make_orax_signal_fn(b, "CRYPTO", _tf, bench_bars=_btc, allow_short=True, use_resid_filter=False, precomputed=ca),
                c_start, c_end, 0.0020, 0.020,
            ))

        # Richtung B: FFX (Long+Short symmetrisch + Long-Only Check)
        ffx_caches: Dict[str, Dict[str, Any]] = {s: {} for s in c_bars}
        results.append(eval_signal_strategy(
            f"FFX_CRYPTO_{tf}_LS", "B_FFX", "SHORT_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _tf=tf, _fc=ffx_caches: make_ffx_signal_fn(b, "CRYPTO", _tf, shock_k=3, shock_thresh=2.2, vol_z_min=1.2, allow_long=True, allow_short=True, precomputed=_fc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))
        results.append(eval_signal_strategy(
            f"FFX_CRYPTO_{tf}_LONG", "B_FFX", "SHORT_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _tf=tf, _fc=ffx_caches: make_ffx_signal_fn(b, "CRYPTO", _tf, shock_k=3, shock_thresh=2.2, vol_z_min=1.2, allow_long=True, allow_short=False, precomputed=_fc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))

        # Richtung C: CEX + Donchian Ablation (30m & 1h)
        if tf in ("30m", "1h"):
            cex_caches: Dict[str, Dict[str, Any]] = {s: {} for s in c_bars}
            results.append(eval_signal_strategy(
                f"CEX_CRYPTO_{tf}_LS", "C_CEX", "SHORT_TF", "CRYPTO", tf, c_bars,
                lambda sym, b, ca, _tf=tf, _cc=cex_caches: make_cex_signal_fn(b, "CRYPTO", _tf, comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True, precomputed=_cc[sym]),
                c_start, c_end, 0.0020, 0.020,
            ))
            results.append(eval_signal_strategy(
                f"CEX_ABL_DONCH_CRYPTO_{tf}_LS", "C_CEX_ABL", "SHORT_TF", "CRYPTO", tf, c_bars,
                lambda sym, b, ca, _tf=tf, _cc=cex_caches: make_cex_signal_fn(b, "CRYPTO", _tf, allow_short=True, ablation_raw_donchian=True, precomputed=_cc[sym]),
                c_start, c_end, 0.0020, 0.020,
            ))

    print("=== LOADING & SCREENING KURZ-TF US (IS 2020-08 .. 2022-12) ===", flush=True)
    for tf in ["15m", "30m", "1h"]:
        print(f"  -> US {tf} ...", flush=True)
        u_bars = load_universe("US", US_ALL_46, tf, max_ts=u_end)
        spy = u_bars.get("SPY")
        u_eq = {k: v for k, v in u_bars.items() if k in US_EQUITIES_39}

        # Richtung A: ORAX (nur 15m/30m auf Equities mit SPY-Residual)
        if tf in ("15m", "30m"):
            orax_caches: Dict[str, Dict[str, Any]] = {s: {} for s in u_eq}
            results.append(eval_signal_strategy(
                f"ORAX_US_{tf}_LS", "A_ORAX", "SHORT_TF", "US", tf, u_eq,
                lambda sym, b, ca, _tf=tf, _spy=spy, _oc=orax_caches: make_orax_signal_fn(b, "US", _tf, bench_bars=_spy, rvol_min=1.20, er_min=0.50, allow_short=True, precomputed=_oc[sym]),
                u_start, u_end, 0.0010, 0.010,
            ))
            results.append(eval_signal_strategy(
                f"ORAX_US_{tf}_LONG", "A_ORAX", "SHORT_TF", "US", tf, u_eq,
                lambda sym, b, ca, _tf=tf, _spy=spy, _oc=orax_caches: make_orax_signal_fn(b, "US", _tf, bench_bars=_spy, rvol_min=1.20, er_min=0.50, allow_short=False, precomputed=_oc[sym]),
                u_start, u_end, 0.0010, 0.010,
            ))

        # Richtung B: FFX
        results.append(eval_signal_strategy(
            f"FFX_US_{tf}_LS", "B_FFX", "SHORT_TF", "US", tf, u_bars,
            lambda sym, b, ca, _tf=tf: make_ffx_signal_fn(b, "US", _tf, shock_k=3, shock_thresh=2.2, vol_z_min=1.2, dd_guard=-0.12, allow_long=True, allow_short=True, precomputed=ca),
            u_start, u_end, 0.0010, 0.010,
        ))

        # Richtung C: CEX + Ablation (30m, 1h)
        if tf in ("30m", "1h"):
            u_cex_caches: Dict[str, Dict[str, Any]] = {s: {} for s in u_bars}
            results.append(eval_signal_strategy(
                f"CEX_US_{tf}_LS", "C_CEX", "SHORT_TF", "US", tf, u_bars,
                lambda sym, b, ca, _tf=tf, _uc=u_cex_caches: make_cex_signal_fn(b, "US", _tf, comp_rank_max=0.35, rvol_min=1.25, er_min=0.45, allow_short=True, precomputed=_uc[sym]),
                u_start, u_end, 0.0010, 0.010,
            ))
            results.append(eval_signal_strategy(
                f"CEX_ABL_DONCH_US_{tf}_LS", "C_CEX_ABL", "SHORT_TF", "US", tf, u_bars,
                lambda sym, b, ca, _tf=tf, _uc=u_cex_caches: make_cex_signal_fn(b, "US", _tf, allow_short=True, ablation_raw_donchian=True, precomputed=_uc[sym]),
                u_start, u_end, 0.0010, 0.010,
            ))

    # =======================================================================
    # TEIL 2: GROSS-TIMEFRAME IS SCREENING (4h, 8h, 1d Crypto / 1d US)
    # =======================================================================
    print("=== LOADING & SCREENING GROSS-TF CRYPTO (IS 2018-01 .. 2021-06) ===", flush=True)
    for tf in ["4h", "8h", "1d"]:
        print(f"  -> Crypto {tf} ...", flush=True)
        c_bars = load_universe("CRYPTO", CRYPTO_5, tf, max_ts=c_end)
        tpq_caches: Dict[str, Dict[str, Any]] = {s: {} for s in c_bars}
        reg_caches: Dict[str, Dict[str, Any]] = {s: {} for s in c_bars}
        # Richtung 1: TPQ (Long-Only & Long+Short getrennt)
        results.append(eval_signal_strategy(
            f"TPQ_CRYPTO_{tf}_LONG", "1_TPQ", "LARGE_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _tf=tf, _tc=tpq_caches: make_tpq_signal_fn(b, _tf, tpq_thresh=0.25, er_min=0.22, allow_short=False, precomputed=_tc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))
        results.append(eval_signal_strategy(
            f"TPQ_CRYPTO_{tf}_LS", "1_TPQ", "LARGE_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _tf=tf, _tc=tpq_caches: make_tpq_signal_fn(b, _tf, tpq_thresh=0.25, er_min=0.22, allow_short=True, precomputed=_tc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))

        # Richtung 3: REG Dual-Engine + Ablationen
        results.append(eval_signal_strategy(
            f"REG_CRYPTO_{tf}_DUAL", "3_REG", "LARGE_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _rc=reg_caches: make_reg_signal_fn(b, allow_short=True, mode="DUAL", precomputed=_rc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))
        results.append(eval_signal_strategy(
            f"REG_CRYPTO_{tf}_TREND_ABL", "3_REG_ABL", "LARGE_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _rc=reg_caches: make_reg_signal_fn(b, allow_short=True, mode="TREND_ONLY", precomputed=_rc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))
        results.append(eval_signal_strategy(
            f"REG_CRYPTO_{tf}_RANGE_ABL", "3_REG_ABL", "LARGE_TF", "CRYPTO", tf, c_bars,
            lambda sym, b, ca, _rc=reg_caches: make_reg_signal_fn(b, allow_short=True, mode="RANGE_ONLY", precomputed=_rc[sym]),
            c_start, c_end, 0.0020, 0.020,
        ))

        # Richtung 2: XSM Rotation (8h und 1d)
        if tf in ("8h", "1d"):
            reb = 5 if tf == "1d" else 15
            lb = 40 if tf == "1d" else 120
            sk = 3 if tf == "1d" else 9
            xm1 = run_xsm_portfolio(c_bars, "BTCUSDT", c_start, c_end, 0.0020, 1.0, lookback=lb, skip_bars=sk, rebal_every=reb, top_k=2, invert_ranking=False)
            xm2 = run_xsm_portfolio(c_bars, "BTCUSDT", c_start, c_end, 0.0020, 2.0, lookback=lb, skip_bars=sk, rebal_every=reb, top_k=2, invert_ranking=False)
            xminv = run_xsm_portfolio(c_bars, "BTCUSDT", c_start, c_end, 0.0020, 1.0, lookback=lb, skip_bars=sk, rebal_every=reb, top_k=2, invert_ranking=True)
            xsm_results.append({"name": f"XSM_CRYPTO_{tf}", "tf": tf, "asset_class": "CRYPTO", "cost_1x": xm1, "cost_2x": xm2, "inverted": xminv})

    print("=== LOADING & SCREENING GROSS-TF US (IS 2020-08 .. 2022-12) ===", flush=True)
    u_1d = load_universe("US", US_ALL_46, "1d", max_ts=u_end)
    u_tpq_caches: Dict[str, Dict[str, Any]] = {s: {} for s in u_1d}
    u_reg_caches: Dict[str, Dict[str, Any]] = {s: {} for s in u_1d}
    results.append(eval_signal_strategy(
        "TPQ_US_1d_LONG", "1_TPQ", "LARGE_TF", "US", "1d", u_1d,
        lambda sym, b, ca, _tc=u_tpq_caches: make_tpq_signal_fn(b, "1d", tpq_thresh=0.25, er_min=0.22, allow_short=False, precomputed=_tc[sym]),
        u_start, u_end, 0.0010, 0.010,
    ))
    results.append(eval_signal_strategy(
        "TPQ_US_1d_LS", "1_TPQ", "LARGE_TF", "US", "1d", u_1d,
        lambda sym, b, ca, _tc=u_tpq_caches: make_tpq_signal_fn(b, "1d", tpq_thresh=0.25, er_min=0.22, allow_short=True, precomputed=_tc[sym]),
        u_start, u_end, 0.0010, 0.010,
    ))
    results.append(eval_signal_strategy(
        "REG_US_1d_DUAL", "3_REG", "LARGE_TF", "US", "1d", u_1d,
        lambda sym, b, ca, _rc=u_reg_caches: make_reg_signal_fn(b, allow_short=True, mode="DUAL", precomputed=_rc[sym]),
        u_start, u_end, 0.0010, 0.010,
    ))
    results.append(eval_signal_strategy(
        "REG_US_1d_TREND_ABL", "3_REG_ABL", "LARGE_TF", "US", "1d", u_1d,
        lambda sym, b, ca, _rc=u_reg_caches: make_reg_signal_fn(b, allow_short=True, mode="TREND_ONLY", precomputed=_rc[sym]),
        u_start, u_end, 0.0010, 0.010,
    ))
    results.append(eval_signal_strategy(
        "REG_US_1d_RANGE_ABL", "3_REG_ABL", "LARGE_TF", "US", "1d", u_1d,
        lambda sym, b, ca, _rc=u_reg_caches: make_reg_signal_fn(b, allow_short=True, mode="RANGE_ONLY", precomputed=_rc[sym]),
        u_start, u_end, 0.0010, 0.010,
    ))

    # XSM auf US_ALL_46 1d
    u_xm1 = run_xsm_portfolio(u_1d, "SPY", u_start, u_end, 0.0010, 1.0, lookback=60, skip_bars=5, rebal_every=5, top_k=6, invert_ranking=False)
    u_xm2 = run_xsm_portfolio(u_1d, "SPY", u_start, u_end, 0.0010, 2.0, lookback=60, skip_bars=5, rebal_every=5, top_k=6, invert_ranking=False)
    u_xminv = run_xsm_portfolio(u_1d, "SPY", u_start, u_end, 0.0010, 1.0, lookback=60, skip_bars=5, rebal_every=5, top_k=6, invert_ranking=True)
    xsm_results.append({"name": "XSM_US_1d", "tf": "1d", "asset_class": "US", "cost_1x": u_xm1, "cost_2x": u_xm2, "inverted": u_xminv})

    apply_bh_fdr(results, p_key="p_val", out_key="q_fdr")

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps({
        "runtime_sec": round(time.time() - t0, 1),
        "signal_strategies": results,
        "xsm_portfolio_strategies": xsm_results,
    }, indent=2), encoding="utf-8")

    print(f"\n=== IS SCREENING FERTIG in {time.time()-t0:.1f}s ({len(results)} Signal-Tests + {len(xsm_results)} XSM-Tests) ===")
    for r in sorted(results, key=lambda x: (x["bucket"], x["asset_class"], -x["exp_r"])):
        print(
            f"{r['bucket']:8s} | {r['asset_class']:6s} | {r['name']:30s} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
            f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}, Trim={r['trimmed_exp_r_95']:+6.3f}) "
            f"t_cl={r['t_clustered']:+5.2f} q={r['q_fdr']:.3f} | G1={r['gate1_is_pass']}"
        )
    print("\n=== XSM PORTFOLIO RESULTS (IS) ===")
    for x in xsm_results:
        c1 = x["cost_1x"]
        c2 = x["cost_2x"]
        inv = x["inverted"]
        print(
            f"{x['name']:15s} | SR={c1['sharpe']:+.3f} (2x={c2['sharpe']:+.3f}) CAGR={c1['cagr_pct']:+.1f}% DD={c1['max_dd_pct']:.1f}% | "
            f"B&H SR={c1['bh_sharpe']:+.3f} CAGR={c1['bh_cagr_pct']:+.1f}% DD={c1['bh_max_dd_pct']:.1f}% | "
            f"Jensen_t={c1['jensen_t']:+.2f} Inv_SR={inv['sharpe']:+.3f}"
        )


if __name__ == "__main__":
    main()
