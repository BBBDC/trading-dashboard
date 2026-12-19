#!/usr/bin/env python3
"""
TradingView Super-Analyst – Benachrichtigungs- & State-Tracking-Engine.
- Sendet iOS-Push-Nachrichten (ntfy / Telegram) NUR wenn sich Vorhersagen/Einstufungen ändern.
- Informiert gezielt NUR über jene Aktien/Kryptos, die sich tatsächlich geändert haben.
- Führt eine lückenlose Historie aller Benachrichtigungen in dashboard/history.json.
"""

import json
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "notification_config.json"
STATE_FILE = BASE_DIR / "knowledge_base" / "signal_state.json"
HISTORY_FILE = BASE_DIR / "dashboard" / "history.json"
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"

DEFAULT_CONFIG = {
    "enabled": True,
    "provider": "ntfy",
    "only_on_change": True,
    "min_score_filter": 85,
    "alert_filters": {
        "cooldown_hours_by_timeframe": {
            "1h": 2,
            "4h": 4,
            "1D": 12,
            "3D": 18,
            "1W": 24
        },
        "default_cooldown_hours": 4,
        "min_score_jump_for_alert": 10,
        "notify_on_setup_text_change": False,
        "notify_on_setup_family_change": True,
        "suppress_cascade_pingpong": True
    },
    "ntfy": {
        "topic": "",
        "server": "https://ntfy.sh",
        "priority": "high",
        "tags": ["chart_with_upwards_trend", "bell"],
        "click_url": "https://bbbdc.github.io/trading-dashboard/history.html"
    },
    "telegram": {
        "bot_token": "",
        "chat_id": ""
    }
}


def load_config():
    if not CONFIG_FILE.exists():
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
        return DEFAULT_CONFIG
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return DEFAULT_CONFIG


def send_ntfy_alert(title, message, click_url=None, priority="high", tags=None):
    conf = load_config().get("ntfy", DEFAULT_CONFIG["ntfy"])
    topic = conf.get("topic")
    if not topic:
        return False

    server = conf.get("server", "https://ntfy.sh").rstrip("/")
    url = f"{server}/{topic}"

    headers = {
        "Title": title.encode("utf-8"),
        "Priority": priority,
    }
    if click_url:
        headers["Click"] = click_url
    if tags:
        headers["Tags"] = ",".join(tags)

    req = urllib.request.Request(url, data=message.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"ntfy Alert Fehler: {e}")
        return False


TELEGRAM_CONFIG_FILE = BASE_DIR / "telegram_config.json"


USER_PREFS_FILE = BASE_DIR / "knowledge_base" / "user_alert_preferences.json"
POSITIONS_FILE = BASE_DIR / "knowledge_base" / "user_positions.json"
LIVE_WATCHLISTS_FILE = BASE_DIR / "knowledge_base" / "live_watchlists.json"


def load_live_watchlists_map():
    wl_map = {}
    if LIVE_WATCHLISTS_FILE.exists():
        try:
            with open(LIVE_WATCHLISTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for wl in data.get("watchlists", []):
                    name = wl.get("name")
                    if name:
                        wl_map[name] = set(wl.get("symbols", []))
        except Exception:
            pass
    return wl_map


def map_symbol_to_category_key(symbol):
    try:
        from market_schedule import classify_symbol
        c = classify_symbol(symbol).get("category")
        if c == "CRYPTO":
            return "cat_crypto"
        elif c == "US_STOCKS":
            return "cat_ustech"
        elif c == "EU_STOCKS":
            return "cat_dax"
        elif c == "COMMODITIES_FUTURES":
            return "cat_commodities"
    except Exception:
        pass
    return "cat_crypto" if any(x in symbol for x in ["BTC", "ETH", "USDT"]) else "cat_ustech"


def send_telegram_alert(message, parse_mode="HTML", target_chat_ids=None, reply_markup=None):
    token = None
    chat_ids = set()

    # 1. Aus telegram_config.json lesen (bevorzugt)
    if TELEGRAM_CONFIG_FILE.exists():
        try:
            with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
                tconf = json.load(f)
                token = tconf.get("bot_token")
                for cid in tconf.get("admin_chat_ids", []):
                    chat_ids.add(str(cid))
                for uname, udata in tconf.get("authorized_users", {}).items():
                    if isinstance(udata, dict) and udata.get("chat_id"):
                        chat_ids.add(str(udata.get("chat_id")))
        except Exception:
            pass

    # 2. Fallback auf notification_config.json
    if not token or not chat_ids:
        conf = load_config().get("telegram", {})
        token = token or conf.get("bot_token")
        if conf.get("chat_id"):
            chat_ids.add(str(conf.get("chat_id")))

    # Falls gezielte Empfänger übergeben wurden
    if target_chat_ids:
        chat_ids = set(str(c) for c in target_chat_ids if str(c))

    if not token or not chat_ids:
        return False

    success = False
    for chat_id in chat_ids:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload_data = {
            "chat_id": chat_id,
            "text": message,
            "parse_mode": parse_mode,
            "disable_web_page_preview": "true"
        }
        if reply_markup:
            payload_data["reply_markup"] = json.dumps(reply_markup) if isinstance(reply_markup, dict) else str(reply_markup)

        payload = urllib.parse.urlencode(payload_data).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    success = True
        except Exception as e:
            print(f"Telegram Alert Fehler für {chat_id}: {e}")

    return success


def load_signal_state():
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_signal_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def load_history():
    if HISTORY_FILE.exists():
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
                elif isinstance(data, dict) and "events" in data:
                    return data["events"]
        except Exception:
            pass
    return []


def record_history_event(event):
    history = load_history()
    history.insert(0, event)  # Neueste zuerst
    history = history[:150]   # Maximal 150 Events im Speicher halten
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)
    try:
        from build_history import generate_history_html
        generate_history_html()
    except Exception:
        pass


def normalize_setup_family(setup_name: str) -> str:
    """
    Normalisiert freie oder variierende Setup-Namen in standardisierte Setup-Familien.
    Verhindert Schein-Änderungen durch LLM-Synonyme (z.B. 'SMC FVG' vs 'Bullish FVG')
    oder wandernde Order-Block Indizes (z.B. [R1] vs [R5]).
    """
    if not setup_name:
        return "UNKNOWN"
    s = setup_name.lower().strip()
    if any(k in s for k in ("beobachten", "lauerstellung", "warten", "no trade", "keine daten", "konsolidierung", "re-evaluation")):
        return "WAITING_OBSERVATION"
    if "fvg" in s or "fair value gap" in s or "imbalance" in s:
        return "FVG_CONTINUATION"
    if any(k in s for k in ("pocket", "degencoder", "chaos band")):
        return "POCKET_TRIGGER"
    if any(k in s for k in ("order block", "support reversal", "golden confluence", "golden pocket", "rejection", "sweep")):
        return "ORDER_BLOCK_REVERSAL"
    if any(k in s for k in ("trendfolge", "trend continuation", "breakout", "hidden div")):
        return "TREND_CONTINUATION"
    if any(k in s for k in ("exhaustion", "erschöpfung", "divergence", "divergenz", "climax")):
        return "EXHAUSTION_REVERSAL"
    return "GENERIC_CONFLUENCE"


def detect_signal_changes(current_assets):
    """
    Vergleicht den aktuellen Scan mit dem vorherigen Scan-Zustand.
    Erkennt echte Signal-Änderungen unter Berücksichtigung von:
    - Säule 1: Semantische Setup-Normalisierung (Setup-Familien statt reiner Text-Drift)
    - Säule 2: Zeitskalen-adaptiver Cooldown-Filter (1h: 2h, 4h: 4h, 1D: 12h, 1W: 24h)
    - Säule 3: Kaskaden-Hysterese (Schutz vor Math-Engine vs. KI Ping-Pong bei Timeouts)
    """
    conf = load_config()
    alert_filters = conf.get("alert_filters", {})
    cooldown_map = alert_filters.get("cooldown_hours_by_timeframe", {
        "1h": 2,
        "4h": 4,
        "1D": 12,
        "3D": 18,
        "1W": 24
    })
    default_cooldown = alert_filters.get("default_cooldown_hours", 4)
    min_score_jump = alert_filters.get("min_score_jump_for_alert", 10)
    notify_text_change = alert_filters.get("notify_on_setup_text_change", False)
    notify_family_change = alert_filters.get("notify_on_setup_family_change", True)
    suppress_cascade_pingpong = alert_filters.get("suppress_cascade_pingpong", True)

    prev_state = load_signal_state()
    is_initial_run = (len(prev_state) == 0)

    changes = []
    new_state = {}
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()

    for a in current_assets:
        sym = a["symbol"]
        curr_sig = a.get("signal", "NEUTRAL")
        curr_score = a.get("score") if a.get("score") is not None else 50
        curr_setup = a.get("setup_name", "")
        curr_family = normalize_setup_family(curr_setup)
        curr_price = a.get("price", 0.0)
        curr_sl = float(a.get("stop_loss", 0.0))
        curr_tp2 = float(a.get("take_profit_2", 0.0))
        primary_tf = a.get("primary_timeframe", "4h")
        eval_by = str(a.get("evaluated_by", "Confluence"))
        curr_watch = a.get("htf_reversal_watch")
        curr_watch_key = f"{curr_watch.get('direction')}:{curr_watch.get('timeframe')}" if isinstance(curr_watch, dict) else ""

        p_entry = prev_state.get(sym, {})
        old_sig = p_entry.get("signal", "NEUTRAL")
        old_score = p_entry.get("score") if p_entry.get("score") is not None else 50
        old_setup = p_entry.get("setup_name", "")
        old_family = p_entry.get("setup_family") or normalize_setup_family(old_setup)
        old_sl = float(p_entry.get("stop_loss", 0.0))
        old_tp2 = float(p_entry.get("take_profit_2", 0.0))
        prev_eval = str(p_entry.get("evaluated_by", ""))
        old_watch_key = p_entry.get("htf_watch_key", "")

        last_notified_at_str = p_entry.get("last_notified_at")
        last_notified_sig = p_entry.get("last_notified_signal", old_sig)
        raw_last_notified_score = p_entry.get("last_notified_score")
        last_notified_score_cmp = raw_last_notified_score if raw_last_notified_score is not None else old_score
        last_notified_family = p_entry.get("last_notified_family", old_family)

        hours_since_alert = 999.0
        if last_notified_at_str:
            try:
                last_dt = datetime.fromisoformat(last_notified_at_str)
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                hours_since_alert = max(0.0, (now_dt - last_dt).total_seconds() / 3600.0)
            except Exception:
                pass

        cooldown_hours = cooldown_map.get(primary_tf, default_cooldown)
        in_cooldown = (hours_since_alert < cooldown_hours)

        if is_initial_run:
            new_state[sym] = {
                "symbol": sym,
                "name": a["name"],
                "signal": curr_sig,
                "score": curr_score,
                "setup_name": curr_setup,
                "setup_family": curr_family,
                "price": curr_price,
                "entry_range": a.get("entry_range", [curr_price, curr_price]),
                "stop_loss": curr_sl,
                "take_profit_2": curr_tp2,
                "primary_timeframe": primary_tf,
                "timeframe_label": a.get("timeframe_label", "4h Core Swing"),
                "holding_period": a.get("holding_period", "2–5 Tage"),
                "evaluated_by": eval_by,
                "updated_at": now_iso,
                "last_notified_at": None,
                "last_notified_signal": None,
                "last_notified_score": None,
                "last_notified_family": None
            }
            continue

        if sym not in prev_state:
            # Neues Symbol in Watchlist mit aktivem Signal
            if curr_sig != "NEUTRAL":
                changes.append({
                    "symbol": sym,
                    "name": a["name"],
                    "category": a.get("category", ""),
                    "change_type": "NEW_ASSET",
                    "old_signal": "NEU",
                    "new_signal": curr_sig,
                    "old_score": 0,
                    "new_score": curr_score,
                    "price": curr_price,
                    "setup_name": curr_setup,
                    "entry_range": a.get("entry_range", []),
                    "stop_loss": curr_sl,
                    "take_profit_2": curr_tp2,
                    "reasons": a.get("reasons", []),
                    "primary_timeframe": primary_tf,
                    "timeframe_label": a.get("timeframe_label", "4h Core Swing"),
                    "holding_period": a.get("holding_period", "2–5 Tage"),
                    "change_reason": f"Neues aktives Setup ({curr_sig}) mit {curr_score}% Konfluenz.",
                    "note": a.get("analyst_note", ""),
                    "evaluated_by": eval_by
                })
                new_state[sym] = {
                    "symbol": sym,
                    "name": a["name"],
                    "signal": curr_sig,
                    "score": curr_score,
                    "setup_name": curr_setup,
                    "setup_family": curr_family,
                    "price": curr_price,
                    "entry_range": a.get("entry_range", [curr_price, curr_price]),
                    "stop_loss": curr_sl,
                    "take_profit_2": curr_tp2,
                    "primary_timeframe": primary_tf,
                    "timeframe_label": a.get("timeframe_label", "4h Core Swing"),
                    "holding_period": a.get("holding_period", "2–5 Tage"),
                    "evaluated_by": eval_by,
                    "updated_at": now_iso,
                    "last_notified_at": now_iso,
                    "last_notified_signal": curr_sig,
                    "last_notified_score": curr_score,
                    "last_notified_family": curr_family
                }
            else:
                new_state[sym] = {
                    "symbol": sym,
                    "name": a["name"],
                    "signal": curr_sig,
                    "score": curr_score,
                    "setup_name": curr_setup,
                    "setup_family": curr_family,
                    "price": curr_price,
                    "entry_range": a.get("entry_range", [curr_price, curr_price]),
                    "stop_loss": curr_sl,
                    "take_profit_2": curr_tp2,
                    "primary_timeframe": primary_tf,
                    "timeframe_label": a.get("timeframe_label", "4h Core Swing"),
                    "holding_period": a.get("holding_period", "2–5 Tage"),
                    "evaluated_by": eval_by,
                    "updated_at": now_iso,
                    "last_notified_at": None,
                    "last_notified_signal": None,
                    "last_notified_score": None,
                    "last_notified_family": None
                }
            continue

        # 1. Kaskaden-Ping-Pong-Schutz (Säule 3):
        # Wenn Asset zuvor durch KI auf NEUTRAL gesetzt wurde (z.B. Lauerstellung),
        # und nun ein Math-Fallback-Lauf 'LONG' meldet:
        is_cascade_bounce = False
        if suppress_cascade_pingpong:
            if old_sig == "NEUTRAL" and curr_sig in ("LONG", "SHORT"):
                if ("gemini" in prev_eval.lower() or "pro" in prev_eval.lower()) and ("quantitative" in eval_by.lower() or "math" in eval_by.lower()):
                    if curr_score < 96:
                        is_cascade_bounce = True

        signal_changed = (curr_sig != old_sig) and not is_cascade_bounce

        # Setup- und Score-Kriterien prüfen
        score_diff = abs(curr_score - last_notified_score_cmp)
        score_jump = score_diff >= min_score_jump
        family_changed = (curr_family != old_family) and curr_family not in ("UNKNOWN", "WAITING_OBSERVATION")
        text_changed = (curr_setup != old_setup)

        # Signifikante SL/TP Verschiebung prüfen (z.B. Trailing Stop)
        sl_shifted = (old_sl > 0 and abs(curr_sl - old_sl) / old_sl >= 0.035)
        tp_shifted = (old_tp2 > 0 and abs(curr_tp2 - old_tp2) / old_tp2 >= 0.06)

        # 85% A+ Schwellenwert-Übertritt
        threshold_crossed = (last_notified_score_cmp < 85 and curr_score >= 85)

        notify_this_asset = False
        change_type = None

        if signal_changed:
            # Echte Signalwechsel (LONG/SHORT/NEUTRAL) brechen Cooldown IMMER
            notify_this_asset = True
            change_type = "SIGNAL_CHANGE"
        elif curr_sig != "NEUTRAL":
            if in_cooldown:
                # Innerhalb des Cooldowns: Nur bei gravierender SL/TP Änderung oder massivem Score-Sprung
                if sl_shifted or tp_shifted:
                    notify_this_asset = True
                    change_type = "SETUP_UPDATE"
                elif score_jump and curr_score >= 85:
                    notify_this_asset = True
                    change_type = "SCORE_JUMP"
            else:
                # Außerhalb des Cooldowns:
                if threshold_crossed:
                    notify_this_asset = True
                    change_type = "SCORE_JUMP"
                elif family_changed and notify_family_change:
                    notify_this_asset = True
                    change_type = "SETUP_UPDATE"
                elif text_changed and notify_text_change:
                    notify_this_asset = True
                    change_type = "SETUP_UPDATE"
                elif score_jump:
                    notify_this_asset = True
                    change_type = "SCORE_JUMP"

        if is_cascade_bounce:
            notify_this_asset = False

        if not notify_this_asset and curr_watch_key and curr_watch_key != old_watch_key:
            notify_this_asset = True
            change_type = "HTF_REVERSAL_WATCH"

        new_state[sym] = {
            "symbol": sym,
            "name": a["name"],
            "signal": curr_sig,
            "score": curr_score,
            "setup_name": curr_setup,
            "setup_family": curr_family,
            "price": curr_price,
            "entry_range": a.get("entry_range", [curr_price, curr_price]),
            "stop_loss": curr_sl,
            "take_profit_2": curr_tp2,
            "primary_timeframe": primary_tf,
            "timeframe_label": a.get("timeframe_label", "4h Core Swing"),
            "holding_period": a.get("holding_period", "2–5 Tage"),
            "evaluated_by": eval_by,
            "htf_watch_key": curr_watch_key,
            "updated_at": now_iso,
            "last_notified_at": now_iso if notify_this_asset else last_notified_at_str,
            "last_notified_signal": curr_sig if notify_this_asset else last_notified_sig,
            "last_notified_score": curr_score if notify_this_asset else raw_last_notified_score,
            "last_notified_family": curr_family if notify_this_asset else last_notified_family
        }

        if notify_this_asset:
            # Konkrete Begründung ermitteln
            reasons = a.get("reasons", [])
            primary_reason = reasons[0] if reasons else a.get("analyst_note", "")
            if signal_changed:
                if old_sig == "NEUTRAL" and curr_sig in ("LONG", "SHORT"):
                    change_reason = f"Einstiegssignal: 3-fache Konfluenz bestätigt ({primary_reason})."
                elif old_sig in ("LONG", "SHORT") and curr_sig == "NEUTRAL":
                    change_reason = f"Ausstieg/Invalidierung: Setup nicht mehr aktiv ({primary_reason or 'Struktur verloren'})."
                else:
                    change_reason = f"Signal-Drehung ({old_sig} ➔ {curr_sig}): Marktstruktur hat gedreht ({primary_reason})."
            elif sl_shifted or tp_shifted:
                change_reason = f"Risiko-Update: SL/TP angepasst (SL: {curr_sl:.2f}, TP2: {curr_tp2:.2f})."
            elif change_type == "SCORE_JUMP":
                change_reason = f"Konfluenz-Veränderung: Score springt von {last_notified_score_cmp}% auf {curr_score}% ({primary_reason})."
            elif change_type == "HTF_REVERSAL_WATCH" and isinstance(curr_watch, dict):
                change_reason = f"HTF Trendwende-Alarm ({curr_watch.get('timeframe')} {curr_watch.get('direction')}): {', '.join(curr_watch.get('factors', []))}."
            else:
                change_reason = f"Setup-Update: Wechsel auf '{curr_setup}' ({primary_reason})."

            changes.append({
                "symbol": sym,
                "name": a["name"],
                "category": a.get("category", ""),
                "change_type": change_type,
                "old_signal": old_sig,
                "new_signal": curr_sig,
                "old_score": old_score,
                "new_score": curr_score,
                "price": curr_price,
                "setup_name": curr_setup,
                "setup_family": curr_family,
                "entry_range": a.get("entry_range", []),
                "stop_loss": curr_sl,
                "take_profit_2": curr_tp2,
                "reasons": reasons,
                "primary_timeframe": primary_tf,
                "timeframe_label": a.get("timeframe_label", "4h Core Swing"),
                "holding_period": a.get("holding_period", "2–5 Tage"),
                "change_reason": change_reason,
                "note": a.get("analyst_note", ""),
                "evaluated_by": eval_by,
                "htf_reversal_watch": curr_watch
            })

    return changes, new_state, is_initial_run


def format_telegram_change_notification(changes, click_url):
    """
    Formatiert eine übersichtliche HTML-Benachrichtigung für Telegram im modernen
    Signal-Card Design mit klaren Kennzahlen, Zeithorizonten und 1-Klick Trade-Übernahme.
    Gibt ein Tupel (message_text, inline_keyboard_dict) zurück.
    """
    count = len(changes)
    unit_str = "Signal" if count == 1 else "Signale"

    # Priorisieren: Echte Richtungswechsel (LONG/SHORT) zuerst
    actionable = [c for c in changes if c.get("new_signal") in ("LONG", "SHORT")]
    neutrals = [c for c in changes if c.get("new_signal") not in ("LONG", "SHORT")]
    sorted_changes = actionable + neutrals

    lines = [
        f"🔔 <b>TradingView Markt-Alarm: {count} {unit_str}</b>\n"
    ]

    action_buttons = []

    for c in sorted_changes[:4]:
        sig = c["new_signal"]
        name = c.get("name", "Asset")
        sym = c.get("symbol", "")
        ticker = sym.split(":")[-1]
        score = c.get("new_score", 0)
        curr = "€" if "TRADEGATE" in sym or "XETR" in sym else "$"

        # Zeithorizont & Handlungs-Timeframe ermitteln
        setup = c.get("setup_name", "Konfluenz-Setup")
        p_tf = c.get("primary_timeframe") or ("1D" if "1d" in str(c.get("reasons", "")).lower() else "4h")
        tf_lbl = c.get("timeframe_label") or ("1D Position" if p_tf == "1D" else "4h Core Swing")
        holding = c.get("holding_period") or ("1–3 Wochen" if p_tf == "1D" else "2–5 Tage")

        if sig in ("LONG", "SHORT"):
            icon = "🟢" if sig == "LONG" else "🔴"
            score_badge = "🔥 Exzellent" if score >= 92 else "✨ Stark"
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(f"{icon} <b>NEUES SIGNAL: {sig} · {p_tf} Chart ({holding})</b>")
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(f"📈 <b>{name}</b> (<code>{ticker}</code>) · <i>{c.get('category', 'Asset')}</i>")
            lines.append(f"⏱️ <b>Handlungs-Chart:</b> <b><code>{p_tf} Chart</code></b> · <i>{tf_lbl} ({holding})</i>")
            
            ev_badge = c.get("evaluator_badge")
            if not ev_badge:
                ev_raw = str(c.get("evaluated_by", ""))
                ev_raw_l = ev_raw.lower()
                if "gemini-helium" in ev_raw_l:
                    if "[high]" in ev_raw_l or "(high)" in ev_raw_l:
                        ev_badge = "🤖 Gemini Helium (High)"
                    elif "[medium]" in ev_raw_l or "(medium)" in ev_raw_l:
                        ev_badge = "🤖 Gemini Helium (Med)"
                    elif "[low]" in ev_raw_l or "(low)" in ev_raw_l:
                        ev_badge = "⚡ Gemini Helium (Low)"
                    else:
                        ev_badge = "🤖 Gemini Helium"
                elif "gemini-4-hydrogen" in ev_raw_l:
                    if "[high]" in ev_raw_l or "(high)" in ev_raw_l:
                        ev_badge = "🤖 Gemini 4 Hydrogen (High)"
                    elif "[medium]" in ev_raw_l or "(medium)" in ev_raw_l:
                        ev_badge = "🤖 Gemini 4 Hydrogen (Med)"
                    elif "[low]" in ev_raw_l or "(low)" in ev_raw_l:
                        ev_badge = "⚡ Gemini 4 Hydrogen (Low)"
                    else:
                        ev_badge = "🤖 Gemini 4 Hydrogen"
                elif "gemini-3.8" in ev_raw_l or "pro" in ev_raw_l:
                    ev_badge = "🤖 Gemini 3.8 Pro"
                elif "gemini" in ev_raw_l:
                    ev_badge = "⚡ Gemini Flash"
                else:
                    ev_badge = "📐 Quantitative Engine"

            consensus = c.get("consensus_label")
            if consensus:
                lines.append(f"📊 <b>Triade-Konsens:</b> {consensus}")
            badges = c.get("evaluator_badges")
            if badges:
                lines.append(f"🤖 <b>KI-Council:</b> {' · '.join([f'<code>{b}</code>' for b in badges])}")
            else:
                lines.append(f"🏆 <b>KI-Score:</b> <b>{score}%</b> ({score_badge}) · <code>{ev_badge}</code>")
            if c.get("macro_headwind"):
                lines.append(f"🛡️ <b>Makro-Status:</b> <i>{c.get('headwind_label')}</i> (Hebel defensiv gedämpft)")
            lines.append("")

            curr_p = float(c.get("price", 0.0))
            entry = float(c.get("entry_range", [curr_p])[0]) if c.get("entry_range") else curr_p
            sl = float(c.get("stop_loss", 0.0))
            tp1 = float(c.get("take_profit_1", 0.0))
            tp2 = float(c.get("take_profit_2", 0.0))
            crv = c.get("crv", "2.5")

            if entry > 0 and sl > 0:
                if sig == "LONG":
                    sl_pct = ((sl - entry) / entry) * 100.0
                    tp1_pct = ((tp1 - entry) / entry) * 100.0 if tp1 > 0 else 0.0
                    tp2_pct = ((tp2 - entry) / entry) * 100.0 if tp2 > 0 else 0.0
                else:
                    sl_pct = ((entry - sl) / entry) * 100.0
                    tp1_pct = ((entry - tp1) / entry) * 100.0 if tp1 > 0 else 0.0
                    tp2_pct = ((entry - tp2) / entry) * 100.0 if tp2 > 0 else 0.0

                entry_fmt = f"{entry:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                sl_fmt = f"{sl:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                tp1_fmt = f"{tp1:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if tp1 > 0 else "-"
                tp2_fmt = f"{tp2:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if tp2 > 0 else "-"

                lines.append(f"📍 <b>Einstieg:</b>   <code>{entry_fmt} {curr}</code> (Markt/Retest)")
                lines.append(f"🛑 <b>Stop-Loss:</b>  <code>{sl_fmt} {curr}</code> (<b>{sl_pct:+.1f}%</b>)")
                if tp1 > 0:
                    lines.append(f"🎯 <b>Teilziel 1:</b> <code>{tp1_fmt} {curr}</code> (<b>{tp1_pct:+.1f}%</b> · 50% TP)")
                if tp2 > 0:
                    lines.append(f"🚀 <b>Hauptziel 2:</b> <code>{tp2_fmt} {curr}</code> (<b>{tp2_pct:+.1f}%</b> · CRV 1:{crv})\n")

            lines.append(f"💡 <b>Setup:</b> {setup}")

            reasons = c.get("reasons", [])
            trigger_str = reasons[0] if reasons else c.get("change_reason", "")
            if trigger_str:
                lines.append(f"📊 <b>Auslöser:</b> {trigger_str[:110]}")

            lines.append("")

            # Multi-Timeframe Detail-Buttons
            action_buttons.append([
                {"text": "⏱️ 1h", "callback_data": f"view_tf:{sym}:1h"},
                {"text": "⏱️ 4h", "callback_data": f"view_tf:{sym}:4h"},
                {"text": "⏱️ 1D", "callback_data": f"view_tf:{sym}:1D"},
                {"text": "⏱️ 1W", "callback_data": f"view_tf:{sym}:1W"},
            ])
            # 1-Klick Action Button vorbereiten
            action_buttons.append([
                {"text": f"➕ {ticker} Trade mit 1 Klick anlegen", "callback_data": f"wiz_adopt:{sym}"}
            ])

        elif c.get("change_type") == "HTF_REVERSAL_WATCH" and isinstance(c.get("htf_reversal_watch"), dict):
            hw = c["htf_reversal_watch"]
            w_dir = hw.get("direction", "LONG")
            w_tf = hw.get("timeframe", "1D")
            w_fac = ", ".join(hw.get("factors") or [])
            w_dist = hw.get("ema233_distance_pct", 0.0)
            w_inv = hw.get("invalidation_level", 0.0)
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(f"🔭 <b>HTF REVERSAL WATCH (Stufe 1): {w_tf} {w_dir}</b>")
            lines.append(f"📈 <b>{name}</b> (<code>{ticker}</code>) · <i>{c.get('category', 'Asset')}</i>")
            lines.append(f"🧩 <b>Faktoren:</b> {w_fac}")
            lines.append(f"📏 <b>EMA233-Abstand:</b> <code>{w_dist:+.1f}%</code> · <b>Invalidierung:</b> <code>{w_inv} {curr}</code>")
            lines.append("<i>Hinweis: Frühwarnung auf großer Zeitskala (Auto-Trade wartet auf EMA233/4h-Bestätigung).</i>")
            lines.append("")

        else:
            # Neutralisierung
            lines.append(f"⚪ <b>{name}</b> (<code>{ticker}</code>) ➔ Neutralisiert (Konsolidierung)")
            lines.append("")

    if count > 4:
        lines.append(f"<i>... und {count - 4} weitere Einstufungswechsel.</i>\n")

    action_buttons.append([
        {"text": "🌐 Signal-Historie & Live-Charts öffnen", "url": click_url or "https://bbbdc.github.io/trading-dashboard/"}
    ])

    markup = {"inline_keyboard": action_buttons}
    return "\n".join(lines), markup


USER_POS_ALERT_STATE = BASE_DIR / "knowledge_base" / "user_pos_alert_state.json"


def check_and_notify_user_positions(evaluated_positions):
    """
    Prüft alle Nutzerpositionen und sendet eine gezielte Push-Warnung, wenn:
    - SL-Gefahr / Liquidationsrisiko besteht (CRITICAL -> sofort)
    - Take-Profit erreicht ist / Teilgewinne anstehen (TAKE_PROFIT)
    - Reversal-Divergenzen gegen die Position vorliegen (WARNING)
    
    Mit Anti-Flapping / Cooldown-Schutz:
    - Verhindert Oszillieren/Spammen zwischen TAKE_PROFIT und WARNING im 5-Minuten-Takt.
    - Nicht-kritische Empfehlungen werden pro Position maximal alle 45 Minuten wiederholt.
    - CRITICAL (Stop-Loss / Liquidationsgefahr) bricht den Cooldown IMMER und warnt sofort.
    """
    if not evaluated_positions:
        return

    prev_state = {}
    if USER_POS_ALERT_STATE.exists():
        try:
            with open(USER_POS_ALERT_STATE, "r", encoding="utf-8") as f:
                prev_state = json.load(f)
        except Exception:
            pass

    new_state = dict(prev_state)
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()

    COOLDOWN_NON_CRITICAL_SEC = 2700  # 45 Minuten Cooldown für TAKE_PROFIT / WARNING Oszillationen
    COOLDOWN_CRITICAL_REPEAT_SEC = 1800  # 30 Minuten Wiederholungssperre bei dauerhaftem CRITICAL

    for pos in evaluated_positions:
        pos_id = pos.get("id") or pos.get("symbol")
        rec = pos.get("recommendation", {})
        status = rec.get("status", "NEUTRAL")
        action = rec.get("action", "")
        sym = pos.get("symbol")
        user_id = pos.get("user_id")

        prev_entry = prev_state.get(pos_id)
        if isinstance(prev_entry, dict):
            last_status = prev_entry.get("status")
            last_alert_time_str = prev_entry.get("last_alert_time")
            last_action = prev_entry.get("last_action", "")
        else:
            last_status = prev_entry
            last_alert_time_str = None
            last_action = ""

        # Zeit seit der letzten Benachrichtigung berechnen
        elapsed_sec = None
        if last_alert_time_str:
            try:
                dt = datetime.fromisoformat(last_alert_time_str.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                elapsed_sec = (now_utc - dt).total_seconds()
            except Exception:
                elapsed_sec = None

        # 1. Unkritischer Normalzustand (HEALTHY / NEUTRAL)
        if status not in ("CRITICAL", "TAKE_PROFIT", "WARNING"):
            new_state[pos_id] = {
                "status": status,
                "action": action,
                "last_alert_time": last_alert_time_str
            }
            continue

        # 2. Gleicher Status wie zuvor -> Kein doppelter Alarm
        if last_status == status:
            if status == "CRITICAL" and elapsed_sec is not None and elapsed_sec >= COOLDOWN_CRITICAL_REPEAT_SEC:
                pass  # Erneute Erinnerung bei andauerndem Notfall nach 30 Min
            else:
                new_state[pos_id] = {
                    "status": status,
                    "action": action,
                    "last_alert_time": last_alert_time_str or now_iso
                }
                continue

        # 3. Status hat sich geändert:
        if status == "CRITICAL":
            pass  # Akute Notfälle (SL-Gefahr) haben immer sofort Vorrang vor Cooldowns
        else:
            # Anti-Flapping: Oszillationen zwischen TAKE_PROFIT und WARNING innerhalb von 45 Min unterdrücken
            if elapsed_sec is not None and elapsed_sec < COOLDOWN_NON_CRITICAL_SEC:
                new_state[pos_id] = {
                    "status": status,
                    "action": action,
                    "last_alert_time": last_alert_time_str
                }
                continue

        # Wenn wir hier ankommen: Benachrichtigung tatsächlich absenden!
        new_state[pos_id] = {
            "status": status,
            "action": action,
            "last_alert_time": now_iso
        }

        sig = pos.get("direction", "LONG")
        sig_icon = "🟢" if sig == "LONG" else "🔴"
        lev = pos.get("leverage", 1.0)
        pnl = pos.get("pnl_leveraged_pct", 0.0)
        pnl_sign = "+" if pnl >= 0 else ""

        if status == "CRITICAL":
            alert_header = f"🚨 <b>Dringende Warnung bei deinem Trade {sym}</b>"
        elif status == "TAKE_PROFIT":
            alert_header = f"🎯 <b>Gewinnmitnahme empfohlen bei {sym}</b>"
        else:
            alert_header = f"⚠️ <b>Achtung bei deiner Position {sym}</b>"

        msg_lines = [
            alert_header,
            "",
            f"• <b>Position:</b> {sig_icon} <b>{sym}</b> ({sig} | {lev:g}x Hebel)",
            f"• <b>Aktuelle Performance:</b> <b>{pnl_sign}{pnl:.2f}%</b>",
            f"• 💡 <b>Empfehlung:</b> <b>[{rec.get('action')}]</b> {rec.get('title')}",
            f"• <i>{rec.get('message')}</i>",
            "",
            "👉 Öffne den Bot oder das Dashboard, um deinen Stop-Loss anzupassen oder den Trade zu schließen."
        ]
        alert_msg = "\n".join(msg_lines)

        # 1. An den jeweiligen Trade-Inhaber senden
        if user_id:
            send_telegram_alert(alert_msg, parse_mode="HTML", target_chat_ids=[user_id])

        # 2. Master-Admin erhält IMMER Benachrichtigungen zu ALLEN Positionen
        admin_cids = []
        if TELEGRAM_CONFIG_FILE.exists():
            try:
                with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
                    admin_cids = json.load(f).get("admin_chat_ids", [])
            except Exception:
                pass

        admin_targets = [str(acid) for acid in admin_cids if str(acid) != str(user_id)]
        if admin_targets:
            uname = pos.get("user_name") or f"User_{user_id}"
            admin_msg = f"👤 <b>Nutzer-Trade (@{uname}):</b>\n\n{alert_msg}"
            send_telegram_alert(admin_msg, parse_mode="HTML", target_chat_ids=admin_targets)

    USER_POS_ALERT_STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = USER_POS_ALERT_STATE.with_suffix(".tmp")
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(new_state, f, indent=2, ensure_ascii=False)
    tmp_file.replace(USER_POS_ALERT_STATE)


def send_user_position_closed_notification(closed_pos):
    """
    Sendet eine sofortige Push-Benachrichtigung an den Nutzer (und Admin),
    wenn ein eigener Trade geschlossen wurde (SL-Trigger, TP-Trigger oder manuell).
    Archiviert das Event auch in dashboard/history.json.
    """
    if not closed_pos:
        return False
        
    sym = closed_pos.get("symbol", "")
    name = closed_pos.get("name", sym)
    direction = closed_pos.get("direction", "LONG")
    sig_icon = "🟢" if direction == "LONG" else "🔴"
    lev = float(closed_pos.get("leverage", 1.0))
    entry_p = float(closed_pos.get("entry_price", 0.0))
    exit_p = float(closed_pos.get("exit_price", entry_p))
    raw_pnl = float(closed_pos.get("realized_pnl_pct", 0.0))
    lev_pnl = float(closed_pos.get("realized_pnl_leveraged_pct", 0.0))
    pnl_sign = "+" if lev_pnl >= 0 else ""
    pnl_icon = "📈" if lev_pnl >= 0 else "📉"
    
    exit_reason = closed_pos.get("exit_reason", "MANUAL_CLOSE")
    dur_str = closed_pos.get("holding_duration_str", "")
    user_id = closed_pos.get("user_id")
    uname = closed_pos.get("user_name") or f"User_{user_id}"
    
    if exit_reason == "STOP_LOSS_TRIGGERED":
        title = f"🛑 Stop-Loss ausgelöst – {sym} geschlossen"
        header = f"🛑 <b>Stop-Loss ausgelöst – Trade automatisch geschlossen!</b>"
        reason_txt = closed_pos.get("exit_reason_display") or f"Stop-Loss bei {closed_pos.get('stop_loss', exit_p):,.2f} $ erreicht."
    elif exit_reason == "TAKE_PROFIT_TRIGGERED":
        title = f"🎯 Take-Profit erreicht – {sym} geschlossen (+{lev_pnl:.1f}%)"
        header = f"🎯 <b>Take-Profit erreicht – Gewinne gesichert!</b>"
        reason_txt = closed_pos.get("exit_reason_display") or f"Take-Profit Ziel bei {closed_pos.get('take_profit', exit_p):,.2f} $ voll erreicht."
    else:
        title = f"✅ Trade {sym} geschlossen ({pnl_sign}{lev_pnl:.1f}%)"
        header = f"✅ <b>Position erfolgreich geschlossen</b>"
        reason_txt = "Manuell durch Nutzer beendet."
        
    entry_fmt = f"{entry_p:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    exit_fmt = f"{exit_p:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    
    lines = [
        header,
        "",
        f"• <b>Asset:</b> {sig_icon} <b>{name}</b> (<code>{sym}</code>)",
        f"• <b>Richtung:</b> <b>{direction}</b> ({lev:g}x Hebel)",
        f"• <b>Einstieg:</b> {entry_fmt} $ ➔ <b>Ausstieg:</b> {exit_fmt} $",
        f"• {pnl_icon} <b>Realisierte Performance:</b> <b>{pnl_sign}{lev_pnl:.2f}%</b> ({pnl_sign}{raw_pnl:.2f}% Basis)",
        f"• 💡 <b>Auslöser:</b> {reason_txt}",
    ]
    if dur_str and dur_str != "-":
        lines.append(f"• ⏱️ <b>Haltedauer:</b> {dur_str}")
        
    lines.append("")
    lines.append(f"📜 <i>In deiner Trade-Historie archiviert.</i>")
    
    click_url = "https://bbbdc.github.io/trading-dashboard/"
    lines.append(f"🌐 <a href=\"{click_url}\">Web-Dashboard & Historie öffnen</a>")
    
    tg_msg = "\n".join(lines)
    
    # 1. An den betroffenen Nutzer senden
    if user_id:
        send_telegram_alert(tg_msg, parse_mode="HTML", target_chat_ids=[str(user_id)])
        
    # 2. Master-Admin informieren falls abweichend
    admin_cids = []
    if TELEGRAM_CONFIG_FILE.exists():
        try:
            with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
                admin_cids = json.load(f).get("admin_chat_ids", [])
        except Exception:
            pass
            
    admin_targets = [str(acid) for acid in admin_cids if str(acid) != str(user_id)]
    if admin_targets:
        admin_msg = f"👤 <b>Nutzer-Trade geschlossen (@{uname}):</b>\n\n{tg_msg}"
        send_telegram_alert(admin_msg, parse_mode="HTML", target_chat_ids=admin_targets)
        
    # 3. Auch via ntfy pushen
    send_ntfy_alert(
        title=title,
        message=f"{name} ({sym}) | {direction} {lev:g}x | PnL: {pnl_sign}{lev_pnl:.2f}% | {reason_txt}",
        click_url=click_url,
        priority="high" if exit_reason == "STOP_LOSS_TRIGGERED" else "default",
        tags=["stop_sign" if exit_reason == "STOP_LOSS_TRIGGERED" else "dart", "chart_with_upwards_trend"]
    )
    
    # 4. In dashboard/history.json registrieren
    event_entry = {
        "id": f"evt_trade_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{sym.split(':')[-1]}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "timestamp_display": datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC"),
        "title": title,
        "type": "USER_TRADE_CLOSED",
        "change_count": 1,
        "changes": [{
            "symbol": sym,
            "name": name,
            "category": "UserTrade",
            "change_type": exit_reason,
            "old_signal": direction,
            "new_signal": "CLOSED",
            "old_score": 0,
            "new_score": 0,
            "price": exit_p,
            "reasons": [f"Realisierter PnL: {pnl_sign}{lev_pnl:.2f}% (Basis: {pnl_sign}{raw_pnl:.2f}%)", reason_txt],
            "change_reason": reason_txt,
            "note": f"Einstieg: {entry_fmt} $, Ausstieg: {exit_fmt} $, Hebel: {lev:g}x, Dauer: {dur_str}"
        }],
        "notification_sent": True,
        "provider": "telegram",
        "raw_message": f"{name} ({sym}) geschlossen mit {pnl_sign}{lev_pnl:.2f}% ({reason_txt})"
    }
    record_history_event(event_entry)
    return True


def send_user_partial_close_notification(partial_rec, active_pos=None, is_full_close=False):
    """
    Sendet eine Push-Benachrichtigung an den Nutzer (und Admin),
    wenn ein Teilgewinn für eine eigene Position realisiert wurde.
    """
    if not partial_rec:
        return False

    sym = partial_rec.get("symbol", "")
    name = partial_rec.get("name", sym)
    direction = partial_rec.get("direction", "LONG")
    sig_icon = "🟢" if direction == "LONG" else "🔴"
    lev = float(partial_rec.get("leverage", 1.0))
    entry_p = float(partial_rec.get("entry_price", 0.0))
    exit_p = float(partial_rec.get("exit_price", entry_p))
    raw_pnl = float(partial_rec.get("realized_pnl_pct", 0.0))
    lev_pnl = float(partial_rec.get("realized_pnl_leveraged_pct", 0.0))
    pnl_sign = "+" if lev_pnl >= 0 else ""
    pnl_icon = "📈" if lev_pnl >= 0 else "📉"
    portion = float(partial_rec.get("portion_pct", 50.0))
    rem = float(partial_rec.get("remaining_size_pct", 50.0))

    exit_reason_disp = partial_rec.get("exit_reason_display") or f"Teilgewinn ({portion:g}%) realisiert"
    user_id = partial_rec.get("user_id")
    uname = partial_rec.get("user_name") or f"User_{user_id}"

    entry_fmt = f"{entry_p:,.2f} $".replace(",", "X").replace(".", ",").replace("X", ".")
    exit_fmt = f"{exit_p:,.2f} $".replace(",", "X").replace(".", ",").replace("X", ".")

    if is_full_close:
        header = f"🎯 <b>Position {sym} durch finalen Teilverkauf vollständig geschlossen!</b>"
        sub_info = f"• <b>Status:</b> 100% der Position im Gewinn gesichert ({exit_fmt})"
    else:
        header = f"💰 <b>Teilgewinn verbucht: {name}</b> (<code>{sym}</code>)"
        sub_info = (
            f"• 💰 <b>Realisierte Tranche:</b> <b>{portion:g}%</b> bei <b>{exit_fmt}</b>\n"
            f"• 📊 <b>Verbleibende Restposition:</b> <b>{rem:g}%</b>"
        )

    lines = [
        header,
        "",
        f"• <b>Trade:</b> {sig_icon} <b>{sym}</b> ({direction} | {lev:g}x Hebel)",
        f"• <b>Einstieg:</b> {entry_fmt}",
        f"• {pnl_icon} <b>Realisierter PnL:</b> <b>{pnl_sign}{lev_pnl:.2f}%</b> (Basis: {pnl_sign}{raw_pnl:.2f}%)",
        sub_info,
        f"• ℹ️ <b>Aktion:</b> {exit_reason_disp}"
    ]

    if not is_full_close and entry_p > 0:
        lines.extend([
            "",
            f"🛡️ <i>Tipp: Ziehe deinen Stop-Loss im Bot oder Dashboard auf Break-Even ({entry_fmt}) nach, um die Restposition völlig risikofrei laufen zu lassen!</i>"
        ])

    tg_msg = "\n".join(lines)

    if user_id:
        send_telegram_alert(tg_msg, parse_mode="HTML", target_chat_ids=[str(user_id)])

    admin_cids = []
    if TELEGRAM_CONFIG_FILE.exists():
        try:
            with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
                admin_cids = json.load(f).get("admin_chat_ids", [])
        except Exception:
            pass

    admin_targets = [str(acid) for acid in admin_cids if str(acid) != str(user_id)]
    if admin_targets:
        admin_msg = f"👤 <b>Nutzer-Teilverkauf (@{uname}):</b>\n\n{tg_msg}"
        send_telegram_alert(admin_msg, parse_mode="HTML", target_chat_ids=admin_targets)

    return True


def format_change_notification(changes, click_url):
    """
    Formatiert eine kristallklare Benachrichtigung, die AUSSCHLIESSLICH die geänderten Assets
    und die exakte Begründung für den Signalwechsel enthält.
    """
    count = len(changes)
    unit_str = "Asset" if count == 1 else "Assets"
    title = f"🔔 TV-Signaländerung: {count} {unit_str} aktualisiert"

    lines = [
        f"🔄 Folgende {count} Einstufungen haben sich geändert:\n"
    ]

    for c in changes[:6]:  # Bis zu 6 Änderungen in einem Push
        sig = c["new_signal"]
        icon = "🟢" if sig == "LONG" else ("🔴" if sig == "SHORT" else "⚪")
        name = c["name"]
        ticker = c["symbol"].split(":")[-1]
        old_s = c["old_signal"]
        new_s = c["new_signal"]
        score = c["new_score"]

        lines.append(f"{icon} {name} ({ticker}):")
        if old_s != new_s:
            lines.append(f"   Signalwechsel: {old_s} ➔ {new_s} (Score: {score}%)")
        else:
            lines.append(f"   Score-Sprung: {c['old_score']}% ➔ {score}% ({new_s})")

        # Ausführliche Begründung für den Nutzer
        if c.get("change_reason"):
            lines.append(f"   💡 Grund: {c['change_reason']}")
        elif c.get("reasons"):
            lines.append(f"   💡 Grund: {' | '.join(c['reasons'][:2])}")
        
        if c.get("note") and len(c.get("note")) > 10:
            lines.append(f"   📝 KI-Rationale: {c['note'][:130]}...")

        lines.append(f"   Setup: {c['setup_name']}")
        p_tf = c.get("primary_timeframe", "4h")
        tf_lbl = c.get("timeframe_label", "4h Core Swing")
        holding = c.get("holding_period", "2–5 Tage")
        lines.append(f"   ⏱️ Handlungs-Chart: {p_tf} Chart · {tf_lbl} ({holding})")
        if sig != "NEUTRAL" and c["entry_range"]:
            lines.append(f"   Entry: {c['entry_range'][0]:,.2f} | SL: {c['stop_loss']:,.2f} | TP2: {c['take_profit_2']:,.2f}")
        lines.append("")

    if count > 6:
        lines.append(f"... und {count - 6} weitere Änderungen.")

    lines.append(f"📜 Historie & Charts: {click_url}")
    return title, "\n".join(lines)


def send_scan_summary_notification(db_data, force_send=False):
    """
    Hauptfunktion für Benachrichtigungen:
    Prüft Änderungen, filtert Duplikate und sendet Push-Alerts nur bei echten Signalwechseln.
    Speichert jede Benachrichtigung in dashboard/history.json.
    """
    conf = load_config()
    if not conf.get("enabled", True):
        print("ℹ️ iOS Push-Alerts sind in notification_config.json derzeit deaktiviert (enabled: false).")
        return False

    assets = db_data.get("assets", [])
    if not assets:
        return False

    changes, new_state, is_initial = detect_signal_changes(assets)
    save_signal_state(new_state)

    click_url = conf.get("ntfy", {}).get("click_url", "https://bbbdc.github.io/trading-dashboard/history.html")

    # Bei allererstem Lauf: System-Start initialisieren
    if is_initial:
        print("ℹ️ Signal-State initialisiert (Baseline für 58 Assets angelegt).")
        init_event = {
            "id": f"evt_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "timestamp_display": datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC"),
            "title": "System-Start: Baseline-Scan initialisiert",
            "type": "SYSTEM_INIT",
            "change_count": 0,
            "changes": [],
            "summary": f"Initialisierung abgeschlossen. 58 Assets im 4h-Überwachungszyklus aktiv ({db_data.get('long_count', 0)} Longs, {db_data.get('short_count', 0)} Shorts). Zukünftige Signalwechsel werden automatisch erfasst.",
            "notification_sent": False
        }
        record_history_event(init_event)
        return False

    only_on_change = conf.get("only_on_change", True)

    if only_on_change and not changes and not force_send:
        print(f"ℹ️ Keine Signal- oder Einstufungsänderungen festgestellt ({len(assets)} Assets unverändert). Push-Benachrichtigung unterdrückt.")
        return False

    if not changes and force_send:
        # Fallback bei manueller Test-Ausführung
        top_assets = [a for a in assets if a.get("signal") != "NEUTRAL"][:3]
        title = f"ℹ️ Test-Scan: {len(assets)} Assets überwacht"
        lines = ["Manuell ausgelöster Testlauf. Aktuelle Top-Setups:\n"]
        for a in top_assets:
            lines.append(f"• [{a['signal']} {a['score']}%] {a['name']}: Entry {a['entry_range'][0]:,.2f} | TP2 {a['take_profit_2']:,.2f}")
        lines.append(f"\n👉 Historie: {click_url}")
        message = "\n".join(lines)
    else:
        title, message = format_change_notification(changes, click_url)

    provider = conf.get("provider", "ntfy")
    success = False

    if provider in ("ntfy", "all"):
        tags = ["chart_with_upwards_trend", "bell"]
        success = send_ntfy_alert(title, message, click_url=click_url, tags=tags)
        if success:
            print(f"✅ iOS Alert via ntfy erfolgreich versendet! ({len(changes)} Änderungen gemeldet)")

    if provider in ("telegram", "all"):
        user_targets = {}
        if TELEGRAM_CONFIG_FILE.exists():
            try:
                with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
                    tconf = json.load(f)
                    for cid in tconf.get("admin_chat_ids", []):
                        user_targets[str(cid)] = "admin"
                    for uname, udata in tconf.get("authorized_users", {}).items():
                        if isinstance(udata, dict) and udata.get("chat_id"):
                            user_targets[str(udata.get("chat_id"))] = udata.get("name") or uname
            except Exception:
                pass

        # User Positions laden (für Filter 'nur eigene Trades')
        active_user_symbols = {}
        if POSITIONS_FILE.exists():
            try:
                with open(POSITIONS_FILE, "r", encoding="utf-8") as f:
                    pos_data = json.load(f).get("positions", [])
                    for p in pos_data:
                        uid = str(p.get("user_id", ""))
                        if uid:
                            active_user_symbols.setdefault(uid, set()).add(p.get("symbol", ""))
            except Exception:
                pass

        # Alle gespeicherten Nutzerpräferenzen laden
        user_prefs_all = {}
        if USER_PREFS_FILE.exists():
            try:
                with open(USER_PREFS_FILE, "r", encoding="utf-8") as f:
                    user_prefs_all = json.load(f)
            except Exception:
                pass

        # TradingView Watchlists Map laden
        live_wl_map = load_live_watchlists_map()

        tg_sent_count = 0
        if not user_targets:
            res = format_telegram_change_notification(changes, click_url) if changes else (f"<b>{title}</b>\n\n{message}", None)
            tg_msg, tg_kb = res if isinstance(res, tuple) else (res, None)
            if send_telegram_alert(tg_msg, parse_mode="HTML", reply_markup=tg_kb):
                tg_sent_count += 1
        else:
            for uid, uname in user_targets.items():
                u_pref = user_prefs_all.get(uid, {
                    "enabled": True,
                    "categories": ["cat_crypto", "cat_ustech", "cat_dax", "cat_commodities"],
                    "watchlists": ["Aktien", "Crypto", "Commodities", "Rohstoffe", "Devisen", "Eigene Trades"],
                    "min_score": 85,
                    "only_my_trades": False
                })

                if not u_pref.get("enabled", True):
                    continue

                u_cats = set(u_pref.get("categories", ["cat_crypto", "cat_ustech", "cat_dax", "cat_commodities"]))
                u_min_score = u_pref.get("min_score", 85)
                u_only_my_trades = u_pref.get("only_my_trades", False)
                u_wls = u_pref.get("watchlists")

                if u_wls is not None:
                    allowed_wl_symbols = set()
                    for wl_name in u_wls:
                        allowed_wl_symbols.update(live_wl_map.get(wl_name, set()))
                else:
                    allowed_wl_symbols = None

                # Filter changes für diesen spezifischen Nutzer
                filtered_changes = []
                for c in changes:
                    sym = c.get("symbol", "")
                    if c.get("new_score", 0) < u_min_score:
                        continue
                    cat_k = map_symbol_to_category_key(sym)
                    if cat_k not in u_cats:
                        continue
                    if allowed_wl_symbols is not None and sym not in allowed_wl_symbols:
                        continue
                    if u_only_my_trades:
                        user_syms = active_user_symbols.get(uid, set())
                        if sym not in user_syms:
                            continue
                    filtered_changes.append(c)

                if filtered_changes:
                    res = format_telegram_change_notification(filtered_changes, click_url)
                    u_msg, u_kb = res if isinstance(res, tuple) else (res, None)
                    if send_telegram_alert(u_msg, parse_mode="HTML", target_chat_ids=[uid], reply_markup=u_kb):
                        tg_sent_count += 1
                        print(f"✅ Personalisierter Telegram Alert an @{uname} ({len(filtered_changes)} Treffer) gesendet.")
                elif force_send:
                    # Bei manuellem Testlauf trotzdem Bescheid geben
                    fallback_msg = f"<b>{title}</b>\n\n{message}"
                    send_telegram_alert(fallback_msg, parse_mode="HTML", target_chat_ids=[uid])
                    tg_sent_count += 1

        if tg_sent_count > 0:
            print(f"✅ Telegram Alerts erfolgreich an {tg_sent_count} Empfänger zugestellt!")
            success = True

    # In Web-Historie protokollieren
    event_entry = {
        "id": f"evt_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "timestamp_display": datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC"),
        "title": title,
        "type": "SIGNAL_UPDATE",
        "change_count": len(changes),
        "changes": changes,
        "notification_sent": success,
        "provider": provider,
        "raw_message": message
    }
    record_history_event(event_entry)

    return success


def get_ki_portfolio_recipients():
    """
    Ermittelt alle Telegram chat_ids, die Benachrichtigungen für das KI-Portfolio aktiviert haben.
    Admin (deine ID): Default True (AN).
    Trader: Default False (AUS) - Opt-In.
    """
    recipients = []
    if not TELEGRAM_CONFIG_FILE.exists():
        return recipients

    try:
        with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
            tconf = json.load(f)
    except Exception:
        return recipients

    admin_chat_ids = set(str(c) for c in tconf.get("admin_chat_ids", []))
    auth_users = tconf.get("authorized_users", {})

    prefs_file = BASE_DIR / "knowledge_base" / "user_alert_preferences.json"
    prefs = {}
    if prefs_file.exists():
        try:
            with open(prefs_file, "r", encoding="utf-8") as f:
                prefs = json.load(f)
        except Exception:
            prefs = {}

    for uname, udata in auth_users.items():
        if not isinstance(udata, dict) or not udata.get("chat_id"):
            continue
        cid = str(udata.get("chat_id"))
        is_admin = cid in admin_chat_ids or udata.get("role") == "admin"

        user_pref = prefs.get(cid, {})
        if "notify_ki_portfolio" in user_pref:
            if user_pref["notify_ki_portfolio"]:
                recipients.append(cid)
        else:
            # Standard: Admin -> AN, Trader -> AUS
            if is_admin:
                recipients.append(cid)

    for acid in admin_chat_ids:
        if acid not in recipients:
            user_pref = prefs.get(acid, {})
            if user_pref.get("notify_ki_portfolio", True):
                recipients.append(acid)

    return list(set(recipients))


def send_ki_portfolio_alert(event_type: str, trade: dict, detail: str = ""):
    """
    Versendet formatierte Telegram-Push-Benachrichtigungen für Ereignisse im KI-Portfolio.
    Prüft pro Nutzer dessen Präferenz `notify_ki_portfolio`.
    """
    recipients = get_ki_portfolio_recipients()
    if not recipients:
        return False

    sym = trade.get("symbol", "")
    name = trade.get("name", sym)
    direction = trade.get("direction", "LONG")
    lev = trade.get("leverage", 1)
    entry_p = trade.get("entry_price", 0.0)
    curr_p = trade.get("current_price", entry_p)
    sl = trade.get("stop_loss", 0.0)
    tp1 = trade.get("take_profit_1", 0.0)
    tp2 = trade.get("take_profit_2", 0.0)
    crv = trade.get("crv", 2.5)
    score = trade.get("score", 0)
    horizon_lbl = trade.get("horizon_label", "🎯 Core Swing")
    setup = trade.get("setup_name", "Quantitative Confluence")
    risk_pct = trade.get("risk_pct", 0.5)
    risk_cash = trade.get("risk_cash", 50.0)
    cap = trade.get("allocated_capital", 1000.0)

    badges = trade.get("evaluator_badges", [])
    if not badges and trade.get("evaluator_badge"):
        badges = [trade.get("evaluator_badge")]
    badges_str = " · ".join([f"<code>{b}</code>" for b in badges]) if badges else "<code>📐 Antigravity: PASS</code>"

    msg = ""

    if event_type == "TRADE_OPENED":
        dir_icon = "🟢" if direction == "LONG" else "🔴"
        msg = (
            f"🤖 <b>KI-PORTFOLIO: NEUER TRADE ERÖFFNET</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{dir_icon} <b>{name} ({sym})</b> · <code>{direction}</code>\n"
            f"• <b>Hebel:</b> <b>{lev}x</b> | <b>Horizont:</b> {horizon_lbl}\n"
            f"• <b>Einstiegskurs:</b> <code>{entry_p:,.2f}</code>\n"
            f"• <b>Stop-Loss:</b> <code>{sl:,.2f}</code>\n"
            f"• <b>Take-Profit 1:</b> <code>{tp1:,.2f}</code> (Teilgewinn 50%)\n"
            f"• <b>Take-Profit 2:</b> <code>{tp2:,.2f}</code> (CRV {crv}:1)\n"
            f"• <b>Setup:</b> <i>{setup}</i> (Score: <b>{score}%</b>)\n"
            f"• <b>Risiko:</b> <code>{risk_pct}%</code> (~${risk_cash:.2f}) | <b>Kapital:</b> ${cap:,.2f}\n\n"
            f"🏛️ <b>Triade-Konsens &amp; Prüfsiegel:</b>\n"
            f"{badges_str}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>Automatisch überwacht im KI-Portfolio</i>"
        )

    elif event_type == "TRADE_PARTIAL_CLOSE":
        part_raw = trade.get("partial_tp_realized_raw_pct", 0.0)
        part_lev = round(part_raw * lev, 2)
        msg = (
            f"🎯 <b>KI-PORTFOLIO: TP1 ERREICHT (TEILGEWINN)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 <b>{name} ({sym})</b> · <code>{direction}</code>\n"
            f"• <b>Ausführungskurs:</b> <code>{tp1:,.2f}</code>\n"
            f"• <b>Gesicherter Teilgewinn (50%):</b> <b>+{part_raw:.2f}%</b> (gehebelt <b>+{part_lev:.2f}%</b>)\n"
            f"• <b>Schutz-Aktion:</b> 🛡️ <b>Stop-Loss auf Break-Even ({entry_p:,.2f}) nachgezogen</b>\n"
            f"• <b>Restposition:</b> Läuft risikofrei bis TP2 ({tp2:,.2f}) mit Trailing-SL.\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>Kapitalschutz aktiv · Keine Verlustgefahr mehr</i>"
        )

    elif event_type == "TRADE_EXPANDED":
        tranches = trade.get("tranches", 2)
        msg = (
            f"📈 <b>KI-PORTFOLIO: POSITION AUFGESTOCKT</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🚀 <b>{name} ({sym})</b> · <code>{direction}</code>\n"
            f"• <b>Status:</b> <b>Tranche {tranches}/3 hinzugefügt</b>\n"
            f"• <b>Ausführungskurs:</b> <code>{curr_p:,.2f}</code> (Score: <b>{score}%</b>)\n"
            f"• <b>Neuer Mischkurs:</b> <code>{entry_p:,.2f}</code>\n"
            f"• <b>Neuer Stop-Loss:</b> <code>{sl:,.2f}</code> (Gewinnschutz angehoben)\n"
            f"• <b>Gesamtkapital:</b> ${cap:,.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>Pyramiding aktiv bei Signalverstärkung</i>"
        )

    elif event_type == "TRADE_TRAILING_UPDATE":
        msg = (
            f"🛡️ <b>KI-PORTFOLIO: TRAILING-STOP NACHGEZOGEN</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💎 <b>{name} ({sym})</b> · <code>{direction}</code>\n"
            f"• <b>Neuer Stop-Loss:</b> <code>{sl:,.2f}</code>\n"
            f"• <b>Aktueller Kurs:</b> <code>{curr_p:,.2f}</code>\n"
            f"• <b>Info:</b> {detail}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>Gewinne dynamisch abgesichert</i>"
        )

    elif event_type == "TRADE_CLOSED":
        res = trade.get("result", "CLOSED")
        is_win = res == "WIN"
        is_be = res == "BREAKEVEN"
        icon = "✅" if is_win else ("⚖️" if is_be else "🛑")
        raw_pnl = trade.get("realized_pnl_pct", 0.0)
        lev_pnl = trade.get("realized_pnl_leveraged_pct", 0.0)
        cash_pnl = trade.get("realized_pnl_cash", 0.0)
        r_val = trade.get("realized_r", 0.0)
        days = trade.get("holding_days", 0.0)
        exit_r = trade.get("exit_reason", detail or "Ausstieg gemäß Strategie")
        exit_p = trade.get("exit_price", curr_p)
        learning = trade.get("post_mortem_learning") or (trade.get("ai_post_mortem", {}).get("summary_text", ""))

        learning_block = f"\n\n🧠 <b>AI Post-Mortem Learning:</b>\n<i>{learning}</i>" if learning else ""

        msg = (
            f"{icon} <b>KI-PORTFOLIO: TRADE GESCHLOSSEN</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>{name} ({sym})</b> · <code>{direction}</code>\n"
            f"• <b>Ergebnis:</b> <b>{res}</b> (<b>{r_val:+.2f}R</b>)\n"
            f"• <b>Realisierter PnL:</b> <b>{raw_pnl:+.2f}%</b> (gehebelt <b>{lev_pnl:+.2f}%</b>)\n"
            f"• <b>Cash PnL:</b> <b>${cash_pnl:+.2f} USD</b>\n"
            f"• <b>Einstieg ➔ Ausstieg:</b> <code>{entry_p:,.2f}</code> ➔ <code>{exit_p:,.2f}</code>\n"
            f"• <b>Haltedauer:</b> <b>{days:.1f} Tage</b>\n"
            f"• <b>Grund:</b> <i>{exit_r}</i>{learning_block}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>In Historie archiviert &amp; ins Trade-Gedächtnis übernommen</i>"
        )

    if msg:
        print(f"📢 [KI-Portfolio Alert] Sende {event_type} an {len(recipients)} Empfänger: {recipients}")
        send_telegram_alert(msg, parse_mode="HTML", target_chat_ids=recipients)
        return True
    return False


if __name__ == "__main__":
    print("Prüfe Benachrichtigungs-System & Historie...")
    if HISTORY_FILE.exists():
        h = load_history()
        print(f"Bestehende Historie-Einträge: {len(h)}")
    else:
        print("Noch keine Historie-Datei vorhanden.")

    if DB_FILE.exists():
        with open(DB_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
        print("Führe Test-Prüfung auf Änderungen durch...")
        send_scan_summary_notification(db)
