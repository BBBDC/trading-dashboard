#!/usr/bin/env python3
"""
backtest_audit/run_wma233_8h_robustness.py
==========================================
Opus-Robustheitspaket fuer CRYPTO_8h | BL_WMA233_Trend (ohne Re-Optimierung):
1. Perpetual-Funding-Stress (0, 1 bp, 2 bp pro 8h-Bar auf Shorts bzw. alle Positionen)
2. Parameter-Plateau (WMA 144, 200, 233, 300, 377)
3. Timeframe- & Bar-Phase-Sensitivitaet (6h, 8h, 8h_shift4h, 12h direkt aus 1m-Parquet)
4. Leave-One-Coin-Out (LOCO ueber BTC, ETH, BNB, XRP, SOL)
5. Portfolio-Sim mit <= 2R Richtungs-Cap + Monatsrenditen Block-Bootstrap (mean_block=3m)
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR
from backtest_audit.indicators import atr_wilder
from backtest_audit.monte_carlo_bootstrap import max_drawdown_r, stationary_block_bootstrap
from backtest_audit.run_single_indicator_study import _wma_series
from data_lake.timeframe_aggregator import RAW_1M_DIR, load_parquet_bars

COINS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
COST_RT = 0.0020  # 20 bp


def wma_cross_signals(bars: List[Dict[str, Any]], length: int = 233) -> List[int]:
    n = len(bars)
    out = [0] * n
    if n < length + 2:
        return out
    c = [float(b["c"]) for b in bars]
    w = _wma_series(c, length)
    for t in range(length + 1, n):
        if w[t] is not None and w[t - 1] is not None:
            if c[t] > w[t] and c[t - 1] <= w[t - 1]:
                out[t] = 1
            elif c[t] < w[t] and c[t - 1] >= w[t - 1]:
                out[t] = -1
    return out


def simulate_wma_with_funding(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    wma_len: int,
    start_ts: int,
    end_ts: int,
    cost_rt_frac: float = COST_RT,
    funding_per_bar_all: float = 0.0,
    funding_per_bar_short: float = 0.0,
) -> Dict[str, Any]:
    events: List[Tuple[int, int, float]] = []  # (exit_ts, dir, net_r)

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < max(260, wma_len + 10):
            continue
        atr14 = atr_wilder(
            [float(b["h"]) for b in bars],
            [float(b["l"]) for b in bars],
            [float(b["c"]) for b in bars],
            14,
        )
        sigs = wma_cross_signals(bars, wma_len)

        pos_dir = 0
        entry_p = sl = tp1 = tp2 = init_risk = 0.0
        entry_idx = 0
        tp1_done = False

        for t in range(max(250, wma_len + 2), n):
            bt = int(bars[t]["t"])
            if bt < start_ts or bt > end_ts:
                continue
            o_p, h_p, l_p = float(bars[t]["o"]), float(bars[t]["h"]), float(bars[t]["l"])
            a = atr14[t]
            if a is None or a <= 0:
                continue

            if pos_dir != 0:
                held = max(1, t - entry_idx)
                f_rate = funding_per_bar_all + (funding_per_bar_short if pos_dir == -1 else 0.0)
                fund_r = (entry_p * f_rate * held) / init_risk
                cost_r = (entry_p * cost_rt_frac) / init_risk

                if pos_dir == 1:
                    if l_p <= sl:
                        fill = min(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((fill - entry_p) / init_risk)) if tp1_done else ((fill - entry_p) / init_risk)
                        events.append((bt, 1, gross_r - cost_r - fund_r))
                        pos_dir = 0
                        continue
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        events.append((bt, 1, gross_r - cost_r - fund_r))
                        pos_dir = 0
                        continue
                    if not tp1_done and h_p >= tp1:
                        tp1_done = True
                        sl = max(sl, entry_p)
                    if tp1_done:
                        sl = max(sl, h_p - 2.0 * a)
                else:
                    if h_p >= sl:
                        fill = max(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((entry_p - fill) / init_risk)) if tp1_done else ((entry_p - fill) / init_risk)
                        events.append((bt, -1, gross_r - cost_r - fund_r))
                        pos_dir = 0
                        continue
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        events.append((bt, -1, gross_r - cost_r - fund_r))
                        pos_dir = 0
                        continue
                    if not tp1_done and l_p <= tp1:
                        tp1_done = True
                        sl = min(sl, entry_p)
                    if tp1_done:
                        sl = min(sl, l_p + 2.0 * a)

            if pos_dir == 0 and int(bars[t - 1]["t"]) >= start_ts:
                sig_t = t - 1
                dir_sig = sigs[sig_t]
                a_sig = atr14[sig_t]
                if dir_sig != 0 and a_sig is not None and a_sig > 0 and o_p > 0:
                    pos_dir = dir_sig
                    entry_p = o_p
                    entry_idx = t
                    init_risk = 2.0 * a_sig
                    tp1_done = False
                    if pos_dir == 1:
                        sl, tp1, tp2 = entry_p - init_risk, entry_p + 1.5 * init_risk, entry_p + 3.0 * init_risk
                    else:
                        sl, tp1, tp2 = entry_p + init_risk, entry_p - 1.5 * init_risk, entry_p - 3.0 * init_risk

    events.sort(key=lambda x: x[0])
    r_list = [e[2] for e in events]
    m = len(r_list)
    if m < 5:
        return {"trades": m, "pf": 0.0, "exp_r": 0.0, "total_r": 0.0, "max_dd_r": 0.0}
    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r < 0]
    pf = (sum(wins) / (-sum(losses))) if losses else 99.0
    long_r = [e[2] for e in events if e[1] == 1]
    short_r = [e[2] for e in events if e[1] == -1]
    return {
        "trades": m,
        "wr": round(len(wins) / m * 100.0, 1),
        "pf": round(pf, 3),
        "exp_r": round(sum(r_list) / m, 4),
        "total_r": round(sum(r_list), 2),
        "max_dd_r": round(max_drawdown_r(r_list), 2),
        "long_total_r": round(sum(long_r), 2),
        "short_total_r": round(sum(short_r), 2),
    }


def load_custom_tf_from_1m(symbol: str, sec: int, offset_sec: int = 0) -> List[Dict[str, Any]]:
    """Aggregate 1m Parquet on-the-fly with optional phase offset (e.g. 8h shifted by 4h)."""
    glob_path = str(RAW_1M_DIR / symbol / "year=*" / "data.parquet")
    expected = sec // 60
    bucket_sql = f"(((t - {offset_sec}) // {sec}) * {sec} + {offset_sec})"
    con = duckdb.connect(database=":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    try:
        rows = con.execute(f"""
            SELECT
                CAST({bucket_sql} AS BIGINT) AS t,
                ARG_MIN(o, t) AS o,
                MAX(h) AS h,
                MIN(l) AS l,
                ARG_MAX(c, t) AS c,
                SUM(v) AS v
            FROM read_parquet('{glob_path}')
            GROUP BY 1
            HAVING COUNT(*) = {expected}
            ORDER BY 1 ASC
        """).fetchall()
        return [{"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]), "v": float(r[5])} for r in rows]
    finally:
        con.close()


def simulate_portfolio_capped(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    start_ts: int,
    end_ts: int,
    max_same_dir: int = 2,
    funding_per_bar_short: float = 0.0001,
) -> Dict[str, Any]:
    """Synchronized bar-by-bar portfolio simulation with <= max_same_dir directional risk cap."""
    per_sym: Dict[str, Dict[int, Dict[str, Any]]] = {}
    all_ts = set()
    for sym, bars in bars_by_sym.items():
        atr14 = atr_wilder([float(b["h"]) for b in bars], [float(b["l"]) for b in bars], [float(b["c"]) for b in bars], 14)
        sigs = wma_cross_signals(bars, 233)
        bmap: Dict[int, Dict[str, Any]] = {}
        for i in range(250, len(bars)):
            bt = int(bars[i]["t"])
            if start_ts <= bt <= end_ts:
                bmap[bt] = {
                    "o": float(bars[i]["o"]),
                    "h": float(bars[i]["h"]),
                    "l": float(bars[i]["l"]),
                    "a": atr14[i],
                    "sig_prev": sigs[i - 1],
                    "a_prev": atr14[i - 1],
                }
                all_ts.add(bt)
        per_sym[sym] = bmap

    sorted_ts = sorted(all_ts)
    positions: Dict[str, Dict[str, Any]] = {}
    monthly_r: Dict[str, float] = {}
    trade_r: List[float] = []

    for bt in sorted_ts:
        ym = datetime.fromtimestamp(bt, tz=timezone.utc).strftime("%Y-%m")
        monthly_r.setdefault(ym, 0.0)

        # 1. Process exits first
        for sym in list(positions.keys()):
            bar = per_sym[sym].get(bt)
            if not bar or bar["a"] is None or bar["a"] <= 0:
                continue
            pos = positions[sym]
            pos["held"] += 1
            o_p, h_p, l_p, a = bar["o"], bar["h"], bar["l"], bar["a"]
            ep, ir, sl, tp1, tp2 = pos["ep"], pos["ir"], pos["sl"], pos["tp1"], pos["tp2"]
            tp1_done = pos["tp1_done"]
            cost_r = (ep * COST_RT) / ir
            fund_r = (ep * (funding_per_bar_short if pos["dir"] == -1 else 0.0) * pos["held"]) / ir

            exited_r: Optional[float] = None
            if pos["dir"] == 1:
                if l_p <= sl:
                    fill = min(o_p, sl)
                    gross = (0.5 * 1.5 + 0.5 * ((fill - ep) / ir)) if tp1_done else ((fill - ep) / ir)
                    exited_r = gross - cost_r - fund_r
                elif h_p >= tp2:
                    exited_r = (2.25 if tp1_done else 3.0) - cost_r - fund_r
                else:
                    if not tp1_done and h_p >= tp1:
                        pos["tp1_done"] = True
                        pos["sl"] = max(sl, ep)
                    if pos["tp1_done"]:
                        pos["sl"] = max(pos["sl"], h_p - 2.0 * a)
            else:
                if h_p >= sl:
                    fill = max(o_p, sl)
                    gross = (0.5 * 1.5 + 0.5 * ((ep - fill) / ir)) if tp1_done else ((ep - fill) / ir)
                    exited_r = gross - cost_r - fund_r
                elif l_p <= tp2:
                    exited_r = (2.25 if tp1_done else 3.0) - cost_r - fund_r
                else:
                    if not tp1_done and l_p <= tp1:
                        pos["tp1_done"] = True
                        pos["sl"] = min(sl, ep)
                    if pos["tp1_done"]:
                        pos["sl"] = min(pos["sl"], l_p + 2.0 * a)

            if exited_r is not None:
                trade_r.append(exited_r)
                monthly_r[ym] += exited_r
                del positions[sym]

        # 2. Process entries respecting <= max_same_dir directional cap
        for sym in COINS:
            if sym in positions:
                continue
            bar = per_sym[sym].get(bt)
            if not bar or bar["sig_prev"] == 0 or bar["a_prev"] is None or bar["a_prev"] <= 0 or bar["o"] <= 0:
                continue
            d = bar["sig_prev"]
            same_dir_cnt = sum(1 for p in positions.values() if p["dir"] == d)
            if same_dir_cnt >= max_same_dir:
                continue
            ep = bar["o"]
            ir = 2.0 * bar["a_prev"]
            positions[sym] = {
                "dir": d,
                "ep": ep,
                "ir": ir,
                "sl": ep - ir if d == 1 else ep + ir,
                "tp1": ep + 1.5 * ir if d == 1 else ep - 1.5 * ir,
                "tp2": ep + 3.0 * ir if d == 1 else ep - 3.0 * ir,
                "tp1_done": False,
                "held": 0,
            }

    m_seq = [monthly_r[k] for k in sorted(monthly_r.keys())]
    bb_m = stationary_block_bootstrap(m_seq, n_boot=2000, mean_block=3.0, seed=42)
    return {
        "max_same_dir": max_same_dir,
        "trades": len(trade_r),
        "total_r": round(sum(trade_r), 2),
        "exp_r": round(sum(trade_r) / len(trade_r), 4) if trade_r else 0.0,
        "max_dd_r": round(max_drawdown_r(trade_r), 2),
        "months": len(m_seq),
        "monthly_boot_p": bb_m.get("boot_p_value"),
        "monthly_boot_ci95_r": bb_m.get("boot_exp_r_ci95"),
        "monthly_boot_mdd_p95_r": bb_m.get("boot_mdd_p95_r"),
    }


def main() -> None:
    t_is_s = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
    t_is_e = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    t_ho_s = int(datetime(2023, 1, 1, tzinfo=timezone.utc).timestamp())
    t_ho_e = int(datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    t_all_s, t_all_e = t_is_s, t_ho_e

    bars_8h = {s: load_parquet_bars(s, "8h", complete_only=True) for s in COINS}

    print("=== 1. PERPETUAL FUNDING STRESS (WMA233 8h, Holdout 2023-2026) ===")
    funding_res = []
    for label, f_all, f_short in [
        ("Baseline (0 bp)", 0.0, 0.0),
        ("Short 1 bp / 8h", 0.0, 0.0001),
        ("Short 2 bp / 8h", 0.0, 0.0002),
        ("All 1 bp / 8h", 0.0001, 0.0),
        ("All 2 bp / 8h", 0.0002, 0.0),
    ]:
        m = simulate_wma_with_funding(bars_8h, 233, t_ho_s, t_ho_e, COST_RT, f_all, f_short)
        funding_res.append({"scenario": label, **m})
        print(f"  {label:18s} | tr={m['trades']} PF={m['pf']} E[R]={m['exp_r']:+.4f} Tot={m['total_r']:+.2f}R (Short={m['short_total_r']:+.2f}R)")

    print("\n=== 2. PARAMETER-PLATEAU (8h, Full 2018-2026) ===")
    plateau_res = []
    for wlen in (144, 200, 233, 300, 377):
        m_is = simulate_wma_with_funding(bars_8h, wlen, t_is_s, t_is_e)
        m_ho = simulate_wma_with_funding(bars_8h, wlen, t_ho_s, t_ho_e)
        plateau_res.append({"wma_len": wlen, "is_val": m_is, "holdout": m_ho})
        print(f"  WMA({wlen:3d}) | IS+Val: PF={m_is['pf']} E[R]={m_is['exp_r']:+.4f} | Holdout: PF={m_ho['pf']} E[R]={m_ho['exp_r']:+.4f} DD={m_ho['max_dd_r']}R")

    print("\n=== 3. TIMEFRAME & BAR-PHASE SENSITIVITAET (Full 2018-2026) ===")
    tf_res = []
    for label, sec, off in [("6h", 21600, 0), ("8h_utc0", 28800, 0), ("8h_shift4h", 28800, 14400), ("12h", 43200, 0)]:
        b_tf = {s: load_custom_tf_from_1m(s, sec, off) for s in COINS}
        m_all = simulate_wma_with_funding(b_tf, 233, t_all_s, t_all_e)
        tf_res.append({"tf": label, **m_all})
        print(f"  {label:10s} | tr={m_all['trades']:3d} PF={m_all['pf']} E[R]={m_all['exp_r']:+.4f} Tot={m_all['total_r']:+.2f}R DD={m_all['max_dd_r']}R")

    print("\n=== 4. LEAVE-ONE-COIN-OUT (WMA233 8h, Holdout 2023-2026) ===")
    loco_res = []
    for drop in COINS:
        sub = {s: bars_8h[s] for s in COINS if s != drop}
        m = simulate_wma_with_funding(sub, 233, t_ho_s, t_ho_e)
        loco_res.append({"dropped": drop, **m})
        print(f"  Ohne {drop:8s} | tr={m['trades']:3d} PF={m['pf']} E[R]={m['exp_r']:+.4f} Tot={m['total_r']:+.2f}R DD={m['max_dd_r']}R")

    print("\n=== 5. PORTFOLIO CAP (<= 2R) & MONATS-BLOCK-BOOTSTRAP (2018-2026) ===")
    cap_res = []
    for cap in (5, 2):
        res_c = simulate_portfolio_capped(bars_8h, t_all_s, t_all_e, max_same_dir=cap, funding_per_bar_short=0.0001)
        cap_res.append(res_c)
        print(
            f"  Cap={cap}R | tr={res_c['trades']} Tot={res_c['total_r']:+.2f}R E[R]={res_c['exp_r']:+.4f} "
            f"DD={res_c['max_dd_r']}R | Monthly_Boot_p={res_c['monthly_boot_p']} "
            f"CI95_m={res_c['monthly_boot_ci95_r']} Boot_DD_p95={res_c['monthly_boot_mdd_p95_r']}R"
        )

    out_p = AUDIT_CACHE_DIR / "wma233_8h_robustness_report.json"
    out_p.write_text(
        json.dumps(
            {
                "funding_stress_holdout": funding_res,
                "parameter_plateau": plateau_res,
                "tf_and_phase_sensitivity": tf_res,
                "leave_one_coin_out_holdout": loco_res,
                "portfolio_cap_and_monthly_boot": cap_res,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
