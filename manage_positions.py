#!/usr/bin/env python3
"""
TradingView Super-Analyst – User Positions Manager & Micro-API.
Ermöglicht das bequeme Eintragen, Anzeigen und Löschen von eigenen Nutzer-Positionen
entweder über das Terminal (CLI) oder über einen sicheren lokalen REST-Endpunkt.
"""

import sys
import json
import argparse
import subprocess
from pathlib import Path
from datetime import datetime, timezone

from db_store import (
    atomic_write_json,
    file_lock,
    load_json_strict,
    try_file_lock,
    update_json,
)

BASE_DIR = Path(__file__).resolve().parent
POSITIONS_FILE = BASE_DIR / "knowledge_base" / "user_positions.json"
USER_HISTORY_FILE = BASE_DIR / "knowledge_base" / "user_positions_history.json"
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"


def _extract_history_list(data):
    if isinstance(data, dict):
        closed = data.get("closed_positions", [])
        return closed if isinstance(closed, list) else []
    if isinstance(data, list):
        return data
    return []


def sync_dashboard_state(git_push=True):
    """Aktualisiert Berechnungen, baut das Dashboard neu und pusht optional zu GitHub."""
    try:
        from portfolio_engine import evaluate_user_positions
        if DB_FILE.exists():
            with file_lock(DB_FILE):
                db_snapshot = load_json_strict(DB_FILE, dict, expected_type=dict)
            evaluated = evaluate_user_positions(db_snapshot.get("assets", []))
            evaluated_positions = evaluated.get("positions", [])
            history_list = load_history()

            def _apply_user_sync(cur_db):
                cur_db["user_positions"] = evaluated_positions
                cur_db["user_positions_history"] = history_list

            update_json(DB_FILE, _apply_user_sync, default_factory=dict, expected_type=dict)

        # HTML neu bauen
        subprocess.run([sys.executable, str(BASE_DIR / "build_dashboard.py")], cwd=str(BASE_DIR), check=True)

        # Cloud Sync falls gewünscht (mit eigenem kurzem Try-Lock auf .update_dashboard.lock)
        if git_push:
            with try_file_lock(BASE_DIR / ".update_dashboard.lock") as got_lock:
                if got_lock:
                    from cloudflare_r2_sync import sync_trading_to_r2
                    sync_trading_to_r2()
                else:
                    print("ℹ️ Dashboard R2-Sync übersprungen (.update_dashboard.lock belegt).")
    except Exception as e:
        print(f"Sync Dashboard Fehler: {e}")


def load_history(user_id=None, strict_user_filter=False):
    """Lädt die Liste aller bisher geschlossenen Nutzer-Trades aus user_positions_history.json."""
    if not USER_HISTORY_FILE.exists():
        return []
    with file_lock(USER_HISTORY_FILE):
        data = load_json_strict(USER_HISTORY_FILE, lambda: {"closed_positions": []}, expected_type=None)
    closed = _extract_history_list(data)
    if user_id:
        uid_str = str(user_id).strip()
        if strict_user_filter:
            return [p for p in closed if isinstance(p, dict) and str(p.get("user_id", "")).strip() == uid_str]
        return [p for p in closed if str(p.get("user_id", "")) == uid_str or not p.get("user_id")]
    return closed


def save_history(closed_positions):
    """Speichert geschlossene Positionen gelockt und atomar in user_positions_history.json."""
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "closed_positions": closed_positions
    }
    with file_lock(USER_HISTORY_FILE):
        atomic_write_json(USER_HISTORY_FILE, payload, indent=2, ensure_ascii=False)


def format_duration(start_iso, end_iso=None):
    """Berechnet und formatiert die Haltedauer als lesbaren String."""
    if not start_iso:
        return "Unbekannt"
    try:
        if isinstance(start_iso, str):
            dt_start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        else:
            dt_start = start_iso
        if end_iso:
            if isinstance(end_iso, str):
                dt_end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
            else:
                dt_end = end_iso
        else:
            dt_end = datetime.now(timezone.utc)
        
        diff = dt_end - dt_start
        total_seconds = max(0, int(diff.total_seconds()))
        days = total_seconds // 86400
        hours = (total_seconds % 86400) // 3600
        minutes = (total_seconds % 3600) // 60
        
        if days > 0:
            return f"{days}T {hours}Std." if hours > 0 else f"{days}T"
        elif hours > 0:
            return f"{hours}Std. {minutes}Min."
        else:
            return f"{max(1, minutes)}Min."
    except Exception:
        return "-"


def _extract_positions_list(data):
    if isinstance(data, dict):
        positions = data.get("positions", [])
        return positions if isinstance(positions, list) else []
    if isinstance(data, list):
        return data
    return []


def load_positions():
    if not POSITIONS_FILE.exists():
        return []
    with file_lock(POSITIONS_FILE):
        data = load_json_strict(POSITIONS_FILE, lambda: {"positions": []}, expected_type=None)
    return _extract_positions_list(data)


def save_positions(positions):
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "positions": positions
    }
    with file_lock(POSITIONS_FILE):
        atomic_write_json(POSITIONS_FILE, payload, indent=2, ensure_ascii=False)


def add_position(symbol, direction, entry_price, leverage=1.0, note="", user_id="", user_name="", stop_loss=None, take_profit=None, take_profit_1=None, take_profit_2=None, sync_db=True, git_push=True):
    direction = direction.upper()
    if direction not in ("LONG", "SHORT"):
        print("Fehler: Art der Position muss 'LONG' oder 'SHORT' sein.")
        return False

    sl_val = None
    if stop_loss is not None and str(stop_loss).strip() != "":
        try:
            sl_val = float(stop_loss)
        except (ValueError, TypeError):
            sl_val = None

    tp_val = None
    if take_profit is not None and str(take_profit).strip() != "":
        try:
            tp_val = float(take_profit)
        except (ValueError, TypeError):
            tp_val = None

    tp1_val = None
    if take_profit_1 is not None and str(take_profit_1).strip() != "":
        try:
            tp1_val = float(take_profit_1)
        except (ValueError, TypeError):
            tp1_val = None

    tp2_val = None
    if take_profit_2 is not None and str(take_profit_2).strip() != "":
        try:
            tp2_val = float(take_profit_2)
        except (ValueError, TypeError):
            tp2_val = None

    # Falls TP2 gesetzt ist, aber kein Haupt-TP, wird TP2 als Haupt-TP verwendet
    if tp_val is None and tp2_val is not None:
        tp_val = tp2_val
    elif tp_val is None and tp1_val is not None:
        tp_val = tp1_val

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    pos_id = f"pos_{symbol.replace(':', '_')}_{int(now_dt.timestamp() * 1000)}"
    new_pos = {
        "id": pos_id,
        "symbol": symbol,
        "direction": direction,
        "entry_price": float(entry_price),
        "leverage": float(leverage),
        "stop_loss": sl_val,
        "take_profit": tp_val,
        "take_profit_1": tp1_val,
        "take_profit_2": tp2_val,
        "remaining_size_pct": 100.0,
        "partial_closes": [],
        "tp1_hit": False,
        "note": note,
        "user_id": str(user_id) if user_id else "",
        "user_name": str(user_name) if user_name else "",
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    state_holder = {"updated": False}

    def _apply_add(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        positions = list(_extract_positions_list(cur_data))
        updated = False
        for i, p in enumerate(positions):
            same_user = (str(p.get("user_id") or "") == str(user_id or ""))
            if p.get("symbol") == symbol and same_user:
                new_pos["id"] = p.get("id", pos_id)
                new_pos["created_at"] = p.get("created_at", new_pos["created_at"])
                new_pos["remaining_size_pct"] = p.get("remaining_size_pct", 100.0)
                new_pos["partial_closes"] = p.get("partial_closes", [])
                new_pos["tp1_hit"] = p.get("tp1_hit", False)
                positions[i] = new_pos
                updated = True
                break
        if not updated:
            positions.append(new_pos)
        state_holder["updated"] = updated
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["positions"] = positions
        return base

    update_json(POSITIONS_FILE, _apply_add, default_factory=lambda: {"positions": []}, expected_type=None)
    updated = state_holder["updated"]
    print(f"✅ Position erfolgreich {'aktualisiert' if updated else 'hinzugefügt'}:")
    sl_txt = f"{sl_val:,.2f}" if sl_val is not None else "Kein SL"
    tp_txt = f"{tp_val:,.2f}" if tp_val is not None else "Kein TP"
    tp1_txt = f" | TP1: {tp1_val:,.2f}" if tp1_val is not None else ""
    tp2_txt = f" | TP2: {tp2_val:,.2f}" if tp2_val is not None else ""
    print(f"   {symbol} | {direction} | Entry: {entry_price:,.2f} | Hebel: {leverage}x | SL: {sl_txt} | TP: {tp_txt}{tp1_txt}{tp2_txt} | User: {user_name or 'Default'}")

    # Ad-hoc Einzel-Scan & Chart-Generierung für dieses Asset sofort ausführen
    try:
        from single_asset_rescan import rescan_and_evaluate_asset
        rescan_and_evaluate_asset(symbol, user_pos=new_pos)
    except Exception as re:
        print(f"Hinweis: Ad-hoc Einzelscan fehlgeschlagen ({re})")

    if sync_db:
        sync_dashboard_state(git_push=git_push)

    return new_pos


def update_position(symbol_or_id, user_id=None, stop_loss=None, take_profit=None, take_profit_1=None, take_profit_2=None, entry_price=None, leverage=None, direction=None, note=None, clear_sl=False, clear_tp=False, clear_tp1=False, clear_tp2=False, remaining_size_pct=None, tp1_hit=None, sync_db=True, git_push=True):
    """Aktualisiert Stop-Loss, Take-Profit (TP1/TP2), Einstieg, Hebel, Richtung oder Notiz einer bestehenden Position."""
    holder = {"updated_pos": None}

    def _apply_update(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        positions = list(_extract_positions_list(cur_data))
        for i, p in enumerate(positions):
            match_id = (p.get("id") == symbol_or_id or p.get("symbol") == symbol_or_id)
            match_user = (str(p.get("user_id")) == str(user_id)) if (user_id and p.get("user_id")) else True
            if match_id and match_user:
                p = dict(p)
                if direction is not None:
                    d_up = str(direction).strip().upper()
                    if d_up in ("LONG", "SHORT"):
                        p["direction"] = d_up

                if clear_sl:
                    p["stop_loss"] = None
                elif stop_loss is not None and str(stop_loss).strip() != "":
                    p["stop_loss"] = float(stop_loss)

                if clear_tp:
                    p["take_profit"] = None
                elif take_profit is not None and str(take_profit).strip() != "":
                    p["take_profit"] = float(take_profit)

                if clear_tp1:
                    p["take_profit_1"] = None
                elif take_profit_1 is not None and str(take_profit_1).strip() != "":
                    p["take_profit_1"] = float(take_profit_1)

                if clear_tp2:
                    p["take_profit_2"] = None
                elif take_profit_2 is not None and str(take_profit_2).strip() != "":
                    p["take_profit_2"] = float(take_profit_2)

                if remaining_size_pct is not None:
                    p["remaining_size_pct"] = float(remaining_size_pct)

                if tp1_hit is not None:
                    p["tp1_hit"] = bool(tp1_hit)

                if entry_price is not None and str(entry_price).strip() != "":
                    p["entry_price"] = float(entry_price)
                if leverage is not None and str(leverage).strip() != "":
                    p["leverage"] = float(leverage)
                if note is not None:
                    p["note"] = str(note)

                p["updated_at"] = datetime.now(timezone.utc).isoformat()
                positions[i] = p
                holder["updated_pos"] = p
                break
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["positions"] = positions
        return base

    update_json(POSITIONS_FILE, _apply_update, default_factory=lambda: {"positions": []}, expected_type=None)
    updated_pos = holder["updated_pos"]

    if not updated_pos:
        print(f"⚠️ Keine Position mit Symbol oder ID '{symbol_or_id}' gefunden.")
        return None

    print(f"✅ Position '{symbol_or_id}' erfolgreich aktualisiert:")
    print(f"   Richtung: {updated_pos.get('direction')} | Entry: {updated_pos.get('entry_price')} | Hebel: {updated_pos.get('leverage')}x | SL: {updated_pos.get('stop_loss')} | TP: {updated_pos.get('take_profit')}")

    # Ad-hoc Einzelscan für dieses Asset anstoßen
    try:
        from single_asset_rescan import rescan_and_evaluate_asset
        rescan_and_evaluate_asset(updated_pos.get("symbol"), user_pos=updated_pos)
    except Exception:
        pass

    if sync_db:
        sync_dashboard_state(git_push=git_push)

    return updated_pos


def archive_closed_position(pos, exit_price=None, exit_reason="MANUAL_CLOSE", exit_reason_display=None):
    """Archiviert einen geschlossenen Nutzer-Trade in user_positions_history.json."""
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    
    direction = str(pos.get("direction", "LONG")).upper()
    entry_p = float(pos.get("entry_price", 0.0))
    lev = float(pos.get("leverage", 1.0))
    
    if exit_price is not None:
        try:
            exit_p = float(exit_price)
        except (ValueError, TypeError):
            exit_p = float(pos.get("current_price", entry_p))
    else:
        exit_p = float(pos.get("current_price", entry_p))
        
    if entry_p > 0:
        if direction == "LONG":
            raw_pnl = ((exit_p - entry_p) / entry_p) * 100.0
        else:
            raw_pnl = ((entry_p - exit_p) / entry_p) * 100.0
    else:
        raw_pnl = 0.0
        
    lev_pnl = raw_pnl * lev
    is_win = raw_pnl > 0
    result = "WIN" if is_win else ("LOSS" if raw_pnl < 0 else "BREAKEVEN")
    
    # Standard-Displaytext für Schließungsgrund
    if not exit_reason_display:
        if exit_reason == "STOP_LOSS_TRIGGERED":
            sl_val = pos.get("stop_loss")
            sl_str = f" bei {sl_val:,.2f} $" if sl_val is not None else ""
            exit_reason_display = f"🛑 Stop-Loss ausgelöst{sl_str}"
        elif exit_reason == "TAKE_PROFIT_TRIGGERED":
            tp_val = pos.get("take_profit")
            tp_str = f" bei {tp_val:,.2f} $" if tp_val is not None else ""
            exit_reason_display = f"🎯 Take-Profit erreicht{tp_str}"
        elif exit_reason == "MANUAL_CLOSE":
            exit_reason_display = "✋ Manuell geschlossen"
        else:
            exit_reason_display = exit_reason
            
    closed_rec = {
        "id": pos.get("id") or f"pos_{pos.get('symbol', '').replace(':', '_')}_{int(now_dt.timestamp() * 1000)}",
        "symbol": pos.get("symbol"),
        "name": pos.get("name") or pos.get("symbol"),
        "direction": direction,
        "entry_price": round(entry_p, 4 if entry_p < 10 else 2),
        "exit_price": round(exit_p, 4 if exit_p < 10 else 2),
        "leverage": round(lev, 1),
        "stop_loss": pos.get("stop_loss"),
        "take_profit": pos.get("take_profit"),
        "realized_pnl_pct": round(raw_pnl, 2),
        "realized_pnl_leveraged_pct": round(lev_pnl, 2),
        "result": result,
        "exit_reason": exit_reason,
        "exit_reason_display": exit_reason_display,
        "created_at": pos.get("created_at", now_iso),
        "closed_at": now_iso,
        "holding_duration_str": format_duration(pos.get("created_at"), now_iso),
        "user_id": str(pos.get("user_id", "")),
        "user_name": str(pos.get("user_name", "")),
        "note": pos.get("note", "")
    }
    
    # Prepend zu bestehender Historie (gelocktes Read-Modify-Write, vermeide Duplikate)
    def _prepend_history(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        items = [h for h in _extract_history_list(cur_data) if h.get("id") != closed_rec["id"]]
        items.insert(0, closed_rec)
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["closed_positions"] = items
        return base

    update_json(USER_HISTORY_FILE, _prepend_history, default_factory=lambda: {"closed_positions": []}, expected_type=None)
    return closed_rec


def try_auto_close_position(pos_snapshot, expected_updated_at, exit_price=None, exit_reason="AUTO_CLOSE", exit_reason_display=None):
    """
    Poppt eine Position atomar unter POSITIONS_FILE-Lock nur dann, wenn sie noch existiert
    und updated_at unveraendert ist (verhindert H2 TOCTOU mit Telegram-Mutationen).
    Archiviert anschliessend in user_positions_history.json (mit Rollback bei Fehler).
    """
    from db_store import position_key

    target_key = position_key(pos_snapshot)
    holder = {"popped_pos": None}

    def _pop_if_unchanged(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        positions = _extract_positions_list(cur_data)
        remaining = []
        for p in positions:
            if holder["popped_pos"] is None and position_key(p) == target_key:
                if p.get("updated_at") == expected_updated_at:
                    holder["popped_pos"] = dict(p)
                    continue
            remaining.append(p)
        if holder["popped_pos"] is None:
            return cur_data if isinstance(cur_data, dict) else base
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["positions"] = remaining
        return base

    update_json(POSITIONS_FILE, _pop_if_unchanged, default_factory=lambda: {"positions": []}, expected_type=None)
    popped = holder["popped_pos"]
    if popped is None:
        return None

    for metric_key in ("current_price", "pnl_pct", "pnl_leveraged_pct", "name"):
        if metric_key in pos_snapshot:
            popped[metric_key] = pos_snapshot[metric_key]

    try:
        return archive_closed_position(
            popped,
            exit_price=exit_price,
            exit_reason=exit_reason,
            exit_reason_display=exit_reason_display,
        )
    except Exception:
        def _restore_pos(cur_data):
            base = dict(cur_data) if isinstance(cur_data, dict) else {}
            positions = list(_extract_positions_list(cur_data))
            if not any(position_key(p) == target_key for p in positions):
                positions.append(popped)
            base["updated_at"] = datetime.now(timezone.utc).isoformat()
            base["positions"] = positions
            return base

        update_json(POSITIONS_FILE, _restore_pos, default_factory=lambda: {"positions": []}, expected_type=None)
        raise


def close_position(symbol_or_id, exit_price=None, exit_reason="MANUAL_CLOSE", exit_reason_display=None, user_id=None, sync_db=True, git_push=True, notify=True):
    """Schließt eine aktive Position, archiviert sie in der Historie und benachrichtigt optional."""
    holder = {"found_pos": None}

    def _pop_target(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        positions = _extract_positions_list(cur_data)
        remaining = []
        for p in positions:
            match_id = (p.get("id") == symbol_or_id or p.get("symbol") == symbol_or_id)
            match_user = (str(p.get("user_id")) == str(user_id)) if (user_id and p.get("user_id")) else True
            if match_id and match_user and holder["found_pos"] is None:
                holder["found_pos"] = p
            else:
                remaining.append(p)
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["positions"] = remaining
        return base

    update_json(POSITIONS_FILE, _pop_target, default_factory=lambda: {"positions": []}, expected_type=None)
    found_pos = holder["found_pos"]

    if not found_pos:
        print(f"⚠️ Keine Position mit Symbol oder ID '{symbol_or_id}' gefunden.")
        return None

    # In Historie archivieren; bei Fehler Position sicher zuruecklegen
    try:
        closed_rec = archive_closed_position(found_pos, exit_price=exit_price, exit_reason=exit_reason, exit_reason_display=exit_reason_display)
    except Exception:
        def _restore_pos(cur_data):
            from db_store import position_key
            base = dict(cur_data) if isinstance(cur_data, dict) else {}
            positions = list(_extract_positions_list(cur_data))
            fkey = position_key(found_pos)
            if not any(position_key(p) == fkey for p in positions):
                positions.append(found_pos)
            base["updated_at"] = datetime.now(timezone.utc).isoformat()
            base["positions"] = positions
            return base
        update_json(POSITIONS_FILE, _restore_pos, default_factory=lambda: {"positions": []}, expected_type=None)
        raise

    print(f"✅ Position '{symbol_or_id}' geschlossen und archiviert:")
    print(f"   Entry: {closed_rec['entry_price']} -> Exit: {closed_rec['exit_price']} | PnL: {closed_rec['realized_pnl_leveraged_pct']:+.2f}% | Grund: {closed_rec['exit_reason_display']}")
    
    # Optional Benachrichtigung senden
    if notify:
        try:
            from notifications import send_user_position_closed_notification
            send_user_position_closed_notification(closed_rec)
        except Exception as ne:
            print(f"Hinweis: Push-Benachrichtigung fehlgeschlagen ({ne})")
            
    if sync_db:
        sync_dashboard_state(git_push=git_push)
        
    return closed_rec


def partial_close_position(symbol_or_id, portion_pct=50.0, exit_price=None, exit_reason="MANUAL_PARTIAL_CLOSE", exit_reason_display=None, user_id=None, sync_db=True, git_push=True, notify=True, require_tp1_unhit=False, expected_updated_at=None):
    """
    Führt einen Teilverkauf (z.B. 50%, 25%, 33%, 75%) für eine aktive Position durch.
    1. Bucht die geschlossene Tranche mit realisiertem PnL in user_positions_history.json ein.
    2. Reduziert remaining_size_pct der Position in user_positions.json.
    3. Falls remaining_size_pct <= 1%, wird die Position komplett geschlossen.
    Gibt (partial_rec, active_pos, is_full_close) zurück.
    """
    holder = {"partial_rec": None, "found_pos": None, "prev_pos": None, "is_full_close": False, "portion_num": float(portion_pct), "new_remaining_pct": 0.0}

    def _apply_partial(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        positions = _extract_positions_list(cur_data)
        found_pos = None
        remaining_positions = []
        for p in positions:
            match_id = (p.get("id") == symbol_or_id or p.get("symbol") == symbol_or_id)
            match_user = (str(p.get("user_id")) == str(user_id)) if (user_id and p.get("user_id")) else True
            if match_id and match_user and found_pos is None:
                found_pos = dict(p)
            else:
                remaining_positions.append(p)

        if not found_pos:
            return cur_data if isinstance(cur_data, dict) else base

        if require_tp1_unhit and found_pos.get("tp1_hit"):
            return cur_data if isinstance(cur_data, dict) else base
        if expected_updated_at is not None and found_pos.get("updated_at") != expected_updated_at:
            return cur_data if isinstance(cur_data, dict) else base

        holder["prev_pos"] = dict(found_pos)

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        direction = str(found_pos.get("direction", "LONG")).upper()
        entry_p = float(found_pos.get("entry_price", 0.0))
        lev = float(found_pos.get("leverage", 1.0))
        sym = found_pos.get("symbol", "")

        if exit_price is not None:
            try:
                exit_p = float(exit_price)
            except (ValueError, TypeError):
                exit_p = float(found_pos.get("current_price", entry_p))
        else:
            exit_p = float(found_pos.get("current_price", entry_p))

        if entry_p > 0:
            if direction == "LONG":
                raw_pnl = ((exit_p - entry_p) / entry_p) * 100.0
            else:
                raw_pnl = ((entry_p - exit_p) / entry_p) * 100.0
        else:
            raw_pnl = 0.0
        lev_pnl = raw_pnl * lev

        prev_remaining = float(found_pos.get("remaining_size_pct", 100.0))
        portion_num = float(portion_pct)
        portion_closed_pct = round(prev_remaining * (portion_num / 100.0), 1)
        new_remaining_pct = round(max(0.0, prev_remaining - portion_closed_pct), 1)
        is_full_close = (new_remaining_pct <= 1.0)

        disp = exit_reason_display
        if not disp:
            if exit_reason == "TP1_TRIGGERED":
                disp = f"🎯 TP1 erreicht ({portion_num:g}% Teilgewinn)"
            else:
                disp = f"💰 Teilgewinn ({portion_num:g}%) realisiert"

        sub_id = f"partial_{found_pos.get('id', sym)}_{int(now_dt.timestamp() * 1000)}"
        partial_rec = {
            "id": sub_id,
            "parent_id": found_pos.get("id"),
            "symbol": sym,
            "name": found_pos.get("name") or sym,
            "direction": direction,
            "entry_price": round(entry_p, 4 if entry_p < 10 else 2),
            "exit_price": round(exit_p, 4 if exit_p < 10 else 2),
            "leverage": round(lev, 1),
            "portion_pct": portion_num,
            "portion_closed_pct": portion_closed_pct,
            "remaining_size_pct": new_remaining_pct,
            "realized_pnl_pct": round(raw_pnl, 2),
            "realized_pnl_leveraged_pct": round(lev_pnl, 2),
            "result": "WIN" if raw_pnl > 0 else ("LOSS" if raw_pnl < 0 else "BREAKEVEN"),
            "exit_reason": exit_reason,
            "exit_reason_display": disp,
            "created_at": found_pos.get("created_at", now_iso),
            "closed_at": now_iso,
            "holding_duration_str": format_duration(found_pos.get("created_at"), now_iso),
            "user_id": str(found_pos.get("user_id", "")),
            "user_name": str(found_pos.get("user_name", "")),
            "is_partial": True
        }

        if not is_full_close:
            found_pos["remaining_size_pct"] = new_remaining_pct
            if exit_reason == "TP1_TRIGGERED":
                found_pos["tp1_hit"] = True
            closes = list(found_pos.get("partial_closes", []))
            closes.append({
                "timestamp": now_iso,
                "portion_pct": portion_num,
                "exit_price": exit_p,
                "realized_pnl_leveraged_pct": round(lev_pnl, 2)
            })
            found_pos["partial_closes"] = closes
            found_pos["updated_at"] = now_iso
            remaining_positions.append(found_pos)

        holder["partial_rec"] = partial_rec
        holder["found_pos"] = found_pos
        holder["is_full_close"] = is_full_close
        holder["portion_num"] = portion_num
        holder["new_remaining_pct"] = new_remaining_pct
        base["updated_at"] = now_iso
        base["positions"] = remaining_positions
        return base

    update_json(POSITIONS_FILE, _apply_partial, default_factory=lambda: {"positions": []}, expected_type=None)

    partial_rec = holder["partial_rec"]
    found_pos = holder["found_pos"]
    is_full_close = holder["is_full_close"]

    if not found_pos or not partial_rec:
        print(f"⚠️ Keine Position mit Symbol oder ID '{symbol_or_id}' gefunden.")
        return None, None, False

    def _prepend_partial(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        items = list(_extract_history_list(cur_data))
        items.insert(0, partial_rec)
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["closed_positions"] = items
        return base

    try:
        update_json(USER_HISTORY_FILE, _prepend_partial, default_factory=lambda: {"closed_positions": []}, expected_type=None)
    except Exception:
        prev_pos = holder.get("prev_pos")
        if prev_pos is not None:
            def _rollback_partial(cur_data):
                from db_store import position_key
                base = dict(cur_data) if isinstance(cur_data, dict) else {}
                positions = list(_extract_positions_list(cur_data))
                pkey = position_key(prev_pos)
                replaced = False
                for idx, p in enumerate(positions):
                    if position_key(p) == pkey:
                        positions[idx] = prev_pos
                        replaced = True
                        break
                if not replaced:
                    positions.append(prev_pos)
                base["updated_at"] = datetime.now(timezone.utc).isoformat()
                base["positions"] = positions
                return base
            update_json(POSITIONS_FILE, _rollback_partial, default_factory=lambda: {"positions": []}, expected_type=None)
        raise

    if is_full_close:
        print(f"✅ Position '{symbol_or_id}' durch finalen Teilverkauf vollständig geschlossen.")
    else:
        print(f"✅ Teilgewinn ({holder['portion_num']:g}%) für '{symbol_or_id}' erfolgreich verbucht (Rest: {holder['new_remaining_pct']:g}%).")

    if notify:
        try:
            from notifications import send_user_partial_close_notification
            send_user_partial_close_notification(partial_rec, found_pos, is_full_close)
        except Exception as ne:
            print(f"Hinweis: Push für Teilverkauf fehlgeschlagen ({ne})")

    if sync_db:
        sync_dashboard_state(git_push=git_push)

    return partial_rec, found_pos, is_full_close


def remove_position(symbol_or_id, user_id=None, sync_db=True, git_push=True, archive=True):
    """Löscht eine Position. Standardmäßig wird sie in die Trade-Historie archiviert."""
    if archive:
        closed = close_position(symbol_or_id, user_id=user_id, sync_db=sync_db, git_push=git_push, exit_reason="MANUAL_CLOSE")
        return bool(closed)

    holder = {"removed": False}

    def _remove_positions(cur_data):
        base = dict(cur_data) if isinstance(cur_data, dict) else {}
        positions = list(_extract_positions_list(cur_data))
        initial_len = len(positions)
        if user_id:
            filtered = [p for p in positions if not ((p.get("symbol") == symbol_or_id or p.get("id") == symbol_or_id) and str(p.get("user_id")) == str(user_id))]
        else:
            filtered = [p for p in positions if p.get("symbol") != symbol_or_id and p.get("id") != symbol_or_id]
        holder["removed"] = len(filtered) < initial_len
        base["updated_at"] = datetime.now(timezone.utc).isoformat()
        base["positions"] = filtered
        return base

    update_json(POSITIONS_FILE, _remove_positions, default_factory=lambda: {"positions": []}, expected_type=None)

    if holder["removed"]:
        print(f"✅ Position '{symbol_or_id}' erfolgreich entfernt (ohne Archiv).")
        if sync_db:
            sync_dashboard_state(git_push=git_push)
        return True
    else:
        print(f"⚠️ Keine Position mit Symbol oder ID '{symbol_or_id}' gefunden.")
        return False


def list_positions():
    positions = load_positions()
    print("=" * 65)
    print(f"  EIGENE GETRACKTE NUTZER-POSITIONEN ({len(positions)})")
    print("=" * 65)
    if not positions:
        print("Aktuell keine eigenen Positionen hinterlegt.")
        print("Tipp: Trage eine neue Position ein mit:")
        print("  python3 manage_positions.py add NASDAQ:NVDA LONG 180.50 5 --sl 170 --tp 210")
        print("=" * 65)
        return

    for idx, p in enumerate(positions, 1):
        sym = p.get("symbol")
        sig = p.get("direction")
        entry = p.get("entry_price", 0.0)
        curr = p.get("current_price", entry)
        lev = p.get("leverage", 1.0)
        pnl = p.get("pnl_pct", 0.0)
        lev_pnl = p.get("pnl_leveraged_pct", 0.0)
        rec = p.get("recommendation", {})
        sl = p.get("stop_loss")
        tp = p.get("take_profit")

        icon = "🟢" if sig == "LONG" else "🔴"
        pnl_sign = "+" if lev_pnl >= 0 else ""
        print(f"{idx}. {icon} {p.get('name', sym)} ({sym})")
        print(f"   Typ: {sig} | Hebel: {lev:g}x | Entry: {entry:,.2f} | Aktuell: {curr:,.2f}")
        
        sl_str = f"{sl:,.2f} $" if sl is not None else "-"
        tp_str = f"{tp:,.2f} $" if tp is not None else "-"
        crv_info = ""
        if sl is not None and tp is not None:
            risk = abs(entry - float(sl))
            reward = abs(float(tp) - entry)
            if risk > 0:
                crv_info = f" | CRV: 1:{reward / risk:.2f}"
        print(f"   🛑 Stop-Loss: {sl_str} | 🎯 Take-Profit: {tp_str}{crv_info}")
        print(f"   Performance: {pnl_sign}{pnl:.2f}% Basis | {pnl_sign}{lev_pnl:.2f}% Gehebelt")
        if rec and rec.get("action"):
            print(f"   💡 Empfehlung: [{rec.get('action')}] {rec.get('title')} - {rec.get('message')}")
        print("-" * 65)


def list_history(user_id=None):
    """Gibt eine formatierte Tabelle aller bisher geschlossenen Nutzer-Trades aus."""
    history = load_history(user_id=user_id)
    print("=" * 70)
    print(f"  GESCHLOSSENE NUTZER-TRADES / HISTORIE ({len(history)})")
    print("=" * 70)
    if not history:
        print("Bisher keine geschlossenen Trades in der Historie vorhanden.")
        print("=" * 70)
        return
        
    wins = [t for t in history if t.get("realized_pnl_pct", 0) > 0]
    wr = (len(wins) / len(history) * 100.0) if history else 0.0
    tot_pnl = sum(t.get("realized_pnl_leveraged_pct", 0) for t in history)
    print(f"  📊 Statistik: {len(history)} Trades | Win-Rate: {wr:.1f}% ({len(wins)}W/{len(history)-len(wins)}L) | Netto-PnL: {tot_pnl:+.2f}%")
    print("-" * 70)
    
    for idx, t in enumerate(history, 1):
        sym = t.get("symbol")
        sig = t.get("direction", "LONG")
        entry = t.get("entry_price", 0.0)
        exit_p = t.get("exit_price", entry)
        lev = t.get("leverage", 1.0)
        pnl = t.get("realized_pnl_pct", 0.0)
        lev_pnl = t.get("realized_pnl_leveraged_pct", 0.0)
        reason = t.get("exit_reason_display", t.get("exit_reason", ""))
        dur = t.get("holding_duration_str", "-")
        closed_at = t.get("closed_at", "")[:16].replace("T", " ")
        
        icon = "🟢" if sig == "LONG" else "🔴"
        res_badge = "✅ WIN" if pnl > 0 else ("❌ LOSS" if pnl < 0 else "⚪ BE")
        pnl_sign = "+" if lev_pnl >= 0 else ""
        
        print(f"{idx}. {icon} {t.get('name', sym)} ({sym}) [{res_badge}]")
        print(f"   Typ: {sig} {lev:g}x | Entry: {entry:,.2f} $ ➔ Exit: {exit_p:,.2f} $ | Dauer: {dur}")
        print(f"   Realisierter PnL: {pnl_sign}{lev_pnl:.2f}% (Basis: {pnl_sign}{pnl:.2f}%)")
        print(f"   Grund: {reason} | Geschlossen: {closed_at} UTC | User: {t.get('user_name', 'Default')}")
        print("-" * 70)


def _get_or_create_local_api_token():
    import os
    import secrets
    token_file = BASE_DIR / "knowledge_base" / ".positions_api_token"
    if token_file.exists():
        tok = token_file.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    token_file.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (tok + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return tok


def run_api_server(port=8085):
    """Startet einen lokalen, token-geschuetzten REST-Endpunkt (nur 127.0.0.1, TR-09)."""
    import hmac
    from http.server import HTTPServer, BaseHTTPRequestHandler
    import urllib.parse

    api_token = _get_or_create_local_api_token()

    allowed_local_hosts = {"localhost", "127.0.0.1"}
    max_body_bytes = 1048576

    class PositionsHandler(BaseHTTPRequestHandler):
        def _send_json_error(self, status_code, error_msg):
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(json.dumps({"error": error_msg}).encode("utf-8"))

        def _is_valid_host(self):
            host_header = (self.headers.get("Host") or "").strip()
            if not host_header:
                return False
            try:
                parsed = urllib.parse.urlparse(f"//{host_header}")
                hostname = (parsed.hostname or "").lower()
            except Exception:
                return False
            return hostname in allowed_local_hosts

        def _is_allowed_origin(self, origin):
            if not origin:
                return False
            try:
                parsed = urllib.parse.urlparse(origin)
                hostname = (parsed.hostname or "").lower()
            except Exception:
                return False
            return parsed.scheme in ("http", "https") and hostname in allowed_local_hosts

        def _send_cors_headers(self):
            origin = self.headers.get("Origin", "")
            if self._is_allowed_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

        def _is_authorized(self):
            auth_header = self.headers.get("Authorization", "")
            if not auth_header.startswith("Bearer "):
                return False
            provided = auth_header[7:].strip()
            return bool(provided and hmac.compare_digest(provided, api_token))

        def _require_auth(self):
            if not self._is_valid_host():
                self._send_json_error(403, "forbidden_host")
                return False
            if self._is_authorized():
                return True
            self._send_json_error(401, "unauthorized")
            return False

        def _read_json_body(self, allow_empty=False):
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                if allow_empty:
                    return {}
                self._send_json_error(400, "missing_content_length")
                return None
            try:
                length = int(raw_len)
            except (TypeError, ValueError):
                self._send_json_error(400, "invalid_content_length")
                return None
            if length < 0:
                self._send_json_error(400, "invalid_content_length")
                return None
            if length > max_body_bytes:
                self._send_json_error(413, "payload_too_large")
                return None
            if length == 0:
                if allow_empty:
                    return {}
                self._send_json_error(400, "empty_body")
                return None
            raw_bytes = self.rfile.read(length)
            try:
                body_str = raw_bytes.decode("utf-8")
                data = json.loads(body_str) if body_str.strip() else ({} if allow_empty else None)
            except Exception:
                self._send_json_error(400, "invalid_json")
                return None
            if not isinstance(data, dict):
                self._send_json_error(400, "invalid_json_object")
                return None
            return data

        def do_OPTIONS(self):
            if not self._is_valid_host():
                self._send_json_error(403, "forbidden_host")
                return
            self.send_response(200)
            self._send_cors_headers()
            self.end_headers()

        def do_GET(self):
            if not self._require_auth():
                return
            if self.path.startswith("/api/positions"):
                positions = load_positions()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(json.dumps({"positions": positions}, ensure_ascii=False).encode("utf-8"))
            elif self.path.startswith("/api/history"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                uid = qs.get("user_id", [None])[0]
                history = load_history(user_id=uid, strict_user_filter=bool(uid))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(json.dumps({"history": history}, ensure_ascii=False).encode("utf-8"))
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            if not self._require_auth():
                return
            if self.path == "/api/positions":
                data = self._read_json_body(allow_empty=False)
                if data is None:
                    return
                try:
                    sym = data.get("symbol")
                    direction = data.get("direction", "LONG")
                    entry = float(data.get("entry_price", 0))
                    lev = float(data.get("leverage", 1))
                    note = data.get("note", "")
                    sl = data.get("stop_loss")
                    tp = data.get("take_profit")
                    user_id = data.get("user_id", "")
                    user_name = data.get("user_name", "")

                    if sym and entry > 0:
                        res = add_position(sym, direction, entry, lev, note, user_id=user_id, user_name=user_name, stop_loss=sl, take_profit=tp)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self._send_cors_headers()
                        self.end_headers()
                        self.wfile.write(json.dumps({"status": "ok", "position": res}).encode("utf-8"))
                        return
                    self._send_json_error(400, "invalid_position_payload")
                    return
                except Exception as e:
                    self._send_json_error(400, str(e))
                    return
            elif self.path == "/api/positions/close":
                data = self._read_json_body(allow_empty=False)
                if data is None:
                    return
                try:
                    pos_id = data.get("id") or data.get("symbol")
                    exit_p = data.get("exit_price")
                    exit_reason = data.get("exit_reason", "MANUAL_CLOSE")
                    user_id = data.get("user_id")

                    if pos_id:
                        res = close_position(pos_id, exit_price=exit_p, exit_reason=exit_reason, user_id=user_id)
                        if res:
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self._send_cors_headers()
                            self.end_headers()
                            self.wfile.write(json.dumps({"status": "ok", "closed": res}).encode("utf-8"))
                            return
                        else:
                            self._send_json_error(404, "Position not found")
                            return
                    self._send_json_error(400, "missing_position_id")
                    return
                except Exception as e:
                    self._send_json_error(400, str(e))
                    return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self):
            if not self._require_auth():
                return
            if self.path == "/api/positions":
                data = self._read_json_body(allow_empty=False)
                if data is None:
                    return
                try:
                    pos_id = data.get("id") or data.get("symbol")
                    sl = data.get("stop_loss")
                    tp = data.get("take_profit")
                    entry_p = data.get("entry_price")
                    lev = data.get("leverage")
                    direction = data.get("direction")
                    note = data.get("note")
                    clear_sl = data.get("clear_sl", False)
                    clear_tp = data.get("clear_tp", False)
                    user_id = data.get("user_id")

                    if pos_id:
                        res = update_position(
                            pos_id,
                            user_id=user_id,
                            stop_loss=sl,
                            take_profit=tp,
                            entry_price=entry_p,
                            leverage=lev,
                            direction=direction,
                            note=note,
                            clear_sl=clear_sl,
                            clear_tp=clear_tp
                        )
                        if res:
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self._send_cors_headers()
                            self.end_headers()
                            self.wfile.write(json.dumps({"status": "ok", "position": res}).encode("utf-8"))
                            return
                        else:
                            self._send_json_error(404, "Position not found")
                            return
                    self._send_json_error(400, "missing_position_id")
                    return
                except Exception as e:
                    self._send_json_error(400, str(e))
                    return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):
            if not self._require_auth():
                return
            if self.path.startswith("/api/positions"):
                data = self._read_json_body(allow_empty=True)
                if data is None:
                    return
                try:
                    pos_id = data.get("id") or data.get("symbol")
                    if not pos_id:
                        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                        pos_id = qs.get("id", [None])[0] or qs.get("symbol", [None])[0]
                    if pos_id:
                        res = close_position(pos_id, exit_reason="MANUAL_CLOSE", user_id=data.get("user_id"))
                        if res:
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self._send_cors_headers()
                            self.end_headers()
                            self.wfile.write(json.dumps({"status": "ok", "closed": res}).encode("utf-8"))
                            return
                        else:
                            self._send_json_error(404, "Position not found")
                            return
                    self._send_json_error(400, "missing_position_id")
                    return
                except Exception as e:
                    self._send_json_error(400, str(e))
                    return
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                    return
            self.send_response(404)
            self.end_headers()

    server = HTTPServer(("127.0.0.1", port), PositionsHandler)
    print(f"🔒 Geschuetzte Positions Micro-API läuft lokal auf 127.0.0.1:{port} (Token in knowledge_base/.positions_api_token)")
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="User Positions Manager")
    subparsers = parser.add_subparsers(dest="command")

    # add
    add_p = subparsers.add_parser("add", help="Neue Position anlegen")
    add_p.add_argument("symbol", help="Ticker, z.B. NASDAQ:NVDA oder BINANCE:BTCUSDT")
    add_p.add_argument("direction", choices=["LONG", "SHORT", "long", "short"], help="Richtung: LONG oder SHORT")
    add_p.add_argument("entry_price", type=float, help="Einstiegskurs")
    add_p.add_argument("leverage", type=float, default=1.0, nargs="?", help="Hebel (Standard: 1.0)")
    add_p.add_argument("--sl", "--stop-loss", dest="stop_loss", type=float, default=None, help="Stop-Loss Kurs")
    add_p.add_argument("--tp", "--take-profit", dest="take_profit", type=float, default=None, help="Take-Profit Kurs")
    add_p.add_argument("--note", default="", help="Optionale Notiz")

    # update / edit
    upd_p = subparsers.add_parser("update", aliases=["edit"], help="Position bearbeiten (SL/TP nachtragen)")
    upd_p.add_argument("symbol_or_id", help="Symbol oder Position ID")
    upd_p.add_argument("--sl", "--stop-loss", dest="stop_loss", type=float, default=None, help="Neuer Stop-Loss Kurs")
    upd_p.add_argument("--tp", "--take-profit", dest="take_profit", type=float, default=None, help="Neuer Take-Profit Kurs")
    upd_p.add_argument("--clear-sl", action="store_true", help="Stop-Loss entfernen")
    upd_p.add_argument("--clear-tp", action="store_true", help="Take-Profit entfernen")
    upd_p.add_argument("--entry", dest="entry_price", type=float, default=None, help="Neuer Einstiegskurs")
    upd_p.add_argument("--leverage", dest="leverage", type=float, default=None, help="Neuer Hebel")
    upd_p.add_argument("--note", default=None, help="Notiz aktualisieren")

    # close
    close_p = subparsers.add_parser("close", help="Position schließen und in Historie archivieren")
    close_p.add_argument("symbol_or_id", help="Symbol oder Position ID")
    close_p.add_argument("--price", dest="exit_price", type=float, default=None, help="Ausstiegskurs (Standard: aktueller Live-Kurs)")
    close_p.add_argument("--reason", default="MANUAL_CLOSE", help="Schließungsgrund")

    # remove
    rem_p = subparsers.add_parser("remove", help="Position löschen")
    rem_p.add_argument("symbol_or_id", help="Symbol oder Position ID")
    rem_p.add_argument("--no-archive", action="store_true", help="Ohne Archivierung endgültig löschen")

    # list
    subparsers.add_parser("list", help="Alle Positionen anzeigen")

    # history
    hist_p = subparsers.add_parser("history", help="Historie geschlossener Trades anzeigen")
    hist_p.add_argument("--user-id", default=None, help="Nach User-ID filtern")

    # serve
    srv_p = subparsers.add_parser("serve", help="Micro-API starten")
    srv_p.add_argument("--port", type=int, default=8085)

    args = parser.parse_args()

    if args.command == "add":
        add_position(args.symbol, args.direction, args.entry_price, args.leverage, args.note, stop_loss=args.stop_loss, take_profit=args.take_profit)
    elif args.command in ("update", "edit"):
        update_position(args.symbol_or_id, stop_loss=args.stop_loss, take_profit=args.take_profit, clear_sl=args.clear_sl, clear_tp=args.clear_tp, entry_price=args.entry_price, leverage=args.leverage, note=args.note)
    elif args.command == "close":
        close_position(args.symbol_or_id, exit_price=args.exit_price, exit_reason=args.reason)
    elif args.command == "remove":
        remove_position(args.symbol_or_id, archive=not args.no_archive)
    elif args.command == "history":
        list_history(user_id=args.user_id)
    elif args.command == "list" or not args.command:
        list_positions()
    elif args.command == "serve":
        run_api_server(args.port)
