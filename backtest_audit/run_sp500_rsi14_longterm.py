#!/usr/bin/env python3
"""
backtest_audit/run_sp500_rsi14_longterm.py
==========================================
Teil B: 20-Jahres-Pruefung fuer SP500_37_1d | LongOnly | BL_RSI14_MeanRev
gemaess knowledge_base/SP500_RSI14_MEANREV_PREREGISTRATION.md.

- Laedt adjclose-skalierte 1d-Daten (2006-01-01 .. heute) von Yahoo Finance
  und cached sie unter knowledge_base/audit_cache/sp500_1d/{SYM}.json.
- Trennt strikt:
    * IS+Val (100% ungesehen): 2006-01-01 .. 2019-12-31
    * Explorativ (Referenz):   2020-01-01 .. 2023-12-31
    * Holdout (gesperrt):      2024-01-01 .. 2026-12-31 (nur geoeffnet, falls IS+Val Gate=True!)
- Vergleicht gegen gematchte Naive Random Long-Only Baseline + MC / Block-Bootstrap / Top-5%-Trim.
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR
from backtest_audit.monte_carlo_bootstrap import (
    outlier_trim_stress,
    stationary_block_bootstrap,
    trade_order_monte_carlo,
)
from backtest_audit.run_crypto_trend_holdout import simulate_with_details
from backtest_audit.run_single_indicator_study import compute_baseline_signals
from backtest_audit.run_sp500_diversified_study import SP500_37

CACHE_1D_DIR = AUDIT_CACHE_DIR / "sp500_1d"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}


def fetch_yahoo_adj_1d(symbol: str, start_ts: int = 1136073600) -> List[Dict[str, Any]]:
    """Fetch 1d bars from Yahoo Finance since 2006-01-01 with adjclose scaling on O/H/L/C."""
    CACHE_1D_DIR.mkdir(parents=True, exist_ok=True)
    cache_p = CACHE_1D_DIR / f"{symbol}.json"
    if cache_p.exists():
        return json.loads(cache_p.read_text(encoding="utf-8"))

    end_ts = int(datetime.now(timezone.utc).timestamp())
    enc = urllib.parse.quote(symbol, safe="=^.-")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?interval=1d&period1={start_ts}&period2={end_ts}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    res = (data.get("chart", {}).get("result") or [None])[0]
    if not res:
        return []
    ts = res.get("timestamp") or []
    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
    adj = ((res.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []
    opens = quote.get("open", [])
    highs = quote.get("high", [])
    lows = quote.get("low", [])
    closes = quote.get("close", [])
    vols = quote.get("volume", [])

    bars: List[Dict[str, Any]] = []
    for i in range(len(ts)):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        ac = adj[i] if i < len(adj) else c
        if None in (o, h, l, c, ac) or c <= 0 or ac <= 0:
            continue
        fac = float(ac) / float(c)
        bars.append({
            "t": int(ts[i]),
            "o": float(o) * fac,
            "h": float(h) * fac,
            "l": float(l) * fac,
            "c": float(ac),
            "v": float((vols[i] if i < len(vols) else 0.0) or 0.0),
        })

    cache_p.write_text(json.dumps(bars), encoding="utf-8")
    time.sleep(0.15)
    return bars


def build_matched_random_long_signals(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    target_sigs: Dict[str, List[int]],
    seed: int = 42,
) -> Dict[str, List[int]]:
    """Create random Long-Only signals with identical per-asset signal probability for Beta check."""
    rng = random.Random(seed)
    out: Dict[str, List[int]] = {}
    for sym, bars in bars_by_sym.items():
        n = len(bars)
        s = target_sigs[sym]
        n_pos = sum(1 for x in s[250:] if x == 1)
        arr = [0] * n
        if n > 250 and n_pos > 0:
            chosen = rng.sample(range(250, n), min(n_pos, n - 250))
            for idx in chosen:
                arr[idx] = 1
        out[sym] = arr
    return out


def main() -> None:
    print(f"📥 Lade/Prüfe 2006–2026 1d-Daten für {len(SP500_37)} SP500-Werte + SPY...")
    bars_by_sym = {s: fetch_yahoo_adj_1d(s) for s in SP500_37}
    spy_bars = fetch_yahoo_adj_1d("SPY")
    print(f"  Geladen: {sum(1 for b in bars_by_sym.values() if len(b) > 500)}/{len(SP500_37)} Aktien (>500 Bars), SPY={len(spy_bars)} Bars")

    sigs_long = {}
    for s, bars in bars_by_sym.items():
        raw = compute_baseline_signals(bars)["BL_RSI14_MeanRev"]
        sigs_long[s] = [v if v == 1 else 0 for v in raw]

    t_is_s = int(datetime(2006, 1, 1, tzinfo=timezone.utc).timestamp())
    t_is_e = int(datetime(2019, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    t_exp_s = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
    t_exp_e = int(datetime(2023, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    t_ho_s = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
    t_ho_e = int(datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

    # 1. IS+Val (2006-2019, 100% ungesehen)
    ev_is_1x, m_is_1x = simulate_with_details(bars_by_sym, sigs_long, t_is_s, t_is_e, 0.0010)
    _, m_is_2x = simulate_with_details(bars_by_sym, sigs_long, t_is_s, t_is_e, 0.0020)

    r_is = [e[2] for e in ev_is_1x]
    mc_is = trade_order_monte_carlo(r_is, n_sim=5000, seed=42)
    ot_is = outlier_trim_stress(r_is, trim_pct=0.05)

    # Matched Random Long-Only Beta Benchmark (average over 5 seeds)
    rand_exps = []
    for sd in (42, 43, 44, 45, 46):
        rsigs = build_matched_random_long_signals(bars_by_sym, sigs_long, seed=sd)
        _, mr = simulate_with_details(bars_by_sym, rsigs, t_is_s, t_is_e, 0.0010)
        if mr.get("trades", 0) >= 20:
            rand_exps.append(mr["exp_r"])
    rand_mean_exp = round(sum(rand_exps) / len(rand_exps), 4) if rand_exps else 0.0

    is_gate = bool(
        m_is_1x.get("trades", 0) >= 200
        and m_is_1x.get("pf", 0.0) >= 1.25
        and m_is_1x.get("exp_r", 0.0) >= 0.12
        and m_is_2x.get("exp_r", 0.0) > 0.0
        and m_is_1x.get("t_clustered", 0.0) >= 2.00
        and m_is_1x.get("boot_p", 1.0) < 0.05
        and ot_is.get("trimmed_exp_r", 0.0) > 0.0
        and m_is_1x.get("exp_r", 0.0) > rand_mean_exp
    )

    print("\n=== TEIL B: SP500_37_1d | LongOnly | BL_RSI14_MeanRev ===")
    print(
        f"  IS+Val (2006-2019, ungesehen): tr={m_is_1x.get('trades')} WR={m_is_1x.get('wr')}% PF={m_is_1x.get('pf')} "
        f"E[R]={m_is_1x.get('exp_r'):+.4f} (2x={m_is_2x.get('exp_r'):+.4f}) DD={m_is_1x.get('max_dd_r')}R "
        f"(MC_p95={mc_is.get('mc_mdd_p95_r')}R) t_cl={m_is_1x.get('t_clustered'):+.2f} Boot_p={m_is_1x.get('boot_p')} "
        f"NoTop5%={ot_is.get('trimmed_exp_r'):+.4f} | RandomLong_E[R]={rand_mean_exp:+.4f} | GATE={is_gate}"
    )

    # 2. Exploratives Fenster (2020-2023, Referenz)
    _, m_exp = simulate_with_details(bars_by_sym, sigs_long, t_exp_s, t_exp_e, 0.0010)
    print(
        f"  Explorativ (2020-2023):        tr={m_exp.get('trades')} WR={m_exp.get('wr')}% PF={m_exp.get('pf')} "
        f"E[R]={m_exp.get('exp_r'):+.4f} DD={m_exp.get('max_dd_r')}R t_cl={m_exp.get('t_clustered'):+.2f}"
    )

    # 3. Holdout (2024-2026) nur oeffnen, falls is_gate == True!
    ho_report: Dict[str, Any] = {"status": "LOCKED (IS+Val Gate nicht bestanden)"}
    if is_gate:
        _, m_ho_1x = simulate_with_details(bars_by_sym, sigs_long, t_ho_s, t_ho_e, 0.0010)
        _, m_ho_2x = simulate_with_details(bars_by_sym, sigs_long, t_ho_s, t_ho_e, 0.0020)
        ho_report = {"status": "OPENED", "holdout_1x": m_ho_1x, "holdout_2x_exp_r": m_ho_2x.get("exp_r", 0.0)}
        print(
            f"  Holdout (2024-2026, GEÖFFNET): tr={m_ho_1x.get('trades')} WR={m_ho_1x.get('wr')}% PF={m_ho_1x.get('pf')} "
            f"E[R]={m_ho_1x.get('exp_r'):+.4f} (2x={m_ho_2x.get('exp_r'):+.4f}) DD={m_ho_1x.get('max_dd_r')}R t_cl={m_ho_1x.get('t_clustered'):+.2f}"
        )
    else:
        print("  Holdout (2024-2026): BLEIBT GESPERRT (IS+Val Gate nicht bestanden).")

    out_p = AUDIT_CACHE_DIR / "sp500_rsi14_longterm_report.json"
    out_p.write_text(
        json.dumps(
            {
                "is_val_2006_2019": {
                    "metrics_1x": m_is_1x,
                    "metrics_2x_exp_r": m_is_2x.get("exp_r", 0.0),
                    "monte_carlo": mc_is,
                    "outlier_stress": ot_is,
                    "matched_random_long_exp_r": rand_mean_exp,
                    "gate_pass": is_gate,
                },
                "exploratory_2020_2023": m_exp,
                "holdout_2024_2026": ho_report,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
