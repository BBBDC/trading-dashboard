#!/usr/bin/env python3
"""
test_pattern_detector.py
========================
Strict truncation causality & sanity tests for pattern_detector.py (Phase 0).
"""

from __future__ import annotations

from collections import Counter
from data_lake.timeframe_aggregator import load_parquet_bars
from pattern_detector import detect_patterns


def _sig(ev):
    return (
        ev.pattern_id,
        ev.family,
        ev.subtype,
        ev.direction,
        ev.created_at,
        ev.confirmed_at,
        ev.trigger_bar,
        round(ev.trigger_price, 8) if ev.trigger_price is not None else None,
        tuple((idx, round(p, 8), lbl) for idx, p, lbl in ev.points),
    )


def run_truncation_test(bars, label: str, cuts=(150, 250, 350, 500, 750)) -> None:
    sample = bars[:850]
    full_events = detect_patterns(sample)

    for t_cut in cuts:
        if t_cut >= len(sample):
            continue
        trunc_events = detect_patterns(sample[: t_cut + 1])

        # 1. All confirmed patterns with confirmed_at <= t_cut must match 1:1
        full_conf = sorted(
            [_sig(e) for e in full_events if e.confirmed_at is not None and e.confirmed_at <= t_cut]
        )
        trunc_conf = sorted(
            [_sig(e) for e in trunc_events if e.confirmed_at is not None]
        )
        assert full_conf == trunc_conf, (
            f"Causality violation (confirmed) in {label} at t_cut={t_cut}: "
            f"full={len(full_conf)} vs trunc={len(trunc_conf)}"
        )

        # 2. All created patterns with created_at <= t_cut must have identical IDs and created_at
        full_created = sorted(
            [(e.pattern_id, e.created_at) for e in full_events if e.created_at <= t_cut]
        )
        trunc_created = sorted([(e.pattern_id, e.created_at) for e in trunc_events])
        assert full_created == trunc_created, (
            f"Causality violation (created) in {label} at t_cut={t_cut}: "
            f"full={len(full_created)} vs trunc={len(trunc_created)}"
        )

        # 3. No event in trunc_events may reference any bar > t_cut
        for e in trunc_events:
            assert e.created_at <= t_cut, f"created_at > t_cut in {e.pattern_id}"
            if e.confirmed_at is not None:
                assert e.confirmed_at <= t_cut, f"confirmed_at > t_cut in {e.pattern_id}"
            if e.invalidated_at is not None:
                assert e.invalidated_at <= t_cut, f"invalidated_at > t_cut in {e.pattern_id}"

    print(f"TRUNCATION_CAUSALITY_OK [{label}]: tested cuts={cuts} on {len(sample)} bars")


def main() -> None:
    for sym, tf in [("BTCUSDT", "4h"), ("ETHUSDT", "1h")]:
        bars = load_parquet_bars(sym, tf, complete_only=True)
        assert len(bars) >= 850, f"Not enough bars for {sym} {tf}: {len(bars)}"
        run_truncation_test(bars[-1200:], f"{sym}_{tf}")

        events = detect_patterns(bars[-2000:])
        by_sub = Counter((e.family, e.subtype, e.status) for e in events)
        print(f"--- {sym} {tf} (last 2000 bars): total={len(events)} ---")
        for k, v in sorted(by_sub.items()):
            print(f"  {k[0]:12s} {k[1]:14s} {k[2]:11s}: {v}")


if __name__ == "__main__":
    main()
