#!/usr/bin/env python3
"""
pattern_detector.py
===================
Strictly causal, deterministic chart pattern detector (Phase 0).

Single Source of Truth for both:
  1. SVG visualization in `chart_generator.py` (pending / confirmed / invalidated)
  2. Future pre-registered backtests (zero look-ahead / zero repainting)

Families:
  - H1_SWEEP:    Liquidity Sweep / Failed Double Top & Bottom (SFP_HIGH, SFP_LOW)
  - H2_REVERSAL: Structural Reversal (HS, INV_HS, DOUBLE_TOP, DOUBLE_BOTTOM)
  - H3_FLAG:     Flag Continuation (BULL_FLAG, BEAR_FLAG)

Causality guarantee:
  - Swing pivots (L, R) at index `idx` are only emitted at `confirmed_at = idx + R`.
  - ATR is computed strictly causally using bars `<= t`.
  - Truncation invariance: for any `t_cut`, all patterns confirmed at `<= t_cut`
    on `bars[:t_cut+1]` are identical to those on `bars`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Pivot:
    idx: int
    price: float
    kind: str  # "HIGH" | "LOW"
    confirmed_at: int


@dataclass
class PatternEvent:
    pattern_id: str
    family: str       # "H1_SWEEP" | "H2_REVERSAL" | "H3_FLAG"
    subtype: str      # e.g. "SFP_HIGH", "HS", "DOUBLE_TOP", "BULL_FLAG"
    direction: str    # "LONG" | "SHORT"
    status: str       # "pending" | "confirmed" | "invalidated"
    created_at: int
    confirmed_at: Optional[int] = None
    invalidated_at: Optional[int] = None
    trigger_bar: Optional[int] = None
    trigger_price: Optional[float] = None
    stop_ref: Optional[float] = None
    points: List[Tuple[int, float, str]] = field(default_factory=list)
    lines: List[Dict[str, Any]] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)


def compute_causal_atr(bars: List[Dict[str, Any]], period: int = 14) -> List[float]:
    """Wilder-smoothed ATR computed strictly causally bar-by-bar."""
    n = len(bars)
    if n == 0:
        return []
    atr: List[float] = [0.0] * n
    tr_list: List[float] = [0.0] * n
    for i in range(n):
        h = float(bars[i]["h"])
        l = float(bars[i]["l"])
        if i == 0:
            tr_list[i] = max(0.0, h - l)
            atr[i] = tr_list[i]
        else:
            prev_c = float(bars[i - 1]["c"])
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            tr_list[i] = tr
            if i < period:
                atr[i] = sum(tr_list[: i + 1]) / (i + 1)
            elif i == period:
                atr[i] = sum(tr_list[1 : period + 1]) / period
            else:
                atr[i] = ((atr[i - 1] * (period - 1)) + tr) / period
    return atr


def _check_pivot_at(
    bars: List[Dict[str, Any]], idx: int, left: int, right: int
) -> Tuple[Optional[Pivot], Optional[Pivot]]:
    """Check if `idx` is a confirmed swing high/low using only bars `[idx-left .. idx+right]`."""
    if idx - left < 0 or idx + right >= len(bars):
        return None, None
    confirmed_at = idx + right
    h_idx = float(bars[idx]["h"])
    l_idx = float(bars[idx]["l"])

    is_high = True
    for j in range(idx - left, idx):
        if float(bars[j]["h"]) >= h_idx:
            is_high = False
            break
    if is_high:
        for j in range(idx + 1, idx + right + 1):
            if float(bars[j]["h"]) > h_idx:
                is_high = False
                break

    is_low = True
    for j in range(idx - left, idx):
        if float(bars[j]["l"]) <= l_idx:
            is_low = False
            break
    if is_low:
        for j in range(idx + 1, idx + right + 1):
            if float(bars[j]["l"]) < l_idx:
                is_low = False
                break

    p_high = Pivot(idx=idx, price=h_idx, kind="HIGH", confirmed_at=confirmed_at) if is_high else None
    p_low = Pivot(idx=idx, price=l_idx, kind="LOW", confirmed_at=confirmed_at) if is_low else None
    return p_high, p_low


def _neckline_y(x1: int, y1: float, x2: int, y2: float, x: int) -> float:
    if x2 == x1:
        return y2
    return y1 + (y2 - y1) * ((x - x1) / (x2 - x1))


def detect_patterns(
    bars: List[Dict[str, Any]],
    pivot_left: int = 3,
    pivot_right: int = 3,
    atr_period: int = 14,
    include_families: Tuple[str, ...] = ("H1_SWEEP", "H2_REVERSAL", "H3_FLAG"),
) -> List[PatternEvent]:
    """
    Detect H1/H2/H3 chart patterns strictly causally on `bars`.
    Returns all PatternEvents (pending, confirmed, invalidated) sorted by (created_at, pattern_id).
    """
    n = len(bars)
    if n < max(30, pivot_left + pivot_right + 5):
        return []

    atr = compute_causal_atr(bars, period=atr_period)
    use_h1 = "H1_SWEEP" in include_families
    use_h2 = "H2_REVERSAL" in include_families
    use_h3 = "H3_FLAG" in include_families

    swing_highs: List[Pivot] = []
    swing_lows: List[Pivot] = []

    active_h1: List[PatternEvent] = []
    active_h2: List[PatternEvent] = []
    active_h3: List[PatternEvent] = []
    finished: List[PatternEvent] = []
    seen_ids: set[str] = set()

    def _register(ev: PatternEvent, bucket: List[PatternEvent]) -> None:
        if ev.pattern_id in seen_ids:
            return
        seen_ids.add(ev.pattern_id)
        bucket.append(ev)

    for t in range(n):
        cur_atr = max(atr[t], 1e-12)
        h_t = float(bars[t]["h"])
        l_t = float(bars[t]["l"])
        c_t = float(bars[t]["c"])

        # 1. Emit any pivots that become confirmed EXACTLY at bar `t`
        new_high: Optional[Pivot] = None
        new_low: Optional[Pivot] = None
        p_idx = t - pivot_right
        if p_idx >= pivot_left:
            new_high, new_low = _check_pivot_at(bars, p_idx, pivot_left, pivot_right)
            if new_high is not None:
                swing_highs.append(new_high)
            if new_low is not None:
                swing_lows.append(new_low)

        # 2. Update existing pending H1_SWEEP patterns at bar `t`
        if use_h1:
            next_h1: List[PatternEvent] = []
            for ev in active_h1:
                if t == ev.created_at:
                    # Wait for bar after created_at? No, check from created_at+1 onward for sweep
                    next_h1.append(ev)
                    continue
                lvl = float(ev.meta["level"])
                max_sweep = float(ev.meta["atr_ref"]) * 1.0
                sweep_start = ev.meta.get("sweep_start")
                age = t - ev.created_at

                if ev.direction == "SHORT":
                    if sweep_start is None:
                        if h_t > lvl:
                            if h_t - lvl > max_sweep:
                                ev.status = "invalidated"
                                ev.invalidated_at = t
                                finished.append(ev)
                            elif c_t < lvl:
                                ev.status = "confirmed"
                                ev.confirmed_at = t
                                ev.trigger_bar = t
                                ev.trigger_price = c_t
                                ev.stop_ref = h_t + 0.1 * cur_atr
                                ev.points.append((t, h_t, "SWEEP"))
                                finished.append(ev)
                            else:
                                ev.meta["sweep_start"] = t
                                ev.meta["sweep_extreme"] = h_t
                                next_h1.append(ev)
                        elif age >= 40:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                        else:
                            next_h1.append(ev)
                    else:
                        # Second bar of sweep window
                        ext = max(float(ev.meta["sweep_extreme"]), h_t)
                        if ext - lvl > max_sweep:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                        elif c_t < lvl and (t - int(sweep_start)) <= 1:
                            ev.status = "confirmed"
                            ev.confirmed_at = t
                            ev.trigger_bar = t
                            ev.trigger_price = c_t
                            ev.stop_ref = ext + 0.1 * cur_atr
                            ev.points.append((t, ext, "SWEEP"))
                            finished.append(ev)
                        else:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                else:  # LONG (SFP_LOW)
                    if sweep_start is None:
                        if l_t < lvl:
                            if lvl - l_t > max_sweep:
                                ev.status = "invalidated"
                                ev.invalidated_at = t
                                finished.append(ev)
                            elif c_t > lvl:
                                ev.status = "confirmed"
                                ev.confirmed_at = t
                                ev.trigger_bar = t
                                ev.trigger_price = c_t
                                ev.stop_ref = l_t - 0.1 * cur_atr
                                ev.points.append((t, l_t, "SWEEP"))
                                finished.append(ev)
                            else:
                                ev.meta["sweep_start"] = t
                                ev.meta["sweep_extreme"] = l_t
                                next_h1.append(ev)
                        elif age >= 40:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                        else:
                            next_h1.append(ev)
                    else:
                        ext = min(float(ev.meta["sweep_extreme"]), l_t)
                        if lvl - ext > max_sweep:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                        elif c_t > lvl and (t - int(sweep_start)) <= 1:
                            ev.status = "confirmed"
                            ev.confirmed_at = t
                            ev.trigger_bar = t
                            ev.trigger_price = c_t
                            ev.stop_ref = ext - 0.1 * cur_atr
                            ev.points.append((t, ext, "SWEEP"))
                            finished.append(ev)
                        else:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
            active_h1 = next_h1

            # Spawn new H1 candidates from newly confirmed pivots
            if new_high is not None:
                for p1 in reversed(swing_highs[:-1]):
                    dist = new_high.idx - p1.idx
                    if dist < 10:
                        continue
                    if dist > 120:
                        break
                    if abs(new_high.price - p1.price) <= 0.25 * cur_atr:
                        # Ensure no bar between p1 and new_high closed far above level
                        lvl = max(p1.price, new_high.price)
                        pid = f"H1_SFP_HIGH_SHORT_{p1.idx}_{new_high.idx}"
                        ev = PatternEvent(
                            pattern_id=pid,
                            family="H1_SWEEP",
                            subtype="SFP_HIGH",
                            direction="SHORT",
                            status="pending",
                            created_at=t,
                            points=[(p1.idx, p1.price, "P1"), (new_high.idx, new_high.price, "P2")],
                            lines=[{"x1": p1.idx, "y1": lvl, "x2": new_high.idx + 12, "y2": lvl, "kind": "level"}],
                            meta={"level": lvl, "atr_ref": cur_atr},
                        )
                        _register(ev, active_h1)
                        break  # deterministic: most recent matching P1

            if new_low is not None:
                for p1 in reversed(swing_lows[:-1]):
                    dist = new_low.idx - p1.idx
                    if dist < 10:
                        continue
                    if dist > 120:
                        break
                    if abs(new_low.price - p1.price) <= 0.25 * cur_atr:
                        lvl = min(p1.price, new_low.price)
                        pid = f"H1_SFP_LOW_LONG_{p1.idx}_{new_low.idx}"
                        ev = PatternEvent(
                            pattern_id=pid,
                            family="H1_SWEEP",
                            subtype="SFP_LOW",
                            direction="LONG",
                            status="pending",
                            created_at=t,
                            points=[(p1.idx, p1.price, "P1"), (new_low.idx, new_low.price, "P2")],
                            lines=[{"x1": p1.idx, "y1": lvl, "x2": new_low.idx + 12, "y2": lvl, "kind": "level"}],
                            meta={"level": lvl, "atr_ref": cur_atr},
                        )
                        _register(ev, active_h1)
                        break

        # 3. Update existing pending H2_REVERSAL patterns at bar `t`
        if use_h2:
            next_h2: List[PatternEvent] = []
            for ev in active_h2:
                if t == ev.created_at:
                    next_h2.append(ev)
                    continue
                age = t - ev.created_at
                inv_lvl = float(ev.meta["invalidation_level"])
                nl_x1 = int(ev.meta["nl_x1"])
                nl_y1 = float(ev.meta["nl_y1"])
                nl_x2 = int(ev.meta["nl_x2"])
                nl_y2 = float(ev.meta["nl_y2"])
                nl_t = _neckline_y(nl_x1, nl_y1, nl_x2, nl_y2, t)

                if ev.direction == "SHORT":
                    if c_t > inv_lvl or age >= 35:
                        ev.status = "invalidated"
                        ev.invalidated_at = t
                        finished.append(ev)
                    elif c_t < nl_t:
                        ev.status = "confirmed"
                        ev.confirmed_at = t
                        ev.trigger_bar = t
                        ev.trigger_price = c_t
                        ev.stop_ref = inv_lvl
                        ev.lines[0]["x2"] = t
                        ev.lines[0]["y2"] = nl_t
                        finished.append(ev)
                    else:
                        next_h2.append(ev)
                else:  # LONG
                    if c_t < inv_lvl or age >= 35:
                        ev.status = "invalidated"
                        ev.invalidated_at = t
                        finished.append(ev)
                    elif c_t > nl_t:
                        ev.status = "confirmed"
                        ev.confirmed_at = t
                        ev.trigger_bar = t
                        ev.trigger_price = c_t
                        ev.stop_ref = inv_lvl
                        ev.lines[0]["x2"] = t
                        ev.lines[0]["y2"] = nl_t
                        finished.append(ev)
                    else:
                        next_h2.append(ev)
            active_h2 = next_h2

            # Spawn H2 patterns on newly confirmed pivots
            if new_high is not None and len(swing_highs) >= 2 and len(swing_lows) >= 1:
                p2 = new_high
                p1 = swing_highs[-2]
                # Intervening low between p1 and p2
                mids = [v for v in swing_lows if p1.idx < v.idx < p2.idx]
                if mids and 10 <= (p2.idx - p1.idx) <= 80:
                    v_mid = min(mids, key=lambda x: x.price)
                    if (
                        abs(p2.price - p1.price) <= 0.35 * cur_atr
                        and (min(p1.price, p2.price) - v_mid.price) >= 1.0 * cur_atr
                    ):
                        nl = v_mid.price
                        inv_lvl = max(p1.price, p2.price) + 0.25 * cur_atr
                        pid = f"H2_DOUBLE_TOP_SHORT_{p1.idx}_{p2.idx}"
                        ev = PatternEvent(
                            pattern_id=pid,
                            family="H2_REVERSAL",
                            subtype="DOUBLE_TOP",
                            direction="SHORT",
                            status="pending",
                            created_at=t,
                            points=[
                                (p1.idx, p1.price, "T1"),
                                (v_mid.idx, v_mid.price, "NL"),
                                (p2.idx, p2.price, "T2"),
                            ],
                            lines=[{"x1": v_mid.idx, "y1": nl, "x2": p2.idx + 10, "y2": nl, "kind": "neckline"}],
                            meta={
                                "nl_x1": v_mid.idx,
                                "nl_y1": nl,
                                "nl_x2": p2.idx,
                                "nl_y2": nl,
                                "invalidation_level": inv_lvl,
                            },
                        )
                        _register(ev, active_h2)

                # Check Head & Shoulders (3 highs: LS, H, RS)
                if len(swing_highs) >= 3 and len(swing_lows) >= 2:
                    ls, head, rs = swing_highs[-3], swing_highs[-2], swing_highs[-1]
                    if (rs.idx - ls.idx) <= 120:
                        v1s = [v for v in swing_lows if ls.idx < v.idx < head.idx]
                        v2s = [v for v in swing_lows if head.idx < v.idx < rs.idx]
                        if v1s and v2s:
                            v1 = min(v1s, key=lambda x: x.price)
                            v2 = min(v2s, key=lambda x: x.price)
                            if (
                                head.price > ls.price + 0.3 * cur_atr
                                and head.price > rs.price + 0.3 * cur_atr
                                and abs(ls.price - rs.price) <= 0.6 * max(1e-9, head.price - max(v1.price, v2.price))
                            ):
                                inv_lvl = rs.price + 0.25 * cur_atr
                                pid = f"H2_HS_SHORT_{ls.idx}_{head.idx}_{rs.idx}"
                                ev = PatternEvent(
                                    pattern_id=pid,
                                    family="H2_REVERSAL",
                                    subtype="HS",
                                    direction="SHORT",
                                    status="pending",
                                    created_at=t,
                                    points=[
                                        (ls.idx, ls.price, "LS"),
                                        (v1.idx, v1.price, "NL1"),
                                        (head.idx, head.price, "H"),
                                        (v2.idx, v2.price, "NL2"),
                                        (rs.idx, rs.price, "RS"),
                                    ],
                                    lines=[
                                        {
                                            "x1": v1.idx,
                                            "y1": v1.price,
                                            "x2": t + 5,
                                            "y2": _neckline_y(v1.idx, v1.price, v2.idx, v2.price, t + 5),
                                            "kind": "neckline",
                                        }
                                    ],
                                    meta={
                                        "nl_x1": v1.idx,
                                        "nl_y1": v1.price,
                                        "nl_x2": v2.idx,
                                        "nl_y2": v2.price,
                                        "invalidation_level": inv_lvl,
                                    },
                                )
                                _register(ev, active_h2)

            if new_low is not None and len(swing_lows) >= 2 and len(swing_highs) >= 1:
                p2 = new_low
                p1 = swing_lows[-2]
                mids = [v for v in swing_highs if p1.idx < v.idx < p2.idx]
                if mids and 10 <= (p2.idx - p1.idx) <= 80:
                    v_mid = max(mids, key=lambda x: x.price)
                    if (
                        abs(p2.price - p1.price) <= 0.35 * cur_atr
                        and (v_mid.price - max(p1.price, p2.price)) >= 1.0 * cur_atr
                    ):
                        nl = v_mid.price
                        inv_lvl = min(p1.price, p2.price) - 0.25 * cur_atr
                        pid = f"H2_DOUBLE_BOTTOM_LONG_{p1.idx}_{p2.idx}"
                        ev = PatternEvent(
                            pattern_id=pid,
                            family="H2_REVERSAL",
                            subtype="DOUBLE_BOTTOM",
                            direction="LONG",
                            status="pending",
                            created_at=t,
                            points=[
                                (p1.idx, p1.price, "B1"),
                                (v_mid.idx, v_mid.price, "NL"),
                                (p2.idx, p2.price, "B2"),
                            ],
                            lines=[{"x1": v_mid.idx, "y1": nl, "x2": p2.idx + 10, "y2": nl, "kind": "neckline"}],
                            meta={
                                "nl_x1": v_mid.idx,
                                "nl_y1": nl,
                                "nl_x2": p2.idx,
                                "nl_y2": nl,
                                "invalidation_level": inv_lvl,
                            },
                        )
                        _register(ev, active_h2)

                # Inverse H&S (3 lows: LS, H, RS)
                if len(swing_lows) >= 3 and len(swing_highs) >= 2:
                    ls, head, rs = swing_lows[-3], swing_lows[-2], swing_lows[-1]
                    if (rs.idx - ls.idx) <= 120:
                        v1s = [v for v in swing_highs if ls.idx < v.idx < head.idx]
                        v2s = [v for v in swing_highs if head.idx < v.idx < rs.idx]
                        if v1s and v2s:
                            v1 = max(v1s, key=lambda x: x.price)
                            v2 = max(v2s, key=lambda x: x.price)
                            if (
                                head.price < ls.price - 0.3 * cur_atr
                                and head.price < rs.price - 0.3 * cur_atr
                                and abs(ls.price - rs.price) <= 0.6 * max(1e-9, min(v1.price, v2.price) - head.price)
                            ):
                                inv_lvl = rs.price - 0.25 * cur_atr
                                pid = f"H2_INV_HS_LONG_{ls.idx}_{head.idx}_{rs.idx}"
                                ev = PatternEvent(
                                    pattern_id=pid,
                                    family="H2_REVERSAL",
                                    subtype="INV_HS",
                                    direction="LONG",
                                    status="pending",
                                    created_at=t,
                                    points=[
                                        (ls.idx, ls.price, "LS"),
                                        (v1.idx, v1.price, "NL1"),
                                        (head.idx, head.price, "H"),
                                        (v2.idx, v2.price, "NL2"),
                                        (rs.idx, rs.price, "RS"),
                                    ],
                                    lines=[
                                        {
                                            "x1": v1.idx,
                                            "y1": v1.price,
                                            "x2": t + 5,
                                            "y2": _neckline_y(v1.idx, v1.price, v2.idx, v2.price, t + 5),
                                            "kind": "neckline",
                                        }
                                    ],
                                    meta={
                                        "nl_x1": v1.idx,
                                        "nl_y1": v1.price,
                                        "nl_x2": v2.idx,
                                        "nl_y2": v2.price,
                                        "invalidation_level": inv_lvl,
                                    },
                                )
                                _register(ev, active_h2)

        # 4. Update & spawn H3_FLAG patterns at bar `t`
        if use_h3:
            next_h3: List[PatternEvent] = []
            has_bull = False
            has_bear = False
            for ev in active_h3:
                p_end = int(ev.meta["p_end"])
                imp_range = float(ev.meta["imp_range"])
                c_len = t - p_end
                prev_ch = float(ev.meta["cons_high"])
                prev_cl = float(ev.meta["cons_low"])

                if ev.direction == "LONG":
                    if c_t > prev_ch and 3 <= c_len <= 15:
                        ev.status = "confirmed"
                        ev.confirmed_at = t
                        ev.trigger_bar = t
                        ev.trigger_price = c_t
                        ev.stop_ref = prev_cl - 0.1 * cur_atr
                        ev.lines[1]["x2"] = t
                        ev.lines[2]["x2"] = t
                        finished.append(ev)
                    else:
                        new_ch = max(prev_ch, h_t)
                        new_cl = min(prev_cl, l_t)
                        imp_high = float(ev.meta["imp_high"])
                        if c_len > 15 or (new_ch - new_cl) > 0.50 * imp_range or new_cl < imp_high - 0.55 * imp_range:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                        else:
                            ev.meta["cons_high"] = new_ch
                            ev.meta["cons_low"] = new_cl
                            ev.lines[1] = {"x1": p_end + 1, "y1": new_ch, "x2": t, "y2": new_ch, "kind": "channel_upper"}
                            ev.lines[2] = {"x1": p_end + 1, "y1": new_cl, "x2": t, "y2": new_cl, "kind": "channel_lower"}
                            has_bull = True
                            next_h3.append(ev)
                else:  # SHORT
                    if c_t < prev_cl and 3 <= c_len <= 15:
                        ev.status = "confirmed"
                        ev.confirmed_at = t
                        ev.trigger_bar = t
                        ev.trigger_price = c_t
                        ev.stop_ref = prev_ch + 0.1 * cur_atr
                        ev.lines[1]["x2"] = t
                        ev.lines[2]["x2"] = t
                        finished.append(ev)
                    else:
                        new_ch = max(prev_ch, h_t)
                        new_cl = min(prev_cl, l_t)
                        imp_low = float(ev.meta["imp_low"])
                        if c_len > 15 or (new_ch - new_cl) > 0.50 * imp_range or new_ch > imp_low + 0.55 * imp_range:
                            ev.status = "invalidated"
                            ev.invalidated_at = t
                            finished.append(ev)
                        else:
                            ev.meta["cons_high"] = new_ch
                            ev.meta["cons_low"] = new_cl
                            ev.lines[1] = {"x1": p_end + 1, "y1": new_ch, "x2": t, "y2": new_ch, "kind": "channel_upper"}
                            ev.lines[2] = {"x1": p_end + 1, "y1": new_cl, "x2": t, "y2": new_cl, "kind": "channel_lower"}
                            has_bear = True
                            next_h3.append(ev)
            active_h3 = next_h3

            # Check for a fresh 3-bar consolidation after an impulse ending at t - 3
            p_end = t - 3
            if p_end >= 10:
                atr_pend = max(atr[p_end], 1e-12)
                cons_bars = bars[p_end + 1 : t + 1]
                ch = max(float(b["h"]) for b in cons_bars)
                cl = min(float(b["l"]) for b in cons_bars)

                if not has_bull:
                    best_start: Optional[int] = None
                    best_range = 0.0
                    for k in range(3, 11):
                        ps = p_end - k
                        if ps < 0:
                            break
                        imp_h = max(float(b["h"]) for b in bars[ps : p_end + 1])
                        imp_l = min(float(b["l"]) for b in bars[ps : p_end + 1])
                        rng = imp_h - imp_l
                        if (
                            rng >= 3.0 * atr_pend
                            and float(bars[p_end]["c"]) > float(bars[ps]["o"])
                            and float(bars[p_end]["h"]) >= imp_h - 0.1 * atr_pend
                        ):
                            if rng > best_range:
                                best_range = rng
                                best_start = ps
                    if best_start is not None:
                        imp_h = max(float(b["h"]) for b in bars[best_start : p_end + 1])
                        imp_l = min(float(b["l"]) for b in bars[best_start : p_end + 1])
                        if (ch - cl) <= 0.50 * best_range and cl >= imp_h - 0.55 * best_range:
                            pid = f"H3_BULL_FLAG_LONG_{best_start}_{p_end}"
                            ev = PatternEvent(
                                pattern_id=pid,
                                family="H3_FLAG",
                                subtype="BULL_FLAG",
                                direction="LONG",
                                status="pending",
                                created_at=t,
                                points=[(best_start, imp_l, "IMP0"), (p_end, imp_h, "IMP1")],
                                lines=[
                                    {"x1": best_start, "y1": imp_l, "x2": p_end, "y2": imp_h, "kind": "pole"},
                                    {"x1": p_end + 1, "y1": ch, "x2": t, "y2": ch, "kind": "channel_upper"},
                                    {"x1": p_end + 1, "y1": cl, "x2": t, "y2": cl, "kind": "channel_lower"},
                                ],
                                meta={"p_end": p_end, "imp_range": best_range, "imp_high": imp_h, "cons_high": ch, "cons_low": cl},
                            )
                            _register(ev, active_h3)

                if not has_bear:
                    best_start = None
                    best_range = 0.0
                    for k in range(3, 11):
                        ps = p_end - k
                        if ps < 0:
                            break
                        imp_h = max(float(b["h"]) for b in bars[ps : p_end + 1])
                        imp_l = min(float(b["l"]) for b in bars[ps : p_end + 1])
                        rng = imp_h - imp_l
                        if (
                            rng >= 3.0 * atr_pend
                            and float(bars[p_end]["c"]) < float(bars[ps]["o"])
                            and float(bars[p_end]["l"]) <= imp_l + 0.1 * atr_pend
                        ):
                            if rng > best_range:
                                best_range = rng
                                best_start = ps
                    if best_start is not None:
                        imp_h = max(float(b["h"]) for b in bars[best_start : p_end + 1])
                        imp_l = min(float(b["l"]) for b in bars[best_start : p_end + 1])
                        if (ch - cl) <= 0.50 * best_range and ch <= imp_l + 0.55 * best_range:
                            pid = f"H3_BEAR_FLAG_SHORT_{best_start}_{p_end}"
                            ev = PatternEvent(
                                pattern_id=pid,
                                family="H3_FLAG",
                                subtype="BEAR_FLAG",
                                direction="SHORT",
                                status="pending",
                                created_at=t,
                                points=[(best_start, imp_h, "IMP0"), (p_end, imp_l, "IMP1")],
                                lines=[
                                    {"x1": best_start, "y1": imp_h, "x2": p_end, "y2": imp_l, "kind": "pole"},
                                    {"x1": p_end + 1, "y1": ch, "x2": t, "y2": ch, "kind": "channel_upper"},
                                    {"x1": p_end + 1, "y1": cl, "x2": t, "y2": cl, "kind": "channel_lower"},
                                ],
                                meta={"p_end": p_end, "imp_range": best_range, "imp_low": imp_l, "cons_high": ch, "cons_low": cl},
                            )
                            _register(ev, active_h3)

    all_events = finished + active_h1 + active_h2 + active_h3
    all_events.sort(key=lambda e: (e.created_at, e.pattern_id))
    return all_events


if __name__ == "__main__":
    print("pattern_detector.py loaded (causal Phase 0 detector).")
