#!/usr/bin/env python3
"""
backtest_audit/test_wma233_macro_etfs.py
========================================
Prueft, ob BL_WMA233_Trend auf 1d ueber die 10 Makro-ETFs (audit_cache, 2008-2021 IS+Val,
10 bp RT) als diversifizierte Ergaenzung zu CRYPTO_8h einen belastbaren Edge liefert.
Holdout (2022-2026) bleibt gesperrt, bis IS+Val die Gates besteht!
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, ETF_UNIVERSE
from backtest_audit.monte_carlo_bootstrap import outlier_trim_stress, trade_order_monte_carlo
from backtest_audit.run_crypto_trend_holdout import simulate_with_details
from backtest_audit.run_wma233_8h_robustness import wma_cross_signals


def main() -> None:
    etf_bars = {s: json.loads((AUDIT_CACHE_DIR / f"{s}_1d.json").read_text(encoding="utf-8")) for s in ETF_UNIVERSE}
    t_is_s = int(datetime(2008, 3, 1, tzinfo=timezone.utc).timestamp())
    t_is_e = int(datetime(2021, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

    results: List[Dict[str, Any]] = []
    print("=== MAKRO-ETFS (10 ETFs, 1d, IS+Val 2008-2021, 10 bp RT) | BL_WMA233_Trend ===")

    for mode, long_only in (("Long&Short", False), ("LongOnly", True)):
        sigs = {}
        for s, bars in etf_bars.items():
            raw = wma_cross_signals(bars, 233)
            sigs[s] = [v if v == 1 else 0 for v in raw] if long_only else raw

        ev1, m1 = simulate_with_details(etf_bars, sigs, t_is_s, t_is_e, 0.0010)
        _, m2 = simulate_with_details(etf_bars, sigs, t_is_s, t_is_e, 0.0020)
        r_seq = [e[2] for e in ev1]
        mc = trade_order_monte_carlo(r_seq, n_sim=5000, seed=42)
        ot = outlier_trim_stress(r_seq, trim_pct=0.05)

        gate = bool(
            m1.get("trades", 0) >= 100
            and m1.get("pf", 0.0) >= 1.25
            and m1.get("exp_r", 0.0) >= 0.12
            and m2.get("exp_r", 0.0) > 0.0
            and m1.get("boot_p", 1.0) < 0.05
            and ot.get("trimmed_exp_r", 0.0) > 0.0
        )
        rec = {
            "mode": mode,
            "metrics_1x": m1,
            "metrics_2x_exp_r": m2.get("exp_r", 0.0),
            "mc_p95_dd": mc.get("mc_mdd_p95_r"),
            "no_top5_exp_r": ot.get("trimmed_exp_r"),
            "gate_pass": gate,
        }
        results.append(rec)
        print(
            f"  {mode:10s} | tr={m1.get('trades')} WR={m1.get('wr')}% PF={m1.get('pf')} "
            f"E[R]={m1.get('exp_r'):+.4f} (2x={m2.get('exp_r'):+.4f}) DD={m1.get('max_dd_r')}R "
            f"(MC_p95={mc.get('mc_mdd_p95_r')}R) t_cl={m1.get('t_clustered'):+.2f} "
            f"Boot_p={m1.get('boot_p')} NoTop5%={ot.get('trimmed_exp_r'):+.4f} | GATE={gate}"
        )

    out_p = AUDIT_CACHE_DIR / "wma233_macro_etfs_is_val.json"
    out_p.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
