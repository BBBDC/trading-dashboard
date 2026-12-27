#!/usr/bin/env python3
"""
hl_h1_auflage4_hl_coverage.py
=============================
Executes Opus Mandatory Condition 4 (Hyperliquid Historical Tradability & Funding Parity)
locally on the Pi against `https://api.hyperliquid.xyz/info`, then merges Conditions 0-4
into `/home/admin/trading/strategy_evo_lab/results/hl_h1_forensic_audit.json`.

Checks:
1. Maps every H1-held Binance coin in 2023-05-13..2026-12-25 to its Hyperliquid perp symbol
   (handling `1000PEPE -> kPEPE`, `1000SHIB -> kSHIB`, `1000BONK -> kBONK`, `1000FLOKI -> kFLOKI`,
   `1000LUNC -> kLUNC`, `1000NEIRO -> kNEIRO`, `1MBABYDOGE -> kBABYDOGE`, etc. explicitly).
2. Queries Hyperliquid `candleSnapshot` (1d) AND first `fundingHistory` page for every matched coin
   to determine the exact first funded UTC date on Hyperliquid.
3. Computes exact shares across BOTH `2023-05-13..2026-12-25` AND `2025-01-01..2026-12-25`:
   - % of gross weight-days on coins live & funded on Hyperliquid on that exact day
   - % of Total Net PnL on coins live & funded on Hyperliquid
   - % of Funding PnL on coins live & funded on Hyperliquid
4. Direct Binance-vs.-Hyperliquid hourly funding parity check on the Top-10 HL-overlapping
   high-funding coin-weeks!
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

RESULTS_DIR = Path("/home/admin/trading/strategy_evo_lab/results")
HL_INFO_URL = "https://api.hyperliquid.xyz/info"

SPECIAL_MAP = {
    "1000PEPEUSDT": "kPEPE",
    "1000SHIBUSDT": "kSHIB",
    "1000BONKUSDT": "kBONK",
    "1000FLOKIUSDT": "kFLOKI",
    "1000LUNCUSDT": "kLUNC",
    "1000NEIROUSDT": "kNEIRO",
    "1000RATSUSDT": "kRATS",
    "1000SATSUSDT": "kSATS",
    "1000XECUSDT": "kXEC",
    "1MBABYDOGEUSDT": "kBABYDOGE",
    "MATICUSDT": "MATIC",
    "POLUSDT": "POL",
    "RNDRUSDT": "RNDR",
    "RENDERUSDT": "RENDER",
    "FTMUSDT": "FTM",
    "SUSDT": "S",
    "TONUSDT": "TON",
}


def _hl_post(payload: Dict, retries: int = 4):
    for att in range(retries):
        try:
            r = requests.post(HL_INFO_URL, json=payload, timeout=20)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.0 * (att + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception:
            if att == retries - 1:
                return None
            time.sleep(1.0 * (att + 1))
    return None


def _map_binance_to_hl(sym: str, hl_universe: set) -> Optional[str]:
    if sym in SPECIAL_MAP and SPECIAL_MAP[sym] in hl_universe:
        return SPECIAL_MAP[sym]
    base = sym[:-4] if sym.endswith("USDT") else sym
    if base in hl_universe:
        return base
    if base.startswith("1000") and ("k" + base[4:]) in hl_universe:
        return "k" + base[4:]
    return None


def _fetch_hl_first_funded_day(hl_coin: str) -> Optional[int]:
    """Query earliest fundingHistory entry starting 2023-05-12 -> exact first funded YYYYMMDD."""
    res = _hl_post({"type": "fundingHistory", "coin": hl_coin, "startTime": 1683849600000})
    if isinstance(res, list) and res:
        ft = int(res[0]["time"]) / 1000.0
        dt = datetime.fromtimestamp(ft, tz=timezone.utc)
        return dt.year * 10000 + dt.month * 100 + dt.day
    # Fallback to 1d candleSnapshot
    res_c = _hl_post({"type": "candleSnapshot", "req": {"coin": hl_coin, "interval": "1d", "startTime": 1672531200000, "endTime": 1800000000000}})
    if isinstance(res_c, list) and res_c:
        dt = datetime.fromtimestamp(int(res_c[0]["t"]) / 1000.0, tz=timezone.utc)
        return dt.year * 10000 + dt.month * 100 + dt.day
    return None


def _fetch_hl_funding_sum_window(hl_coin: str, start_day: int, end_day: int) -> Tuple[float, int]:
    """Sum exact HL hourly funding rates in (start_day 00:00Z, end_day+1 00:00Z]."""
    d0 = datetime.strptime(str(start_day), "%Y%m%d").replace(tzinfo=timezone.utc)
    d1 = datetime.strptime(str(end_day), "%Y%m%d").replace(tzinfo=timezone.utc)
    t0_ms = int(d0.timestamp()) * 1000
    t1_ms = int(d1.timestamp() + 86400) * 1000
    cur = t0_ms + 1000  # strictly after entry 00:00Z
    tot = 0.0
    cnt = 0
    while cur <= t1_ms:
        batch = _hl_post({"type": "fundingHistory", "coin": hl_coin, "startTime": cur})
        if not isinstance(batch, list) or not batch:
            break
        for it in batch:
            ft = int(it["time"])
            if t0_ms < ft <= t1_ms:
                tot += float(it["fundingRate"])
                cnt += 1
        last_t = int(batch[-1]["time"])
        if last_t <= cur or last_t >= t1_ms or len(batch) < 500:
            break
        cur = last_t + 1
        time.sleep(0.08)
    return tot, cnt


def main() -> None:
    t0 = time.time()
    colab_path = RESULTS_DIR / "hl_h1_forensic_colab.json"
    hold_path = Path("/home/admin/trading/strategy_evo_lab/data/hl_h1_daily_holdings_hl_era.json")
    colab_rep = json.loads(colab_path.read_text())
    hold_data = json.loads(hold_path.read_text())
    rows = hold_data["rows"]
    uniq_coins = hold_data["unique_coins"]

    print(f"[Auflage 4] Querying Hyperliquid metaAndAssetCtxs for {len(uniq_coins)} H1-era coins...")
    meta_res = _hl_post({"type": "metaAndAssetCtxs"})
    assert isinstance(meta_res, list) and len(meta_res) >= 1, "Failed to query HL metaAndAssetCtxs!"
    hl_universe = {u["name"] for u in meta_res[0]["universe"]}
    print(f"  Hyperliquid universe size: {len(hl_universe)} perpetuals")

    sym_map: Dict[str, Optional[str]] = {}
    first_funded: Dict[str, Optional[int]] = {}
    matched = 0
    for sym in uniq_coins:
        hc = _map_binance_to_hl(sym, hl_universe)
        sym_map[sym] = hc
        if hc is not None:
            matched += 1
            first_funded[sym] = _fetch_hl_first_funded_day(hc)
            time.sleep(0.06)
        else:
            first_funded[sym] = None
    print(f"  Matched {matched}/{len(uniq_coins)} H1 coins to HL universe (incl. delisted/unlisted note!)")

    # Compute exact shares for 2023-05-13..2026-12-25 AND 2025-01-01..2026-12-25
    def _eval_window(min_day: int, max_day: int) -> Dict:
        tot_w = 0.0
        hl_w = 0.0
        tot_net = 0.0
        hl_net = 0.0
        tot_fund = 0.0
        hl_fund = 0.0
        by_coin_f = defaultdict(lambda: {"fund_pnl": 0.0, "price_pnl": 0.0, "w_days": 0.0, "hl_fund_pnl": 0.0, "hl_w_days": 0.0})

        for did, sym, wj, pp, fp, fr_sum in rows:
            if not (min_day <= did <= max_day):
                continue
            ff = first_funded.get(sym)
            on_hl = (ff is not None) and (did >= ff)
            aw = abs(wj)
            tot_w += aw
            tot_net += (pp + fp)
            tot_fund += fp
            bc = by_coin_f[sym]
            bc["fund_pnl"] += fp
            bc["price_pnl"] += pp
            bc["w_days"] += aw
            if on_hl:
                hl_w += aw
                hl_net += (pp + fp)
                hl_fund += fp
                bc["hl_fund_pnl"] += fp
                bc["hl_w_days"] += aw

        top10_f = sorted(by_coin_f.items(), key=lambda kv: -kv[1]["fund_pnl"])[:10]
        top10_tbl = [
            {
                "symbol": s,
                "hl_symbol": sym_map.get(s),
                "hl_first_funded_day": first_funded.get(s),
                "fund_pnl_pct": round(v["fund_pnl"] * 100.0, 2),
                "price_pnl_pct": round(v["price_pnl"] * 100.0, 2),
                "hl_live_fund_pnl_pct": round(v["hl_fund_pnl"] * 100.0, 2),
                "share_of_window_funding_pct": round(100.0 * v["fund_pnl"] / max(tot_fund, 1e-9), 2),
                "on_hl_at_funding_dates_pct": round(100.0 * v["hl_fund_pnl"] / max(abs(v["fund_pnl"]), 1e-9), 1) if v["fund_pnl"] > 0 else 0.0,
            }
            for s, v in top10_f
        ]
        return {
            "window": [min_day, max_day],
            "gross_weight_days_total": round(tot_w, 2),
            "gross_weight_days_on_hl_pct": round(100.0 * hl_w / max(tot_w, 1e-9), 2),
            "total_net_pnl_pct": round(tot_net * 100.0, 2),
            "hl_live_net_pnl_pct": round(hl_net * 100.0, 2),
            "hl_live_net_pnl_share_pct": round(100.0 * hl_net / max(abs(tot_net), 1e-9), 2),
            "total_funding_pnl_pct": round(tot_fund * 100.0, 2),
            "hl_live_funding_pnl_pct": round(hl_fund * 100.0, 2),
            "hl_live_funding_share_pct": round(100.0 * hl_fund / max(tot_fund, 1e-9), 2),
            "top10_funding_coins": top10_tbl,
        }

    hl_era = _eval_window(20230513, 20261225)
    era_2526 = _eval_window(20250101, 20261225)

    # Direct Binance-vs.-Hyperliquid hourly funding parity check on Top-10 HL-live high-funding coin-days
    hl_live_pos_days = [
        (did, sym, wj, fp, fr_sum)
        for did, sym, wj, pp, fp, fr_sum in rows
        if (first_funded.get(sym) is not None and did >= first_funded[sym] and fp > 0)
    ]
    hl_live_pos_days.sort(key=lambda x: -x[3])
    parity_checks = []
    seen_cw = set()
    for did, sym, wj, fp, bin_fr in hl_live_pos_days:
        if len(parity_checks) >= 10:
            break
        # Deduplicate by (sym, month) to get 10 diverse extreme events
        key = (sym, did // 100)
        if key in seen_cw:
            continue
        seen_cw.add(key)
        hc = sym_map[sym]
        hl_fr, n_ev = _fetch_hl_funding_sum_window(hc, did, did)
        direction = "LONG" if wj > 0 else "SHORT"
        parity_checks.append({
            "day_id": did,
            "symbol": sym,
            "hl_symbol": hc,
            "direction": direction,
            "weight": round(wj, 4),
            "binance_fund_rate_sum_pct": round(bin_fr * 100.0, 4),
            "hl_fund_rate_sum_pct": round(hl_fr * 100.0, 4),
            "hl_n_hourly_events": n_ev,
            "binance_port_fund_pnl_pct": round(fp * 100.0, 4),
            "hl_est_port_fund_pnl_pct": round(-wj * hl_fr * 100.0, 4),
            "hl_vs_binance_capture_ratio": round((-wj * hl_fr) / max(fp, 1e-9), 3) if n_ev > 0 else None,
        })
        time.sleep(0.1)

    auflage4 = {
        "n_unique_h1_coins_2023_05_to_2026_12": len(uniq_coins),
        "n_matched_current_hl_universe": matched,
        "caveat": "Hyperliquid metaAndAssetCtxs only lists currently active perps (possible HL delisted coins excluded, biasing coverage slightly DOWN).",
        "hl_era_2023_05_13_to_2026_12_25": hl_era,
        "peak_era_2025_01_01_to_2026_12_25": era_2526,
        "opus_rule_hl_funding_coverage_ge_50pct": bool(hl_era["hl_live_funding_share_pct"] >= 50.0),
        "top10_hl_vs_binance_extreme_funding_parity": parity_checks,
        "elapsed_sec": round(time.time() - t0, 1),
    }

    # Merge into final unified forensic report
    colab_rep["audit_4_hyperliquid_tradability_and_parity"] = auflage4
    out_path = RESULTS_DIR / "hl_h1_forensic_audit.json"
    out_path.write_text(json.dumps(colab_rep, indent=2))
    print(json.dumps({
        "hl_era_weight_on_hl_pct": hl_era["gross_weight_days_on_hl_pct"],
        "hl_era_net_share_pct": hl_era["hl_live_net_pnl_share_pct"],
        "hl_era_funding_share_pct": hl_era["hl_live_funding_share_pct"],
        "era_2526_funding_share_pct": era_2526["hl_live_funding_share_pct"],
        "opus_rule_ge_50pct": auflage4["opus_rule_hl_funding_coverage_ge_50pct"],
        "top5_funding_coins_hl_era": hl_era["top10_funding_coins"][:5],
        "parity_sample": parity_checks[:5],
    }, indent=2))
    print(f"Saved merged report to {out_path}")


if __name__ == "__main__":
    main()
