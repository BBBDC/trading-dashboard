#!/usr/bin/env python3
"""
render_pattern_phase0_review.py
===============================
Phase 0 visual sanity check:
Samples 50 random confirmed pattern detections across H1_SWEEP, H2_REVERSAL, H3_FLAG
on real parquet_lake data and renders them as SVGs via chart_generator.py
into reports/pattern_phase0_review/ (without computing any PnL/returns).
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from chart_generator import generate_svg_chart
from data_lake.timeframe_aggregator import load_parquet_bars
from pattern_detector import detect_patterns

OUT_DIR = Path(__file__).resolve().parent / "reports" / "pattern_phase0_review"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)

    sources = [
        ("BTCUSDT", "4h"),
        ("ETHUSDT", "1h"),
        ("SOLUSDT", "4h"),
        ("EURUSD", "fx_4h"),
    ]

    pool = []
    for sym, tf in sources:
        bars = load_parquet_bars(sym, tf, complete_only=True)
        if len(bars) < 300:
            continue
        # Use a clean slice of up to 4000 bars for Phase 0 geometry review
        bars_slice = bars[-4000:]
        events = detect_patterns(bars_slice)
        for ev in events:
            if ev.status == "confirmed" and ev.confirmed_at is not None and ev.confirmed_at >= 120:
                pool.append((sym, tf, bars_slice, ev))

    by_fam = {
        "H1_SWEEP": [x for x in pool if x[3].family == "H1_SWEEP"],
        "H2_REVERSAL": [x for x in pool if x[3].family == "H2_REVERSAL"],
        "H3_FLAG": [x for x in pool if x[3].family == "H3_FLAG"],
    }

    # Sample up to 18 H1, 16 H2, 16 H3 = 50 SVGs
    targets = {"H1_SWEEP": 18, "H2_REVERSAL": 16, "H3_FLAG": 16}
    selected = []
    for fam, k in targets.items():
        items = by_fam[fam]
        rng.shuffle(items)
        selected.extend(items[: min(k, len(items))])

    # Top up to 50 if any family had fewer
    if len(selected) < 50:
        selected_ids = {(s, t, e.pattern_id) for s, t, _, e in selected}
        rest = [x for x in pool if (x[0], x[1], x[3].pattern_id) not in selected_ids]
        rng.shuffle(rest)
        selected.extend(rest[: 50 - len(selected)])

    manifest = []
    for idx, (sym, tf, bars_slice, ev) in enumerate(selected[:50], start=1):
        end_idx = min(len(bars_slice), ev.confirmed_at + 10)
        start_idx = max(0, end_idx - 260)
        window_bars = bars_slice[start_idx:end_idx]

        # Re-adjust event indices into window_bars coordinates for clean rendering
        # Better: run detect_patterns on window_bars directly (strictly causal!)
        win_events = detect_patterns(window_bars)
        svg_str = generate_svg_chart(
            window_bars,
            {"name": f"{sym} · {ev.subtype} ({ev.direction})"},
            timeframe=tf.replace("fx_", ""),
            n_bars=90,
            patterns=win_events,
            show_patterns=True,
        )
        assert "<svg " in svg_str and "[UNVALIDATED PATTERN LAYER]" in svg_str
        fname = f"{idx:02d}_{sym}_{tf}_{ev.subtype}_{ev.pattern_id}.svg"
        (OUT_DIR / fname).write_text(svg_str, encoding="utf-8")
        manifest.append(
            {
                "file": fname,
                "symbol": sym,
                "timeframe": tf,
                "family": ev.family,
                "subtype": ev.subtype,
                "direction": ev.direction,
                "pattern_id": ev.pattern_id,
            }
        )

    # Also verify backward compatibility of default generate_svg_chart()
    compat_svg = generate_svg_chart(selected[0][2][-100:], {"name": "COMPAT_TEST"}, timeframe="4h")
    assert "<svg " in compat_svg and "[UNVALIDATED PATTERN LAYER]" not in compat_svg

    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"RENDERED_SVGS={len(manifest)} into {OUT_DIR}")
    for fam in ("H1_SWEEP", "H2_REVERSAL", "H3_FLAG"):
        cnt = sum(1 for m in manifest if m["family"] == fam)
        print(f"  {fam}: {cnt} SVGs (pool={len(by_fam[fam])})")


if __name__ == "__main__":
    main()
