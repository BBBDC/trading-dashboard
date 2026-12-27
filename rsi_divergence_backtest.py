#!/usr/bin/env python3
"""
rsi_divergence_backtest.py
==========================
Strikte Zero-Lookahead historische Trade-Simulation für alle v2.1 RSI-Divergenz-Signale
über alle kanonischen Feeds × 6 Timeframes (1h, 4h, 8h, 1D, 3D, 1W).

- Stdlib-only (`/usr/bin/python3`).
- Isolierter tiefer Binance-Cache (`knowledge_base/rsi_div_backtest_cache/`);
  `knowledge_base/rsi_div_cache/` bleibt schreibgeschützt unangetastet!
- Entry strikt bei `bars[confirm_idx + 1]["o"]` (frühestens nach 2 geschlossenen Bestätigungskerzen).
- Pessimistische Intra-Bar-Ausführung: Gap-Check -> SL VOR TP -> TP1/TP2 -> kausales Trailing-SL
  (erst ab Bar `k + 1` aktiv!) -> `MAX_HOLD = 60` Kerzen / `END_OF_DATA`.
- 14 Varianten = 2 SL-Modelle (`STRUCT`, `ATR15`) × 7 Exit-Regeln (Fixed, TP1+BE+TP2, Trail, Pure Trail).
- Realistische Transaktionskosten je Seite (Crypto 10 bps, US-Aktien 5 bps, EU/FX/Futures 8 bps).
- Maximal 1 gleichzeitige Position pro `(feed_key, tf)`.
- Strikter chronologischer IS/OOS-Split (60 % / 40 % je TF anhand globalem 60.-Perzentil `entry_ts`).
- BH-FDR q-Werte über alle 14 Varianten sowie Subgruppen + 1.000× Bootstrap 95%-KI auf OOS `net_exp_r`.

WICHTIG: Verändert NIEMALS Dateien in `strategy_evo_lab/`.
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import rsi_divergence_engine as rde
from db_store import atomic_write_json, file_lock

BT_CACHE_DIR = BASE_DIR / "knowledge_base" / "rsi_div_backtest_cache"
RESULTS_JSON = BASE_DIR / "knowledge_base" / "rsi_div_backtest_results.json"
REPORT_MD = BASE_DIR / "RSI_DIVERGENCE_SIMULATION_REPORT.md"

BINANCE_DEEP_TARGETS = {
    "1h": 2000,
    "4h": 2000,
    "8h": 2000,
    "1D": 1000,
    "3D": 1000,
    "1W": 1000,
}

MAX_HOLD_BARS = 60
COST_BPS_PER_SIDE = {
    "Crypto": 10.0,
    "US Equities": 5.0,
    "EU Equities": 8.0,
    "FX & Futures": 8.0,
}

FLAGSHIP_TICKERS = ("NVDA", "BTCUSDT", "ETHUSDT", "SOLUSDT", "AAPL", "MSFT", "GOOG", "GOOGL", "META", "AMZN", "MU")
FLAGSHIP_MAP = {
    "BTCUSDT": "BTC", "BTC-USD": "BTC", "ETHUSDT": "ETH", "ETH-USD": "ETH",
    "SOLUSDT": "SOL", "SOL-USD": "SOL", "NVDA": "NVDA", "AAPL": "AAPL",
    "MSFT": "MSFT", "GOOG": "GOOG", "GOOGL": "GOOG", "META": "META",
    "AMZN": "AMZN", "MU": "MU",
}


@dataclass(frozen=True)
class ExitVariant:
    variant_id: str
    sl_model: str       # "STRUCT" | "ATR15"
    exit_rule: str
    tp1_r: Optional[float]
    tp1_weight: float
    move_be_on_tp1: bool
    tp2_r: Optional[float]
    trail_atr_mult: Optional[float]
    pure_trail_be_r: Optional[float] = None


def build_variants() -> List[ExitVariant]:
    rules = [
        ("FIXED_2R_ALL", None, 0.0, False, 2.0, None, None),
        ("FIXED_1R_2R", 1.0, 0.5, False, 2.0, None, None),
        ("TP1_1R_BE_TP2_2.5R", 1.0, 0.5, True, 2.5, None, None),
        ("TP1_1.5R_BE_TP2_3R", 1.5, 0.5, True, 3.0, None, None),
        ("TP1_1R_BE_TRAIL_2ATR", 1.0, 0.5, True, None, 2.0, None),
        ("TP1_1R_BE_TRAIL_2ATR_CAP4R", 1.0, 0.5, True, 4.0, 2.0, None),
        ("PURE_TRAIL_2ATR", None, 0.0, False, None, 2.0, 1.0),
    ]
    out: List[ExitVariant] = []
    for sl_m in ("STRUCT", "ATR15"):
        for rname, tp1, tp1_w, be_tp1, tp2, trail_m, pure_be in rules:
            out.append(ExitVariant(
                variant_id=f"{sl_m}__{rname}",
                sl_model=sl_m,
                exit_rule=rname,
                tp1_r=tp1,
                tp1_weight=tp1_w,
                move_be_on_tp1=be_tp1,
                tp2_r=tp2,
                trail_atr_mult=trail_m,
                pure_trail_be_r=pure_be,
            ))
    return out


VARIANTS = build_variants()


def classify_asset_class(effective_provider: str, effective_ticker: str, primary_symbol: str) -> str:
    prov = (effective_provider or "").lower()
    tk = (effective_ticker or "").upper()
    sym = (primary_symbol or "").upper()
    if prov == "binance" or tk.endswith("-USD") or tk.endswith("-BTC") or (tk.endswith("-EUR") and prov == "yahoo"):
        return "Crypto"
    if tk.endswith("=X") or tk.endswith("=F"):
        return "FX & Futures"
    if tk.endswith(".DE") or sym.startswith(("XETR:", "TRADEGATE:", "EURONEXT:", "LSE:", "SIX:")):
        return "EU Equities"
    if sym.startswith(("NASDAQ:", "NYSE:", "AMEX:", "BATS:")):
        return "US Equities"
    return "FX & Futures"


def fetch_binance_deep_closed_bars(
    clean_symbol: str,
    interval: str,
    target_bars: int,
    now_ts: int,
    cache_dir: Path = BT_CACHE_DIR,
) -> Tuple[List[Dict[str, Any]], str]:
    """Lädt tiefe geschlossene Binance-Klines (max 2 API-Aufrufe à <=1000 Bars) in isolierten Cache."""
    b_tf = rde.BINANCE_TF_MAP.get(interval)
    if not b_tf:
        return [], "unsupported"
    cfile = cache_dir / f"binance_deep_{rde._safe_filename(clean_symbol)}_{interval}_{target_bars}.json"
    if cfile.exists():
        try:
            d = json.loads(cfile.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("bars"), list) and len(d["bars"]) >= 80:
                return rde.sanitize_bars(d["bars"], strip_flat_zero_vol=False), "bt_cache"
        except Exception:
            pass

    now_ms = int(now_ts) * 1000
    all_bars: List[Dict[str, Any]] = []
    end_ms: Optional[int] = None
    remaining = int(target_bars)
    calls = 0

    while remaining > 0 and calls < 2:
        lim = min(1000, remaining)
        params = f"symbol={urllib.parse.quote(clean_symbol)}&interval={b_tf}&limit={lim}"
        if end_ms is not None:
            params += f"&endTime={int(end_ms)}"
        url = f"https://api.binance.com/api/v3/klines?{params}"
        try:
            data, code = rde._http_get_json(url, timeout=10.0, retries=1)
        except Exception:
            break
        calls += 1
        if code == 400 or not isinstance(data, list) or not data:
            break
        batch: List[Dict[str, Any]] = []
        for row in data:
            if int(row[6]) > now_ms:
                continue
            batch.append({
                "t": int(row[0]) // 1000,
                "o": float(row[1]),
                "h": float(row[2]),
                "l": float(row[3]),
                "c": float(row[4]),
                "v": float(row[5]),
                "dur_frac": 1.0,
            })
        if not batch:
            break
        all_bars.extend(batch)
        oldest_open_ms = int(data[0][0])
        end_ms = oldest_open_ms - 1
        remaining -= len(batch)
        if len(data) < lim:
            break
        time.sleep(0.15)

    bars = rde.sanitize_bars(all_bars, strip_flat_zero_vol=False)
    if bars:
        cache_dir.mkdir(parents=True, exist_ok=True)
        with file_lock(cfile):
            atomic_write_json(cfile, {
                "provider": "binance",
                "ticker": clean_symbol,
                "interval": interval,
                "fetched_at": int(now_ts),
                "bars": bars,
            }, indent=None)
        return bars, "binance_deep"
    return [], "error"


def simulate_trade(
    bars: Sequence[Dict[str, Any]],
    atr_vals: Sequence[Optional[float]],
    div_event: Dict[str, Any],
    variant: ExitVariant,
    cost_bps_per_side: float,
    max_hold_bars: int = MAX_HOLD_BARS,
) -> Optional[Dict[str, Any]]:
    """
    Exakte, streng kausale Einzelsignal-Simulation:
    - Entry: `bars[confirm_idx + 1]["o"]`
    - Reihenfolge je Bar k:
        1) Gap-Check gegen `active_sl` (Fill zum `open`)
        2) Pessimistisch: SL vor TP (Fill zu `active_sl`)
        3) TP1 / TP2 (konservativ zum Limit-Preis, kein positiver Gap-Bonus)
        4) Kausales Trail-/BE-Update am Bar-Ende (aktiv erst ab Bar `k + 1`!)
        5) Max-Hold (`max_hold_bars` Kerzen) oder `END_OF_DATA` zum `close`
    """
    confirm_idx = int(div_event["confirm_idx"])
    entry_idx = confirm_idx + 1
    if entry_idx >= len(bars):
        return None
    atr_sig = atr_vals[confirm_idx]
    if atr_sig is None or not math.isfinite(float(atr_sig)) or float(atr_sig) <= 0.0:
        return None
    atr_val = float(atr_sig)

    entry_px = float(bars[entry_idx]["o"])
    if not math.isfinite(entry_px) or entry_px <= 0.0:
        return None

    direction = 1 if div_event["direction"] == "BULL" else -1
    if variant.sl_model == "STRUCT":
        raw_sl = float(div_event["p2_price"]) - direction * 0.5 * atr_val
        if (direction == 1 and entry_px <= raw_sl) or (direction == -1 and entry_px >= raw_sl):
            return None  # bereits ausgestoppt bevor Entry moeglich
        raw_risk = abs(entry_px - raw_sl)
        risk_dist = min(3.5 * atr_val, max(0.8 * atr_val, raw_risk))
        init_sl = entry_px - direction * risk_dist
    else:  # ATR15
        risk_dist = 1.5 * atr_val
        init_sl = entry_px - direction * risk_dist

    if not math.isfinite(risk_dist) or risk_dist <= 0.0:
        return None

    tp1_px = (entry_px + direction * variant.tp1_r * risk_dist) if variant.tp1_r is not None else None
    tp2_px = (entry_px + direction * variant.tp2_r * risk_dist) if variant.tp2_r is not None else None

    active_sl = init_sl
    sl_tag = "SL"
    rem_weight = 1.0
    tp1_hit = False
    trail_active = False
    mfe_px = entry_px
    legs: List[Tuple[float, float]] = []
    exit_reason = "END_OF_DATA"
    exit_idx = len(bars) - 1

    last_k = min(len(bars) - 1, entry_idx + max_hold_bars - 1)
    for k in range(entry_idx, last_k + 1):
        b = bars[k]
        bo, bh, bl, bc = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])

        # 1. Gap-Check gegen aktiven SL
        if (direction == 1 and bo <= active_sl) or (direction == -1 and bo >= active_sl):
            legs.append((rem_weight, bo))
            rem_weight = 0.0
            exit_reason = f"{sl_tag}_GAP"
            exit_idx = k
            break

        # 2. Pessimistisch: SL vor TP auf derselben Kerze
        if (direction == 1 and bl <= active_sl) or (direction == -1 and bh >= active_sl):
            legs.append((rem_weight, active_sl))
            rem_weight = 0.0
            exit_reason = sl_tag
            exit_idx = k
            break

        # 3. TP1 / TP2 (Fill konservativ zum Limitpreis; BE/Trail greift erst ab Bar k+1!)
        if tp1_px is not None and not tp1_hit:
            if (direction == 1 and bh >= tp1_px) or (direction == -1 and bl <= tp1_px):
                w1 = min(rem_weight, variant.tp1_weight)
                legs.append((w1, tp1_px))
                rem_weight -= w1
                tp1_hit = True
                if rem_weight <= 1e-12:
                    exit_reason = "TP1"
                    exit_idx = k
                    break

        can_tp2 = (tp2_px is not None) and (tp1_hit or tp1_px is None)
        if can_tp2 and tp2_px is not None:
            if (direction == 1 and bh >= tp2_px) or (direction == -1 and bl <= tp2_px):
                legs.append((rem_weight, tp2_px))
                rem_weight = 0.0
                exit_reason = "TP2"
                exit_idx = k
                break

        # 4. Kausales BE-/Trailing-SL-Update am Ende von Bar k (aktiv erst ab Bar k+1!)
        if direction == 1:
            if bh > mfe_px:
                mfe_px = bh
        else:
            if bl < mfe_px:
                mfe_px = bl

        mfe_r = direction * (mfe_px - entry_px) / risk_dist
        atr_k = atr_vals[k]

        if variant.move_be_on_tp1 and tp1_hit:
            if (direction == 1 and entry_px > active_sl) or (direction == -1 and entry_px < active_sl):
                active_sl = entry_px
                sl_tag = "BE"

        if variant.pure_trail_be_r is not None and mfe_r >= variant.pure_trail_be_r:
            trail_active = True
            if (direction == 1 and entry_px > active_sl) or (direction == -1 and entry_px < active_sl):
                active_sl = entry_px
                sl_tag = "BE"

        if variant.trail_atr_mult is not None and (tp1_hit or trail_active):
            if atr_k is not None and math.isfinite(float(atr_k)) and float(atr_k) > 0.0:
                cand_sl = mfe_px - direction * variant.trail_atr_mult * float(atr_k)
                if (direction == 1 and cand_sl > active_sl) or (direction == -1 and cand_sl < active_sl):
                    active_sl = cand_sl
                    sl_tag = "TRAIL"

        # 5. Max-Hold / End-of-Data
        if k == last_k:
            legs.append((rem_weight, bc))
            rem_weight = 0.0
            exit_idx = k
            exit_reason = "MAX_HOLD" if (k == entry_idx + max_hold_bars - 1 and k < len(bars) - 1) else "END_OF_DATA"
            break

    cost_side = cost_bps_per_side / 10000.0
    gross_r = sum(w * direction * (px - entry_px) / risk_dist for w, px in legs)
    cost_r = (cost_side * entry_px + sum(w * cost_side * px for w, px in legs)) / risk_dist
    net_r = gross_r - cost_r

    return {
        "entry_idx": entry_idx,
        "exit_idx": exit_idx,
        "entry_ts": int(bars[entry_idx]["t"]),
        "exit_ts": int(bars[exit_idx]["t"]),
        "entry_px": entry_px,
        "risk_dist": risk_dist,
        "risk_pct": (risk_dist / entry_px) * 100.0,
        "bars_held": (exit_idx - entry_idx) + 1,
        "tp1_hit": tp1_hit,
        "exit_reason": exit_reason,
        "gross_r": gross_r,
        "cost_r": cost_r,
        "net_r": net_r,
        "type": div_event["type"],
        "direction": div_event["direction"],
        "strength": div_event["strength"],
        "score": int(div_event["score"]),
        "trend_aligned": bool(div_event.get("trend_aligned", True)),
    }


def _normal_two_sided_p(t_stat: float) -> float:
    return math.erfc(abs(t_stat) / math.sqrt(2.0))


def bh_fdr_adjust(p_values: Sequence[float]) -> List[float]:
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda x: x[1])
    q_out = [1.0] * m
    prev_q = 1.0
    for rank_rev in range(m - 1, -1, -1):
        orig_i, pv = indexed[rank_rev]
        rank = rank_rev + 1
        q = min(prev_q, (float(pv) * m) / rank)
        q_out[orig_i] = min(1.0, max(0.0, q))
        prev_q = q_out[orig_i]
    return q_out


def bootstrap_mean_ci(values: Sequence[float], n_boot: int = 1000, seed: int = 42) -> Tuple[float, float]:
    n = len(values)
    if n == 0:
        return (0.0, 0.0)
    if n == 1:
        v = float(values[0])
        return (v, v)
    rng = random.Random(seed)
    means: List[float] = []
    for _ in range(n_boot):
        s = 0.0
        for _ in range(n):
            s += values[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    lo_i = max(0, int(0.025 * n_boot))
    hi_i = min(n_boot - 1, int(0.975 * n_boot))
    return (means[lo_i], means[hi_i])


def summarize_trades(trades: Sequence[Dict[str, Any]], with_bootstrap: bool = False, boot_seed: int = 42) -> Dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "n_trades": 0, "win_rate_pct": 0.0, "gross_exp_r": 0.0, "cost_avg_r": 0.0,
            "net_exp_r": 0.0, "profit_factor": 0.0, "total_net_r": 0.0, "max_dd_r": 0.0,
            "avg_bars_held": 0.0, "t_stat": 0.0, "p_value": 1.0,
            "ci95_lo": 0.0, "ci95_hi": 0.0, "exit_reasons": {},
        }
    nets = [float(t["net_r"]) for t in trades]
    grosses = [float(t["gross_r"]) for t in trades]
    costs = [float(t["cost_r"]) for t in trades]
    wins = sum(1 for x in nets if x > 0.0)
    sum_pos = sum(x for x in nets if x > 0.0)
    sum_neg = abs(sum(x for x in nets if x < 0.0))
    pf = (sum_pos / sum_neg) if sum_neg > 1e-12 else (99.9 if sum_pos > 0 else 0.0)

    mean_n = sum(nets) / n
    if n >= 2:
        var = sum((x - mean_n) ** 2 for x in nets) / (n - 1)
        sd = math.sqrt(max(0.0, var))
        t_stat = (mean_n / (sd / math.sqrt(n))) if sd > 1e-12 else 0.0
    else:
        t_stat = 0.0
    p_val = _normal_two_sided_p(t_stat)

    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in sorted(trades, key=lambda x: (x["exit_ts"], x["entry_ts"])):
        eq += float(t["net_r"])
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd

    reasons: Dict[str, int] = {}
    for t in trades:
        r = str(t["exit_reason"])
        reasons[r] = reasons.get(r, 0) + 1

    ci_lo, ci_hi = bootstrap_mean_ci(nets, n_boot=1000, seed=boot_seed) if with_bootstrap else (0.0, 0.0)
    return {
        "n_trades": n,
        "win_rate_pct": round((wins / n) * 100.0, 2),
        "gross_exp_r": round(sum(grosses) / n, 4),
        "cost_avg_r": round(sum(costs) / n, 4),
        "net_exp_r": round(mean_n, 4),
        "profit_factor": round(pf, 3),
        "total_net_r": round(sum(nets), 2),
        "max_dd_r": round(max_dd, 2),
        "avg_bars_held": round(sum(int(t["bars_held"]) for t in trades) / n, 1),
        "t_stat": round(t_stat, 3),
        "p_value": round(p_val, 5),
        "ci95_lo": round(ci_lo, 4),
        "ci95_hi": round(ci_hi, 4),
        "exit_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
    }


def _load_one_feed_history(feed: Dict[str, Any], now_ts: int) -> Dict[str, Any]:
    prov = feed["provider"]
    ticker = feed["feed_ticker"]
    bars_by_tf: Dict[str, List[Dict[str, Any]]] = {}
    sources: Dict[str, str] = {}
    eff_prov = prov
    eff_tk = ticker

    if prov == "binance":
        got_any = False
        for tf in rde.ALL_TIMEFRAMES:
            bars, src = fetch_binance_deep_closed_bars(ticker, tf, BINANCE_DEEP_TARGETS[tf], now_ts)
            if bars:
                got_any = True
                bars_by_tf[tf] = bars
                sources[tf] = src
        if not got_any:
            bmap, eff_prov, eff_tk = rde.load_clean_bars_for_feed(feed, rde.ALL_TIMEFRAMES, now_ts=now_ts, refresh=False)
            for tf, (bars, src) in bmap.items():
                if bars:
                    bars_by_tf[tf] = bars
                    sources[tf] = src
    else:
        bmap, eff_prov, eff_tk = rde.load_clean_bars_for_feed(feed, rde.ALL_TIMEFRAMES, now_ts=now_ts, refresh=False)
        for tf, (bars, src) in bmap.items():
            if bars:
                bars_by_tf[tf] = bars
                sources[tf] = src

    asset_class = classify_asset_class(eff_prov, eff_tk, feed["primary_symbol"])
    flagship = FLAGSHIP_MAP.get(eff_tk.upper()) or FLAGSHIP_MAP.get(feed["primary_symbol"].split(":")[-1].upper())
    return {
        "feed_key": feed["feed_key"],
        "symbol": feed["primary_symbol"],
        "display_name": feed["display_name"],
        "effective_provider": eff_prov,
        "effective_ticker": eff_tk,
        "asset_class": asset_class,
        "flagship": flagship,
        "bars_by_tf": bars_by_tf,
        "sources": sources,
    }


def _percentile_60(sorted_vals: Sequence[int]) -> int:
    if not sorted_vals:
        return 0
    idx = min(len(sorted_vals) - 1, max(0, int(0.60 * len(sorted_vals))))
    return int(sorted_vals[idx])


def run_backtest(max_workers: int = 4) -> Dict[str, Any]:
    t0 = time.time()
    now_ts = int(time.time())
    feeds = rde.build_canonical_universe()

    # 1. Lade alle Historien (Yahoo aus Cache, Binance tief in isoliertem bt_cache)
    loaded: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as ex:
        futs = [ex.submit(_load_one_feed_history, f, now_ts) for f in feeds]
        for fut in as_completed(futs):
            loaded.append(fut.result())

    # 2. Detektiere Divergenzen exakt einmal je (feed_key, tf) & bestimme globalen 60/40 IS/OOS Split je TF
    series_pool: List[Dict[str, Any]] = []
    entry_ts_by_tf: Dict[str, List[int]] = {tf: [] for tf in rde.ALL_TIMEFRAMES}
    coverage_summary: Dict[str, Dict[str, Any]] = {}
    binance_deep_stats = {"ok_series": 0, "failed_series": 0, "total_binance_feeds": 0}
    binance_deep_stats["total_binance_feeds"] = sum(1 for x in loaded if x["effective_provider"] == "binance")

    for rec in loaded:
        for tf, src in rec["sources"].items():
            if src in ("binance_deep", "bt_cache"):
                binance_deep_stats["ok_series"] += 1
        if rec["effective_provider"] == "binance":
            for tf in rde.ALL_TIMEFRAMES:
                if rec["sources"].get(tf) not in ("binance_deep", "bt_cache"):
                    binance_deep_stats["failed_series"] += 1

        cost_bps = COST_BPS_PER_SIDE[rec["asset_class"]]
        for tf in rde.ALL_TIMEFRAMES:
            bars = rec["bars_by_tf"].get(tf) or []
            if len(bars) < rde.DEFAULT_DIV_CONFIG.min_warmup_bars:
                continue
            divs = rde.detect_rsi_divergences(bars)
            if not divs:
                continue
            atr_vals = rde.wilder_atr(bars, rde.DEFAULT_DIV_CONFIG.atr_period)
            divs_chrono = sorted(divs, key=lambda d: (int(d["confirm_idx"]), -int(d["score"])))
            for d in divs_chrono:
                e_idx = int(d["confirm_idx"]) + 1
                if e_idx < len(bars):
                    entry_ts_by_tf[tf].append(int(bars[e_idx]["t"]))
            series_pool.append({
                "feed_key": rec["feed_key"],
                "symbol": rec["symbol"],
                "display_name": rec["display_name"],
                "effective_ticker": rec["effective_ticker"],
                "asset_class": rec["asset_class"],
                "flagship": rec["flagship"],
                "cost_bps": cost_bps,
                "tf": tf,
                "bars": bars,
                "atr_vals": atr_vals,
                "divs": divs_chrono,
            })

    t_split_by_tf: Dict[str, int] = {}
    for tf in rde.ALL_TIMEFRAMES:
        vals = sorted(entry_ts_by_tf[tf])
        t_split_by_tf[tf] = _percentile_60(vals)
        n_feeds_tf = sum(1 for r in loaded if len(r["bars_by_tf"].get(tf) or []) >= 80)
        lens = sorted(len(r["bars_by_tf"][tf]) for r in loaded if len(r["bars_by_tf"].get(tf) or []) >= 80)
        min_t = min((r["bars_by_tf"][tf][0]["t"] for r in loaded if len(r["bars_by_tf"].get(tf) or []) >= 80), default=0)
        max_t = max((r["bars_by_tf"][tf][-1]["t"] for r in loaded if len(r["bars_by_tf"].get(tf) or []) >= 80), default=0)
        coverage_summary[tf] = {
            "feeds": n_feeds_tf,
            "med_bars": lens[len(lens) // 2] if lens else 0,
            "span_start": datetime.fromtimestamp(min_t, tz=timezone.utc).strftime("%Y-%m-%d") if min_t else "-",
            "span_end": datetime.fromtimestamp(max_t, tz=timezone.utc).strftime("%Y-%m-%d") if max_t else "-",
            "t_split_utc": datetime.fromtimestamp(t_split_by_tf[tf], tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if t_split_by_tf[tf] else "-",
            "candidate_signals": len(vals),
        }

    # 3. Simuliere alle 14 Varianten mit 1-Position-pro-(feed_key, tf)-Regel
    variant_trades: Dict[str, List[Dict[str, Any]]] = {}
    variant_skipped_stopped: Dict[str, int] = {}
    variant_skipped_overlap: Dict[str, int] = {}
    variant_summaries: List[Dict[str, Any]] = []

    for vi, var in enumerate(VARIANTS):
        all_t: List[Dict[str, Any]] = []
        skipped_stop = 0
        skipped_ov = 0
        for s in series_pool:
            tf = s["tf"]
            split_ts = t_split_by_tf[tf]
            last_exit_idx = -1
            for d in s["divs"]:
                e_idx = int(d["confirm_idx"]) + 1
                if e_idx >= len(s["bars"]):
                    continue
                if e_idx <= last_exit_idx:
                    skipped_ov += 1
                    continue
                res = simulate_trade(s["bars"], s["atr_vals"], d, var, s["cost_bps"], max_hold_bars=MAX_HOLD_BARS)
                if res is None:
                    skipped_stop += 1
                    continue
                last_exit_idx = int(res["exit_idx"])
                res["tf"] = tf
                res["asset_class"] = s["asset_class"]
                res["flagship"] = s["flagship"]
                res["symbol"] = s["symbol"]
                res["display_name"] = s["display_name"]
                res["feed_key"] = s["feed_key"]
                res["is_oos"] = int(res["entry_ts"]) > split_ts
                all_t.append(res)

        variant_trades[var.variant_id] = all_t
        variant_skipped_stopped[var.variant_id] = skipped_stop
        variant_skipped_overlap[var.variant_id] = skipped_ov

        is_t = [t for t in all_t if not t["is_oos"]]
        oos_t = [t for t in all_t if t["is_oos"]]
        variant_summaries.append({
            "variant_id": var.variant_id,
            "sl_model": var.sl_model,
            "exit_rule": var.exit_rule,
            "skipped_already_stopped": skipped_stop,
            "skipped_overlap": skipped_ov,
            "is": summarize_trades(is_t, with_bootstrap=False),
            "oos": summarize_trades(oos_t, with_bootstrap=True, boot_seed=100 + vi),
            "all": summarize_trades(all_t, with_bootstrap=False),
        })

    # BH-FDR über die 14 Varianten (getrennt für IS und OOS)
    q_is = bh_fdr_adjust([v["is"]["p_value"] for v in variant_summaries])
    q_oos = bh_fdr_adjust([v["oos"]["p_value"] for v in variant_summaries])
    for v, qi, qo in zip(variant_summaries, q_is, q_oos):
        v["is"]["q_fdr"] = round(qi, 5)
        v["oos"]["q_fdr"] = round(qo, 5)

    # Strikte Auswahl: Rank #1 NUR nach IS net_exp_r!
    ranked_is = sorted(variant_summaries, key=lambda v: v["is"]["net_exp_r"], reverse=True)
    is_winner_id = ranked_is[0]["variant_id"]
    baseline_id = "STRUCT__FIXED_2R_ALL"

    def _build_oos_breakdowns(vid: str) -> Dict[str, Dict[str, Dict[str, Any]]]:
        oos_t = [t for t in variant_trades[vid] if t["is_oos"]]
        groups = {
            "quality": [
                ("ALL", lambda t: True),
                ("STARK", lambda t: t["strength"] == "STARK"),
                ("STANDARD", lambda t: t["strength"] == "STANDARD"),
                ("trend_aligned=True", lambda t: t["trend_aligned"]),
                ("trend_aligned=False", lambda t: not t["trend_aligned"]),
            ],
            "type": [(dt, lambda t, d=dt: t["type"] == d) for dt in ("REG_BULL", "HID_BULL", "REG_BEAR", "HID_BEAR")],
            "timeframe": [(tf, lambda t, x=tf: t["tf"] == x) for tf in rde.ALL_TIMEFRAMES],
            "asset_class": [(ac, lambda t, x=ac: t["asset_class"] == x) for ac in ("Crypto", "US Equities", "EU Equities", "FX & Futures")],
            "flagship": [(fl, lambda t, x=fl: t["flagship"] == x) for fl in ("NVDA", "BTC", "ETH", "SOL", "AAPL", "MSFT", "GOOG", "META", "AMZN", "MU")],
        }
        out_bd: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for gname, specs in groups.items():
            rows: List[Tuple[str, Dict[str, Any]]] = []
            for label, pred in specs:
                sub = [t for t in oos_t if pred(t)]
                rows.append((label, summarize_trades(sub, with_bootstrap=(len(sub) >= 10), boot_seed=42)))
            qs = bh_fdr_adjust([r[1]["p_value"] for r in rows])
            gdict: Dict[str, Dict[str, Any]] = {}
            for (label, st), qv in zip(rows, qs):
                st["q_fdr"] = round(qv, 5)
                gdict[label] = st
            out_bd[gname] = gdict
        return out_bd

    result = {
        "schema_version": "rsi_div_backtest_v1.0",
        "generated_at_utc": datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_sec": round(time.time() - t0, 2),
        "canonical_feeds": len(loaded),
        "binance_deep_stats": binance_deep_stats,
        "cost_bps_per_side": COST_BPS_PER_SIDE,
        "max_hold_bars": MAX_HOLD_BARS,
        "is_oos_split": "60% IS / 40% OOS global chronological entry_ts per TF",
        "coverage_by_tf": coverage_summary,
        "is_winner_id": is_winner_id,
        "baseline_id": baseline_id,
        "variants_ranked_by_is": ranked_is,
        "oos_breakdowns": {
            is_winner_id: _build_oos_breakdowns(is_winner_id),
            baseline_id: _build_oos_breakdowns(baseline_id),
        },
    }
    return result


def render_markdown_report(res: Dict[str, Any]) -> str:
    win_id = res["is_winner_id"]
    base_id = res["baseline_id"]
    lines: List[str] = [
        "# RSI-Divergenz Trade-Simulation (v2.1 Signale, SL / TP1 / TP2 / Trailing-SL)",
        "",
        f"- **Stand (UTC):** `{res['generated_at_utc']}` | **Laufzeit:** `{res['elapsed_sec']} s` | **Feeds:** `{res['canonical_feeds']}`",
        f"- **Binance Deep-Fetch:** `{res['binance_deep_stats']['ok_series']}` Serien OK, `{res['binance_deep_stats']['failed_series']}` fehlgeschlagen (von `{res['binance_deep_stats']['total_binance_feeds']}` Binance-Feeds)",
        f"- **Ausführung:** Entry `bars[confirm_idx+1].open` · Gap-Check -> **SL vor TP** -> TP1/TP2 (Limit) -> kausales Trail/BE ab Bar `k+1` · `MAX_HOLD = {res['max_hold_bars']}` Kerzen · max. `1` Trade je `(feed, TF)`",
        f"- **Kosten je Seite:** Crypto `10 bps` (0,20 % RT) · US-Aktien `5 bps` (0,10 % RT) · EU/FX/Futures `8 bps` (0,16 % RT)",
        f"- **IS/OOS-Split:** {res['is_oos_split']} · **IS-Gewinner (eingefroren für OOS):** `{win_id}` · **Baseline:** `{base_id}`",
        "",
        "> **Hinweis zu Überanpassung:** Der Gewinner wird ausschließlich im In-Sample-Teil (IS 60 %) gewählt und unverändert im Out-of-Sample-Teil (OOS 40 %) geprüft. Ein echter handelbarer Vorteil erfordert positives OOS `net_exp_r`, ein Bootstrap-95%-KI > 0 und ein BH-FDR `q_fdr <= 0,05`.",
        "",
        "## 1. Datengrundlage & IS/OOS-Trennung je Timeframe",
        "",
        "| TF | Feeds | Median-Bars | Zeitraum | IS/OOS-Schnitt (UTC) | Kandidaten-Signale |",
        "|---|---:|---:|---|---|---:|",
    ]
    for tf in rde.ALL_TIMEFRAMES:
        c = res["coverage_by_tf"][tf]
        lines.append(f"| `{tf}` | {c['feeds']} | {c['med_bars']} | {c['span_start']} .. {c['span_end']} | `{c['t_split_utc']}` | {c['candidate_signals']} |")

    lines.extend([
        "",
        "## 2. Alle 14 Exit-Varianten (sortiert nach IS `net_exp_r`)",
        "",
        "| Rang | Variante | IS n | IS Win% | IS Net-R | IS PF | IS q(FDR) | OOS n | OOS Win% | OOS Gross-R | OOS Kosten-R | **OOS Net-R** | OOS 95%-KI | OOS PF | OOS MaxDD | OOS q(FDR) |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ])
    for idx, v in enumerate(res["variants_ranked_by_is"], 1):
        si, so = v["is"], v["oos"]
        mark = " 🏆" if v["variant_id"] == win_id else (" ⭐" if v["variant_id"] == base_id else "")
        lines.append(
            f"| {idx} | `{v['variant_id']}`{mark} | {si['n_trades']} | {si['win_rate_pct']:.1f}% | {si['net_exp_r']:+.4f} | {si['profit_factor']:.2f} | {si['q_fdr']:.3f} | "
            f"{so['n_trades']} | {so['win_rate_pct']:.1f}% | {so['gross_exp_r']:+.4f} | {so['cost_avg_r']:.4f} | **{so['net_exp_r']:+.4f}** | "
            f"[{so['ci95_lo']:+.4f}, {so['ci95_hi']:+.4f}] | {so['profit_factor']:.2f} | {so['max_dd_r']:.1f}R | {so['q_fdr']:.3f} |"
        )

    lines.extend(["", "### Exit-Gründe (OOS) & Haltedauer", ""])
    lines.append("| Variante | Ø Haltedauer | Skipped (already stopped / overlap) | Exit-Gründe (OOS) |")
    lines.append("|---|---:|---|---|")
    for v in res["variants_ranked_by_is"]:
        er = ", ".join(f"{k}:{val}" for k, val in v["oos"]["exit_reasons"].items())
        lines.append(f"| `{v['variant_id']}` | {v['oos']['avg_bars_held']:.1f} Bars | {v['skipped_already_stopped']} / {v['skipped_overlap']} | {er} |")

    def _emit_bd(vid: str, title: str) -> None:
        bd = res["oos_breakdowns"][vid]
        lines.extend(["", f"## {title}: `{vid}` (nur OOS)"])
        for gname, gtitle in [
            ("quality", "Signalqualität & Trend-Alignment"),
            ("type", "Divergenz-Typ"),
            ("timeframe", "Timeframe"),
            ("asset_class", "Asset-Klasse"),
            ("flagship", "Flagship-Assets (kleine Stichproben beachten!)"),
        ]:
            lines.extend([
                "",
                f"### {gtitle}",
                "",
                "| Gruppe | n | Win% | Gross-R | Kosten-R | **Net-R** | 95%-KI | PF | Total-R | MaxDD | q(FDR) |",
                "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|",
            ])
            for label, st in bd[gname].items():
                ci_s = f"[{st['ci95_lo']:+.4f}, {st['ci95_hi']:+.4f}]" if st["n_trades"] >= 10 else "–"
                lines.append(
                    f"| `{label}` | {st['n_trades']} | {st['win_rate_pct']:.1f}% | {st['gross_exp_r']:+.4f} | {st['cost_avg_r']:.4f} | "
                    f"**{st['net_exp_r']:+.4f}** | {ci_s} | {st['profit_factor']:.2f} | {st['total_net_r']:+.1f}R | {st['max_dd_r']:.1f}R | {st['q_fdr']:.3f} |"
                )

    _emit_bd(win_id, "3. OOS-Aufschlüsselung IS-Gewinner")
    if base_id != win_id:
        _emit_bd(base_id, "4. OOS-Aufschlüsselung Baseline")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    res = run_backtest(max_workers=4)
    RESULTS_JSON.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(RESULTS_JSON):
        atomic_write_json(RESULTS_JSON, res, indent=2)
    rde.write_text_atomic(REPORT_MD, render_markdown_report(res))
    win = next(v for v in res["variants_ranked_by_is"] if v["variant_id"] == res["is_winner_id"])
    print(json.dumps({
        "elapsed_sec": res["elapsed_sec"],
        "canonical_feeds": res["canonical_feeds"],
        "binance_deep_stats": res["binance_deep_stats"],
        "is_winner_id": res["is_winner_id"],
        "is_winner_is": win["is"],
        "is_winner_oos": win["oos"],
        "report_md": str(REPORT_MD),
        "results_json": str(RESULTS_JSON),
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
