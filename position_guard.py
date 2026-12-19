#!/usr/bin/env python3
"""
TradingView Super-Analyst – High-Speed Position Guard (5-Minuten-Takt).
Überwacht alle aktiven Nutzer-Positionen ("Meine Positionen") auf 5m- und 15m-Ebene:
1. Ruft echte Live-Kerzen von Binance (Krypto 24/7) und Yahoo Finance (Aktien) ab.
2. Berechnet exakte PnL-, Hebel-, CRV- und SL/TP-Abstände in Echtzeit.
3. Führt Auto-Close bei Erreichen von Hard-SL oder TP durch.
4. Berechnet degencoder-Indikatoren (Order Blocks, Sweeps, Chaos-Bänder, VSA, Divergenzen).
5. Bewertet jede Position mit Google Gemini 3.8 Flash High (inklusive Math-Fallback).
6. Sendet gezielte Push-Benachrichtigungen per Telegram bei Risiken oder Gewinnmitnahmen.
7. Hält user_positions.json und market_analysis_db.json stets auf dem neuesten Stand.
"""

import sys
import json
import time
import logging
from pathlib import Path
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Set

from db_store import (
    CorruptStateError,
    atomic_write_json,
    file_lock,
    load_json_strict,
    merge_evaluated_positions,
    position_key,
    try_file_lock,
    update_json,
)

BASE_DIR = Path(__file__).resolve().parent
POSITIONS_FILE = BASE_DIR / "knowledge_base" / "user_positions.json"
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("position_guard")


def _extract_positions(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, dict):
        positions = data.get("positions", [])
        return positions if isinstance(positions, list) else []
    if isinstance(data, list):
        return data
    return []


def load_user_positions() -> List[Dict[str, Any]]:
    if not POSITIONS_FILE.exists():
        return []
    with file_lock(POSITIONS_FILE):
        data = load_json_strict(POSITIONS_FILE, lambda: {"positions": []}, expected_type=None)
    return _extract_positions(data)


def save_user_positions(positions: List[Dict[str, Any]]) -> None:
    try:
        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "positions": positions
        }
        with file_lock(POSITIONS_FILE):
            atomic_write_json(POSITIONS_FILE, payload, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error(f"Fehler beim Speichern von user_positions.json: {e}")


def merge_user_positions(
    evaluated_positions: List[Dict[str, Any]],
    initial_updated_map: Dict[str, Any],
    closed_keys: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Merged Guard-Bewertungen lock-geschuetzt gegen konkurrierende Telegram-Mutationen."""
    merged_holder: List[Dict[str, Any]] = []

    def _mutate(data: Any) -> Dict[str, Any]:
        base = dict(data) if isinstance(data, dict) else {}
        fresh_positions = _extract_positions(data)
        merged = merge_evaluated_positions(
            fresh_positions,
            evaluated_positions,
            initial_updated_map=initial_updated_map,
            closed_keys=closed_keys,
        )
        merged_holder.clear()
        merged_holder.extend(merged)
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["positions"] = merged
        return base

    update_json(
        POSITIONS_FILE,
        _mutate,
        default_factory=lambda: {"positions": []},
        expected_type=None,
    )
    return merged_holder


def update_db_user_positions(positions: List[Dict[str, Any]]) -> None:
    """Synchronisiert die bewerteten Nutzer-Positionen gelockt und atomar in market_analysis_db.json."""
    if not DB_FILE.exists():
        return
    try:
        def _apply(db: Dict[str, Any]) -> None:
            db["user_positions"] = positions
            db["last_user_positions_guard_time"] = datetime.now(timezone.utc).isoformat()

        update_json(DB_FILE, _apply, default_factory=dict, expected_type=dict)
    except Exception as e:
        logger.warning(f"Konnte market_analysis_db.json nicht synchronisieren: {e}")


def evaluate_position_with_gemini_ai(pos: Dict[str, Any], tech_5m: Dict[str, Any], tech_15m: Dict[str, Any], fallback_rec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fragt Google Gemini nach einer blitzschnellen, präzisen Einschätzung der Position.
    Nutzt ultra-schnelle Flash-Lite Modelle (0.8s) mit nahtlosem Math-Fallback.
    """
    sym = pos.get("symbol", "")
    direction = pos.get("direction", "LONG").upper()
    entry = float(pos.get("entry_price", 0.0))
    curr = float(pos.get("current_price", entry))
    lev = float(pos.get("leverage", 1.0))
    raw_pnl = float(pos.get("pnl_pct", 0.0))
    lev_pnl = float(pos.get("pnl_leveraged_pct", 0.0))
    sl = pos.get("stop_loss")
    tp = pos.get("take_profit")
    tp1 = pos.get("take_profit_1")
    tp2 = pos.get("take_profit_2") or tp
    rem_pct = float(pos.get("remaining_size_pct", 100.0))
    tp1_hit = pos.get("tp1_hit", False)

    if tp1 and tp2:
        tp_str = f"TP1: {tp1:,.2f} $ (50%), TP2: {tp2:,.2f} $"
    elif tp:
        tp_str = f"{tp:,.2f} $"
    else:
        tp_str = "Keiner gesetzt"
    if tp1_hit:
        tp_str += " [TP1 bereits erfolgreich realisiert!]"

    rsi_5m = tech_5m.get("rsi", 50.0) if tech_5m else 50.0
    rsi_15m = tech_15m.get("rsi", 50.0) if tech_15m else 50.0
    divs_5m = tech_5m.get("divergences", []) if tech_5m else []
    divs_15m = tech_15m.get("divergences", []) if tech_15m else []
    trend_5m = tech_5m.get("trend", "NEUTRAL") if tech_5m else "NEUTRAL"
    trend_15m = tech_15m.get("trend", "NEUTRAL") if tech_15m else "NEUTRAL"

    prompt = f"""Du bist der TradingView Super-Analyst Position Guard. Analysiere diesen aktiven Trade eines Traders auf Basis frischer 5m- und 15m-Kerzendaten:

Symbol: {sym}
Richtung: {direction}
Einstieg: {entry:,.2f} $ | Aktuell: {curr:,.2f} $ | Hebel: {lev:g}x
Restposition: {rem_pct:g}%
Aktueller PnL: {lev_pnl:+.2f}% (Basis: {raw_pnl:+.2f}%)
Stop-Loss: {sl if sl else 'Keiner gesetzt'} | Take-Profit: {tp_str}

Technische Daten:
- 5m-Chart: Trend {trend_5m}, RSI {rsi_5m:.1f}, Divergenzen: {', '.join(divs_5m) if divs_5m else 'Keine'}
- 15m-Chart: Trend {trend_15m}, RSI {rsi_15m:.1f}, Divergenzen: {', '.join(divs_15m) if divs_15m else 'Keine'}

Aufgabe:
Bewerte die Situation objektiv.
Gib die Antwort AUSSCHLIESSLICH als gültiges JSON-Objekt ohne Markdown-Codeblöcke zurück:
{{
  "status": "HEALTHY" | "WARNING" | "CRITICAL" | "TAKE_PROFIT" | "NEUTRAL",
  "badge_color": "emerald" | "amber" | "rose" | "indigo" | "slate",
  "action": "POSITION ENTSPANNT HALTEN" | "STOP NACHZIEHEN" | "TEILGEWINNE REALISIEREN" | "STOP-LOSS IN GEFAHR" | "BEOBACHTEN",
  "title": "Prägnanter Titel mit Emoji (max 45 Zeichen)",
  "message": "Konkrete Begründung und Handlungsempfehlung in 1-2 klaren Sätzen auf Deutsch.",
  "suggested_sl": null oder Zahl für empfohlenen Trailing-Stop
}}
"""
    try:
        from gemini_evaluator import call_gemini_via_pro_cli, load_config as load_gemini_config
        gconf = load_gemini_config()
        pg_model = gconf.get("primary_model", "gemini-helium")
        pg_effort = gconf.get("primary_effort", "high")
        pg_timeout = max(45, min(int(gconf.get("timeout_seconds", 90)), 90))
        parsed, err = call_gemini_via_pro_cli(prompt, model=pg_model, effort=pg_effort, timeout=pg_timeout)
        if not (isinstance(parsed, dict) and "action" in parsed and "message" in parsed):
            fb_model = gconf.get("fallback_model", "gemini-helium")
            fb_effort = gconf.get("fallback_effort", "medium")
            fb_timeout = max(35, min(int(gconf.get("fallback_timeout_seconds", 45)), 60))
            parsed, err = call_gemini_via_pro_cli(prompt, model=fb_model, effort=fb_effort, timeout=fb_timeout)
            pg_model, pg_effort = fb_model, fb_effort
        if isinstance(parsed, dict) and "action" in parsed and "message" in parsed:
            parsed["source"] = f"{pg_model} ({pg_effort} · AI Pro)"
            try:
                from gemini_quota_tracker import record_pro_cli_request
                record_pro_cli_request(model=pg_model, effort=pg_effort, source="position_guard")
            except Exception:
                pass
            return parsed
    except Exception as e:
        logger.debug(f"Gemini Position Guard Anfrage übersprungen ({e}), nutze mathematische Fallback-Regel.")

    # Fallback auf bewährtes Regelwerk
    fallback_rec["source"] = "Quantitative Confluence Rules"
    return fallback_rec


def run_position_guard_cycle() -> int:
    """Führt einen kompletten 5-Minuten-Überwachungszyklus für alle Nutzerpositionen aus."""
    with try_file_lock(BASE_DIR / ".position_guard.lock") as got_guard_lock:
        if not got_guard_lock:
            logger.info("⏭️ Position Guard läuft bereits parallel – überspringe doppelten Start.")
            return 0
        return _run_position_guard_cycle_locked()


def _run_position_guard_cycle_locked() -> int:
    t0 = time.time()
    try:
        positions = load_user_positions()
    except CorruptStateError as ce:
        logger.critical(f"❌ Abbruch im Position Guard wegen korrupter Positionsdatei (kein Überschreiben): {ce}")
        return 0
    if not positions:
        logger.info("ℹ️ Keine aktiven Nutzer-Positionen vorhanden. Position Guard beendet.")
        return 0

    logger.info(f"🛡️ Starte High-Speed Position Guard für {len(positions)} aktive Positionen...")

    from fetch_real_ohlcv_cache import fetch_bars_direct
    from degencoder_engine import analyze_degencoder_full
    from portfolio_engine import generate_actionable_recommendation

    initial_updated_map: Dict[str, Any] = {
        position_key(p): p.get("updated_at")
        for p in positions
    }
    closed_keys: Set[str] = set()
    evaluated_positions = []
    now_iso = datetime.now(timezone.utc).isoformat()
    now_str = datetime.now(timezone.utc).strftime("%d.%m. %H:%M UTC")

    for pos in positions:
        sym = pos.get("symbol", "")
        direction = pos.get("direction", "LONG").upper()
        entry_p = float(pos.get("entry_price", 0.0))
        lev = float(pos.get("leverage", 1.0))
        sl_val = pos.get("stop_loss")
        tp_val = pos.get("take_profit")
        tp1_val = pos.get("take_profit_1")
        tp2_val = pos.get("take_profit_2") or tp_val
        tp1_hit = pos.get("tp1_hit", False)

        try:
            sl_val = float(sl_val) if sl_val is not None and str(sl_val).strip() != "" else None
        except (ValueError, TypeError):
            sl_val = None

        try:
            tp_val = float(tp_val) if tp_val is not None and str(tp_val).strip() != "" else None
        except (ValueError, TypeError):
            tp_val = None

        try:
            tp1_val = float(tp1_val) if tp1_val is not None and str(tp1_val).strip() != "" else None
        except (ValueError, TypeError):
            tp1_val = None

        try:
            tp2_val = float(tp2_val) if tp2_val is not None and str(tp2_val).strip() != "" else None
        except (ValueError, TypeError):
            tp2_val = None

        # 1. Frische 5m- und 15m-Kerzen laden
        bars_5m = fetch_bars_direct(sym, interval="5m", count=80)
        bars_15m = fetch_bars_direct(sym, interval="15m", count=60)

        curr_p = float(pos.get("current_price") or entry_p)
        if curr_p <= 0:
            curr_p = entry_p
        price_valid = False
        if bars_5m and len(bars_5m) > 0 and float(bars_5m[-1].get("c") or 0) > 0:
            curr_p = float(bars_5m[-1]["c"])
            price_valid = True
        elif bars_15m and len(bars_15m) > 0 and float(bars_15m[-1].get("c") or 0) > 0:
            curr_p = float(bars_15m[-1]["c"])
            price_valid = True

        # 2. PnL berechnen
        if direction == "LONG":
            raw_pnl = ((curr_p - entry_p) / entry_p) * 100.0 if entry_p > 0 else 0.0
        else:
            raw_pnl = ((entry_p - curr_p) / entry_p) * 100.0 if entry_p > 0 else 0.0

        lev_pnl = raw_pnl * lev

        # 3. Auto-Trigger Prüfung: Stop-Loss oder TP1 (Teilgewinn) oder TP2/TP (Vollabschluss) – nur bei verifiziertem Kurs!
        is_sl_triggered = False
        is_tp2_triggered = False

        if price_valid and sl_val is not None and curr_p > 0:
            if direction == "LONG" and curr_p <= sl_val:
                is_sl_triggered = True
            elif direction == "SHORT" and curr_p >= sl_val:
                is_sl_triggered = True

        # TP1 (50% Teilgewinn) automatisch buchen
        if price_valid and not is_sl_triggered and tp1_val is not None and not tp1_hit and curr_p > 0:
            is_tp1_triggered = (curr_p >= tp1_val) if direction == "LONG" else (curr_p <= tp1_val)
            if is_tp1_triggered:
                try:
                    from manage_positions import partial_close_position
                    cmp_sym = ">=" if direction == "LONG" else "<="
                    reason_disp = f"🎯 TP1 erreicht ({curr_p:,.2f} {cmp_sym} {tp1_val:,.2f} $)"
                    logger.info(f"⚡ [AUTO-TP1] {sym} ({direction}): {reason_disp} – buche 50% Teilgewinn...")
                    partial_rec, updated_p, is_full = partial_close_position(
                        pos.get("id") or sym,
                        portion_pct=50.0,
                        exit_price=curr_p,
                        exit_reason="TP1_TRIGGERED",
                        exit_reason_display=reason_disp,
                        user_id=pos.get("user_id"),
                        sync_db=False,
                        git_push=False,
                        notify=True,
                        require_tp1_unhit=True,
                        expected_updated_at=initial_updated_map.get(position_key(pos)),
                    )
                    if is_full:
                        closed_keys.add(position_key(pos))
                        logger.info(f"⚡ [AUTO-TP1] {sym} ({direction}) durch finalen Teilverkauf voll geschlossen.")
                        continue
                    if updated_p:
                        updated_p["tp1_hit"] = True
                        initial_updated_map[position_key(pos)] = updated_p.get("updated_at")
                        pos = updated_p
                        tp1_hit = True
                except Exception as tp1_err:
                    logger.error(f"Fehler bei Auto-TP1 für {sym}: {tp1_err}")

        # TP2 oder vollständiger Take-Profit
        check_tp_final = tp2_val or tp_val
        if price_valid and check_tp_final is not None and curr_p > 0:
            if direction == "LONG" and curr_p >= check_tp_final:
                is_tp2_triggered = True
            elif direction == "SHORT" and curr_p <= check_tp_final:
                is_tp2_triggered = True

        if is_sl_triggered or is_tp2_triggered:
            exit_reason = "STOP_LOSS_TRIGGERED" if is_sl_triggered else "TAKE_PROFIT_TRIGGERED"
            exit_p = curr_p
            if is_sl_triggered:
                cmp_sym = "<=" if direction == "LONG" else ">="
                reason_disp = f"🛑 Stop-Loss ausgelöst ({curr_p:,.2f} {cmp_sym} {sl_val:,.2f} $)"
            else:
                cmp_sym = ">=" if direction == "LONG" else "<="
                reason_disp = f"🎯 Take-Profit erreicht ({curr_p:,.2f} {cmp_sym} {check_tp_final:,.2f} $)"

            try:
                from manage_positions import try_auto_close_position
                from notifications import send_user_position_closed_notification

                pos_to_close = dict(pos)
                pos_to_close["current_price"] = curr_p
                pos_to_close["pnl_pct"] = round(raw_pnl, 2)
                pos_to_close["pnl_leveraged_pct"] = round(lev_pnl, 2)

                closed_rec = try_auto_close_position(
                    pos_to_close,
                    expected_updated_at=initial_updated_map.get(position_key(pos)),
                    exit_price=exit_p,
                    exit_reason=exit_reason,
                    exit_reason_display=reason_disp
                )
                if closed_rec is not None:
                    closed_keys.add(position_key(pos))
                    send_user_position_closed_notification(closed_rec)
                    logger.info(f"⚡ [AUTO-CLOSE] {sym} ({direction}) automatisch geschlossen: {reason_disp} | Realisierter PnL: {closed_rec.get('realized_pnl_leveraged_pct'):+.2f}%")
                    continue
                logger.info(f"ℹ️ [AUTO-CLOSE UEBERSPRUNGEN] {sym}: Position wurde waehrend Bewertung per Telegram geaendert/geschlossen.")
            except Exception as ace:
                logger.error(f"Fehler bei Auto-Close für {sym}: {ace}")

            evaluated_positions.append(dict(pos))
            continue

        # 4. Abstände & CRV berechnen
        sl_dist_pct = None
        if sl_val is not None and curr_p > 0:
            if direction == "LONG":
                sl_dist_pct = round(((curr_p - sl_val) / curr_p) * 100.0, 2)
            else:
                sl_dist_pct = round(((sl_val - curr_p) / curr_p) * 100.0, 2)

        tp_dist_pct = None
        if check_tp_final is not None and curr_p > 0:
            if direction == "LONG":
                tp_dist_pct = round(((check_tp_final - curr_p) / curr_p) * 100.0, 2)
            else:
                tp_dist_pct = round(((curr_p - check_tp_final) / curr_p) * 100.0, 2)

        crv = None
        if sl_val is not None and check_tp_final is not None:
            risk = abs(entry_p - sl_val)
            reward = abs(check_tp_final - entry_p)
            if risk > 0:
                crv = round(reward / risk, 2)

        pos_eval = dict(pos)
        if price_valid:
            pos_eval["current_price"] = curr_p
            pos_eval["pnl_pct"] = round(raw_pnl, 2)
            pos_eval["pnl_leveraged_pct"] = round(lev_pnl, 2)
            pos_eval["sl_distance_pct"] = sl_dist_pct
            pos_eval["tp_distance_pct"] = tp_dist_pct
            pos_eval["last_price_update"] = now_iso
            pos_eval["last_price_update_str"] = now_str
        else:
            pos_eval.setdefault("current_price", curr_p)
            pos_eval.setdefault("pnl_pct", round(raw_pnl, 2))
            pos_eval.setdefault("pnl_leveraged_pct", round(lev_pnl, 2))
            pos_eval.setdefault("sl_distance_pct", sl_dist_pct)
            pos_eval.setdefault("tp_distance_pct", tp_dist_pct)
        pos_eval["stop_loss"] = sl_val
        pos_eval["take_profit"] = check_tp_final
        pos_eval["take_profit_1"] = tp1_val
        pos_eval["take_profit_2"] = tp2_val
        pos_eval["remaining_size_pct"] = pos.get("remaining_size_pct", 100.0)
        pos_eval["tp1_hit"] = tp1_hit
        pos_eval["crv"] = crv
        pos_eval["updated_at"] = now_iso

        # 5. Technische Analyse auf 5m und 15m
        tech_5m = analyze_degencoder_full(bars_5m, timeframe="5m") if bars_5m else {}
        tech_15m = analyze_degencoder_full(bars_15m, timeframe="15m") if bars_15m else {}

        # 6. Fallback-Regelwerk vorberechnen
        asset_mock = {
            "symbol": sym,
            "signal": "LONG" if direction == "LONG" else "SHORT",
            "timeframes": {"4h": tech_15m, "1D": tech_15m}
        }
        math_rec = generate_actionable_recommendation(pos_eval, asset_mock, curr_p, raw_pnl, lev_pnl)

        # 7. KI-Bewertung mit Gemini 3.8 Flash High
        ai_rec = evaluate_position_with_gemini_ai(pos_eval, tech_5m, tech_15m, math_rec)
        pos_eval["recommendation"] = ai_rec

        evaluated_positions.append(pos_eval)
        logger.info(f"  • {sym} ({direction} {lev:g}x): Kurs={curr_p:,.2f} $ | PnL={lev_pnl:+.2f}% ({raw_pnl:+.2f}% Basis) | Status=[{ai_rec.get('action')}]")

    # Speichern (ID-basiert mergen, damit waehrend des Laufs per Telegram angelegte/geaenderte Positionen erhalten bleiben)
    merged_positions = merge_user_positions(
        evaluated_positions,
        initial_updated_map=initial_updated_map,
        closed_keys=closed_keys,
    )
    update_db_user_positions(merged_positions)

    # 8. Push-Warnungen bei kritischen Statuswechseln auslösen
    try:
        from notifications import check_and_notify_user_positions
        check_and_notify_user_positions(merged_positions)
    except Exception as ne:
        logger.warning(f"Benachrichtigungs-Check übersprungen: {ne}")

    elapsed = time.time() - t0
    logger.info(f"✅ Position Guard erfolgreich abgeschlossen ({len(merged_positions)} Trades aktiv überwacht in {elapsed:.2f}s).")
    return len(merged_positions)


if __name__ == "__main__":
    run_position_guard_cycle()
