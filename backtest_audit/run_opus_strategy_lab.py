#!/usr/bin/env python3
"""
backtest_audit/run_opus_strategy_lab.py
=======================================
Kausales Backtest-Labor fuer die mit Claude Opus 5.5 vorab gescreenten
Strategie- und Indikator-Kandidaten (IS+Val, Holdout strikt gesperrt).

Regeln:
- Strikte Kausalitaet: Signal auf Bar t, Entry zu Open(t+1).
- Konservative Bar-Ausfuehrung: SL wird immer vor TP/Trailing/Exit geprueft.
- Pre-Backtest-Gates (ohne Rendite-Auswertung):
  1) Kostenfragilitaet: Medianer initialer SL-Abstand >= 10x Roundtrip-Kosten.
  2) Signalzahl-Check: Bei N < 100 Trades wird das Ergebnis als zu geringe Datenbasis markiert.
- Akzeptanz-Gates (IS+Val):
  N >= 100, PF >= 1.25, E[R] >= 0.12, E[R]@2xCost > 0.0, t_clustered >= 2.5, q_FDR < 0.05.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, apply_bh_fdr
from backtest_audit.indicators import atr_wilder, rsi_wilder, sma
from data_lake.timeframe_aggregator import load_parquet_bars
from degencoder_engine import calculate_ema as ema

ETF_12 = ["SPY", "QQQ", "DIA", "GLD", "TLT", "IEF", "EWG", "EWJ", "EWU", "FXE", "FXY", "DBC"]
CRYPTO_5 = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]

TS_2008_03 = int(datetime(2008, 3, 1, tzinfo=timezone.utc).timestamp())
TS_2021_END = int(datetime(2021, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
TS_2018_01 = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
TS_2022_END = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())


def load_etf_bars(symbols: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for sym in symbols:
        p = AUDIT_CACHE_DIR / f"{sym}_1d.json"
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
            if bars:
                out[sym] = bars
    return out


def compute_metrics(
    trades: List[Tuple[int, float]],
    cost_trades_2x: List[Tuple[int, float]],
) -> Dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0, "wr": 0.0, "pf": 0.0, "exp_r": 0.0, "total_r": 0.0,
            "t_stat": 0.0, "t_clustered": 0.0, "p_val": 1.0, "exp_r_2x_cost": 0.0,
        }
    rets = [r for _, r in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = gw / gl if gl > 1e-12 else (99.0 if gw > 0 else 0.0)
    mean_r = sum(rets) / n
    sd = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / max(n - 1, 1))
    t_stat = (mean_r / (sd / math.sqrt(n))) if sd > 1e-12 else 0.0

    # Datum-geclusterte t-Statistik
    buckets: Dict[int, List[float]] = {}
    for d, r in trades:
        buckets.setdefault(d, []).append(r)
    b_means = [sum(v) / len(v) for v in buckets.values()]
    nb = len(b_means)
    if nb >= 3:
        bm = sum(b_means) / nb
        bsd = math.sqrt(sum((x - bm) ** 2 for x in b_means) / (nb - 1))
        t_cl = (bm / (bsd / math.sqrt(nb))) if bsd > 1e-12 else 0.0
    else:
        t_cl = t_stat

    # Einseitige Normal-Approximation fuer p-Wert (wie in degencoder_ablation)
    p_val = 0.5 * math.erfc(t_cl / math.sqrt(2.0)) if t_cl > 0 else 1.0
    exp_2x = sum(r for _, r in cost_trades_2x) / len(cost_trades_2x) if cost_trades_2x else 0.0

    return {
        "trades": n,
        "wr": round(100.0 * len(wins) / n, 1),
        "pf": round(pf, 3),
        "exp_r": round(mean_r, 3),
        "total_r": round(sum(rets), 2),
        "t_stat": round(t_stat, 2),
        "t_clustered": round(t_cl, 2),
        "p_val": round(p_val, 6),
        "exp_r_2x_cost": round(exp_2x, 3),
    }


# ---------------------------------------------------------------------------
# Einzel-Asset-Strategie-Simulator (STRAT_01, 02, 04, 05, 06)
# ---------------------------------------------------------------------------
def simulate_asset_strategy(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    strat_id: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
) -> Tuple[List[Tuple[int, float]], List[float]]:
    """Simuliert STRAT_01, 02, 04, 05, 06 strikt kausal. Gibt (trades, sl_pcts) zurueck."""
    trades: List[Tuple[int, float]] = []
    sl_pcts: List[float] = []
    eff_cost = cost_rt * cost_mult

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < 250:
            continue
        o = [float(b["o"]) for b in bars]
        h = [float(b["h"]) for b in bars]
        l = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]
        v = [float(b.get("v", 0.0)) for b in bars]
        ts = [int(b["t"]) for b in bars]

        atr14 = atr_wilder(h, l, c, 14)
        sma200 = sma(c, 200) if strat_id == "STRAT_01" else None
        sma20 = sma(c, 20) if strat_id == "STRAT_02" else None
        ema20 = ema(c, 20) if strat_id == "STRAT_04" else None
        ema50 = ema(c, 50) if strat_id == "STRAT_04" else None
        ema200 = ema(c, 200) if strat_id == "STRAT_04" else None
        rsi14 = rsi_wilder(c, 14) if strat_id == "STRAT_06" else None

        # Precompute BBW & rollierender Perzentilrang fuer STRAT_02
        bb_upper = [None] * n
        bbw = [None] * n
        squeeze_ok = [False] * n
        if strat_id == "STRAT_02":
            for t in range(19, n):
                m = sma20[t]
                if m is None or m <= 0:
                    continue
                win = c[t - 19 : t + 1]
                sd = math.sqrt(sum((x - m) ** 2 for x in win) / 20.0)
                bu = m + 2.0 * sd
                bl = m - 2.0 * sd
                bb_upper[t] = bu
                bbw[t] = (bu - bl) / m
            for t in range(140, n):
                if bbw[t] is None:
                    continue
                # Pruefe ob in [t-5..t] mindestens einmal Perzentilrang <= 0.10 im Fenster [k-120..k]
                found = False
                for k in range(t - 5, t + 1):
                    if k < 120 or bbw[k] is None:
                        continue
                    w = [bbw[j] for j in range(k - 120, k + 1) if bbw[j] is not None]
                    if len(w) >= 60:
                        rank = sum(1 for x in w if x <= bbw[k]) / len(w)
                        if rank <= 0.10:
                            found = True
                            break
                squeeze_ok[t] = found

        # Precompute nicht-repaintende 5-Bar-Swing-Lows fuer STRAT_04
        # Ein Swing-Low bei k ist ein lokales Tief in [k-2..k+2], bestaetigt erst bei Bar t >= k+2
        last_confirmed_swing_low: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_04":
            cur_sl_val: Optional[float] = None
            for t in range(4, n):
                k = t - 2
                if l[k] <= l[k - 1] and l[k] <= l[k - 2] and l[k] <= l[k + 1] and l[k] <= l[k + 2]:
                    cur_sl_val = l[k]
                last_confirmed_swing_low[t] = cur_sl_val

        pos = False
        entry_p = sl = tp = init_risk = 0.0
        entry_day = 0
        bars_held = 0
        max_high_since_entry = 0.0
        pending_exit = False

        for t in range(225, n):
            bt = ts[t]
            if bt < start_ts or bt > end_ts:
                if pos and bt > end_ts:
                    # Sauber schliessen bei Ende IS+Val
                    gross_r = (o[t] - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    trades.append((entry_day, gross_r - cost_r))
                    pos = False
                continue

            o_p, h_p, l_p, c_p = o[t], h[t], l[t], c[t]
            a_t = atr14[t]

            if pos:
                bars_held += 1
                # 1. Pending Signal-Exit vom Schluss der Vorbar t-1 zu Open(t)
                if pending_exit:
                    fill = o_p
                    gross_r = (fill - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    trades.append((entry_day, gross_r - cost_r))
                    pos = False
                    pending_exit = False
                    continue

                # 2. Intrabar SL vor allem anderen
                if l_p <= sl:
                    fill = min(o_p, sl)
                    gross_r = (fill - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    trades.append((entry_day, gross_r - cost_r))
                    pos = False
                    continue

                # 3. Intrabar TP (falls STRAT_04)
                if strat_id == "STRAT_04" and h_p >= tp:
                    gross_r = (tp - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    trades.append((entry_day, gross_r - cost_r))
                    pos = False
                    continue

                max_high_since_entry = max(max_high_since_entry, h_p)

                # 4. Close-basierte Exits -> fuer Open(t+1) vormerken
                if strat_id == "STRAT_01":
                    if c_p < min(l[t - 10 : t]):
                        pending_exit = True
                elif strat_id == "STRAT_02":
                    if a_t is not None and c_p < (max_high_since_entry - 3.0 * a_t):
                        pending_exit = True
                    elif bars_held >= 20:
                        pending_exit = True
                elif strat_id == "STRAT_04":
                    if (ema50[t] is not None and c_p < ema50[t]) or bars_held >= 30:
                        pending_exit = True
                elif strat_id == "STRAT_05":
                    if c_p < min(l[t - 20 : t]) or bars_held >= 40:
                        pending_exit = True
                elif strat_id == "STRAT_06":
                    if (rsi14[t] is not None and rsi14[t] > 50.0) or bars_held >= 20:
                        pending_exit = True
                continue

            # Kein Position: Entry-Signal auf Bar s = t - 1 pruefen -> Entry zu Open(t)
            s = t - 1
            if ts[s] < start_ts:
                continue
            a_s = atr14[s]
            if a_s is None or a_s <= 0 or o_p <= 0:
                continue

            sig = False
            sl_cand = 0.0

            if strat_id == "STRAT_01":
                if sma200[s] is not None and sma200[s - 20] is not None:
                    if c[s] > max(h[s - 20 : s]) and c[s] > sma200[s] and sma200[s] > sma200[s - 20]:
                        sig = True
                        sl_cand = o_p - 2.0 * a_s
            elif strat_id == "STRAT_02":
                if squeeze_ok[s] and bb_upper[s] is not None:
                    if c[s] > max(h[s - 20 : s]) and c[s] > bb_upper[s]:
                        sig = True
                        sl_cand = o_p - 1.5 * a_s
            elif strat_id == "STRAT_04":
                if (
                    ema50[s] is not None and ema200[s] is not None and ema20[s] is not None
                    and last_confirmed_swing_low[s] is not None
                ):
                    if ema50[s] > ema200[s] and c[s] > ema200[s]:
                        cnt_below = sum(1 for k in range(s - 4, s + 1) if ema20[k] is not None and l[k] < ema20[k])
                        pl = min(l[s - 5 : s + 1])
                        if cnt_below >= 3 and pl > last_confirmed_swing_low[s] and c[s] > h[s - 1] and c[s] > ema20[s]:
                            cand_sl = pl - 0.25 * a_s
                            if cand_sl < o_p:
                                sig = True
                                sl_cand = cand_sl
            elif strat_id == "STRAT_05":
                rng = h[s] - l[s]
                if rng > 0 and s >= 20:
                    med_vol = statistics.median(v[s - 20 : s])
                    rv = (v[s] / med_vol) if med_vol > 0 else 0.0
                    clv = (c[s] - l[s]) / rng
                    if c[s] > max(h[s - 55 : s]) and rv >= 2.0 and clv >= 0.7:
                        sig = True
                        sl_cand = min(l[s], o_p - 1.5 * a_s)
            elif strat_id == "STRAT_06":
                if rsi14[s] is not None and rsi14[s - 1] is not None:
                    if rsi14[s] < 30.0 and rsi14[s - 1] >= 30.0:
                        sig = True
                        sl_cand = o_p - 2.0 * a_s

            if sig and sl_cand < o_p:
                risk = o_p - sl_cand
                if risk / o_p < 0.002:
                    continue
                pos = True
                entry_p = o_p
                sl = sl_cand
                init_risk = risk
                tp = entry_p + 2.5 * init_risk if strat_id == "STRAT_04" else 0.0
                entry_day = bt // 86400
                bars_held = 0
                max_high_since_entry = h_p
                pending_exit = False
                sl_pcts.append(risk / o_p)

    return trades, sl_pcts


# ---------------------------------------------------------------------------
# Portfolio-Strategie STRAT_03 (Risikoadjustiertes Dual-Momentum auf ETF_12)
# ---------------------------------------------------------------------------
def simulate_dual_momentum_etf(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    irx_bars: List[Dict[str, Any]],
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
) -> Tuple[List[Tuple[int, float]], List[float]]:
    """Simuliert STRAT_03 (wöchentliches Rebalancing, Top-3 mit Top-4-Hysterese, IRX-Hürde)."""
    eff_cost = cost_rt * cost_mult
    # Datum (YYYY-MM-DD) -> Bar-Index pro Symbol
    date_maps: Dict[str, Dict[str, int]] = {}
    all_dates_set = set()
    for sym, bars in bars_by_sym.items():
        dm: Dict[str, int] = {}
        for i, b in enumerate(bars):
            d_str = datetime.fromtimestamp(int(b["t"]), tz=timezone.utc).strftime("%Y-%m-%d")
            dm[d_str] = i
            if start_ts <= int(b["t"]) <= end_ts:
                all_dates_set.add(d_str)
        date_maps[sym] = dm

    irx_map: Dict[str, float] = {}
    for b in irx_bars:
        d_str = datetime.fromtimestamp(int(b["t"]), tz=timezone.utc).strftime("%Y-%m-%d")
        irx_map[d_str] = float(b["c"])

    atr20_by_sym = {
        sym: atr_wilder([float(b["h"]) for b in bars], [float(b["l"]) for b in bars], [float(b["c"]) for b in bars], 20)
        for sym, bars in bars_by_sym.items()
    }

    sorted_dates = sorted(all_dates_set)
    trades: List[Tuple[int, float]] = []
    sl_pcts: List[float] = []
    positions: Dict[str, Dict[str, Any]] = {}
    pending_rebalance = False
    target_buys: List[str] = []
    target_sells: List[str] = []

    for idx_d, d_str in enumerate(sorted_dates):
        dt_obj = datetime.strptime(d_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        day_bucket = int(dt_obj.timestamp()) // 86400

        # 1. Pending Rebalancing zu Open(t) ausfuehren
        if pending_rebalance:
            for sym in target_sells:
                if sym in positions and d_str in date_maps[sym]:
                    bi = date_maps[sym][d_str]
                    fill = float(bars_by_sym[sym][bi]["o"])
                    p = positions.pop(sym)
                    gross_r = (fill - p["entry"]) / p["risk"]
                    cost_r = (p["entry"] * eff_cost) / p["risk"]
                    trades.append((p["day"], gross_r - cost_r))
            for sym in target_buys:
                if sym not in positions and d_str in date_maps[sym]:
                    bi = date_maps[sym][d_str]
                    if bi < 1:
                        continue
                    o_p = float(bars_by_sym[sym][bi]["o"])
                    a20 = atr20_by_sym[sym][bi - 1]
                    if a20 is not None and a20 > 0 and o_p > 0:
                        risk = 3.0 * a20
                        positions[sym] = {
                            "entry": o_p,
                            "sl": o_p - risk,
                            "risk": risk,
                            "day": day_bucket,
                        }
                        sl_pcts.append(risk / o_p)
            pending_rebalance = False
            target_buys = []
            target_sells = []

        # 2. Intrabar Katastrophen-SL pruefen
        for sym in list(positions.keys()):
            if d_str not in date_maps[sym]:
                continue
            bi = date_maps[sym][d_str]
            b = bars_by_sym[sym][bi]
            p = positions[sym]
            if float(b["l"]) <= p["sl"]:
                fill = min(float(b["o"]), p["sl"])
                gross_r = (fill - p["entry"]) / p["risk"]
                cost_r = (p["entry"] * eff_cost) / p["risk"]
                trades.append((p["day"], gross_r - cost_r))
                positions.pop(sym)

        # 3. Woechentliches Rebalancing am letzten Handelstag der Woche (oder naechster Tag hat andere ISO-Woche)
        is_week_end = (idx_d == len(sorted_dates) - 1)
        if not is_week_end:
            next_dt = datetime.strptime(sorted_dates[idx_d + 1], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if next_dt.isocalendar()[:2] != dt_obj.isocalendar()[:2]:
                is_week_end = True

        if is_week_end and idx_d < len(sorted_dates) - 1:
            # Kumulierte IRX-Rendite ueber ~126 Handelstage (IRX ist annualisierter T-Bill-Zins in %)
            irx_rate = irx_map.get(d_str, 0.0) / 100.0
            hurdle_ret = (1.0 + irx_rate) ** (126.0 / 252.0) - 1.0

            scores: List[Tuple[float, str, float]] = []
            for sym in ETF_12:
                if d_str not in date_maps.get(sym, {}):
                    continue
                bi = date_maps[sym][d_str]
                if bi < 127:
                    continue
                bars = bars_by_sym[sym]
                c_now = float(bars[bi]["c"])
                c_126 = float(bars[bi - 126]["c"])
                if c_126 <= 0:
                    continue
                ret_126 = (c_now / c_126) - 1.0
                d_rets = [
                    (float(bars[k]["c"]) / float(bars[k - 1]["c"])) - 1.0
                    for k in range(bi - 125, bi + 1)
                    if float(bars[k - 1]["c"]) > 0
                ]
                if len(d_rets) < 60:
                    continue
                m_dr = sum(d_rets) / len(d_rets)
                sd_dr = math.sqrt(sum((x - m_dr) ** 2 for x in d_rets) / (len(d_rets) - 1))
                if sd_dr <= 1e-9:
                    continue
                score = ret_126 / sd_dr
                scores.append((score, sym, ret_126))

            scores.sort(reverse=True, key=lambda x: x[0])
            top4_syms = {s for _, s, _ in scores[:4]}
            abs_ok = {s: (r > hurdle_ret) for _, s, r in scores}

            sells = [s for s in list(positions.keys()) if (s not in top4_syms) or (not abs_ok.get(s, False))]
            held_after_sell = len(positions) - len(sells)
            buys: List[str] = []
            for _, sym, ret_126 in scores[:3]:
                if sym not in positions and ret_126 > hurdle_ret and (held_after_sell + len(buys)) < 3:
                    buys.append(sym)

            if sells or buys:
                pending_rebalance = True
                target_sells = sells
                target_buys = buys

    return trades, sl_pcts


def main() -> None:
    print("Lade Universen (IS+Val, Holdout gesperrt)...")
    etf_bars = load_etf_bars(ETF_12)
    irx_bars = load_etf_bars(["IRX"]).get("IRX", [])
    crypto_1d = {s: load_parquet_bars(s, "1d") for s in CRYPTO_5}
    crypto_4h = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}

    universes = {
        "ETF_1d": (etf_bars, TS_2008_03, TS_2021_END, 0.0010),
        "CRYPTO_1d": (crypto_1d, TS_2018_01, TS_2022_END, 0.0020),
        "CRYPTO_4h": (crypto_4h, TS_2018_01, TS_2022_END, 0.0020),
    }

    prescreen = json.loads((AUDIT_CACHE_DIR / "opus_strategy_prescreen.json").read_text(encoding="utf-8"))
    candidates = prescreen["candidates"]

    confirmatory_rows: List[Dict[str, Any]] = []
    all_rows: List[Dict[str, Any]] = []

    for cand in candidates:
        cid = cand["id"]
        if cand["pre_screen_decision"] == "EXCLUDE":
            all_rows.append({
                "id": cid,
                "name": cand["name"],
                "category": cand["category"],
                "universe": "ALL",
                "status": "EXCLUDED_PRE_BACKTEST",
                "reason": cand["pre_screen_reason"],
                "metrics": None,
                "gate_pass": False,
            })
            continue

        for u_name in cand["universes"]:
            if u_name not in universes:
                continue
            bars_map, s_ts, e_ts, cost_rt = universes[u_name]
            if cid == "STRAT_03":
                tr1, sl_pcts = simulate_dual_momentum_etf(bars_map, irx_bars, s_ts, e_ts, cost_rt, 1.0)
                tr2, _ = simulate_dual_momentum_etf(bars_map, irx_bars, s_ts, e_ts, cost_rt, 2.0)
            else:
                tr1, sl_pcts = simulate_asset_strategy(bars_map, cid, s_ts, e_ts, cost_rt, 1.0)
                tr2, _ = simulate_asset_strategy(bars_map, cid, s_ts, e_ts, cost_rt, 2.0)

            med_sl_pct = statistics.median(sl_pcts) if sl_pcts else 0.0
            min_req_sl = 10.0 * cost_rt

            # Pre-Check Kostenfragilitaet
            if sl_pcts and med_sl_pct < min_req_sl:
                row = {
                    "id": cid,
                    "name": cand["name"],
                    "category": cand["category"],
                    "universe": u_name,
                    "status": "EXCLUDED_COST_FRAGILITY",
                    "reason": f"Medianer SL-Abstand {med_sl_pct*100:.2f}% < 10x Roundtrip-Kosten ({min_req_sl*100:.2f}%)",
                    "median_sl_pct": round(med_sl_pct * 100, 2),
                    "metrics": compute_metrics(tr1, tr2),
                    "gate_pass": False,
                }
                all_rows.append(row)
                continue

            m = compute_metrics(tr1, tr2)
            row = {
                "id": cid,
                "name": cand["name"],
                "category": cand["category"],
                "universe": u_name,
                "status": "NEGATIVE_CONTROL" if cid == "STRAT_06" else "BACKTESTED",
                "median_sl_pct": round(med_sl_pct * 100, 2),
                **m,
                "gate_pass": False,
            }
            all_rows.append(row)
            if cid != "STRAT_06":
                confirmatory_rows.append(row)

    # BH-FDR nur ueber die konfirmatorische Familie (ohne Negativkontrolle)
    if confirmatory_rows:
        apply_bh_fdr(confirmatory_rows)

    for r in all_rows:
        if r.get("status") == "BACKTESTED":
            q = r.get("q_fdr", 1.0)
            r["gate_pass"] = bool(
                r["trades"] >= 100
                and r["pf"] >= 1.25
                and r["exp_r"] >= 0.12
                and r["exp_r_2x_cost"] > 0.0
                and r["t_clustered"] >= 2.5
                and q < 0.05
            )

    print("\n=== OPUS STRATEGY LAB (IS+Val, Holdout gesperrt) ===")
    for r in all_rows:
        if r["status"] in ("EXCLUDED_PRE_BACKTEST", "EXCLUDED_COST_FRAGILITY"):
            print(f"  {r['id']} | {r['universe']:9s} | {r['status']} -> {r['reason'][:90]}")
        else:
            q_str = f"{r.get('q_fdr', 1.0):.4f}" if "q_fdr" in r else "N/A(NC)"
            print(
                f"  {r['id']} | {r['universe']:9s} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
                f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}) "
                f"t_cl={r['t_clustered']:+5.2f} q={q_str} SL_med={r['median_sl_pct']:.2f}% | GATE={r['gate_pass']}"
            )

    out_p = AUDIT_CACHE_DIR / "opus_strategy_lab_results.json"
    out_p.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "acceptance_criteria": prescreen["acceptance_criteria"],
                "exclusion_criteria": prescreen["exclusion_criteria"],
                "confirmatory_tests_count": len(confirmatory_rows),
                "gate_passers": [r for r in all_rows if r.get("gate_pass")],
                "results": all_rows,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
