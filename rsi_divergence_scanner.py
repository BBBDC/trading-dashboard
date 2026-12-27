#!/usr/bin/env python3
"""
rsi_divergence_scanner.py (v2.0 — alle Opus P0/P1-Audit-Befunde eingearbeitet)
=============================================================================
- Globaler `flock` gegen Parallelläufe (P1-23)
- `event_id` = `feed|tf|type|p2_ts` (kein Doppel-Alert bei Anker-Wechsel, P1-11)
- `underlying_group`-Dedup (z. B. SPY vs. ^GSPC, US vs. EU, P1-9)
- Persistente Outbox pro `(event_id, chat_id)` mit Quittierung NACH Erfolg, 429-`retry_after`,
  1 msg/s Limit und Abbruch bei leerer Empfängerliste (P0-4)
- Altersbasierte Bereinigung `seen_events: {event_id: first_seen_ts}` (120 Tage, P0-5)
- Auto-Seed bei fehlendem oder defektem State inkl. Backup & Admin-Warnung (P0-6)
- Ausgewogener Verifikations-Sample-Exporter (`limit` je Typ + alle 6 TFs + >=3 Binance, P0-7)
- Dynamische Zeitzone `MEZ`/`MESZ`, `Feed:`-Angabe, `Letzter Schlusskurs`, TradingView-Link (P2)
- SVG-Dateiname inkl. `p2_ts` + atomares Schreiben + Aufräumen alter Dateien (P1-21)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from db_store import atomic_write_json, file_lock
from rsi_divergence_engine import (
    ALL_TIMEFRAMES,
    CLEAN_CACHE_DIR,
    DEFAULT_DIV_CONFIG,
    DIV_LABELS_DE,
    DIV_SHORT_DE,
    SINGLE_ALERT_TIMEFRAMES,
    TF_SECONDS,
    DivergenceConfig,
    build_canonical_universe,
    detect_rsi_divergences,
    load_clean_bars_for_feed,
    render_divergence_svg,
    resolve_tv_reference_symbol,
    write_text_atomic,
)

BERLIN_TZ = ZoneInfo("Europe/Berlin")
OUTPUT_JSON_PATH = BASE_DIR / "dashboard" / "rsi_divergences.json"
CHARTS_DIR = BASE_DIR / "dashboard" / "charts"
ALERT_STATE_FILE = BASE_DIR / "knowledge_base" / "rsi_div_alert_state.json"
USER_PREFS_FILE = BASE_DIR / "knowledge_base" / "rsi_div_user_prefs.json"
GLOBAL_SCAN_LOCK = BASE_DIR / "knowledge_base" / ".rsi_div_scanner.lock"

SEEN_MAX_AGE_SEC = 120 * 86400
MAX_SINGLE_BEFORE_OVERFLOW_BUNDLE = 10
DEFAULT_VERIFY_DIR = Path(
    "/home/admin/.gemini/antigravity-cli/brain/d6ba744e-9f58-4281-bf31-e60480f54b24/scratch/div_verify"
)


def _safe_id(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in s)


def _berlin_tz_label(dt_de: datetime) -> str:
    return {"CET": "MEZ", "CEST": "MESZ"}.get(dt_de.tzname() or "", dt_de.tzname() or "MEZ")


def _fmt_price(v: float) -> str:
    av = abs(float(v))
    if av >= 1000:
        return f"{v:,.2f}"
    if av >= 10:
        return f"{v:.2f}"
    if av >= 0.5:
        return f"{v:.4f}"
    return f"{v:.6f}"


def _fmt_ts_dual(ts: int, tf: str) -> str:
    dt_utc = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    dt_de = dt_utc.astimezone(BERLIN_TZ)
    tz_lbl = _berlin_tz_label(dt_de)
    if tf in ("1h", "4h", "8h"):
        return f"{dt_de.strftime('%d.%m %H:%M')} {tz_lbl} ({dt_utc.strftime('%H:%M')} UTC)"
    return dt_utc.strftime("%d.%m.%Y")


def _tv_link(symbol: str) -> str:
    return f"https://www.tradingview.com/chart/?symbol={urllib.parse.quote(symbol, safe=':')}"


def _make_event_id(feed_key: str, tf: str, div_event: Dict[str, Any]) -> str:
    """P1-11: Kein `p1_ts` im Event-Key -> Anker-Wechsel erzeugt keinen Doppel-Alert."""
    return f"{feed_key}|{tf}|{div_event['type']}|{div_event['p2_ts']}"


def _is_last_bar_fresh(last_bar_ts: int, tf: str, now_ts: int) -> bool:
    """P1-20: Prüft echtes Uhrzeit-Alter des letzten Bars (verhindert späte Alerts auf toten Feeds)."""
    max_age = {
        "1h": 5 * 86400,     # erlaubt langes Wochenende + Feiertage
        "4h": 6 * 86400,
        "8h": 7 * 86400,
        "1D": 8 * 86400,
        "3D": 14 * 86400,
        "1W": 21 * 86400,
    }.get(tf, 7 * 86400)
    return (int(now_ts) - int(last_bar_ts)) <= max_age


def _scan_one_feed(
    feed: Dict[str, Any],
    timeframes: Sequence[str],
    now_ts: int,
    refresh_cache: bool,
    cfg: DivergenceConfig,
    recent_window_bars: int,
    fresh_window_bars: int,
    cache_dir: Path,
) -> Dict[str, Any]:
    bars_map, eff_provider, eff_ticker = load_clean_bars_for_feed(
        feed, timeframes, now_ts=now_ts, refresh=refresh_cache, cache_dir=cache_dir
    )
    events: List[Dict[str, Any]] = []
    sources: Dict[str, str] = {}
    bars_cache_for_svg: Dict[str, List[Dict[str, Any]]] = {}

    for tf in timeframes:
        bars, src = bars_map.get(tf, ([], "missing"))
        sources[tf] = src
        if len(bars) < cfg.min_warmup_bars:
            continue
        divs = detect_rsi_divergences(bars, cfg=cfg)
        for d in divs:
            age = int(d["bars_since_confirm"])
            if age > recent_window_bars:
                continue
            time_fresh = _is_last_bar_fresh(int(d["last_bar_ts"]), tf, now_ts)
            # P1-2/P1-3: Push nur bei trend_aligned (Hidden), r2-Gate erfüllt (schon im Detektor), frischem Feed & nicht stale!
            push_eligible = (
                age <= fresh_window_bars
                and time_fresh
                and src != "stale_cache"
                and bool(d.get("trend_aligned", True))
            )
            ev = {
                "event_id": _make_event_id(feed["feed_key"], tf, d),
                "feed_key": feed["feed_key"],
                "effective_feed": f"{eff_provider}:{eff_ticker}",
                "tv_reference_symbol": resolve_tv_reference_symbol(eff_provider, eff_ticker, feed["primary_symbol"]),
                "underlying_group": feed.get("underlying_group", feed["feed_key"]),
                "provider": eff_provider,
                "feed_ticker": eff_ticker,
                "symbol": feed["primary_symbol"],
                "display_name": feed["display_name"],
                "category": feed["category"],
                "aliases": feed["aliases"],
                "tf": tf,
                "data_source": src,
                "is_fresh_for_alert": push_eligible,
                **d,
            }
            events.append(ev)
            bars_cache_for_svg[tf] = bars

    return {
        "feed_key": feed["feed_key"],
        "sources": sources,
        "events": events,
        "bars_by_tf": bars_cache_for_svg,
    }


def _dedup_underlying_groups(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """P1-9: Dedupliziert Alerts derselben `underlying_group`, TF und Richtung (P2 innerhalb 1 Bar)."""
    kept: List[Dict[str, Any]] = []
    # N1: Pushfaehige Signale strikt vor nicht-pushfaehigen priorisieren!
    ranked = sorted(
        events,
        key=lambda e: (
            0 if e.get("is_fresh_for_alert") else 1,
            0 if e["strength"] == "STARK" else 1,
            -e["score"],
            0 if e["symbol"].startswith(("NASDAQ:", "NYSE:", "AMEX:", "COINBASE:", "BINANCE:")) else 1,
            e["bars_since_confirm"],
        ),
    )
    for ev in ranked:
        tol_sec = int(TF_SECONDS.get(ev["tf"], 86400) * 1.5)
        dup = False
        for k in kept:
            if (
                k["underlying_group"] == ev["underlying_group"]
                and k["tf"] == ev["tf"]
                and k["direction"] == ev["direction"]
                and abs(int(k["p2_ts"]) - int(ev["p2_ts"])) <= tol_sec
            ):
                dup = True
                break
        if not dup:
            kept.append(ev)
    return kept


def scan_all_assets(
    timeframes: Sequence[str] = ALL_TIMEFRAMES,
    refresh_cache: bool = True,
    max_workers: int = 4,
    recent_window_bars: int = 10,
    fresh_window_bars: int = 2,
    cfg: DivergenceConfig = DEFAULT_DIV_CONFIG,
    cache_dir: Path = CLEAN_CACHE_DIR,
    universe: Optional[List[Dict[str, Any]]] = None,
    now_ts: Optional[int] = None,
) -> Dict[str, Any]:
    t0 = time.time()
    eff_now = int(now_ts) if now_ts is not None else int(time.time())
    feeds = universe if universe is not None else build_canonical_universe()

    raw_events: List[Dict[str, Any]] = []
    bars_lookup: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    coverage_by_tf: Dict[str, Dict[str, int]] = {
        tf: {"ok": 0, "stale": 0, "skipped_rth_8h": 0, "missing_or_short": 0}
        for tf in timeframes
    }
    errors_logged: List[str] = []

    with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as ex:
        fut_to_feed = {
            ex.submit(
                _scan_one_feed, feed, timeframes, eff_now, refresh_cache, cfg,
                recent_window_bars, fresh_window_bars, cache_dir,
            ): feed
            for feed in feeds
        }
        for fut in as_completed(fut_to_feed):
            feed = fut_to_feed[fut]
            try:
                res = fut.result()
            except Exception as exc:
                errors_logged.append(f"{feed['primary_symbol']}:{exc}")
                continue
            fk = res["feed_key"]
            for tf, src in res["sources"].items():
                if src == "SKIPPED_IDENTICAL_TO_1D_RTH":
                    coverage_by_tf[tf]["skipped_rth_8h"] += 1
                elif src == "stale_cache":
                    coverage_by_tf[tf]["stale"] += 1
                elif src in ("binance", "yahoo", "cache", "utc_epoch_agg", "session_agg", "local_date_3d_agg", "legacy_clean"):
                    coverage_by_tf[tf]["ok"] += 1
                else:
                    coverage_by_tf[tf]["missing_or_short"] += 1
            for ev in res["events"]:
                raw_events.append(ev)
                if ev["tf"] in res["bars_by_tf"]:
                    bars_lookup[(fk, ev["tf"])] = res["bars_by_tf"][ev["tf"]]

    all_events = _dedup_underlying_groups(raw_events)
    tf_rank = {"1W": 6, "3D": 5, "1D": 4, "8h": 3, "4h": 2, "1h": 1}
    all_events.sort(
        key=lambda e: (
            e["bars_since_confirm"],
            0 if e["strength"] == "STARK" else 1,
            -tf_rank.get(e["tf"], 0),
            -e["score"],
            e["symbol"],
        )
    )

    counts_by_tf: Dict[str, int] = {tf: 0 for tf in timeframes}
    fresh_by_tf: Dict[str, int] = {tf: 0 for tf in timeframes}
    counts_by_type: Dict[str, int] = {k: 0 for k in DIV_LABELS_DE}
    strong_count = 0
    for ev in all_events:
        counts_by_tf[ev["tf"]] = counts_by_tf.get(ev["tf"], 0) + 1
        if ev["is_fresh_for_alert"]:
            fresh_by_tf[ev["tf"]] = fresh_by_tf.get(ev["tf"], 0) + 1
        counts_by_type[ev["type"]] = counts_by_type.get(ev["type"], 0) + 1
        if ev["strength"] == "STARK":
            strong_count += 1

    elapsed = round(time.time() - t0, 2)
    return {
        "schema_version": "rsi_divergence_v2.0",
        "generated_at_utc": datetime.fromtimestamp(eff_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_elapsed_sec": elapsed,
        "canonical_feeds": len(feeds),
        "timeframes": list(timeframes),
        "feed_errors_count": len(errors_logged),
        "feed_errors_sample": errors_logged[:10],
        "config": {
            "rsi_period": cfg.rsi_period,
            "pivot_left": cfg.pivot_left,
            "pivot_right": cfg.pivot_right,
            "range_lower": cfg.range_lower,
            "range_upper": cfg.range_upper,
            "min_rsi_delta": cfg.min_rsi_delta,
            "min_price_atr_mult": cfg.min_price_atr_mult,
            "price_source": "WICKS (Low/High)",
            "finality_grace_sec": 1200,
            "tv_parity_verified": False,
        },
        "summary": {
            "total_recent": len(all_events),
            "raw_before_group_dedup": len(raw_events),
            "total_fresh": sum(fresh_by_tf.values()),
            "strong_recent": strong_count,
            "counts_by_tf": counts_by_tf,
            "fresh_by_tf": fresh_by_tf,
            "counts_by_type": counts_by_type,
            "coverage_by_tf": coverage_by_tf,
        },
        "divergences": all_events,
        "_bars_lookup": bars_lookup,
    }


def _chart_filename(ev: Dict[str, Any]) -> str:
    """P1-21: `p2_ts` im Dateinamen verhindert SVG-Kollisionen."""
    return f"div_{_safe_id(ev['feed_ticker'])}_{ev['tf']}_{ev['type']}_{int(ev['p2_ts'])}.svg"


def export_dashboard_json_and_charts(
    scan_result: Dict[str, Any],
    out_json: Path = OUTPUT_JSON_PATH,
    charts_dir: Path = CHARTS_DIR,
    max_charts: int = 80,
) -> Dict[str, Any]:
    charts_dir.mkdir(parents=True, exist_ok=True)
    bars_lookup = scan_result.get("_bars_lookup") or {}
    divs_clean: List[Dict[str, Any]] = []
    written_charts = 0
    keep_names = set()

    for ev in scan_result.get("divergences") or []:
        ev_out = dict(ev)
        ev_out.pop("p1_idx", None)
        ev_out.pop("p2_idx", None)
        ev_out.pop("confirm_idx", None)
        chart_file = _chart_filename(ev)
        if written_charts < max_charts:
            bars = bars_lookup.get((ev["feed_key"], ev["tf"]))
            if bars:
                try:
                    svg = render_divergence_svg(
                        bars, ev, f"{ev['display_name']} ({ev['effective_feed']})", ev["tf"]
                    )
                    write_text_atomic(charts_dir / chart_file, svg)
                    ev_out["chart_svg"] = f"charts/{chart_file}"
                    keep_names.add(chart_file)
                    written_charts += 1
                except Exception:
                    ev_out["chart_svg"] = None
        divs_clean.append(ev_out)

    # P1-21: Alte Divergenz-SVGs aufräumen (>10 Tage oder veraltet)
    cutoff = time.time() - 10 * 86400
    for old_p in charts_dir.glob("div_*.svg"):
        try:
            if old_p.name not in keep_names and old_p.stat().st_mtime < cutoff:
                old_p.unlink()
        except OSError:
            pass

    payload = {k: v for k, v in scan_result.items() if k != "_bars_lookup"}
    payload["divergences"] = divs_clean[:200]
    payload["charts_written"] = written_charts
    with file_lock(out_json):
        atomic_write_json(out_json, payload, indent=2)
    return payload


def export_verification_samples(
    scan_result: Dict[str, Any],
    out_dir: Path = DEFAULT_VERIFY_DIR,
    max_samples: int = 16,
) -> Dict[str, Any]:
    """
    P0-7 Fix: Ausgewogene Verifikations-Stichprobe:
    - Mindestens 3 Beispiele je Divergenz-Typ (`REG_BULL`, `HID_BULL`, `REG_BEAR`, `HID_BEAR`)
    - Alle verfügbaren Timeframes (`1h, 4h, 8h, 1D, 3D, 1W`)
    - Mindestens 3 native Binance-Krypto-Feeds
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.svg"):
        try:
            old.unlink()
        except OSError:
            pass

    bars_lookup = scan_result.get("_bars_lookup") or {}
    candidates = list(scan_result.get("divergences") or [])
    priority_tickers = (
        "NVDA", "BTCUSDT", "ETHUSDT", "SOLUSDT", "AAPL", "MSFT", "GOOG", "GOOGL",
        "META", "AMZN", "MU", "TSLA", "AVGO", "AMD",
    )
    selected: List[Dict[str, Any]] = []
    seen_ids = set()

    def _pick(pred: Callable[[Dict[str, Any]], bool], limit: int = 1) -> int:
        added = 0
        for ev in candidates:
            if added >= limit or len(selected) >= max_samples:
                return added
            if ev["event_id"] in seen_ids:
                continue
            if (ev["feed_key"], ev["tf"]) not in bars_lookup:
                continue
            if pred(ev):
                selected.append(ev)
                seen_ids.add(ev["event_id"])
                added += 1
        return added

    # 1. Strikte Typ-Balance: je Typ zuerst Priority/STARK, dann bis zu 3 Stück gesamt!
    for dt in ("REG_BULL", "HID_BULL", "REG_BEAR", "HID_BEAR"):
        _pick(lambda e, d=dt: e["type"] == d and e["strength"] == "STARK" and e["feed_ticker"] in priority_tickers, limit=1)
        _pick(lambda e, d=dt: e["type"] == d and e["strength"] == "STARK", limit=1)
        rem = 3 - sum(1 for s in selected if s["type"] == dt)
        if rem > 0:
            _pick(lambda e, d=dt: e["type"] == d and e["feed_ticker"] in priority_tickers, limit=1)
        rem = 3 - sum(1 for s in selected if s["type"] == dt)
        if rem > 0:
            _pick(lambda e, d=dt: e["type"] == d, limit=rem)

    # 2. Mindestens 3 native Binance-Krypto-Feeds sicherstellen
    bn_have = sum(1 for s in selected if s.get("provider") == "binance")
    if bn_have < 3:
        _pick(lambda e: e.get("provider") == "binance", limit=3 - bn_have)

    # 3. Alle 6 Timeframes abdecken
    for tf in ("1h", "4h", "8h", "1D", "3D", "1W"):
        if not any(s["tf"] == tf for s in selected):
            _pick(lambda e, t=tf: e["tf"] == t, limit=1)

    # 4. Priority-Werte (NVDA, BTC, ETH) bevorzugt ergänzen
    _pick(lambda e: e["feed_ticker"] in ("NVDA", "BTCUSDT", "ETHUSDT"), limit=max_samples - len(selected))

    md_lines = [
        "# RSI-Divergenz Verifikations-Beispiele v2.0 (TradingView-Gegenprobe)",
        "",
        f"Stand: `{scan_result.get('generated_at_utc')}` | Kanonische Feeds: `{scan_result.get('canonical_feeds')}`",
        "",
        "| # | Asset | Feed | TF | Typ | Stärke | P1 (UTC) | P1 Kurs / RSI | P2 (UTC) | P2 Kurs / RSI | SVG |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    samples_meta: List[Dict[str, Any]] = []
    for idx, ev in enumerate(selected, 1):
        bars = bars_lookup[(ev["feed_key"], ev["tf"])]
        svg_name = f"{idx:02d}_{_safe_id(ev['feed_ticker'])}_{ev['tf']}_{ev['type']}.svg"
        svg_path = out_dir / svg_name
        write_text_atomic(
            svg_path,
            render_divergence_svg(bars, ev, f"{ev['display_name']} ({ev['effective_feed']})", ev["tf"]),
        )
        p1_dt = datetime.fromtimestamp(ev["p1_ts"], tz=timezone.utc).strftime("%d.%m.%y %H:%M" if ev["tf"] in ("1h", "4h", "8h") else "%d.%m.%Y")
        p2_dt = datetime.fromtimestamp(ev["p2_ts"], tz=timezone.utc).strftime("%d.%m.%y %H:%M" if ev["tf"] in ("1h", "4h", "8h") else "%d.%m.%Y")
        md_lines.append(
            f"| {idx} | **{ev['display_name']}** (`{ev['symbol']}`) | `{ev['effective_feed']}` | `{ev['tf']}` | {DIV_SHORT_DE[ev['type']]} | "
            f"**{ev['strength']}** ({ev['score']}) | {p1_dt} | {_fmt_price(ev['p1_price'])} / {ev['p1_rsi']:.1f} | "
            f"{p2_dt} | {_fmt_price(ev['p2_price'])} / {ev['p2_rsi']:.1f} | [{svg_name}](file://{svg_path}) |"
        )
        samples_meta.append({
            "idx": idx, "symbol": ev["symbol"], "display_name": ev["display_name"],
            "effective_feed": ev["effective_feed"], "provider": ev["provider"],
            "tf": ev["tf"], "type": ev["type"], "strength": ev["strength"], "score": ev["score"],
            "p1_utc": p1_dt, "p2_utc": p2_dt, "p1_price": ev["p1_price"], "p2_price": ev["p2_price"],
            "p1_rsi": ev["p1_rsi"], "p2_rsi": ev["p2_rsi"], "svg_path": str(svg_path),
        })

    md_path = out_dir / "VERIFY_SAMPLES.md"
    write_text_atomic(md_path, "\n".join(md_lines) + "\n")
    return {"md_path": str(md_path), "samples": samples_meta}


# ---------------------------------------------------------------------------
# User Preferences & Crash-Safe Telegram Delivery (Outbox + Age-Pruned Seen)
# ---------------------------------------------------------------------------

def _default_user_pref() -> Dict[str, Any]:
    return {"enabled_4h_plus": True, "enabled_1h_bundle": True, "strong_only": False}


def load_user_prefs(prefs_path: Path = USER_PREFS_FILE) -> Tuple[Dict[str, Dict[str, Any]], bool]:
    """Gibt `(prefs, corrupt_flag)` zurück; defekte Dateien werden nicht blind überschrieben (P1-22)."""
    if not prefs_path.exists():
        return {}, False
    try:
        data = json.loads(prefs_path.read_text(encoding="utf-8"))
        return (data, False) if isinstance(data, dict) else ({}, True)
    except Exception:
        return {}, True


def get_chat_pref(chat_id: str | int, prefs_path: Path = USER_PREFS_FILE) -> Dict[str, Any]:
    prefs, _ = load_user_prefs(prefs_path)
    raw = prefs.get(str(chat_id))
    base = _default_user_pref()
    if isinstance(raw, dict):
        base.update({k: bool(raw[k]) for k in base if k in raw})
    return base


def toggle_chat_pref(chat_id: str | int, field: str, prefs_path: Path = USER_PREFS_FILE) -> Dict[str, Any]:
    if field not in ("enabled_4h_plus", "enabled_1h_bundle", "strong_only"):
        raise ValueError(f"Unknown preference field: {field}")
    with file_lock(prefs_path):
        prefs, corrupt = load_user_prefs(prefs_path)
        if corrupt and prefs_path.exists():
            backup = prefs_path.with_name(f"{prefs_path.name}.corrupt.{int(time.time())}")
            shutil.copy2(prefs_path, backup)
            prefs = {}
        cur = _default_user_pref()
        raw = prefs.get(str(chat_id))
        if isinstance(raw, dict):
            cur.update({k: bool(raw[k]) for k in cur if k in raw})
        cur[field] = not bool(cur[field])
        prefs[str(chat_id)] = cur
        atomic_write_json(prefs_path, prefs, indent=2)
    return cur


def _format_single_alert(ev: Dict[str, Any]) -> str:
    icon = "🟢" if ev["type"] == "REG_BULL" else ("🔵" if ev["type"] == "HID_BULL" else ("🔴" if ev["type"] == "REG_BEAR" else "🟠"))
    st_badge = "⭐ STARK" if ev["strength"] == "STARK" else "Standard"
    eff_feed = ev.get("effective_feed") or f"{ev.get('provider')}:{ev.get('feed_ticker')}"
    tv_url = _tv_link(ev.get("tv_reference_symbol") or ev["symbol"])
    return "\n".join([
        f"{icon} <b>RSI-Divergenz · {html.escape(ev['display_name'])} ({html.escape(ev['tf'])})</b>",
        f"Typ: <b>{html.escape(ev['label_de'])}</b>",
        f"Symbol: <code>{html.escape(ev['symbol'])}</code> · Feed: <code>{html.escape(eff_feed)}</code>",
        f"Stärke: <b>{st_badge}</b> (Score {ev['score']})",
        "",
        f"• <b>P1 (Open):</b> {_fmt_ts_dual(ev['p1_ts'], ev['tf'])} — <code>{_fmt_price(ev['p1_price'])}</code> | RSI <b>{ev['p1_rsi']:.1f}</b>",
        f"• <b>P2 (Open):</b> {_fmt_ts_dual(ev['p2_ts'], ev['tf'])} — <code>{_fmt_price(ev['p2_price'])}</code> | RSI <b>{ev['p2_rsi']:.1f}</b> (Δ {ev['rsi_delta']:+.1f})",
        f"• <b>Letzter Schlusskurs:</b> <code>{_fmt_price(ev['current_close'])}</code> | RSI {ev['current_rsi']:.1f} | Abstand: {ev['bar_distance']} Kerzen",
        f'• <a href="{html.escape(tv_url)}">In TradingView öffnen</a>',
        "",
        "<i>Bestätigt nach 2 geschlossenen Kerzen · Zum Steuern: /div</i>",
    ])


def _format_bundle(events: Sequence[Dict[str, Any]], title: str) -> str:
    sorted_ev = sorted(events, key=lambda e: (0 if e["strength"] == "STARK" else 1, -e["score"], e["symbol"]))
    bulls = [e for e in sorted_ev if e["direction"] == "BULL"]
    bears = [e for e in sorted_ev if e["direction"] == "BEAR"]
    lines = [
        f"⏱️ <b>{html.escape(title)}</b>",
        f"<i>{len(sorted_ev)} neu bestätigte Signale</i>",
    ]

    def _append_group(label: str, grp: List[Dict[str, Any]], limit: int = 8) -> None:
        if not grp:
            return
        lines.append("")
        lines.append(f"<b>{label} ({len(grp)}):</b>")
        for e in grp[:limit]:
            star = "⭐" if e["strength"] == "STARK" else "•"
            lines.append(
                f"{star} <b>{html.escape(e['display_name'])}</b> (<code>{html.escape(e['feed_ticker'])}</code>, {html.escape(e['tf'])}) "
                f"— {html.escape(DIV_SHORT_DE[e['type']])} | RSI {e['p1_rsi']:.0f}→{e['p2_rsi']:.0f} ({e['score']})"
            )
        if len(grp) > limit:
            lines.append(f"<i>… +{len(grp) - limit} weitere (siehe Dashboard /div)</i>")

    _append_group("🟢 Bullish", bulls)
    _append_group("🔴 Bearish", bears)
    lines.append("")
    lines.append("<i>Zum Anpassen (z. B. nur STARK): /div</i>")
    return "\n".join(lines)


def _load_admin_chat_ids() -> List[str]:
    try:
        from telegram_bot import load_config as load_tg_config
        cfg = load_tg_config()
        cids = [str(c) for c in (cfg.get("admin_chat_ids") or []) if str(c).strip()]
        return list(dict.fromkeys(cids))
    except Exception:
        return []


def _default_send_to_chat(chat_id: str, text: str) -> bool:
    """Versand mit 429-`retry_after`-Behandlung (Opus P0-4)."""
    import urllib.error
    import urllib.request
    try:
        from telegram_bot import load_config as load_tg_config
        cfg = load_tg_config()
        token = cfg.get("bot_token")
        if not token:
            return False
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}).encode("utf-8")
        for attempt in range(2):
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    if resp.status == 200:
                        return True
            except urllib.error.HTTPError as he:
                if he.code == 429 and attempt == 0:
                    try:
                        err_j = json.loads(he.read().decode("utf-8"))
                        wait_s = min(30.0, float((err_j.get("parameters") or {}).get("retry_after", 3)))
                    except Exception:
                        wait_s = 3.0
                    time.sleep(wait_s)
                    continue
                return False
        return False
    except Exception as exc:
        print(f"[RSI-DIV ALERT] Versandfehler an {chat_id}: {exc}", flush=True)
        return False


def _prune_seen_map(seen_map: Dict[str, int], now_ts: int) -> Dict[str, int]:
    """P0-5: Beschneidet ausschließlich nach Alter (120 Tage), NIEMALS alphabetisch!"""
    cutoff = int(now_ts) - SEEN_MAX_AGE_SEC
    return {k: int(v) for k, v in seen_map.items() if int(v) >= cutoff}


def dispatch_divergence_telegram_alerts(
    scan_result: Dict[str, Any],
    *,
    dry_run: bool = False,
    seed_only: bool = False,
    now_ts: Optional[int] = None,
    state_path: Path = ALERT_STATE_FILE,
    prefs_path: Path = USER_PREFS_FILE,
    recipients: Optional[Sequence[str]] = None,
    send_fn: Optional[Callable[[str, str], bool]] = None,
    throttle_sec: float = 0.0,
) -> Dict[str, Any]:
    eff_now = int(now_ts) if now_ts is not None else int(time.time())
    dt_utc = datetime.fromtimestamp(eff_now, tz=timezone.utc)
    dt_de = dt_utc.astimezone(BERLIN_TZ)
    tz_lbl = _berlin_tz_label(dt_de)
    cur_hour_key = dt_utc.strftime("%Y-%m-%dT%H")
    cur_hour_de = f"{dt_de.strftime('%d.%m. %H:00')} {tz_lbl}"

    target_chats = list(recipients) if recipients is not None else _load_admin_chat_ids()
    # P0-4: Bei leerer Empfängerliste sofort abbrechen, OHNE State anzufassen!
    if (not seed_only) and (not dry_run) and (not target_chats):
        return {"aborted": "NO_RECIPIENTS", "sent_single": 0, "sent_1h_bundles": 0}

    with file_lock(state_path):
        state: Dict[str, Any] = {}
        state_missing = not state_path.exists()
        state_corrupt = False
        if not state_missing:
            try:
                raw = json.loads(state_path.read_text(encoding="utf-8"))
                # P0-6 Restluecke: Leeres oder strukturfremdes {} als corrupt behandeln!
                if isinstance(raw, dict) and ("seen_events" in raw or "seen_event_ids" in raw):
                    state = raw
                else:
                    state_corrupt = True
            except Exception:
                state_corrupt = True

        # Migration: ältere Listen-Format `seen_event_ids` -> `{id: ts}`
        raw_seen = state.get("seen_events")
        if isinstance(raw_seen, dict):
            seen_map: Dict[str, int] = {str(k): int(v) for k, v in raw_seen.items()}
        else:
            seen_map = {str(x): eff_now for x in (state.get("seen_event_ids") or [])}
        seen_map = _prune_seen_map(seen_map, eff_now)

        # N2: Persistentes Cross-Run-Gruppen-Gedächtnis (group|tf|direction -> [p2_ts])
        seen_cutoff = eff_now - SEEN_MAX_AGE_SEC
        seen_groups: Dict[str, List[int]] = {}
        raw_groups = state.get("seen_groups")
        if isinstance(raw_groups, dict):
            for gk, ts_list in raw_groups.items():
                if isinstance(ts_list, list):
                    valid_ts = [int(t) for t in ts_list if int(t) >= seen_cutoff]
                    if valid_ts:
                        seen_groups[str(gk)] = valid_ts

        def _group_key(ev: Dict[str, Any]) -> str:
            ug = str(ev.get("underlying_group") or ev.get("feed_key") or ev.get("symbol"))
            return f"{ug}|{ev['tf']}|{ev['direction']}"

        def _group_already_pushed(ev: Dict[str, Any]) -> bool:
            gk = _group_key(ev)
            tol_sec = int(TF_SECONDS.get(str(ev["tf"]), 86400) * 1.5)
            p2 = int(ev["p2_ts"])
            return any(abs(p2 - ts) <= tol_sec for ts in seen_groups.get(gk, ()))

        def _record_group(ev: Dict[str, Any]) -> None:
            gk = _group_key(ev)
            p2 = int(ev["p2_ts"])
            lst = seen_groups.setdefault(gk, [])
            if p2 not in lst:
                lst.append(p2)

        # Outbox laden und abgelaufene / dauerhaft fehlgeschlagene Eintraege bereinigen (P2)
        outbox: Dict[str, Dict[str, Any]] = {}
        for ok_k, ok_v in dict(state.get("pending_outbox") or {}).items():
            if not isinstance(ok_v, dict):
                continue
            cts = int(ok_v.get("created_ts", eff_now))
            att = int(ok_v.get("attempts", 0))
            if (eff_now - cts) > 86400 or att >= 5:
                continue
            outbox[str(ok_k)] = dict(ok_v)

        pending_1h: List[Dict[str, Any]] = list(state.get("pending_1h_buffer") or [])
        last_1h_hour = str(state.get("last_1h_bundle_hour") or "")

        all_divs = list(scan_result.get("divergences") or [])
        sender = send_fn if send_fn is not None else _default_send_to_chat

        # P0-6: Fehlender oder defekter State -> Backup + Auto-Seed (verhindert Alert-Flut!)
        if seed_only or ((state_missing or state_corrupt) and not dry_run):
            if state_corrupt and state_path.exists():
                bkp = state_path.with_name(f"{state_path.name}.corrupt.{eff_now}")
                shutil.copy2(state_path, bkp)
            for ev in all_divs:
                seen_map.setdefault(str(ev["event_id"]), eff_now)
                if ev.get("is_fresh_for_alert", False):
                    _record_group(ev)
            if not dry_run:
                atomic_write_json(state_path, {
                    "schema_version": "rsi_div_alert_state_v2",
                    "updated_at_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "seen_events": seen_map,
                    "seen_groups": seen_groups,
                    "pending_outbox": {},
                    "pending_1h_buffer": [],
                    "last_1h_bundle_hour": cur_hour_key,
                }, indent=2)
                if state_corrupt and target_chats:
                    for cid in target_chats:
                        sender(cid, "⚠️ <b>RSI-Divergenz Alert-State war defekt</b> — Sicherungskopie erstellt und sicher neu geseedet (keine Alert-Flut).")
            return {
                "seed_only": True,
                "auto_seeded_reason": "corrupt" if state_corrupt else ("missing" if state_missing else "explicit"),
                "seeded_ids": len(seen_map),
                "sent_single": 0,
                "sent_1h_bundles": 0,
            }

        new_single: List[Dict[str, Any]] = []
        new_1h: List[Dict[str, Any]] = []
        skipped_cross_run_group = 0
        for ev in all_divs:
            eid = str(ev["event_id"])
            if eid in seen_map:
                continue
            seen_map[eid] = eff_now
            if not ev.get("is_fresh_for_alert", False):
                continue
            # N2: Verhindert Doppel-Push von z. B. NVD.DE (abends) und NVDA (spaeter)
            if _group_already_pushed(ev):
                skipped_cross_run_group += 1
                continue
            _record_group(ev)
            if ev["tf"] in SINGLE_ALERT_TIMEFRAMES:
                new_single.append(ev)
            else:
                new_1h.append(ev)

        pending_1h.extend(new_1h)
        flush_1h = (bool(pending_1h) and cur_hour_key != last_1h_hour)
        bundle_batch = list(pending_1h) if flush_1h else []

        # Outbox befüllen (VOR dem Versand speichern -> kein Verlust bei Crash/429!)
        for cid in target_chats:
            pref = get_chat_pref(cid, prefs_path=prefs_path)
            if pref["enabled_4h_plus"]:
                elig = [ev for ev in new_single if (not pref["strong_only"]) or ev["strength"] == "STARK"]
                if len(elig) > MAX_SINGLE_BEFORE_OVERFLOW_BUNDLE:
                    direct = elig[:MAX_SINGLE_BEFORE_OVERFLOW_BUNDLE]
                    overflow = elig[MAX_SINGLE_BEFORE_OVERFLOW_BUNDLE:]
                    for ev in direct:
                        ok = f"{ev['event_id']}::{cid}"
                        outbox.setdefault(ok, {"chat_id": cid, "kind": "SINGLE", "text": _format_single_alert(ev), "created_ts": eff_now, "attempts": 0})
                    ov_hash = hashlib.sha1(",".join(sorted(str(e["event_id"]) for e in overflow)).encode("utf-8")).hexdigest()[:10]
                    ov_key = f"OVERFLOW:{cur_hour_key}:{ov_hash}::{cid}"
                    outbox.setdefault(ov_key, {"chat_id": cid, "kind": "OVERFLOW_BUNDLE", "text": _format_bundle(overflow, f"Weitere 4h+ RSI-Divergenzen ({cur_hour_de})"), "created_ts": eff_now, "attempts": 0})
                else:
                    for ev in elig:
                        ok = f"{ev['event_id']}::{cid}"
                        outbox.setdefault(ok, {"chat_id": cid, "kind": "SINGLE", "text": _format_single_alert(ev), "created_ts": eff_now, "attempts": 0})
            if flush_1h and pref["enabled_1h_bundle"]:
                filtered_1h = [e for e in bundle_batch if (not pref["strong_only"]) or e["strength"] == "STARK"]
                if filtered_1h:
                    bk = f"BUNDLE1H:{cur_hour_key}::{cid}"
                    outbox.setdefault(bk, {"chat_id": cid, "kind": "BUNDLE_1H", "text": _format_bundle(filtered_1h, f"Stündliches 1h RSI-Divergenz-Bündel ({cur_hour_de})"), "created_ts": eff_now, "attempts": 0})

        if dry_run:
            return {
                "dry_run": True,
                "new_single_count": len(new_single),
                "new_1h_count": len(new_1h),
                "skipped_cross_run_group": skipped_cross_run_group,
                "flushed_1h_bundle": flush_1h,
                "outbox_prepared": len(outbox),
                "sent_single": 0,
                "sent_1h_bundles": 0,
                "preview_messages": list(outbox.values())[:20],
            }

        def _persist_state(cur_outbox: Dict[str, Dict[str, Any]], ts_utc_str: str) -> None:
            atomic_write_json(state_path, {
                "schema_version": "rsi_div_alert_state_v2",
                "updated_at_utc": ts_utc_str,
                "seen_events": seen_map,
                "seen_groups": seen_groups,
                "pending_outbox": cur_outbox,
                "pending_1h_buffer": [] if flush_1h else pending_1h[-200:],
                "last_1h_bundle_hour": cur_hour_key if flush_1h else last_1h_hour,
            }, indent=2)

        # State + Outbox ZUERST atomar sichern (Crash-Sicherheit!)
        _persist_state(outbox, dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"))

        sent_single = 0
        sent_bundles = 0
        failed_outbox = 0
        expired_outbox = 0
        for ok_key in list(outbox.keys()):
            item = outbox[ok_key]
            ok_sent = bool(sender(str(item["chat_id"]), str(item["text"])))
            if ok_sent:
                if item.get("kind") == "SINGLE":
                    sent_single += 1
                else:
                    sent_bundles += 1
                del outbox[ok_key]
                _persist_state(outbox, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
                if throttle_sec > 0:
                    time.sleep(throttle_sec)
            else:
                failed_outbox += 1
                new_att = int(item.get("attempts", 0)) + 1
                if new_att >= 5:
                    del outbox[ok_key]
                    expired_outbox += 1
                else:
                    item["attempts"] = new_att
                    outbox[ok_key] = item
                _persist_state(outbox, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

        return {
            "dry_run": False,
            "new_single_count": len(new_single),
            "new_1h_count": len(new_1h),
            "skipped_cross_run_group": skipped_cross_run_group,
            "flushed_1h_bundle": flush_1h,
            "sent_single": sent_single,
            "sent_1h_bundles": sent_bundles,
            "pending_outbox_remaining": len(outbox),
            "failed_this_run": failed_outbox,
            "expired_outbox_dropped": expired_outbox,
            "buffered_1h_remaining": 0 if flush_1h else len(pending_1h),
        }


def format_div_telegram_hub(chat_id: str | int, json_path: Path = OUTPUT_JSON_PATH) -> Tuple[str, Dict[str, Any]]:
    """Interaktive Telegram-Steueransicht für `/div` / `/divergenzen`."""
    pref = get_chat_pref(chat_id)
    is_admin = str(chat_id) in set(_load_admin_chat_ids())
    data: Dict[str, Any] = {}
    if json_path.exists():
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    summ = data.get("summary") or {}
    divs = data.get("divergences") or []
    by_tf = summ.get("counts_by_tf") or {}

    lines = [
        "📡 <b>RSI-Divergenz-Scanner (1h – 1W)</b>",
        "<i>Wicks (Low/High) · Bestätigt nach 2 Kerzen · No-Break- &amp; Trend-Filter</i>",
        "",
        f"• Gescannte Feeds: <b>{data.get('canonical_feeds', 0)}</b> (Stand: <code>{str(data.get('generated_at_utc', '–'))[:16]} UTC</code>)",
        f"• Aktuell (≤10 Kerzen): <b>{summ.get('total_recent', 0)}</b> (⭐ {summ.get('strong_recent', 0)} stark)",
        "• Verteilung: " + " · ".join(f"{tf}: <b>{by_tf.get(tf, 0)}</b>" for tf in ALL_TIMEFRAMES),
        "",
        "<b>Deine Alert-Einstellungen:</b>",
        f"• 4h/8h/1D/3D/1W Einzel-Alerts: <b>{'✅ AN' if pref['enabled_4h_plus'] else '⏸️ AUS'}</b>",
        f"• 1h Stündliche Bündelung: <b>{'✅ AN' if pref['enabled_1h_bundle'] else '⏸️ AUS'}</b>",
        f"• Filter: <b>{'⭐ Nur STARK' if pref['strong_only'] else 'Alle (STARK + Standard)'}</b>",
    ]
    if not is_admin:
        lines.append("<i>ℹ️ Automatische Push-Alerts sind aktuell nur für Admin-Chat-IDs aktiv.</i>")
    if divs:
        lines.append("")
        lines.append("<b>Neueste Signale:</b>")
        for ev in divs[:6]:
            star = "⭐" if ev.get("strength") == "STARK" else "•"
            lines.append(
                f"{star} <b>{html.escape(str(ev.get('display_name')))}</b> ({ev.get('tf')}) — "
                f"{html.escape(DIV_SHORT_DE.get(ev.get('type', ''), ev.get('type', '')))} | RSI {ev.get('p1_rsi')}→{ev.get('p2_rsi')}"
            )

    kb = {
        "inline_keyboard": [
            [
                {"text": f"4h+ Einzel: {'AN ✅' if pref['enabled_4h_plus'] else 'AUS ⏸️'}", "callback_data": "div_toggle_4h"},
                {"text": f"1h Bündel: {'AN ✅' if pref['enabled_1h_bundle'] else 'AUS ⏸️'}", "callback_data": "div_toggle_1h"},
            ],
            [
                {"text": f"Filter: {'Nur STARK ⭐' if pref['strong_only'] else 'Alle Signale'}", "callback_data": "div_toggle_strong"},
            ],
            [
                {"text": "🔄 Aktualisieren", "callback_data": "menu_rsi_div"},
                {"text": "🔙 Hauptmenü", "callback_data": "menu_main"},
            ],
        ]
    }
    return "\n".join(lines), kb


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-Asset RSI Divergence Scanner v2.1 (1h-1W)")
    parser.add_argument("--no-refresh", action="store_true")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--send-alerts", action="store_true")
    mode_grp.add_argument("--seed-alerts", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify-report", action="store_true")
    parser.add_argument("--sync-r2", action="store_true")
    args = parser.parse_args(argv)
    if args.no_refresh and args.send_alerts:
        parser.error("--no-refresh cannot be combined with --send-alerts")

    with file_lock(GLOBAL_SCAN_LOCK):
        scan = scan_all_assets(refresh_cache=not args.no_refresh)
        exported = export_dashboard_json_and_charts(scan)
        print(json.dumps({
            "generated_at_utc": exported["generated_at_utc"],
            "elapsed_sec": exported["scan_elapsed_sec"],
            "canonical_feeds": exported["canonical_feeds"],
            "feed_errors_count": exported["feed_errors_count"],
            "charts_written": exported["charts_written"],
            "summary": exported["summary"],
        }, indent=2, ensure_ascii=False))

        if args.verify_report:
            ver = export_verification_samples(scan)
            print(json.dumps({"verify_md": ver["md_path"], "sample_count": len(ver["samples"])}, indent=2, ensure_ascii=False))

        if args.seed_alerts or args.send_alerts or args.dry_run:
            res = dispatch_divergence_telegram_alerts(
                scan,
                dry_run=args.dry_run,
                seed_only=args.seed_alerts,
                throttle_sec=1.0 if (args.send_alerts and not args.dry_run) else 0.0,
            )
            print(json.dumps({"alert_dispatch": res}, indent=2, ensure_ascii=False))

        if args.sync_r2:
            try:
                from cloudflare_r2_sync import sync_trading_to_r2
                print(json.dumps({"r2_sync": sync_trading_to_r2()}, ensure_ascii=False))
            except Exception as exc:
                print(f"[RSI-DIV R2 WARN] {exc}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
