#!/usr/bin/env python3
"""
tv_pine_core.py
===============
Zentrale, TradingView-paritätsgeprüfte Pine-Script-v5/v6-Grundbibliothek in Python
sowie statischer Repainting- & Lookahead-Linter.

Baut gezielt auf den bereits kausal geprüften Primitiven aus
`backtest_audit/indicators.py` und `degencoder_engine.py` auf.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backtest_audit.indicators import atr_wilder, rsi_wilder, sma
from degencoder_engine import calculate_ema, calculate_stdev, calculate_wma


def na(val: Any) -> bool:
    """Entspricht Pine na(x)."""
    if val is None:
        return True
    try:
        return not math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def nz(val: Any, replacement: float = 0.0) -> float:
    """Entspricht Pine nz(x, y)."""
    return float(replacement) if na(val) else float(val)


def ta_sma(series: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Pine ta.sma(source, length) mit korrekter na-Behandlung am Serienanfang."""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if length <= 0 or n < length:
        return out
    if all(not na(x) for x in series):
        return sma([float(x) for x in series], length)

    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if any(na(x) for x in win):
            continue
        out[i] = sum(float(x) for x in win) / length
    return out


def ta_ema(series: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Pine ta.ema(source, length) — Initialisierung ab erstem validen Fenster."""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if length <= 0 or n < length:
        return out
    if all(not na(x) for x in series):
        return calculate_ema([float(x) for x in series], length)

    first_valid = None
    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if not any(na(x) for x in win):
            out[i] = sum(float(x) for x in win) / length
            first_valid = i
            break
    if first_valid is None:
        return out
    mult = 2.0 / (length + 1.0)
    for i in range(first_valid + 1, n):
        if na(series[i]):
            out[i] = out[i - 1]
        else:
            out[i] = (float(series[i]) - float(out[i - 1])) * mult + float(out[i - 1])
    return out


def ta_rma(series: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Pine ta.rma(source, length) (Wilder Moving Average, alpha = 1 / length)."""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if length <= 0 or n < length:
        return out

    first_valid = None
    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if not any(na(x) for x in win):
            out[i] = sum(float(x) for x in win) / length
            first_valid = i
            break
    if first_valid is None:
        return out

    alpha = 1.0 / length
    for i in range(first_valid + 1, n):
        if na(series[i]):
            out[i] = out[i - 1]
        else:
            out[i] = alpha * float(series[i]) + (1.0 - alpha) * float(out[i - 1])
    return out


def ta_wma(series: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Pine ta.wma(source, length)."""
    n = len(series)
    if length <= 0 or n < length:
        return [None] * n
    if all(not na(x) for x in series):
        return calculate_wma([float(x) for x in series], length)

    out: List[Optional[float]] = [None] * n
    w_sum = length * (length + 1) / 2.0
    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if any(na(x) for x in win):
            continue
        out[i] = sum(float(win[j]) * (j + 1) for j in range(length)) / w_sum
    return out


def ta_vwma(series: Sequence[float], volumes: Sequence[float], length: int) -> List[Optional[float]]:
    """Pine ta.vwma(source, length) = ta.sma(source * volume, length) / ta.sma(volume, length)."""
    n = len(series)
    sv = [float(series[i]) * float(volumes[i]) for i in range(n)]
    num = ta_sma(sv, length)
    den = ta_sma(list(volumes), length)
    out: List[Optional[float]] = [None] * n
    for i in range(n):
        if num[i] is not None and den[i] is not None and den[i] != 0.0:
            out[i] = num[i] / den[i]
    return out


def ta_stdev(series: Sequence[Optional[float]], length: int, biased: bool = True) -> List[Optional[float]]:
    """Pine ta.stdev(source, length) (standardmäßig biased=True wie TradingView)."""
    n = len(series)
    if length <= 0 or n < length:
        return [None] * n
    if biased and all(not na(x) for x in series):
        return calculate_stdev([float(x) for x in series], length)

    out: List[Optional[float]] = [None] * n
    denom = length if biased else max(1, length - 1)
    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if any(na(x) for x in win):
            continue
        vals = [float(x) for x in win]
        m = sum(vals) / length
        out[i] = math.sqrt(sum((x - m) ** 2 for x in vals) / denom)
    return out


def ta_tr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], handle_na: bool = True) -> List[float]:
    """Pine ta.tr(handle_na)."""
    n = len(closes)
    if n == 0:
        return []
    out = [float(highs[0]) - float(lows[0]) if handle_na else float("nan")]
    for i in range(1, n):
        h, l, pc = float(highs[i]), float(lows[i]), float(closes[i - 1])
        out.append(max(h - l, abs(h - pc), abs(l - pc)))
    return out


def ta_atr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], length: int = 14) -> List[Optional[float]]:
    """Pine ta.atr(length) — Wilder RMA über ta.tr(true)."""
    return atr_wilder(list(highs), list(lows), list(closes), length)


def ta_rsi(series: Sequence[float], length: int = 14) -> List[Optional[float]]:
    """Pine ta.rsi(source, length)."""
    return rsi_wilder(list(series), length)


def ta_highest(series: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Pine ta.highest(source, length) inkl. aktuellem Bar t."""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if length <= 0 or n < length:
        return out
    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if any(na(x) for x in win):
            continue
        out[i] = max(float(x) for x in win)
    return out


def ta_lowest(series: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Pine ta.lowest(source, length) inkl. aktuellem Bar t."""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if length <= 0 or n < length:
        return out
    for i in range(length - 1, n):
        win = series[i - length + 1 : i + 1]
        if any(na(x) for x in win):
            continue
        out[i] = min(float(x) for x in win)
    return out


def ta_crossover(a: Sequence[Optional[float]], b: Sequence[Optional[float]]) -> List[bool]:
    """Pine ta.crossover(a, b): a[t] > b[t] and a[t-1] <= b[t-1]."""
    n = min(len(a), len(b))
    out = [False] * n
    for i in range(1, n):
        if na(a[i]) or na(b[i]) or na(a[i - 1]) or na(b[i - 1]):
            continue
        out[i] = (float(a[i]) > float(b[i])) and (float(a[i - 1]) <= float(b[i - 1]))
    return out


def ta_crossunder(a: Sequence[Optional[float]], b: Sequence[Optional[float]]) -> List[bool]:
    """Pine ta.crossunder(a, b): a[t] < b[t] and a[t-1] >= b[t-1]."""
    n = min(len(a), len(b))
    out = [False] * n
    for i in range(1, n):
        if na(a[i]) or na(b[i]) or na(a[i - 1]) or na(b[i - 1]):
            continue
        out[i] = (float(a[i]) < float(b[i])) and (float(a[i - 1]) >= float(b[i - 1]))
    return out


def ta_change(series: Sequence[Optional[float]], length: int = 1) -> List[Optional[float]]:
    """Pine ta.change(source, length)."""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    for i in range(length, n):
        if not na(series[i]) and not na(series[i - length]):
            out[i] = float(series[i]) - float(series[i - length])
    return out


def ta_bb(series: Sequence[Optional[float]], length: int = 20, mult: float = 2.0) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Pine ta.bb(series, length, mult) -> (basis, upper, lower)."""
    basis = ta_sma(series, length)
    dev = ta_stdev(series, length, biased=True)
    n = len(series)
    upper: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    for i in range(n):
        if basis[i] is not None and dev[i] is not None:
            upper[i] = basis[i] + mult * dev[i]
            lower[i] = basis[i] - mult * dev[i]
    return basis, upper, lower


def ta_kc(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    length: int = 20,
    mult: float = 1.5,
    use_exp: bool = True,
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Pine ta.kc(series, length, mult, useTrueRange=true)."""
    basis = ta_ema(closes, length) if use_exp else ta_sma(closes, length)
    rng = ta_rma(ta_tr(highs, lows, closes, True), length)
    n = len(closes)
    upper: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    for i in range(n):
        if basis[i] is not None and rng[i] is not None:
            upper[i] = basis[i] + mult * rng[i]
            lower[i] = basis[i] - mult * rng[i]
    return basis, upper, lower


def ta_macd(
    series: Sequence[Optional[float]],
    fastlen: int = 12,
    slowlen: int = 26,
    siglen: int = 9,
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Pine ta.macd(source, fastlen, slowlen, siglen) -> (macd, signal, hist)."""
    fast = ta_ema(series, fastlen)
    slow = ta_ema(series, slowlen)
    n = len(series)
    macd_line: List[Optional[float]] = [None] * n
    for i in range(n):
        if fast[i] is not None and slow[i] is not None:
            macd_line[i] = fast[i] - slow[i]
    sig_line = ta_ema(macd_line, siglen)
    hist: List[Optional[float]] = [None] * n
    for i in range(n):
        if macd_line[i] is not None and sig_line[i] is not None:
            hist[i] = macd_line[i] - sig_line[i]
    return macd_line, sig_line, hist


def ta_supertrend(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    factor: float = 3.0,
    atr_period: int = 10,
) -> Tuple[List[Optional[float]], List[Optional[int]]]:
    """
    Pine ta.supertrend(factor, atrPeriod) -> (supertrend, direction).
    TradingView-Konvention: direction == -1 ist Aufwärtstrend (Bullish), +1 ist Abwärtstrend (Bearish).
    """
    n = len(closes)
    st: List[Optional[float]] = [None] * n
    direction: List[Optional[int]] = [None] * n
    atr = ta_atr(highs, lows, closes, atr_period)

    upper_band: List[Optional[float]] = [None] * n
    lower_band: List[Optional[float]] = [None] * n

    for i in range(n):
        if atr[i] is None:
            continue
        hl2 = 0.5 * (float(highs[i]) + float(lows[i]))
        raw_upper = hl2 + factor * atr[i]
        raw_lower = hl2 - factor * atr[i]

        prev_u = upper_band[i - 1] if i > 0 else None
        prev_l = lower_band[i - 1] if i > 0 else None
        prev_c = float(closes[i - 1]) if i > 0 else float(closes[i])

        if prev_u is None or prev_l is None:
            upper_band[i] = raw_upper
            lower_band[i] = raw_lower
            direction[i] = 1
            st[i] = upper_band[i]
            continue

        lower_band[i] = raw_lower if (raw_lower > prev_l or prev_c < prev_l) else prev_l
        upper_band[i] = raw_upper if (raw_upper < prev_u or prev_c > prev_u) else prev_u

        prev_st = st[i - 1]
        if prev_st == prev_u:
            dir_i = -1 if float(closes[i]) > upper_band[i] else 1
        else:
            dir_i = 1 if float(closes[i]) < lower_band[i] else -1

        direction[i] = dir_i
        st[i] = lower_band[i] if dir_i == -1 else upper_band[i]

    return st, direction


def ta_dmi(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    di_length: int = 14,
    adx_smoothing: int = 14,
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Pine ta.dmi(diLength, adxSmoothing) -> (di_plus, di_minus, adx)."""
    n = len(closes)
    plus_dm: List[Optional[float]] = [None] * n
    minus_dm: List[Optional[float]] = [None] * n
    tr = ta_tr(highs, lows, closes, True)

    for i in range(1, n):
        up = float(highs[i]) - float(highs[i - 1])
        down = float(lows[i - 1]) - float(lows[i])
        plus_dm[i] = up if (up > down and up > 0.0) else 0.0
        minus_dm[i] = down if (down > up and down > 0.0) else 0.0

    trur = ta_rma(tr, di_length)
    plus_s = ta_rma(plus_dm, di_length)
    minus_s = ta_rma(minus_dm, di_length)

    di_plus: List[Optional[float]] = [None] * n
    di_minus: List[Optional[float]] = [None] * n
    dx: List[Optional[float]] = [None] * n

    for i in range(n):
        if trur[i] is None or trur[i] == 0.0 or plus_s[i] is None or minus_s[i] is None:
            continue
        p = 100.0 * plus_s[i] / trur[i]
        m = 100.0 * minus_s[i] / trur[i]
        di_plus[i] = p
        di_minus[i] = m
        s = p + m
        dx[i] = 100.0 * abs(p - m) / s if s > 0.0 else 0.0

    adx = ta_rma(dx, adx_smoothing)
    return di_plus, di_minus, adx


def ta_stoch(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    length: int = 14,
) -> List[Optional[float]]:
    """Pine ta.stoch(source, high, low, length)."""
    hh = ta_highest(highs, length)
    ll = ta_lowest(lows, length)
    n = len(closes)
    out: List[Optional[float]] = [None] * n
    for i in range(n):
        if hh[i] is None or ll[i] is None:
            continue
        rng = hh[i] - ll[i]
        out[i] = 100.0 * (float(closes[i]) - ll[i]) / rng if rng > 0.0 else 50.0
    return out


def ta_obv(closes: Sequence[float], volumes: Sequence[float]) -> List[float]:
    """Pine ta.obv."""
    n = len(closes)
    if n == 0:
        return []
    out = [0.0] * n
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            out[i] = out[i - 1] + float(volumes[i])
        elif closes[i] < closes[i - 1]:
            out[i] = out[i - 1] - float(volumes[i])
        else:
            out[i] = out[i - 1]
    return out


def ta_pivothigh_causal(highs: Sequence[float], left: int, right: int) -> List[Optional[float]]:
    """
    Streng kausale Pivot-High-Erkennung:
    Ein Pivot am Index p = t - right wird ERST zum Zeitpunkt t bestätigt (wenn die `right`
    rechten Kerzen geschlossen sind). Gibt zum Bestätigungszeitpunkt t den Pivot-Wert zurück.
    """
    n = len(highs)
    out: List[Optional[float]] = [None] * n
    for t in range(left + right, n):
        p = t - right
        piv = float(highs[p])
        is_left_ok = all(float(highs[j]) <= piv for j in range(p - left, p))
        is_right_ok = all(float(highs[j]) < piv for j in range(p + 1, p + right + 1))
        if is_left_ok and is_right_ok:
            out[t] = piv
    return out


def ta_pivotlow_causal(lows: Sequence[float], left: int, right: int) -> List[Optional[float]]:
    """Streng kausale Pivot-Low-Erkennung: bestätigt erst zum Zeitpunkt t = p + right."""
    n = len(lows)
    out: List[Optional[float]] = [None] * n
    for t in range(left + right, n):
        p = t - right
        piv = float(lows[p])
        is_left_ok = all(float(lows[j]) >= piv for j in range(p - left, p))
        is_right_ok = all(float(lows[j]) > piv for j in range(p + 1, p + right + 1))
        if is_left_ok and is_right_ok:
            out[t] = piv
    return out


def ta_barssince(cond: Sequence[bool]) -> List[Optional[int]]:
    """Pine ta.barssince(condition)."""
    out: List[Optional[int]] = [None] * len(cond)
    last_true: Optional[int] = None
    for i, c in enumerate(cond):
        if c:
            last_true = i
            out[i] = 0
        elif last_true is not None:
            out[i] = i - last_true
    return out


def ta_valuewhen(cond: Sequence[bool], source: Sequence[Optional[float]], occurrence: int = 0) -> List[Optional[float]]:
    """Pine ta.valuewhen(condition, source, occurrence)."""
    out: List[Optional[float]] = [None] * len(cond)
    vals: List[Optional[float]] = []
    for i, c in enumerate(cond):
        if c:
            vals.append(source[i])
        if len(vals) > occurrence:
            out[i] = vals[-1 - occurrence]
    return out


def lint_pine_source(code: str) -> Dict[str, Any]:
    """
    Statischer Linter auf Repainting-, Lookahead- und Nicht-Backtestbarkeit-Risiken.
    """
    issues: List[Dict[str, str]] = []
    checks = [
        ("LOOKAHEAD_ON", "HIGH", r"lookahead\s*=\s*(?:barmerge\.)?lookahead_on"),
        ("REQUEST_SECURITY", "MEDIUM", r"(?:request\.)?security\s*\("),
        ("PIVOT_LOOKBACK_DELAY", "MEDIUM", r"(?:ta\.)?pivot(?:high|low)\s*\("),
        ("REALTIME_BARSTATE", "HIGH", r"barstate\.isrealtime|barstate\.isconfirmed"),
        ("CALC_ON_EVERY_TICK", "HIGH", r"calc_on_every_tick\s*=\s*true"),
        ("TIMENOW_USAGE", "HIGH", r"\btimenow\b"),
        ("DYNAMIC_HTF_ARRAY_OR_MATRIX", "INFO", r"\bmatrix\.|array\.new"),
    ]
    for tag, sev, pat in checks:
        if re.search(pat, code):
            issues.append({"rule": tag, "severity": sev})

    has_strategy = bool(re.search(r"\bstrategy\s*\(", code))
    has_signal_primitives = bool(
        re.search(
            r"strategy\.(?:entry|order|close)|alertcondition\s*\(|plotshape\s*\(|plotchar\s*\(|ta\.crossover|ta\.crossunder",
            code,
        )
    )
    high_risk = any(x["severity"] == "HIGH" for x in issues)
    return {
        "has_strategy": has_strategy,
        "has_signal_primitives": has_signal_primitives,
        "high_repaint_risk": high_risk,
        "issues": issues,
    }
