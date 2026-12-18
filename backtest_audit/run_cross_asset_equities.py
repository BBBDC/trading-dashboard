#!/usr/bin/env python3
"""
backtest_audit/run_cross_asset_equities.py
==========================================
Quertest aller 10 Crypto-Holdout-Gewinner (STRAT_01, 16, 23, 32, 42, 43, 60, 61, 69, 74)
auf dem lokalen Aktien-/ETF-Universum (knowledge_base/backtest_cache/yahoo_*):
1. EQUITY_1D IS+Val (2008-03 .. 2021-12, 10 bp RT + 2x Kosten, BH-FDR)
2. EQUITY_1D Holdout (2022-01 .. 2026-11, 10 bp RT + 2x Kosten)
3. EQUITY_4H Recent-OOS (2024-06 .. 2026-11, 10 bp RT + 2x Kosten)
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, apply_bh_fdr
from backtest_audit.run_opus_batch2 import TS_2022_01, simulate_batch2_strategy
from backtest_audit.run_opus_batch3 import simulate_batch3_strategy
from backtest_audit.run_opus_batch4 import simulate_batch4_strategy
from backtest_audit.run_opus_batch5 import simulate_batch5_strategy
from backtest_audit.run_opus_holdout_and_iteration import TS_NOW, outlier_forensics, simulate_detailed_trades
from backtest_audit.run_opus_strategy_lab import TS_2008_03, TS_2021_END, compute_metrics

BACKTEST_CACHE = BASE_DIR / "knowledge_base" / "backtest_cache"
TS_2024_06 = int(datetime(2024, 6, 1, tzinfo=timezone.utc).timestamp())

EXCLUDE_SYMS = {"DJI", "GSPC", "IXIC", "VIX", "TNX", "DXY", "RUT"}


def load_yahoo_equities(tf: str, min_bars: int) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for p in sorted(BACKTEST_CACHE.glob(f"yahoo_*_{tf}.json")):
        sym = p.name.replace("yahoo_", "").replace(f"_{tf}.json", "")
        if sym in EXCLUDE_SYMS or sym.endswith("_F") or "-EUR" in sym or "-USD" in sym or "=X" in sym:
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
        if not bars or len(bars) < min_bars:
            continue
        nonzero_v = sum(1 for b in bars[-min(500, len(bars)):] if float(b.get("v", 0.0)) > 0)
        if nonzero_v < min(400, int(len(bars) * 0.8)):
            continue
        out[sym] = bars
    return out


def run_strategy(
    bars_map: Dict[str, List[Dict[str, Any]]],
    sid: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float,
) -> List[Dict[str, Any]]:
    if sid == "STRAT_01":
        return simulate_detailed_trades(bars_map, "STRAT_01", start_ts, end_ts, cost_rt, cost_mult)
    if sid == "STRAT_16":
        return simulate_batch2_strategy(bars_map, "STRAT_16", "LONG", start_ts, end_ts, cost_rt, cost_mult)[0]
    if sid in ("STRAT_23", "STRAT_32"):
        return simulate_batch3_strategy(bars_map, sid, "LONG", start_ts, end_ts, cost_rt, cost_mult)[0]
    if sid in ("STRAT_42", "STRAT_43"):
        return simulate_batch4_strategy(bars_map, bars_map, sid, "LONG", start_ts, end_ts, cost_rt, cost_mult)[0]
    return simulate_batch5_strategy(bars_map, sid, start_ts, end_ts, cost_rt, cost_mult)[0]


def main() -> None:
    eq_1d = load_yahoo_equities("1d", min_bars=2000)
    eq_4h = load_yahoo_equities("4h", min_bars=1000)
    print(f"Geladen: EQUITY_1D={len(eq_1d)} Aktien/ETFs, EQUITY_4H={len(eq_4h)} Aktien/ETFs")

    winners = [
        ("STRAT_01", "Regime-Donchian-20/10"),
        ("STRAT_16", "CMF > 0.10 Trend"),
        ("STRAT_23", "OBV-Breakout"),
        ("STRAT_32", "MFI-Trend"),
        ("STRAT_42", "BB-Narrow-Breakout + Vol"),
        ("STRAT_43", "Keltner-Breakout"),
        ("STRAT_60", "VWMA-Donchian"),
        ("STRAT_61", "ADL-Breakout"),
        ("STRAT_69", "Ultimate-Oscillator-Breakout"),
        ("STRAT_74", "BB-Narrow-Breakout + Vol (8h-Design)"),
    ]

    rows_1d_is: List[Dict[str, Any]] = []
    for sid, name in winners:
        d1 = run_strategy(eq_1d, sid, TS_2008_03, TS_2021_END, 0.0010, 1.0)
        d2 = run_strategy(eq_1d, sid, TS_2008_03, TS_2021_END, 0.0010, 2.0)
        m_is = compute_metrics([(t["day"], t["r"]) for t in d1], [(t["day"], t["r"]) for t in d2])

        h1 = run_strategy(eq_1d, sid, TS_2022_01, TS_NOW, 0.0010, 1.0)
        h2 = run_strategy(eq_1d, sid, TS_2022_01, TS_NOW, 0.0010, 2.0)
        m_ho = compute_metrics([(t["day"], t["r"]) for t in h1], [(t["day"], t["r"]) for t in h2])
        f_ho = outlier_forensics(h1) if h1 else {}

        q1 = run_strategy(eq_4h, sid, TS_2024_06, TS_NOW, 0.0010, 1.0)
        q2 = run_strategy(eq_4h, sid, TS_2024_06, TS_NOW, 0.0010, 2.0)
        m_4h = compute_metrics([(t["day"], t["r"]) for t in q1], [(t["day"], t["r"]) for t in q2])

        rows_1d_is.append({
            "id": sid,
            "name": name,
            **m_is,
            "holdout_1d": {**m_ho, "best_asset": f_ho.get("best_asset"), "best_asset_share_pct": f_ho.get("best_asset_share_pct")},
            "recent_4h": m_4h,
        })

    apply_bh_fdr(rows_1d_is)

    print("\n=== QUERTEST AUF AKTIEN / ETFs (EQUITY_1D IS+Val 2008-21, Holdout 2022-26, EQUITY_4H 2024-26) ===")
    for r in rows_1d_is:
        is_pass = bool(r["trades"] >= 100 and r["pf"] >= 1.25 and r["exp_r"] >= 0.12 and r["exp_r_2x_cost"] > 0.0 and r["t_clustered"] >= 2.5 and r["q_fdr"] < 0.05)
        ho = r["holdout_1d"]
        ho_pass = bool(is_pass and ho["trades"] >= 40 and ho["pf"] > 1.25 and ho["exp_r_2x_cost"] > 0.0 and ho["t_clustered"] >= 1.8)
        r["equity_1d_is_pass"] = is_pass
        r["equity_1d_holdout_pass"] = ho_pass
        h4 = r["recent_4h"]
        print(
            f"  {r['id']} | 1D-IS: tr={r['trades']:4d} PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} t_cl={r['t_clustered']:+5.2f} q={r['q_fdr']:.4f} ({'PASS' if is_pass else 'FAIL'}) "
            f"| 1D-HO: tr={ho['trades']:4d} PF={ho['pf']:5.3f} E[R]={ho['exp_r']:+6.3f} t_cl={ho['t_clustered']:+5.2f} ({'PASS' if ho_pass else 'FAIL'}) "
            f"| 4H-OOS: tr={h4['trades']:3d} PF={h4['pf']:5.3f} E[R]={h4['exp_r']:+6.3f} t_cl={h4['t_clustered']:+5.2f}"
        )

    out_p = AUDIT_CACHE_DIR / "cross_asset_equities_results.json"
    out_p.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "equity_1d_count": len(eq_1d),
                "equity_4h_count": len(eq_4h),
                "equity_1d_symbols": sorted(eq_1d.keys()),
                "results": rows_1d_is,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
