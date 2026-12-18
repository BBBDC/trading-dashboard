#!/usr/bin/env python3
"""
backtest_audit/run_htf_event_study.py
=====================================
Event-Study fuer Stufe 1 ("HTF Reversal Watch") auf 1D, 3D und 1W
(ETFs 2008-2021 & Krypto 2018-2022; Holdouts strikt gesperrt).
Misst: Anzahl Events, Forward-Returns (20/60/120 1D-Bars), MAE, MFE und EMA233-Reclaim-Rate.
"""

import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from degencoder_ablation import (
    AUDIT_CACHE_DIR,
    BT_CACHE_DIR,
    CRYPTO_UNIVERSE,
    ETF_UNIVERSE,
    compute_causal_block_signals,
)
from indicators import atr_wilder
from run_htf_reversal_is_val import compute_causal_swings, ema_series, load_bars

ETF_START = int(datetime(2008, 3, 1, tzinfo=timezone.utc).timestamp())
ETF_END = int(datetime(2021, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
CRY_START = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
CRY_END = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())


def resample_bars(bars_1d: List[Dict[str, Any]], group_days: int) -> List[Dict[str, Any]]:
    """Kausales Resampling von 1D-Bars in 3D- oder 1W-(5-Tage/Wochen)-Bars."""
    if group_days <= 1:
        return bars_1d
    out: List[Dict[str, Any]] = []
    if group_days == 7:
        # Kalenderwochen-Gruppierung (ISO-Jahr, ISO-Woche)
        cur_key: Optional[Tuple[int, int]] = None
        bucket: List[Dict[str, Any]] = []
        for b in bars_1d:
            dt = datetime.fromtimestamp(int(b["t"]), tz=timezone.utc)
            iso = dt.isocalendar()
            k = (iso[0], iso[1])
            if cur_key is None or k == cur_key:
                cur_key = k
                bucket.append(b)
            else:
                out.append(_merge_bucket(bucket))
                cur_key = k
                bucket = [b]
        if bucket:
            out.append(_merge_bucket(bucket))
        return out
    else:
        for i in range(0, len(bars_1d), group_days):
            chunk = bars_1d[i : i + group_days]
            if len(chunk) == group_days:
                out.append(_merge_bucket(chunk))
        return out


def _merge_bucket(bucket: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "t": int(bucket[0]["t"]),
        "o": float(bucket[0]["o"]),
        "h": max(float(x["h"]) for x in bucket),
        "l": min(float(x["l"]) for x in bucket),
        "c": float(bucket[-1]["c"]),
        "v": sum(float(x.get("v") or 0.0) for x in bucket),
    }


def run_event_study_for_tf(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    start_ts: int,
    end_ts: int,
    horizons: Tuple[int, int, int],
    ema233_len: int = 233,
    ema50_len: int = 50,
) -> Dict[str, Any]:
    """
    Erkennt HTF Reversal Watch Events strikt kausal:
    - Gegen-EMA233 (Long: Close < EMA233; Short: Close > EMA233)
    - Zone vorhanden (B1/B2/B3/B6)
    - Struktur-Dreh: Close > EMA50 (bzw. < EMA50) UND (Break letztes Swing-High/Low ODER Div/VSA)
    - Cooldown pro Zyklus (1 Event bis EMA233 gekreuzt wird)
    """
    h1, h2, h3 = horizons
    events: List[Dict[str, Any]] = []

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        min_warmup = max(ema233_len + 10, 120)
        if n < min_warmup + h3 + 5:
            continue

        o = [float(b["o"]) for b in bars]
        hi = [float(b["h"]) for b in bars]
        lo = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]

        e50 = ema_series(c, ema50_len)
        e233 = ema_series(c, ema233_len)
        sh, sl = compute_causal_swings(hi, lo)
        sb = compute_causal_block_signals(bars)

        long_cd = False
        short_cd = False

        for t in range(min_warmup, n - h3 - 1):
            bt = int(bars[t]["t"])
            if bt < start_ts or bt > end_ts:
                continue

            if e233[t] is None or e50[t] is None or e50[t - 3] is None:
                continue

            if c[t] > e233[t]:
                long_cd = False
            if c[t] < e233[t]:
                short_cd = False

            w_zone = slice(max(0, t - 4), t + 1)
            w_trig = slice(max(0, t - 5), t + 1)

            bull_zone = any(1 in sb[k][w_zone] for k in ("B1_BandSig", "B2_FVG", "B3_OB", "B6_GoldPkt"))
            bear_zone = any(-1 in sb[k][w_zone] for k in ("B1_BandSig", "B2_FVG", "B3_OB", "B6_GoldPkt"))

            bull_div_vsa = (1 in sb["B5_RSIDiv"][w_trig]) or (1 in sb["B4_VSA"][w_trig]) or (1 in sb["B1_BandSig"][w_trig])
            bear_div_vsa = (-1 in sb["B5_RSIDiv"][w_trig]) or (-1 in sb["B4_VSA"][w_trig]) or (-1 in sb["B1_BandSig"][w_trig])

            ev_dir = 0
            if (
                c[t] < e233[t]
                and not long_cd
                and bull_zone
                and c[t] > e50[t]
                and (e50[t] >= e50[t - 3])
                and ((sh[t] is not None and c[t] > sh[t]) or bull_div_vsa)
            ):
                ev_dir = 1
                long_cd = True
            elif (
                c[t] > e233[t]
                and not short_cd
                and bear_zone
                and c[t] < e50[t]
                and (e50[t] <= e50[t - 3])
                and ((sl[t] is not None and c[t] < sl[t]) or bear_div_vsa)
            ):
                ev_dir = -1
                short_cd = True

            if ev_dir == 0:
                continue

            # Einstieg zum Open(t+1) (strikt kausal)
            ep = o[t + 1]
            if ep <= 0:
                continue

            def fwd_ret(bars_ahead: int) -> float:
                cp = c[t + bars_ahead]
                return ((cp - ep) / ep * 100.0) if ev_dir == 1 else ((ep - cp) / ep * 100.0)

            win_hi = max(hi[t + 1 : t + h3 + 1])
            win_lo = min(lo[t + 1 : t + h3 + 1])
            if ev_dir == 1:
                mfe = (win_hi - ep) / ep * 100.0
                mae = (win_lo - ep) / ep * 100.0
                reclaimed = any(c[k] > e233[k] for k in range(t + 1, t + h3 + 1) if e233[k] is not None)
            else:
                mfe = (ep - win_lo) / ep * 100.0
                mae = (ep - win_hi) / ep * 100.0
                reclaimed = any(c[k] < e233[k] for k in range(t + 1, t + h3 + 1) if e233[k] is not None)

            events.append({
                "sym": sym,
                "dir": ev_dir,
                "r1": fwd_ret(h1),
                "r2": fwd_ret(h2),
                "r3": fwd_ret(h3),
                "mfe": mfe,
                "mae": mae,
                "reclaimed": reclaimed,
            })

    m = len(events)
    if m == 0:
        return {"events": 0}

    return {
        "events": m,
        "long_events": sum(1 for e in events if e["dir"] == 1),
        "short_events": sum(1 for e in events if e["dir"] == -1),
        "horizons": horizons,
        "win_pct_h2": round(sum(1 for e in events if e["r2"] > 0) / m * 100.0, 1),
        "win_pct_h3": round(sum(1 for e in events if e["r3"] > 0) / m * 100.0, 1),
        "med_ret_h1_pct": round(statistics.median(e["r1"] for e in events), 2),
        "med_ret_h2_pct": round(statistics.median(e["r2"] for e in events), 2),
        "med_ret_h3_pct": round(statistics.median(e["r3"] for e in events), 2),
        "mean_ret_h3_pct": round(sum(e["r3"] for e in events) / m, 2),
        "med_mfe_pct": round(statistics.median(e["mfe"] for e in events), 2),
        "med_mae_pct": round(statistics.median(e["mae"] for e in events), 2),
        "ema233_reclaim_pct": round(sum(1 for e in events if e["reclaimed"]) / m * 100.0, 1),
    }


def main() -> None:
    etf_1d = {s: load_bars(AUDIT_CACHE_DIR / f"{s}_1d.json", ETF_END) for s in ETF_UNIVERSE}
    etf_3d = {s: resample_bars(b, 3) for s, b in etf_1d.items()}
    etf_1w = {s: resample_bars(b, 7) for s, b in etf_1d.items()}

    cry_1d = {s: load_bars(BT_CACHE_DIR / f"binance_{s}_1d.json", CRY_END) for s in CRYPTO_UNIVERSE}
    cry_3d = {s: load_bars(BT_CACHE_DIR / f"binance_{s}_3d.json", CRY_END) for s in CRYPTO_UNIVERSE}
    cry_1w = {s: load_bars(BT_CACHE_DIR / f"binance_{s}_1w.json", CRY_END) for s in CRYPTO_UNIVERSE}

    # Hinweis: Auf 3D/1W nutzen wir EMA100 bzw. EMA50 als HTF-Makro-Referenz falls < 250 Bars
    report = {
        "etf_1d": run_event_study_for_tf(etf_1d, ETF_START, ETF_END, (20, 60, 120), ema233_len=233, ema50_len=50),
        "etf_3d": run_event_study_for_tf(etf_3d, ETF_START, ETF_END, (7, 20, 40), ema233_len=80, ema50_len=20),
        "etf_1w": run_event_study_for_tf(etf_1w, ETF_START, ETF_END, (4, 12, 24), ema233_len=50, ema50_len=13),
        "crypto_1d": run_event_study_for_tf(cry_1d, CRY_START, CRY_END, (20, 60, 120), ema233_len=233, ema50_len=50),
        "crypto_3d": run_event_study_for_tf(cry_3d, CRY_START, CRY_END, (7, 20, 40), ema233_len=80, ema50_len=20),
    }

    for k, v in report.items():
        print(f"{k}: {v}")

    out_p = AUDIT_CACHE_DIR / "htf_event_study_report.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
