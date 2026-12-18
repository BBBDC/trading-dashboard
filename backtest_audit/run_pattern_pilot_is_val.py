#!/usr/bin/env python3
"""
backtest_audit/run_pattern_pilot_is_val.py
==========================================
Pre-registered IS+Validation Pilot Backtest for Chart Patterns (18 tests).
Holdout is strictly locked and untouched.

Reads frozen parameters from knowledge_base/PATTERN_PILOT_PREREGISTRATION.json
and uses pattern_detector.py as Single Source of Truth.
"""

from __future__ import annotations

import json
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, ETF_UNIVERSE, apply_bh_fdr
from data_lake.timeframe_aggregator import RAW_1M_DIR, TF_SECONDS, load_parquet_bars
from degencoder_engine import calculate_ema
from pattern_detector import compute_causal_atr, detect_patterns

PREREG_PATH = BASE_DIR / "knowledge_base" / "PATTERN_PILOT_PREREGISTRATION.json"
OUT_REPORT = BASE_DIR / "knowledge_base" / "audit_cache" / "pattern_pilot_is_val_report.json"
CACHE_DIR = BASE_DIR / "knowledge_base" / "backtest_cache"
CRYPTO_UNIVERSE = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]


def _ts_utc(date_str: str, end_of_day: bool = False) -> int:
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59)
    return int(dt.timestamp())


def _load_equity_etf_1d() -> Dict[str, List[Dict[str, Any]]]:
    bars_map: Dict[str, List[Dict[str, Any]]] = {}
    for s in ETF_UNIVERSE:
        p = AUDIT_CACHE_DIR / f"{s}_1d.json"
        if p.exists():
            bars_map[s] = json.loads(p.read_text(encoding="utf-8"))
    for p in sorted(CACHE_DIR.glob("yahoo_*_1d.json")):
        sym = p.stem.replace("yahoo_", "").replace("_1d", "")
        if sym in bars_map:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list) and len(data) >= 300:
                bars_map[sym] = data
        except Exception:
            continue
    return bars_map


class IntrabarResolver1m:
    """Lazy DuckDB resolver for exact 1m SL-vs-TP ordering on Crypto 1h/4h."""

    def __init__(self) -> None:
        self.con = duckdb.connect(database=":memory:")
        self.con.execute("SET memory_limit='1GB'")
        self.con.execute("SET threads=2")
        self.cache: Dict[Tuple[str, int, int, int, float, float], str] = {}

    def resolve(self, sym: str, bar_t: int, tf_sec: int, direction: int, sl: float, tp: float) -> str:
        key = (sym, bar_t, tf_sec, direction, round(sl, 8), round(tp, 8))
        if key in self.cache:
            return self.cache[key]
        glob_path = str(RAW_1M_DIR / sym / "year=*" / "data.parquet")
        end_t = bar_t + tf_sec - 1
        try:
            rows = self.con.execute(
                f"SELECT h, l FROM read_parquet('{glob_path}') WHERE t >= ? AND t <= ? ORDER BY t ASC",
                [bar_t, end_t],
            ).fetchall()
        except Exception:
            rows = []
        res = "SL"  # conservative fallback if 1m missing
        for h_m, l_m in rows:
            if direction == 1:
                hit_sl = l_m <= sl
                hit_tp = h_m >= tp
            else:
                hit_sl = h_m >= sl
                hit_tp = l_m <= tp
            if hit_sl and hit_tp:
                res = "SL"
                break
            if hit_sl:
                res = "SL"
                break
            if hit_tp:
                res = "TP"
                break
        self.cache[key] = res
        return res

    def close(self) -> None:
        self.con.close()


def _sma_vol(bars: List[Dict[str, Any]], period: int = 20) -> List[float]:
    n = len(bars)
    out = [0.0] * n
    s = 0.0
    for i in range(n):
        v = float(bars[i].get("v") or 0.0)
        s += v
        if i >= period:
            s -= float(bars[i - period].get("v") or 0.0)
            out[i] = s / period
        else:
            out[i] = s / (i + 1)
    return out


def _simulate_basket_test(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    patterns_by_sym: Dict[str, List[Any]],
    fam: str,
    mode: str,
    basket_cfg: Dict[str, Any],
    prereg: Dict[str, Any],
    resolver: Optional[IntrabarResolver1m],
) -> Dict[str, Any]:
    is_start = _ts_utc(basket_cfg["is_start"])
    is_end = _ts_utc(basket_cfg["is_end"], end_of_day=True)
    val_start = _ts_utc(basket_cfg["val_start"])
    val_end = _ts_utc(basket_cfg["val_end"], end_of_day=True)

    cost_1x = float(basket_cfg["cost_rt_bps"]) / 10000.0
    cost_2x = float(basket_cfg["stress_cost_rt_bps"]) / 10000.0
    sl_slip_atr = float(basket_cfg["sl_extra_slip_atr"])
    time_stop = int(basket_cfg["time_stop_bars"])
    tp_r = float(prereg["exit_rule"]["tp_r"])
    min_risk_atr = float(prereg["exit_rule"]["min_risk_atr"])
    tf_sec = TF_SECONDS.get(basket_cfg["tf"], 86400)
    use_1m = bool(basket_cfg["use_1m_intrabar"]) and resolver is not None

    # Record tuples: (entry_day, year, is_val_tag, r_1x, r_2x, filled_flag)
    records: List[Tuple[int, int, str, float, float, bool]] = []

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < 220:
            continue
        atr = compute_causal_atr(bars, period=14)
        vol_ma = _sma_vol(bars, 20)
        closes = [float(b["c"]) for b in bars]
        ema50 = calculate_ema(closes, 50)
        ema200 = calculate_ema(closes, 200)

        # Map confirmed_at -> earliest confirmed pattern for this family
        by_conf_bar: Dict[int, Any] = {}
        for ev in patterns_by_sym.get(sym, []):
            if ev.family != fam or ev.status != "confirmed" or ev.confirmed_at is None:
                continue
            cb = int(ev.confirmed_at)
            if cb not in by_conf_bar:
                by_conf_bar[cb] = ev

        busy_until = -1
        for sig_t, ev in sorted(by_conf_bar.items()):
            if sig_t <= busy_until or sig_t < 200 or sig_t + 1 >= n:
                continue
            bt_sig = int(bars[sig_t]["t"])
            if bt_sig < is_start or bt_sig > val_end:
                continue
            split_tag = "IS" if bt_sig <= is_end else "VAL"

            direction = 1 if ev.direction == "LONG" else -1
            a_sig = max(atr[sig_t], 1e-12)

            # Mode filters (strictly causal at sig_t)
            if fam == "H1_SWEEP" and mode == "VOL_CONFIRM":
                if float(bars[sig_t].get("v") or 0.0) < 1.2 * max(vol_ma[sig_t], 1e-12):
                    continue
            if fam == "H3_FLAG" and mode == "HTF_TREND":
                if direction == 1 and ema50[sig_t] <= ema200[sig_t]:
                    continue
                if direction == -1 and ema50[sig_t] >= ema200[sig_t]:
                    continue

            if ev.stop_ref is None:
                continue
            sl_base = float(ev.stop_ref)

            # Determine entry
            entry_bar = sig_t + 1
            if int(bars[entry_bar]["t"]) > val_end:
                continue

            if fam == "H2_REVERSAL" and mode == "RETEST":
                nl_x1 = int(ev.meta["nl_x1"])
                nl_y1 = float(ev.meta["nl_y1"])
                nl_x2 = int(ev.meta["nl_x2"])
                nl_y2 = float(ev.meta["nl_y2"])
                filled_bar = None
                entry_p = 0.0
                for b_idx in range(sig_t + 1, min(n, sig_t + 11)):
                    if int(bars[b_idx]["t"]) > val_end:
                        break
                    nl_b = nl_y1 if nl_x2 == nl_x1 else nl_y1 + (nl_y2 - nl_y1) * ((b_idx - nl_x1) / (nl_x2 - nl_x1))
                    o_b = float(bars[b_idx]["o"])
                    h_b = float(bars[b_idx]["h"])
                    l_b = float(bars[b_idx]["l"])
                    if direction == 1 and l_b <= nl_b:
                        entry_p = min(o_b, nl_b)
                        filled_bar = b_idx
                        break
                    if direction == -1 and h_b >= nl_b:
                        entry_p = max(o_b, nl_b)
                        filled_bar = b_idx
                        break
                if filled_bar is None:
                    # Per-signal evaluation: unfilled retest counts as 0.0R
                    dt = datetime.fromtimestamp(bt_sig, tz=timezone.utc)
                    records.append((bt_sig // 86400, dt.year, split_tag, 0.0, 0.0, False))
                    continue
                entry_bar = filled_bar
            else:
                entry_p = float(bars[entry_bar]["o"])

            if entry_p <= 0:
                continue
            raw_risk = (entry_p - sl_base) if direction == 1 else (sl_base - entry_p)
            if raw_risk < min_risk_atr * a_sig:
                continue

            tp = entry_p + tp_r * raw_risk if direction == 1 else entry_p - tp_r * raw_risk
            sl = sl_base

            # Simulate forward from entry_bar up to time_stop
            exit_r = None
            exit_bar = entry_bar
            end_bar = min(n - 1, entry_bar + time_stop - 1)
            for b_idx in range(entry_bar, end_bar + 1):
                bt_b = int(bars[b_idx]["t"])
                if bt_b > val_end:
                    break
                o_b = float(bars[b_idx]["o"])
                h_b = float(bars[b_idx]["h"])
                l_b = float(bars[b_idx]["l"])
                c_b = float(bars[b_idx]["c"])

                # Gap-aware Open check
                if direction == 1:
                    if o_b <= sl:
                        fill = o_b - sl_slip_atr * a_sig
                        exit_r = (fill - entry_p) / raw_risk
                        exit_bar = b_idx
                        break
                    if o_b >= tp and b_idx > entry_bar:
                        exit_r = (o_b - entry_p) / raw_risk
                        exit_bar = b_idx
                        break
                    hit_sl = l_b <= sl
                    hit_tp = h_b >= tp
                else:
                    if o_b >= sl:
                        fill = o_b + sl_slip_atr * a_sig
                        exit_r = (entry_p - fill) / raw_risk
                        exit_bar = b_idx
                        break
                    if o_b <= tp and b_idx > entry_bar:
                        exit_r = (entry_p - o_b) / raw_risk
                        exit_bar = b_idx
                        break
                    hit_sl = h_b >= sl
                    hit_tp = l_b <= tp

                if hit_sl and hit_tp:
                    which = resolver.resolve(sym, bt_b, tf_sec, direction, sl, tp) if use_1m else "SL"
                    if which == "TP":
                        exit_r = tp_r
                    else:
                        fill = (sl - sl_slip_atr * a_sig) if direction == 1 else (sl + sl_slip_atr * a_sig)
                        exit_r = ((fill - entry_p) / raw_risk) if direction == 1 else ((entry_p - fill) / raw_risk)
                    exit_bar = b_idx
                    break
                elif hit_sl:
                    fill = (sl - sl_slip_atr * a_sig) if direction == 1 else (sl + sl_slip_atr * a_sig)
                    exit_r = ((fill - entry_p) / raw_risk) if direction == 1 else ((entry_p - fill) / raw_risk)
                    exit_bar = b_idx
                    break
                elif hit_tp:
                    exit_r = tp_r
                    exit_bar = b_idx
                    break

                if b_idx == end_bar:
                    exit_r = ((c_b - entry_p) / raw_risk) if direction == 1 else ((entry_p - c_b) / raw_risk)
                    exit_bar = b_idx
                    break

            if exit_r is None:
                continue

            cost_r_1x = (entry_p * cost_1x) / raw_risk
            cost_r_2x = (entry_p * cost_2x) / raw_risk
            bt_ent = int(bars[entry_bar]["t"])
            dt = datetime.fromtimestamp(bt_ent, tz=timezone.utc)
            records.append((bt_ent // 86400, dt.year, split_tag, exit_r - cost_r_1x, exit_r - cost_r_2x, True))
            busy_until = exit_bar

    m = len(records)
    if m < 10:
        return {
            "basket": basket_cfg["id"], "tf": basket_cfg["tf"], "family": fam, "mode": mode,
            "trades": m, "fill_rate": 0.0, "wr": 0.0, "pf": 0.0, "exp_r": 0.0, "exp_r_2x": 0.0,
            "is_exp_r": 0.0, "val_exp_r": 0.0, "t_clustered": 0.0, "p_val": 1.0, "max_year_share": 1.0,
        }

    r1 = [x[3] for x in records]
    r2 = [x[4] for x in records]
    filled = [x for x in records if x[5]]
    wins = [r for r in r1 if r > 0]
    losses = [r for r in r1 if r < 0]
    gw, gl = sum(wins), -sum(losses)
    pf = (gw / gl) if gl > 1e-12 else 99.0
    mean_r = sum(r1) / m
    mean_r2 = sum(r2) / m

    is_rs = [x[3] for x in records if x[2] == "IS"]
    val_rs = [x[3] for x in records if x[2] == "VAL"]
    is_exp = (sum(is_rs) / len(is_rs)) if is_rs else 0.0
    val_exp = (sum(val_rs) / len(val_rs)) if val_rs else 0.0

    # Clustered t-stat by entry day
    by_day: Dict[int, List[float]] = {}
    for d, _, _, r, _, _ in records:
        by_day.setdefault(d, []).append(r)
    g = len(by_day)
    if g >= 5:
        c_var = sum((sum(r - mean_r for r in rs)) ** 2 for rs in by_day.values())
        se_c = math.sqrt((g / (g - 1)) * c_var) / m
        t_clust = (mean_r / se_c) if se_c > 1e-12 else 0.0
    else:
        sd = math.sqrt(sum((r - mean_r) ** 2 for r in r1) / max(1, m - 1))
        t_clust = (mean_r / (sd / math.sqrt(m))) if sd > 1e-12 else 0.0
    p_val = 0.5 * math.erfc(t_clust / math.sqrt(2.0))

    # Max single year share of total positive R
    total_r = sum(r1)
    by_year: Dict[int, float] = {}
    for _, yr, _, r, _, _ in records:
        by_year[yr] = by_year.get(yr, 0.0) + r
    max_yr_share = (max(by_year.values()) / total_r) if total_r > 1e-9 else 1.0

    return {
        "basket": basket_cfg["id"],
        "tf": basket_cfg["tf"],
        "family": fam,
        "mode": mode,
        "trades": m,
        "filled_trades": len(filled),
        "fill_rate": round(len(filled) / m * 100.0, 1),
        "wr": round(len(wins) / max(1, len(filled)) * 100.0, 1),
        "pf": round(pf, 3),
        "exp_r": round(mean_r, 4),
        "exp_r_2x": round(mean_r2, 4),
        "is_exp_r": round(is_exp, 4),
        "val_exp_r": round(val_exp, 4),
        "t_clustered": round(t_clust, 2),
        "p_val": round(p_val, 6),
        "max_year_share": round(max_yr_share, 3),
    }


def main() -> None:
    prereg = json.loads(PREREG_PATH.read_text(encoding="utf-8"))
    resolver = IntrabarResolver1m()
    all_rows: List[Dict[str, Any]] = []

    try:
        for b_cfg in prereg["baskets"]:
            bid = b_cfg["id"]
            tf = b_cfg["tf"]
            if bid.startswith("CRYPTO_"):
                bars_by_sym = {s: load_parquet_bars(s, tf, complete_only=True) for s in CRYPTO_UNIVERSE}
            else:
                bars_by_sym = _load_equity_etf_1d()

            # Precompute causal patterns once per symbol per basket
            val_end_ts = _ts_utc(b_cfg["val_end"], end_of_day=True)
            # Strictly truncate bars to val_end_ts so holdout data is NEVER even touched!
            trunc_bars = {
                s: [b for b in bs if int(b["t"]) <= val_end_ts]
                for s, bs in bars_by_sym.items()
            }
            patterns_by_sym = {s: detect_patterns(bs) for s, bs in trunc_bars.items()}
            print(f"[{bid}] Loaded {len(trunc_bars)} symbols (Holdout strictly excluded <= {b_cfg['val_end']})")

            for hyp in prereg["hypotheses"]:
                fam = hyp["id"]
                for mode in hyp["modes"]:
                    row = _simulate_basket_test(
                        trunc_bars, patterns_by_sym, fam, mode, b_cfg, prereg, resolver
                    )
                    all_rows.append(row)
    finally:
        resolver.close()

    # Apply Benjamini-Hochberg FDR across all 18 tests (mutates row["q_fdr"] in place)
    apply_bh_fdr(all_rows)
    gates = prereg["gates"]
    for row in all_rows:
        row["gate_pass"] = bool(
            row["trades"] >= gates["min_trades"]
            and row["exp_r"] >= gates["min_exp_r"]
            and row["pf"] >= gates["min_pf"]
            and row["exp_r_2x"] > 0.0
            and row["q_fdr"] < gates["max_q_fdr"]
            and row["t_clustered"] >= gates["min_t_clustered"]
            and row["is_exp_r"] > 0.0
            and row["val_exp_r"] > 0.0
            and row["max_year_share"] <= gates["max_single_year_share"]
        )

    OUT_REPORT.parent.mkdir(parents=True, exist_ok=True)
    OUT_REPORT.write_text(json.dumps({"prereg": prereg["study"], "results": all_rows}, indent=2), encoding="utf-8")

    print("\n=== PATTERN PILOT IS+VAL RESULTS (18 TESTS, HOLDOUT LOCKED) ===")
    hdr = f"{'BASKET':14s} {'FAMILY':12s} {'MODE':12s} {'N':>5s} {'FILL%':>6s} {'WR%':>5s} {'PF':>6s} {'E[R]':>7s} {'2xCost':>7s} {'IS':>7s} {'VAL':>7s} {'t_cl':>6s} {'q_FDR':>7s} {'PASS':>5s}"
    print(hdr)
    print("-" * len(hdr))
    for r in all_rows:
        print(
            f"{r['basket']:14s} {r['family']:12s} {r['mode']:12s} {r['trades']:5d} "
            f"{r['fill_rate']:6.1f} {r['wr']:5.1f} {r['pf']:6.3f} {r['exp_r']:+7.4f} "
            f"{r['exp_r_2x']:+7.4f} {r['is_exp_r']:+7.4f} {r['val_exp_r']:+7.4f} "
            f"{r['t_clustered']:6.2f} {r['q_fdr']:7.4f} {str(r['gate_pass']):>5s}"
        )


if __name__ == "__main__":
    main()
