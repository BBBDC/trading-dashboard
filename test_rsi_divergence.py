#!/usr/bin/env python3
"""
test_rsi_divergence.py (v2.0)
=============================
Offline Unit- & Regressions-Tests für `rsi_divergence_engine.py` und `rsi_divergence_scanner.py`
inkl. aller Opus-Audit-Befunde P0-1..P0-7 und P1-1/P1-8..P1-11/P1-17/P1-21/P2:
- Exakter Wilder-RSI(14)-Abgleich gegen manuelle Referenzrechnung
- Erkennung aller 4 Divergenz-Typen (`REG_BULL`, `HID_BULL`, `REG_BEAR`, `HID_BEAR`) & SVG-Wording
- Strikter Kausalitäts-/Anti-Repainting-Test
- Line-of-Sight (No-Break) Verwerfung & Flat-Bar-Filter
- P0-1: US Cash-Equity `4h` schließt NICHT bei `reg_end + 300s`, erst bei `reg_end + 1200s`
- P0-2: Veraltetes `fetched_at` verhindert Schließen künftiger Buckets; `3D` via lokalem Datum
- P0-3: Closing-Snapshot `t >= reg_end` verworfen; doppelte `1D`-Datumseinträge dedupliziert
- P0-4: Fehlerhafter Versand bleibt in `pending_outbox` und wird erneut zugestellt; leere Empfängerliste bricht ab
- P0-5: >2500 `seen_events` bereinigt nur nach Alter (120d), niemals alphabetisch (`binance:` bleibt!)
- P0-6: Fehlender/defekter Alert-State -> Auto-Seed ohne Alert-Flut (+ Backup & Admin-Warnung bei Korruption)
- P0-7: `export_verification_samples` liefert ausgewogene 4 Typen, alle 6 TFs & >=3 Binance-Feeds
- P1-1/P1-8/P1-9/P1-10/P1-11/P1-17/P1-21: Qualitäts-Gates, Stub-Filter, Group-Dedup, Stablecoins, Event-ID, Monday-1W, SVG-`p2_ts`
- Integritätsprüfung `strategy_evo_lab` Freeze-Hash (`d780c0b78c9c0fda`)
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import rsi_divergence_engine as rde
import rsi_divergence_scanner as rds


def _make_wave_bars(pivots: List[tuple], start_ts: int = 1700000000, step: int = 3600, wick: float = 0.2) -> List[Dict[str, Any]]:
    """Interpoliert glatte Kerzen zwischen `(idx, close)` Stützstellen für saubere Divergenz-Tests."""
    closes: List[float] = []
    for k in range(len(pivots) - 1):
        i0, p0 = pivots[k]
        i1, p1 = pivots[k + 1]
        span = i1 - i0
        for s in range(span):
            closes.append(p0 + (p1 - p0) * (s / span))
    closes.append(pivots[-1][1])
    bars = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c
        bars.append({
            "t": start_ts + i * step,
            "o": round(o, 4),
            "h": round(max(o, c) + wick, 4),
            "l": round(min(o, c) - wick, 4),
            "c": round(c, 4),
            "v": 1000.0,
            "dur_frac": 1.0,
        })
    return bars


def _empty_v2_state(path: Path) -> None:
    path.write_text(json.dumps({
        "schema_version": "rsi_div_alert_state_v2",
        "seen_events": {},
        "pending_outbox": {},
        "pending_1h_buffer": [],
        "last_1h_bundle_hour": "",
    }), encoding="utf-8")


def _sample_ev(
    feed_key: str,
    symbol: str,
    display_name: str,
    tf: str,
    div_type: str,
    p1_ts: int,
    p2_ts: int,
    *,
    provider: str = "yahoo",
    ticker: str = "NVDA",
    strength: str = "STARK",
    score: int = 82,
    underlying_group: str = "",
) -> Dict[str, Any]:
    direction = "BULL" if div_type in ("REG_BULL", "HID_BULL") else "BEAR"
    return {
        "event_id": rds._make_event_id(feed_key, tf, {"type": div_type, "p2_ts": p2_ts}),
        "feed_key": feed_key,
        "effective_feed": f"{provider}:{ticker}",
        "underlying_group": underlying_group or feed_key,
        "provider": provider,
        "feed_ticker": ticker,
        "symbol": symbol,
        "display_name": display_name,
        "tf": tf,
        "type": div_type,
        "label_de": rde.DIV_LABELS_DE[div_type],
        "direction": direction,
        "strength": strength,
        "score": score,
        "p1_idx": 62,
        "p2_idx": 80,
        "confirm_idx": 82,
        "p1_ts": p1_ts,
        "p2_ts": p2_ts,
        "p1_price": 130.0,
        "p2_price": 128.0 if direction == "BULL" else 132.0,
        "p1_rsi": 29.5 if direction == "BULL" else 70.5,
        "p2_rsi": 35.1 if direction == "BULL" else 64.9,
        "rsi_delta": 5.6 if direction == "BULL" else -5.6,
        "current_close": 134.0,
        "current_rsi": 44.0,
        "bar_distance": 18,
        "bars_since_confirm": 0,
        "is_fresh_for_alert": True,
    }


class TestRSIDivergenceEngineV2(unittest.TestCase):
    def test_wilder_rsi_manual_reference(self) -> None:
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00]
        rsi = rde.wilder_rsi(closes, 14)
        self.assertIsNone(rsi[13])
        self.assertAlmostEqual(rsi[14], 70.46, places=1)
        self.assertAlmostEqual(rsi[15], 66.25, places=1)

    def test_all_four_divergence_types_and_svg_wording(self) -> None:
        bars_rb = _make_wave_bars([
            (0, 110), (30, 110), (50, 108), (62, 85), (72, 100), (80, 82), (86, 94)
        ], wick=0.1)
        bars_rbear = _make_wave_bars([
            (0, 90), (30, 90), (50, 92), (62, 115), (72, 100), (80, 118), (86, 106)
        ], wick=0.1)
        # HID_BULL: r1 <= 60, r2 <= 50 (tieferer zweiter Rücksetzer bei höherem Tief!)
        bars_hb = _make_wave_bars([
            (0, 100), (15, 104), (30, 108), (45, 120), (58, 114), (66, 132), (72, 116), (80, 126)
        ], wick=0.1)
        # HID_BEAR: r1 >= 40, r2 >= 50 (schärferer zweiter Anstieg bei tieferem Hoch!)
        bars_hbear = _make_wave_bars([
            (0, 100), (15, 96), (30, 92), (45, 80), (58, 86), (66, 68), (72, 84), (80, 74)
        ], wick=0.1)

        cfg = rde.DivergenceConfig(min_rsi_delta=1.0, min_warmup_bars=40)
        d_rb = rde.detect_rsi_divergences(bars_rb, cfg=cfg)
        d_rbear = rde.detect_rsi_divergences(bars_rbear, cfg=cfg)
        d_hb = rde.detect_rsi_divergences(bars_hb, cfg=cfg)
        d_hbear = rde.detect_rsi_divergences(bars_hbear, cfg=cfg)

        self.assertTrue(any(d["type"] == "REG_BULL" for d in d_rb), f"Missing REG_BULL: {d_rb}")
        self.assertTrue(any(d["type"] == "REG_BEAR" for d in d_rbear), f"Missing REG_BEAR: {d_rbear}")
        self.assertTrue(any(d["type"] == "HID_BULL" for d in d_hb), f"Missing HID_BULL: {d_hb}")
        self.assertTrue(any(d["type"] == "HID_BEAR" for d in d_hbear), f"Missing HID_BEAR: {d_hbear}")

        ev = next(d for d in d_rb if d["type"] == "REG_BULL")
        svg = rde.render_divergence_svg(bars_rb, ev, "TEST (NVDA)", "4h")
        self.assertIn("<svg", svg)
        self.assertIn("P1", svg)
        self.assertIn("P2", svg)
        self.assertIn("RSI 70", svg)
        # P2: Kein verfrühter "0% Repaint"-Claim mehr
        self.assertIn("Bestätigt", svg)
        self.assertNotIn("0% Repaint", svg)

    def test_zero_repainting_causality(self) -> None:
        bars = _make_wave_bars([
            (0, 110), (30, 110), (50, 108), (62, 85), (72, 100), (80, 82), (90, 98), (105, 112)
        ], wick=0.1)
        cfg = rde.DivergenceConfig(min_rsi_delta=1.0, min_warmup_bars=40)
        full = rde.detect_rsi_divergences(bars, cfg=cfg)
        self.assertTrue(len(full) >= 1)
        for cut in (82, 84, 90, 95):
            trunc = rde.detect_rsi_divergences(bars[:cut + 1], cfg=cfg)
            exp = {(d["type"], d["p1_ts"], d["p2_ts"]) for d in full if d["confirm_idx"] <= cut}
            got = {(d["type"], d["p1_ts"], d["p2_ts"]) for d in trunc}
            self.assertEqual(got, exp, f"Repainting mismatch at cut={cut}!")

    def test_line_of_sight_and_stub_pivot_rejection(self) -> None:
        bars = _make_wave_bars([
            (0, 110), (30, 110), (50, 108), (62, 85), (72, 100), (80, 82), (86, 94)
        ], wick=0.1)
        bars[72]["l"] = 70.0
        cfg = rde.DivergenceConfig(min_rsi_delta=1.0, min_warmup_bars=40)
        divs = rde.detect_rsi_divergences(bars, cfg=cfg)
        bad = [d for d in divs if d["type"] == "REG_BULL" and d["p1_idx"] == 62 and d["p2_idx"] == 80]
        self.assertEqual(bad, [], f"Should reject broken line-of-sight: {bad}")

        # P1-8: Rumpfkerze (dur_frac=0.30 < 0.50) darf KEIN Pivot werden
        bars_stub = _make_wave_bars([
            (0, 110), (30, 110), (50, 108), (62, 85), (72, 100), (80, 82), (86, 94)
        ], wick=0.1)
        bars_stub[80]["dur_frac"] = 0.30
        divs_stub = rde.detect_rsi_divergences(bars_stub, cfg=cfg)
        self.assertEqual([d for d in divs_stub if d["p2_idx"] == 80], [], "Stub bar must not form pivot!")

    def test_p1_1_hid_bear_rejects_oversold_r1(self) -> None:
        # P1-1: HID_BEAR bei r1 < 40 (z. B. r1=29 wie früher ETH 1D) muss abgelehnt werden!
        # Stark anhaltender Abwärtstrend -> erstes Pivot-Hoch P1 liegt tief im überverkauften Bereich (<40)
        bars = _make_wave_bars([
            (0, 200), (20, 190), (40, 160), (56, 100), (62, 108), (70, 90), (76, 106), (82, 92)
        ], wick=0.1)
        cfg = rde.DivergenceConfig(min_rsi_delta=1.0, min_warmup_bars=40)
        rsi = rde.wilder_rsi([b["c"] for b in bars], 14)
        self.assertLess(rsi[62], 40.0, f"Test setup expected oversold RSI at P1=62, got {rsi[62]}")
        divs = rde.detect_rsi_divergences(bars, cfg=cfg)
        bad_hb = [d for d in divs if d["type"] == "HID_BEAR" and d["p1_rsi"] < 40.0]
        self.assertEqual(bad_hb, [], f"HID_BEAR must reject r1 < 40: {bad_hb}")

        # Zusätzlich direktes Grade-Gate prüfen: unaligned Hidden wird auf <= 60 gedeckelt & nie STARK
        st, sc, aligned = rde._grade_divergence("HID_BEAR", r1=48.0, r2=60.0, c2=120.0, ema50_2=100.0, dist_bars=12, px_diff_atr=2.0)
        self.assertFalse(aligned)
        self.assertLessEqual(sc, 60)
        self.assertEqual(st, "STANDARD")

    def test_flat_synthetic_bars_stripped(self) -> None:
        raw = [
            {"t": 100, "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 50},
            {"t": 200, "o": 10.5, "h": 10.5, "l": 10.5, "c": 10.5, "v": 0.0},
            {"t": 300, "o": 10.5, "h": 12, "l": 10, "c": 11, "v": 80},
        ]
        clean = rde.sanitize_bars(raw, strip_flat_zero_vol=True)
        self.assertEqual([b["t"] for b in clean], [100, 300])

    def test_p0_1_us_cash_4h_grace_and_p0_2_stale_fetch_and_3d_local_date(self) -> None:
        # P0-1: US Session 2026-12-01 (EST = UTC-5): 09:30..16:00 ET = 14:30..21:00 UTC
        reg_start = int(datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc).timestamp())
        reg_end = int(datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc).timestamp())
        bars_us = [
            {"t": reg_start + h * 3600, "o": 100 + h, "h": 102 + h, "l": 99 + h, "c": 101 + h, "v": 1000, "dur_frac": 1.0 if h < 6 else 0.5}
            for h in range(7)
        ]
        meta_us = {"tz_name": "America/New_York", "is_24h": False, "reg_start": reg_start, "reg_end": reg_end}

        # Bei reg_end + 300s (21:05 UTC): as_of = 20:45 UTC < 21:00 UTC -> zweiter 4h-Bucket darf NICHT schließen!
        agg_early, _ = rde.aggregate_yahoo_deterministic(bars_us, "4h", meta_us, now_ts=reg_end + 300, fetched_at=reg_end + 300)
        self.assertEqual(len(agg_early), 1, f"US 4h 2nd bar closed too early at +300s: {agg_early}")

        # Bei reg_end + 1200s (21:20 UTC): as_of = 21:00 UTC == reg_end -> beide 4h-Buckets geschlossen!
        agg_final, _ = rde.aggregate_yahoo_deterministic(bars_us, "4h", meta_us, now_ts=reg_end + 1200, fetched_at=reg_end + 1200)
        self.assertEqual(len(agg_final), 2, f"Expected 2 closed US 4h bars at +1200s: {agg_final}")

        # P0-2: Veraltetes fetched_at darf künftigen 4h-Bucket nicht schließen!
        t0 = int(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).timestamp())
        bars_24 = [{"t": t0 + i * 3600, "o": 100 + i, "h": 101 + i, "l": 99 + i, "c": 100.5 + i, "v": 10} for i in range(16)]
        meta_24 = {"tz_name": "UTC", "is_24h": True, "reg_end": 0}
        agg_stale, _ = rde.aggregate_yahoo_deterministic(bars_24, "4h", meta_24, now_ts=t0 + 48 * 3600, fetched_at=t0 + 9 * 3600)
        self.assertEqual(len(agg_stale), 2, f"Stale fetched_at must cap bucket closing: {agg_stale}")

        # P0-2: Yahoo 3D gruppiert per lokalem Börsendatum (toordinal() // 3), immun gegen BST/UTC-Tagesshift
        bars_1d_eu = []
        for day_num in range(1, 10):
            ts_mid = int(datetime(2026, 7, day_num, 7, 0, tzinfo=timezone.utc).timestamp())  # 09:00 CEST
            bars_1d_eu.append({"t": ts_mid, "o": 100, "h": 102, "l": 99, "c": 101, "v": 500})
        meta_eu = {"tz_name": "Europe/Berlin", "is_24h": False, "reg_start": 0, "reg_end": 0}
        as_of_eu = int(datetime(2026, 7, 10, 20, 0, tzinfo=timezone.utc).timestamp())
        agg_3d, tag_3d = rde.aggregate_yahoo_deterministic(bars_1d_eu, "3D", meta_eu, now_ts=as_of_eu, fetched_at=as_of_eu)
        self.assertEqual(tag_3d, "local_date_3d_agg")
        self.assertTrue(len(agg_3d) >= 2)
        # Prüfen: Verschieben der Uhrzeit innerhalb desselben lokalen Tages ändert 3D-Buckets nicht!
        bars_1d_eu_shifted = [{**b, "t": b["t"] + 3600} for b in bars_1d_eu]
        agg_3d_s, _ = rde.aggregate_yahoo_deterministic(bars_1d_eu_shifted, "3D", meta_eu, now_ts=as_of_eu, fetched_at=as_of_eu)
        self.assertEqual(len(agg_3d), len(agg_3d_s))
        self.assertEqual([b["c"] for b in agg_3d], [b["c"] for b in agg_3d_s])

        # US RTH 7 bars/day -> 8h skipped cleanly
        bars_rth = []
        for d in range(5):
            for h in range(7):
                bars_rth.append({"t": reg_start + d * 86400 + h * 3600, "o": 100, "h": 101, "l": 99, "c": 100.2, "v": 1000})
        agg_8h, tag_8h = rde.aggregate_yahoo_deterministic(bars_rth, "8h", meta_us, now_ts=reg_start + 10 * 86400)
        self.assertEqual(agg_8h, [])
        self.assertEqual(tag_8h, "SKIPPED_IDENTICAL_TO_1D_RTH")

    def test_p0_3_closing_snapshot_discarded_and_1d_deduped(self) -> None:
        reg_start = int(datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc).timestamp())
        reg_end = int(datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc).timestamp())
        now_ts = reg_end + 3600

        # 1h payload mit normaler Kerze + Closing-Snapshot exakt auf reg_end
        payload_1h = {
            "chart": {"result": [{
                "meta": {
                    "exchangeTimezoneName": "Europe/Berlin",
                    "currentTradingPeriod": {"regular": {"start": reg_start, "end": reg_end}},
                },
                "timestamp": [reg_start, reg_start + 3600, reg_end],  # reg_end = Closing-Snapshot!
                "indicators": {"quote": [{
                    "open": [100.0, 101.0, 102.0],
                    "high": [101.5, 102.5, 102.0],
                    "low": [99.5, 100.5, 102.0],
                    "close": [101.0, 102.0, 102.0],
                    "volume": [1000, 1100, 500],
                }]},
            }]}
        }
        # 1d payload mit doppeltem Datum (1x regulär + 1x Closing-Duplikat am selben Tag)
        payload_1d = {
            "chart": {"result": [{
                "meta": {
                    "exchangeTimezoneName": "Europe/Berlin",
                    "currentTradingPeriod": {"regular": {"start": reg_start, "end": reg_end}},
                },
                "timestamp": [reg_start, reg_start + 8 * 3600 + 1800],
                "indicators": {"quote": [{
                    "open": [100.0, 100.0],
                    "high": [103.0, 103.5],
                    "low": [99.0, 99.0],
                    "close": [102.0, 102.5],
                    "volume": [10000, 10500],
                }]},
            }]}
        }
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td)
            with patch.object(rde, "_http_get_json", return_value=(payload_1h, 200)):
                bars_1h, _, src_1h, f_1h = rde.fetch_yahoo_closed_raw("SAP.DE", "1h", now_ts=now_ts, cache_dir=cdir, refresh=True)
            self.assertEqual(src_1h, "yahoo")
            self.assertEqual(f_1h, now_ts)
            self.assertEqual([b["t"] for b in bars_1h], [reg_start, reg_start + 3600], "Closing snapshot at reg_end must be discarded!")

            with patch.object(rde, "_http_get_json", return_value=(payload_1d, 200)):
                bars_1d, _, _, _ = rde.fetch_yahoo_closed_raw("SAP.DE", "1d", now_ts=now_ts, cache_dir=cdir, refresh=True)
            self.assertEqual(len(bars_1d), 1, f"Duplicate 1D same-date row must dedup to 1 bar: {bars_1d}")
            self.assertEqual(bars_1d[0]["c"], 102.5)

    def test_p1_9_10_11_17_21_helpers(self) -> None:
        # P1-10: Stablecoin-Filter
        self.assertTrue(rde._is_stablecoin_pair("DAIEUR"))
        self.assertTrue(rde._is_stablecoin_pair("USDCUSDT"))
        self.assertFalse(rde._is_stablecoin_pair("BTCUSDT"))
        self.assertFalse(rde._is_stablecoin_pair("NVDA"))

        # P1-11: Event-ID ohne p1_ts
        eid1 = rds._make_event_id("yahoo:NVDA", "4h", {"type": "REG_BULL", "p1_ts": 100, "p2_ts": 500})
        eid2 = rds._make_event_id("yahoo:NVDA", "4h", {"type": "REG_BULL", "p1_ts": 200, "p2_ts": 500})
        self.assertEqual(eid1, eid2)
        self.assertEqual(eid1, "yahoo:NVDA|4h|REG_BULL|500")

        # P1-9: underlying_group Dedup (SPY vs ^GSPC)
        e_spy = _sample_ev("yahoo:SPY", "AMEX:SPY", "SPY", "1D", "REG_BULL", 1000, 50000, ticker="SPY", underlying_group="GRP_SP500", score=75)
        e_spx = _sample_ev("yahoo:^GSPC", "TVC:SPX", "S&P 500", "1D", "REG_BULL", 1000, 50000, ticker="^GSPC", underlying_group="GRP_SP500", score=80)
        deduped = rds._dedup_underlying_groups([e_spy, e_spx])
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["symbol"], "TVC:SPX")

        # P1-17: Monday 00:00 UTC
        wed = int(datetime(2026, 12, 23, 15, 42, tzinfo=timezone.utc).timestamp())
        mon = datetime.fromtimestamp(rde._round_down_monday_utc(wed), tz=timezone.utc)
        self.assertEqual(mon.weekday(), 0)
        self.assertEqual((mon.hour, mon.minute, mon.second), (0, 0, 0))
        self.assertEqual(mon.date().isoformat(), "2026-12-21")

        # P1-21: Chart-Dateiname enthält p2_ts
        fn = rds._chart_filename(e_spy)
        self.assertIn("50000", fn)

    def test_p0_4_5_6_dispatch_outbox_age_prune_and_autoseed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            st_p = Path(td) / "state.json"
            pr_p = Path(td) / "prefs.json"
            t10 = int(datetime(2026, 12, 27, 10, 5, tzinfo=timezone.utc).timestamp())
            ev_4h = _sample_ev("yahoo:NVDA", "NASDAQ:NVDA", "NVIDIA", "4h", "REG_BULL", 1798000000, 1798100000, ticker="NVDA")
            ev_1h = _sample_ev("yahoo:AAPL", "NASDAQ:AAPL", "Apple", "1h", "HID_BULL", 1798000000, 1798100000, ticker="AAPL")
            scan = {"divergences": [ev_4h, ev_1h]}

            # P0-6a: Fehlender State -> Auto-Seed, 0 Alert-Flut!
            sent: List[tuple] = []
            r_miss = rds.dispatch_divergence_telegram_alerts(scan, now_ts=t10, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertTrue(r_miss["seed_only"])
            self.assertEqual(r_miss["auto_seeded_reason"], "missing")
            self.assertEqual(sent, [])

            # P0-6b: Defekter State -> Backup + Auto-Seed + 1 Admin-Warnung, KEINE Alert-Flut!
            st_p.write_text("{broken json!!!", encoding="utf-8")
            sent.clear()
            r_corr = rds.dispatch_divergence_telegram_alerts(scan, now_ts=t10 + 60, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertTrue(r_corr["seed_only"])
            self.assertEqual(r_corr["auto_seeded_reason"], "corrupt")
            self.assertEqual(len(sent), 1)
            self.assertIn("defekt", sent[0][1])
            self.assertTrue(list(Path(td).glob("state.json.corrupt.*")))

            # P0-4a: Leere Empfängerliste bricht sauber ab, ohne State zu ändern!
            before_bytes = st_p.read_bytes()
            r_empty = rds.dispatch_divergence_telegram_alerts(scan, now_ts=t10 + 120, state_path=st_p, prefs_path=pr_p, recipients=[], send_fn=lambda c, t: True)
            self.assertEqual(r_empty["aborted"], "NO_RECIPIENTS")
            self.assertEqual(st_p.read_bytes(), before_bytes)

            # Normales Routing ab leerem v2-State: 4h sofort, 1h Bündel, Dedup, Pufferung
            _empty_v2_state(st_p)
            sent.clear()
            r1 = rds.dispatch_divergence_telegram_alerts(scan, now_ts=t10, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertEqual(r1["sent_single"], 1)
            self.assertEqual(r1["sent_1h_bundles"], 1)

            r2 = rds.dispatch_divergence_telegram_alerts(scan, now_ts=t10 + 1800, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertEqual(r2["sent_single"], 0)
            self.assertEqual(r2["sent_1h_bundles"], 0)

            ev_1h_b = _sample_ev("yahoo:MSFT", "NASDAQ:MSFT", "Microsoft", "1h", "REG_BEAR", 1798000000, 1798100000, ticker="MSFT")
            r3 = rds.dispatch_divergence_telegram_alerts({"divergences": [ev_1h_b]}, now_ts=t10 + 1800, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertEqual(r3["sent_1h_bundles"], 0)
            self.assertEqual(r3["buffered_1h_remaining"], 1)

            r4 = rds.dispatch_divergence_telegram_alerts({"divergences": []}, now_ts=t10 + 3600, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertEqual(r4["sent_1h_bundles"], 1)
            self.assertEqual(r4["buffered_1h_remaining"], 0)

            # P0-4b: Fehlgeschlagener Versand bleibt in pending_outbox & wird beim nächsten Lauf erneut gesendet!
            ev_fail = _sample_ev("binance:BTCUSDT", "BINANCE:BTCUSDT", "Bitcoin", "1D", "REG_BEAR", 1798000000, 1798200000, provider="binance", ticker="BTCUSDT")
            r_fail = rds.dispatch_divergence_telegram_alerts({"divergences": [ev_fail]}, now_ts=t10 + 7200, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: False)
            self.assertEqual(r_fail["sent_single"], 0)
            self.assertEqual(r_fail["pending_outbox_remaining"], 1)
            self.assertEqual(r_fail["failed_this_run"], 1)

            sent.clear()
            r_retry = rds.dispatch_divergence_telegram_alerts({"divergences": []}, now_ts=t10 + 9000, state_path=st_p, prefs_path=pr_p, recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1])
            self.assertEqual(r_retry["sent_single"], 1)
            self.assertEqual(r_retry["pending_outbox_remaining"], 0)

            # P0-5: Altersbasierte Bereinigung (>2500 Einträge, frisches binance: bleibt, uralter Eintrag weg!)
            seen_big = {f"yahoo:SYM{i:04d}|1h|REG_BULL|100": t10 for i in range(2600)}
            seen_big["binance:BTCUSDT|1D|REG_BEAR|999"] = t10
            seen_big["yahoo:OLD|1W|HID_BULL|1"] = t10 - (121 * 86400)
            pruned = rds._prune_seen_map(seen_big, t10)
            self.assertIn("binance:BTCUSDT|1D|REG_BEAR|999", pruned)
            self.assertNotIn("yahoo:OLD|1W|HID_BULL|1", pruned)
            self.assertEqual(len(pruned), 2601)

    def test_p0_7_export_verification_samples_balanced(self) -> None:
        bars = _make_wave_bars([(0, 110), (30, 110), (50, 108), (62, 85), (72, 100), (80, 82), (86, 94)], wick=0.1)
        divs = []
        bars_lookup = {}
        specs = [
            ("REG_BULL", "1h", "binance", "BTCUSDT"), ("REG_BULL", "4h", "yahoo", "NVDA"), ("REG_BULL", "1D", "yahoo", "AAPL"),
            ("HID_BULL", "8h", "binance", "ETHUSDT"), ("HID_BULL", "3D", "yahoo", "MSFT"), ("HID_BULL", "1W", "yahoo", "GOOG"),
            ("REG_BEAR", "1h", "binance", "SOLUSDT"), ("REG_BEAR", "4h", "yahoo", "AMD"), ("REG_BEAR", "1D", "yahoo", "META"),
            ("HID_BEAR", "8h", "binance", "ADAUSDT"), ("HID_BEAR", "3D", "yahoo", "AMZN"), ("HID_BEAR", "1W", "yahoo", "TSLA"),
        ]
        # Extra 12 HID_BULL vorn dran (um v1.0 Bias zu simulieren!)
        for i in range(12):
            fk = f"yahoo:BIAS{i}"
            divs.append(_sample_ev(fk, f"NASDAQ:BIAS{i}", f"Bias{i}", "1D", "HID_BULL", 1798000000, 1798100000 + i, ticker=f"BIAS{i}"))
            bars_lookup[(fk, "1D")] = bars
        for i, (dt, tf, prov, tk) in enumerate(specs):
            fk = f"{prov}:{tk}"
            divs.append(_sample_ev(fk, f"{prov.upper()}:{tk}", tk, tf, dt, 1798000000, 1798200000 + i, provider=prov, ticker=tk))
            bars_lookup[(fk, tf)] = bars

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            res = rds.export_verification_samples(
                {"generated_at_utc": "2026-12-27T12:00:00Z", "canonical_feeds": 24, "divergences": divs, "_bars_lookup": bars_lookup},
                out_dir=out_dir,
                max_samples=16,
            )
            samples = res["samples"]
            by_type = {dt: sum(1 for s in samples if s["type"] == dt) for dt in ("REG_BULL", "HID_BULL", "REG_BEAR", "HID_BEAR")}
            for dt, cnt in by_type.items():
                self.assertGreaterEqual(cnt, 3, f"Unbalanced type {dt}: {by_type}")
            bn_cnt = sum(1 for s in samples if s["provider"] == "binance")
            self.assertGreaterEqual(bn_cnt, 3, f"Need >=3 Binance feeds, got {bn_cnt}")
            tfs = {s["tf"] for s in samples}
            self.assertEqual(tfs, {"1h", "4h", "8h", "1D", "3D", "1W"})
            self.assertTrue(Path(res["md_path"]).exists())

    def test_v21_n1_n2_empty_state_outbox_ttl_snapshot_tv_ref_and_cli(self) -> None:
        t0 = int(datetime(2026, 12, 27, 10, 5, tzinfo=timezone.utc).timestamp())

        # N1: Pushfaehiges REG_BULL (Score 58) darf nicht von nicht-pushfaehigem HID_BULL (Score 60) verdraengt werden
        e_non_push = _sample_ev(
            "yahoo:NVDA", "NASDAQ:NVDA", "NVIDIA", "4h", "HID_BULL", 1798000000, 1798100000,
            ticker="NVDA", underlying_group="GRP_NVDA", strength="STANDARD", score=60,
        )
        e_non_push["is_fresh_for_alert"] = False
        e_push = _sample_ev(
            "yahoo:NVDA", "NASDAQ:NVDA", "NVIDIA", "4h", "REG_BULL", 1798000000, 1798100000,
            ticker="NVDA", underlying_group="GRP_NVDA", strength="STANDARD", score=58,
        )
        e_push["is_fresh_for_alert"] = True
        dedup_n1 = rds._dedup_underlying_groups([e_non_push, e_push])
        self.assertEqual(len(dedup_n1), 1)
        self.assertEqual(dedup_n1[0]["type"], "REG_BULL")
        self.assertTrue(dedup_n1[0]["is_fresh_for_alert"])

        # N2 + P0-6 ({}) + Outbox TTL/attempts
        with tempfile.TemporaryDirectory() as td:
            st_p = Path(td) / "state.json"
            pr_p = Path(td) / "prefs.json"

            # P0-6: Leeres {} als corrupt behandeln -> Backup + Auto-Seed, 0 Flut
            st_p.write_text("{}", encoding="utf-8")
            sent: List[tuple] = []
            ev_de = _sample_ev("yahoo:NVD.DE", "XETR:NVD", "NVIDIA DE", "4h", "REG_BULL", 1798000000, 1798100000, ticker="NVD.DE", underlying_group="GRP_NVDA")
            ev_us = _sample_ev("yahoo:NVDA", "NASDAQ:NVDA", "NVIDIA", "4h", "REG_BULL", 1798000000, 1798103600, ticker="NVDA", underlying_group="GRP_NVDA")
            r_empty_obj = rds.dispatch_divergence_telegram_alerts(
                {"divergences": [ev_de]}, now_ts=t0, state_path=st_p, prefs_path=pr_p,
                recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1],
            )
            self.assertTrue(r_empty_obj["seed_only"])
            self.assertEqual(r_empty_obj["auto_seeded_reason"], "corrupt")
            self.assertEqual(len(sent), 1)
            self.assertIn("defekt", sent[0][1])

            # N2: Cross-Run NVD.DE -> NVDA (gleiche Gruppe/TF/Richtung, P2 innerhalb 1.5*TF) -> nur 1 Push!
            _empty_v2_state(st_p)
            sent.clear()
            r_de = rds.dispatch_divergence_telegram_alerts(
                {"divergences": [ev_de]}, now_ts=t0, state_path=st_p, prefs_path=pr_p,
                recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1],
            )
            self.assertEqual(r_de["sent_single"], 1)
            r_us = rds.dispatch_divergence_telegram_alerts(
                {"divergences": [ev_us]}, now_ts=t0 + 1800, state_path=st_p, prefs_path=pr_p,
                recipients=["111"], send_fn=lambda c, t: (sent.append((c, t)), True)[1],
            )
            self.assertEqual(r_us["sent_single"], 0)
            self.assertEqual(r_us["skipped_cross_run_group"], 1)

            # Outbox 5-Versuche-Limit & 24h-Ablauf
            st_p.write_text(json.dumps({
                "schema_version": "rsi_div_alert_state_v2",
                "seen_events": {},
                "seen_groups": {},
                "pending_outbox": {
                    "old_key::111": {"chat_id": "111", "kind": "SINGLE", "text": "alt", "created_ts": t0 - 90000, "attempts": 0},
                    "perm_key::111": {"chat_id": "111", "kind": "SINGLE", "text": "dauerfehler", "created_ts": t0, "attempts": 4},
                },
                "pending_1h_buffer": [],
                "last_1h_bundle_hour": "2026-12-27T10",
            }), encoding="utf-8")
            seen_calls: List[str] = []
            r_exp = rds.dispatch_divergence_telegram_alerts(
                {"divergences": []}, now_ts=t0, state_path=st_p, prefs_path=pr_p,
                recipients=["111"], send_fn=lambda c, t: (seen_calls.append(t), False)[1],
            )
            self.assertEqual(seen_calls, ["dauerfehler"])  # alt vor Versand bereinigt!
            self.assertEqual(r_exp["expired_outbox_dropped"], 1)
            self.assertEqual(r_exp["pending_outbox_remaining"], 0)

            # <= 1800 Closing-Snapshot Filter (genau 1800s Abstand nach letzter 1h-Bar, Volumen > 0)
            reg_start = int(datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc).timestamp())
            reg_end = int(datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc).timestamp())
            payload_1800 = {
                "chart": {"result": [{
                    "meta": {
                        "exchangeTimezoneName": "America/New_York",
                        "currentTradingPeriod": {"regular": {"start": reg_start, "end": reg_end + 600}},
                    },
                    "timestamp": [reg_start, reg_start + 1800],  # exakt 1800s!
                    "indicators": {"quote": [{
                        "open": [100.0, 101.0], "high": [101.0, 102.0], "low": [99.0, 100.0],
                        "close": [100.5, 101.5], "volume": [1000, 900],
                    }]},
                }]}
            }
            with patch.object(rde, "_http_get_json", return_value=(payload_1800, 200)):
                b1h, _, _, _ = rde.fetch_yahoo_closed_raw("NVDA", "1h", now_ts=reg_end + 7200, cache_dir=Path(td), refresh=True)
            self.assertEqual(len(b1h), 1)

        # resolve_tv_reference_symbol
        self.assertEqual(rde.resolve_tv_reference_symbol("binance", "BCHUSDT", "COINBASE:BCHUSD"), "BINANCE:BCHUSDT")
        self.assertEqual(rde.resolve_tv_reference_symbol("yahoo", "7DZ.DE", "TRADEGATE:7DZ"), "XETR:7DZ")
        self.assertEqual(rde.resolve_tv_reference_symbol("yahoo", "BZ=F", "RUS:BR1!"), "NYMEX:BZ1!")
        self.assertEqual(rde.resolve_tv_reference_symbol("yahoo", "NVDA", "NASDAQ:NVDA"), "NASDAQ:NVDA")

        # Mutually exclusive CLI flags & --no-refresh + --send-alerts
        with self.assertRaises(SystemExit):
            rds.main(["--send-alerts", "--seed-alerts"])
        with self.assertRaises(SystemExit):
            rds.main(["--no-refresh", "--send-alerts"])

    def test_strategy_evo_lab_freeze_untouched(self) -> None:
        frozen_p = Path("/home/admin/trading/strategy_evo_lab/shadow_paper_runtime/pre_registration_frozen.json")
        frozen = json.loads(frozen_p.read_text(encoding="utf-8"))
        self.assertTrue(frozen["freeze_hash"].startswith("d780c0b78c9c0fda"))
        lab_dir = Path("/home/admin/trading/strategy_evo_lab")
        for fname, exp_h in frozen["code_hashes"].items():
            actual = hashlib.sha256((lab_dir / fname).read_bytes()).hexdigest()[:16]
            self.assertEqual(actual, exp_h, f"Frozen file drifted: {fname}")


if __name__ == "__main__":
    unittest.main()
