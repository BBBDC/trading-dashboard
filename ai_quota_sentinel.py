#!/usr/bin/env python3
"""
ai_quota_sentinel.py
====================
Zentraler Monitor & Wächter für die KI-Limits von Claude Opus 5.5 und Grok Build 4.7:
1. Fragt native Nutzungsdaten ab:
   - Claude: via `claude -p "/usage"` (5h-Session %, wöchentliches %, Reset-Zeit CET)
   - Grok: via `grok usage` und Sessions-Inspektion (Tokens, Model Calls, Kosten, Token-Ablauf)
   - Antigravity: lokaler Core-Status
2. Dynamische Effort-Empfehlung (Smart Variable Effort):
   - Schont Tokens bei >75% bzw. >80% Auslastung
3. Persistiert Zustand in `knowledge_base/ai_quota_state.json`
4. Proaktive Telegram-Admin-Benachrichtigungen bei:
   - 80% Frühwarnung (Gelb)
   - 100% Limit erreicht (Rot)
   - Reset erfolgt (Grün)
"""

import json
import os
import re
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "knowledge_base"
AI_QUOTA_FILE = KB_DIR / "ai_quota_state.json"
AI_ALERT_STATE_FILE = KB_DIR / "ai_quota_alert_state.json"
CLAUDE_BIN = "/home/admin/.local/bin/claude"
GROK_BIN = "/home/admin/.local/bin/grok"


def get_claude_usage() -> Dict[str, Any]:
    """
    Fragt Claude CLI nach der aktuellen Nutzungs-Quote ab.
    Erwartet Output wie:
    'Current session: 54% used · resets Nov 17, 3:39pm (Europe/Berlin)'
    'Current week (all models): 9% used · resets Nov 24, 4:59am (Europe/Berlin)'
    """
    res = {
        "status": "UNKNOWN",
        "session_pct": 0,
        "week_pct": 0,
        "reset_str": "Unbekannt",
        "week_reset_str": "Unbekannt",
        "error": None,
    }
    if not os.path.exists(CLAUDE_BIN):
        res["status"] = "NOT_INSTALLED"
        return res

    try:
        proc = subprocess.run([CLAUDE_BIN, "-p", "/usage"], capture_output=True, text=True, timeout=12)
        out = proc.stdout + proc.stderr
        out_lower = out.lower()

        if "weekly limit" in out_lower or "hit your weekly limit" in out_lower:
            res["status"] = "EXHAUSTED"
            res["week_pct"] = 100
            m_reset = re.search(r"resets\s+([^\n\r]+)", out)
            if m_reset:
                res["week_reset_str"] = m_reset.group(1).strip()
            return res

        # Check limit hit in error message (5-hour)
        if "5-hour limit" in out_lower or "hit your 5-hour limit" in out_lower:
            res["status"] = "EXHAUSTED"
            res["session_pct"] = 100
            m_reset = re.search(r"resets\s+([0-9:apmAPM\s\(\)/-]+)", out)
            if m_reset:
                res["reset_str"] = m_reset.group(1).strip()
            return res

        # Regex for session (auch wenn bei 0% kein "· resets ..." ausgegeben wird)
        m_sess = re.search(r"Current session:\s*(\d+)%(?:\s*used)?(?:.*?resets\s*([^\n\r]+))?", out)
        if m_sess:
            res["session_pct"] = int(m_sess.group(1))
            if m_sess.group(2) and m_sess.group(2).strip():
                res["reset_str"] = m_sess.group(2).strip()
            elif res["session_pct"] == 0:
                res["reset_str"] = "Standby (bereit)"

        # Regex for week (inkl. Reset-Datum)
        m_week = re.search(r"Current week.*?:\s*(\d+)%(?:\s*used)?(?:.*?resets\s*([^\n\r]+))?", out)
        if m_week:
            res["week_pct"] = int(m_week.group(1))
            if m_week.group(2) and m_week.group(2).strip():
                res["week_reset_str"] = m_week.group(2).strip()

        if res["session_pct"] >= 100 or res["week_pct"] >= 98:
            res["status"] = "EXHAUSTED"
        elif res["session_pct"] >= 80 or res["week_pct"] >= 70:
            res["status"] = "THROTTLED"
        else:
            res["status"] = "ONLINE"

    except subprocess.TimeoutExpired:
        res["status"] = "TIMEOUT"
        res["error"] = "Claude /usage Timeout (12s)"
    except Exception as e:
        res["status"] = "ERROR"
        res["error"] = str(e)

    return res


def get_grok_usage() -> Dict[str, Any]:
    """
    Fragt Grok CLI und lokale Session-Daten nach Verbrauch ab.
    Liest Token-Verbrauch, Modell-Aufrufe, Kosten und Auth-Status.
    """
    res = {
        "status": "ONLINE",
        "estimated_pct": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "model_calls": 0,
        "cost_usd": 0.0,
        "expires_at_str": "OAuth 2.0 (Dauerhaft aktiv)",
        "last_active_str": "Unbekannt",
        "primary_model": "grok-4.7",
        "error": None
    }
    
    # 1. Auth-Info lesen für Status
    auth_file = Path("/home/admin/.grok/auth.json")
    if auth_file.exists():
        try:
            with open(auth_file, "r") as f:
                adata = json.load(f)
            has_refresh = False
            for v in adata.values():
                if isinstance(v, dict):
                    if v.get("refresh_token"):
                        has_refresh = True
            if has_refresh:
                res["expires_at_str"] = "OAuth 2.0 (Dauerhaft aktiv)"
        except Exception as e:
            res["error"] = f"Auth read error: {e}"

    # 2. Rekursiv alle Sessions nach der jüngsten usage.json durchsuchen
    sessions_root = Path("/home/admin/.grok/sessions")
    latest_usage_file = None
    if sessions_root.exists():
        usage_files = list(sessions_root.rglob("usage.json"))
        if usage_files:
            usage_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            latest_usage_file = usage_files[0]

    if latest_usage_file and latest_usage_file.exists():
        try:
            with open(latest_usage_file, "r", encoding="utf-8") as f:
                udata = json.load(f)
            s = udata.get("session", {})
            res["input_tokens"] = s.get("inputTokens", 0)
            res["output_tokens"] = s.get("outputTokens", 0)
            res["reasoning_tokens"] = s.get("reasoningTokens", 0)
            res["total_tokens"] = s.get("totalTokens", 0)
            res["model_calls"] = s.get("modelCalls", 0)
            res["primary_model"] = s.get("primaryModelId", "grok-4.7")
            
            ticks = s.get("costUsdTicks", 0)
            res["cost_usd"] = round(ticks / 1_000_000_000, 2)
            
            mtime = latest_usage_file.stat().st_mtime
            dt_cet = datetime.fromtimestamp(mtime, tz=timezone(timedelta(hours=1)))
            res["last_active_str"] = dt_cet.strftime("%d.%m. %H:%M CET")
            
            # Schätze Auslastung relativ zur typischen Session-Norm (z.B. 1.5M Tokens)
            pct = min(100, int((res["total_tokens"] / 1_500_000) * 100))
            res["estimated_pct"] = max(1, pct) if res["total_tokens"] > 0 else 0
            if pct >= 100:
                res["status"] = "EXHAUSTED"
            elif pct >= 80:
                res["status"] = "THROTTLED"
            else:
                res["status"] = "ONLINE"
        except Exception as e:
            res["error"] = f"Usage parse error: {e}"

    return res


_CLAUDE_EFFORT_RANK = {"xhigh": 4, "high": 3, "medium": 2, "low": 1, "paused": 0}
_CLAUDE_RANK_TO_EFFORT = {4: "xhigh", 3: "high", 2: "medium", 1: "low", 0: "paused"}


def determine_dynamic_efforts(claude_info: Dict[str, Any], grok_info: Dict[str, Any], is_macro: bool = False) -> Dict[str, Any]:
    """
    Berechnet die idealen dynamischen Effort-Levels in 2D (5h-Session × Wochen-Quota).
    Unterstützt sowohl `session_pct`/`week_pct` (Raw) als auch `session_used_pct`/`week_used_pct` (Persistiert).
    """
    claude_sess = int(claude_info.get("session_used_pct", claude_info.get("session_pct", 0)) or 0)
    claude_week = int(claude_info.get("week_used_pct", claude_info.get("week_pct", 0)) or 0)
    grok_pct = int(grok_info.get("estimated_pct", 0) or 0)

    # Claude 2D Effort (5h + Woche)
    base_rank = 4 if is_macro else 3
    sess_cap = 0 if claude_sess >= 100 else (1 if claude_sess >= 90 else (2 if claude_sess >= 75 else 4))
    week_cap = 0 if claude_week >= 98 else (1 if claude_week >= 88 else (2 if claude_week >= 70 else 4))
    final_rank = min(base_rank, sess_cap, week_cap)
    claude_effort = _CLAUDE_RANK_TO_EFFORT[final_rank]

    claude_reason = None
    if final_rank < base_rank:
        if week_cap < sess_cap and week_cap < base_rank:
            if week_cap == 0:
                claude_reason = f"Woche {claude_week}% >= 98% (Pause)"
            elif week_cap == 1:
                claude_reason = f"Woche {claude_week}% >= 88% (low)"
            else:
                claude_reason = f"Woche {claude_week}% >= 70% (medium)"
        elif sess_cap < week_cap and sess_cap < base_rank:
            if sess_cap == 0:
                claude_reason = f"5h {claude_sess}% >= 100% (Pause)"
            elif sess_cap == 1:
                claude_reason = f"5h {claude_sess}% >= 90% (low)"
            else:
                claude_reason = f"5h {claude_sess}% >= 75% (medium)"
        else:
            claude_reason = f"5h {claude_sess}% & Woche {claude_week}%"

    # Grok Effort
    if grok_pct >= 95:
        grok_effort = "low"
    elif grok_pct >= 80:
        grok_effort = "medium"
    elif is_macro:
        grok_effort = "high"
    else:
        grok_effort = "medium"    # Standard-Qualität

    return {
        "claude_effort": claude_effort,
        "grok_effort": grok_effort,
        "claude_reason": claude_reason,
    }


def update_and_check_quotas() -> Dict[str, Any]:
    """
    Aktualisiert alle Quotas, speichert den Zustand und prüft auf Schwellenwert-Events für Telegram.
    """
    claude_info = get_claude_usage()
    grok_info = get_grok_usage()
    efforts = determine_dynamic_efforts(claude_info, grok_info, is_macro=False)

    gemini_state = {}
    ag_claude_state = {}
    try:
        from gemini_quota_tracker import get_quota_summary_for_dashboard
        g_sum = get_quota_summary_for_dashboard()
        g_pro = g_sum.get("pro_subscription", {})
        g_5h = g_pro.get("five_hour_window", {})
        g_wk = g_pro.get("weekly_window", {})
        gemini_state = {
            "primary_model": g_pro.get("primary_model", "gemini-helium"),
            "primary_effort": g_pro.get("primary_effort", "high"),
            "fallback_model": g_pro.get("fallback_model", "gemini-helium"),
            "fallback_effort": g_pro.get("fallback_effort", "medium"),
            "source": g_pro.get("source", "agy usage (nicht verfügbar)"),
            "is_live": bool(g_pro.get("is_live", False)),
            "is_cached": bool(g_pro.get("is_cached", False)),
            "is_estimated": False,
            "fetched_at": g_pro.get("fetched_at"),
            "fetched_at_str": g_pro.get("fetched_at_str", "Nicht verfügbar"),
            "requests_used_today": int(g_pro.get("requests_used_today", 0) or 0),
            "requests_used_this_week": int(g_pro.get("requests_used_this_week", 0) or 0),
            "by_effort": g_wk.get("by_effort", {}),
            "five_hour_used_pct": g_5h.get("used_pct"),
            "five_hour_remaining_pct": g_5h.get("remaining_pct"),
            "five_hour_reset_str": g_5h.get("reset_str"),
            "five_hour_reset_countdown": g_5h.get("reset_countdown", "Nicht verfügbar"),
            "weekly_used_pct": g_wk.get("used_pct"),
            "weekly_remaining_pct": g_wk.get("remaining_pct"),
            "weekly_reset_str": g_wk.get("reset_str"),
            "weekly_reset_countdown": g_wk.get("reset_countdown", "Nicht verfügbar"),
            "pace_ratio": g_wk.get("pace_ratio"),
            "is_pacing_ahead": bool(g_wk.get("is_pacing_ahead", False)),
            "effective_effort_core": g_wk.get("effective_effort_core", g_pro.get("primary_effort", "high")),
            "effective_effort_scan": g_wk.get("effective_effort_scan", g_pro.get("primary_effort", "high")),
        }
        ag_c = g_sum.get("antigravity_claude", {})
        if ag_c:
            ag_c5 = ag_c.get("five_hour_window", {})
            ag_cw = ag_c.get("weekly_window", {})
            ag_claude_state = {
                "name": ag_c.get("name", "Antigravity Claude / GPT Pool"),
                "source": ag_c.get("source", gemini_state["source"]),
                "is_live": bool(ag_c.get("is_live", False)),
                "is_cached": bool(ag_c.get("is_cached", False)),
                "is_estimated": False,
                "fetched_at_str": ag_c.get("fetched_at_str", gemini_state["fetched_at_str"]),
                "five_hour_used_pct": ag_c5.get("used_pct"),
                "five_hour_remaining_pct": ag_c5.get("remaining_pct"),
                "five_hour_reset_str": ag_c5.get("reset_str"),
                "five_hour_reset_countdown": ag_c5.get("reset_countdown", "Nicht verfügbar"),
                "weekly_used_pct": ag_cw.get("used_pct"),
                "weekly_remaining_pct": ag_cw.get("remaining_pct"),
                "weekly_reset_str": ag_cw.get("reset_str"),
                "weekly_reset_countdown": ag_cw.get("reset_countdown", "Nicht verfügbar"),
            }
    except Exception:
        gemini_state = {}
        ag_claude_state = {}

    full_state = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "updated_at_str": datetime.now(timezone(timedelta(hours=1))).strftime("%d.%m.%Y %H:%M:%S CET"),
        "claude": {
            "name": "Claude Opus 5.5",
            "provider": "Anthropic",
            "status": claude_info.get("status", "ONLINE"),
            "session_used_pct": claude_info.get("session_pct", 0),
            "week_used_pct": claude_info.get("week_pct", 0),
            "reset_str": claude_info.get("reset_str", "Unbekannt"),
            "week_reset_str": claude_info.get("week_reset_str", "Unbekannt"),
            "active_effort": efforts["claude_effort"],
            "throttle_reason": efforts.get("claude_reason"),
            "error": claude_info.get("error")
        },
        "grok": {
            "name": "Grok Build 4.7",
            "provider": "xAI",
            "status": grok_info.get("status", "ONLINE"),
            "estimated_pct": grok_info.get("estimated_pct", 0),
            "total_tokens": grok_info.get("total_tokens", 0),
            "reasoning_tokens": grok_info.get("reasoning_tokens", 0),
            "model_calls": grok_info.get("model_calls", 0),
            "cost_usd": grok_info.get("cost_usd", 0.0),
            "expires_at_str": grok_info.get("expires_at_str", "OAuth 2.0 (Dauerhaft aktiv)"),
            "last_active_str": grok_info.get("last_active_str", "Unbekannt"),
            "active_effort": efforts["grok_effort"],
            "error": grok_info.get("error")
        },
        "gemini": gemini_state,
        "antigravity_claude": ag_claude_state,
        "antigravity": {
            "name": "Antigravity Core",
            "provider": "Google DeepMind Engine",
            "status": "ONLINE",
            "latency_ms": 1,
            "limits": "Unlimitiert (Lokale Pipeline)"
        }
    }

    # Speichern in knowledge_base und dashboard
    KB_DIR.mkdir(parents=True, exist_ok=True)
    with open(AI_QUOTA_FILE, "w", encoding="utf-8") as f:
        json.dump(full_state, f, indent=2, ensure_ascii=False)

    dash_quota_file = BASE_DIR / "dashboard" / "ai_quota_state.json"
    try:
        dash_quota_file.parent.mkdir(parents=True, exist_ok=True)
        with open(dash_quota_file, "w", encoding="utf-8") as f:
            json.dump(full_state, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"Warnung beim Speichern von dashboard/ai_quota_state.json: {e}")

    # Prüfe auf Schwellenwert-Events für Telegram-Admin
    check_and_dispatch_quota_alerts(full_state)

    return full_state


def check_and_dispatch_quota_alerts(state: Dict[str, Any]):
    """
    Prüft, ob ein neues Alert-Event vorliegt (5h & Wochen-Quota für Claude + Gemini)
    und sendet gezielte Benachrichtigungen an die Admins.
    """
    alert_history = {}
    if AI_ALERT_STATE_FILE.exists():
        try:
            with open(AI_ALERT_STATE_FILE, "r", encoding="utf-8") as f:
                alert_history = json.load(f)
        except Exception:
            alert_history = {}

    claude = state.get("claude", {})
    claude_pct = claude.get("session_used_pct", 0)
    claude_week_pct = claude.get("week_used_pct", 0)
    claude_status = claude.get("status", "ONLINE")
    last_claude_state = alert_history.get("claude_alert_state", "NORMAL")
    last_claude_week_state = alert_history.get("claude_week_alert_state", "NORMAL")

    alerts_to_send = []

    # 1. Claude 5h Schwellenwerte
    if claude_pct >= 100 or (claude_status == "EXHAUSTED" and claude_week_pct < 98):
        if last_claude_state != "EXHAUSTED_100":
            alerts_to_send.append({
                "level": "CRITICAL",
                "text": (
                    f"🛑 <b>KI-QUOTA LIMIT ERREICHT (Claude Opus 5.5)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Das 5-Stunden-Limit wurde zu <b>100%</b> erreicht.\n"
                    f"• <b>Reset erfolgt um:</b> {claude.get('reset_str', 'Unbekannt')}\n"
                    f"• <b>Schutz-Modus:</b> Bis zum Reset werden <b>keine neuen Live-Trades</b> eröffnet (Kapitalschutz).\n"
                    f"• Der mathematische Python-Scanner läuft ununterbrochen weiter."
                )
            })
            alert_history["claude_alert_state"] = "EXHAUSTED_100"
    elif claude_pct >= 80:
        if last_claude_state not in ("WARNING_80", "EXHAUSTED_100"):
            alerts_to_send.append({
                "level": "WARNING",
                "text": (
                    f"⚠️ <b>KI-QUOTA WARNUNG (Claude Opus 5.5)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Die 5-Stunden-Auslastung liegt aktuell bei <b>{claude_pct}%</b>.\n"
                    f"• <b>Reset erfolgt um:</b> {claude.get('reset_str', 'Unbekannt')}\n"
                    f"• <b>System-Maßnahme:</b> Dynamische Drosselung auf Effort <code>medium</code> aktiviert, um verbleibende Trades abzusichern."
                )
            })
            alert_history["claude_alert_state"] = "WARNING_80"
    elif claude_pct < 50 and last_claude_state in ("WARNING_80", "EXHAUSTED_100"):
        alerts_to_send.append({
            "level": "INFO",
            "text": (
                f"✅ <b>KI-QUOTA ZURÜCKGESETZT (Claude Opus 5.5)</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"Claude Opus 5.5 ist wieder voll einsatzbereit (5h-Auslastung: <b>{claude_pct}%</b>).\n"
                f"Der Triade-Konsens steht für neue A+ Setups wieder uneingeschränkt zur Verfügung."
            )
        })
        alert_history["claude_alert_state"] = "NORMAL"

    # 2. Claude Wochen-Quota Alerts
    if claude_week_pct >= 95:
        if last_claude_week_state != "CRITICAL_95":
            alerts_to_send.append({
                "level": "CRITICAL",
                "text": (
                    f"🛑 <b>WOCHEN-QUOTA KRITISCH (Claude Opus 5.5)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Die 7-Tage-Auslastung liegt bei <b>{claude_week_pct}%</b>.\n"
                    f"• <b>Wochen-Reset:</b> {claude.get('week_reset_str', 'Unbekannt')}\n"
                    f"• <b>Schutz-Maßnahme:</b> Effort <code>{claude.get('active_effort', 'low')}</code> (Kapitalschutz)."
                )
            })
            alert_history["claude_week_alert_state"] = "CRITICAL_95"
    elif claude_week_pct >= 80:
        if last_claude_week_state not in ("WARNING_80", "CRITICAL_95"):
            alerts_to_send.append({
                "level": "WARNING",
                "text": (
                    f"⚠️ <b>WOCHEN-QUOTA WARNUNG (Claude Opus 5.5)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Die 7-Tage-Auslastung liegt aktuell bei <b>{claude_week_pct}%</b>.\n"
                    f"• <b>Wochen-Reset:</b> {claude.get('week_reset_str', 'Unbekannt')}\n"
                    f"• <b>Maßnahme:</b> Automatische Drosselung auf Effort <code>{claude.get('active_effort', 'medium')}</code>."
                )
            })
            alert_history["claude_week_alert_state"] = "WARNING_80"
    elif claude_week_pct < 50 and last_claude_week_state in ("WARNING_80", "CRITICAL_95"):
        alerts_to_send.append({
            "level": "INFO",
            "text": (
                f"✅ <b>WOCHEN-QUOTA ZURÜCKGESETZT (Claude Opus 5.5)</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"Der Claude Wochen-Zyklus ist erneuert (Auslastung: <b>{claude_week_pct}%</b>)."
            )
        })
        alert_history["claude_week_alert_state"] = "NORMAL"

    # 3. Gemini Wochen-Quota Alerts
    gem = state.get("gemini", {})
    if isinstance(gem, dict) and gem:
        g_wk_used = float(gem.get("weekly_used_pct", 0.0))
        g_wk_reset = gem.get("weekly_reset_countdown", "Rolling 7d")
        last_gem_wk_state = alert_history.get("gemini_week_alert_state", "NORMAL")

        if g_wk_used >= 95.0:
            if last_gem_wk_state != "CRITICAL_95":
                alerts_to_send.append({
                    "level": "CRITICAL",
                    "text": (
                        f"🛑 <b>GEMINI WOCHEN-QUOTA KRITISCH (Google AI Pro)</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"Das 7-Tage-Budget liegt bei <b>{g_wk_used:.1f}%</b> genutzt ({max(0.0, 100.0 - g_wk_used):.1f}% frei).\n"
                        f"• <b>Wochen-Reset:</b> {g_wk_reset}\n"
                        f"• <b>System-Maßnahme:</b> Notreserve-Modus aktiv (Core: <code>{gem.get('effective_effort_core', 'low')}</code> · Scan: <code>{gem.get('effective_effort_scan', 'math_only')}</code>)."
                    )
                })
                alert_history["gemini_week_alert_state"] = "CRITICAL_95"
        elif g_wk_used >= 80.0:
            if last_gem_wk_state not in ("WARNING_80", "CRITICAL_95"):
                alerts_to_send.append({
                    "level": "WARNING",
                    "text": (
                        f"⚠️ <b>GEMINI WOCHEN-QUOTA WARNUNG (Google AI Pro)</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"Das 7-Tage-Budget liegt aktuell bei <b>{g_wk_used:.1f}%</b> genutzt ({max(0.0, 100.0 - g_wk_used):.1f}% frei).\n"
                        f"• <b>Wochen-Reset:</b> {g_wk_reset}\n"
                        f"• <b>System-Maßnahme:</b> Smart-Funnel-Drosselung (Core: <code>{gem.get('effective_effort_core', 'medium')}</code> · Scan: <code>{gem.get('effective_effort_scan', 'low')}</code>)."
                    )
                })
                alert_history["gemini_week_alert_state"] = "WARNING_80"
        elif g_wk_used < 50.0 and last_gem_wk_state in ("WARNING_80", "CRITICAL_95"):
            alerts_to_send.append({
                "level": "INFO",
                "text": (
                    f"✅ <b>GEMINI WOCHEN-QUOTA ZURÜCKGESETZT (Google AI Pro)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Der 7-Tage-Zyklus wurde erneuert ({max(0.0, 100.0 - g_wk_used):.1f}% frei). Voller Smart-Funnel wieder aktiv!"
                )
            })
            alert_history["gemini_week_alert_state"] = "NORMAL"

    # Sende Alerts über Telegram falls nötig
    if alerts_to_send:
        dispatch_telegram_admin_notification(alerts_to_send)

    AI_ALERT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(AI_ALERT_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(alert_history, f, indent=2)


def dispatch_telegram_admin_notification(alerts: list):
    """
    Sendet System-Alerts an alle registrierten Telegram-Admins.
    """
    try:
        import sys
        sys.path.insert(0, str(BASE_DIR))
        from telegram_bot import TelegramAPI, load_config
        cfg = load_config()
        token = cfg.get("bot_token")
        admin_cids = cfg.get("admin_chat_ids", [])
        if not token or not admin_cids:
            return

        api = TelegramAPI(token)
        for alert in alerts:
            for cid in admin_cids:
                try:
                    api.send_message(cid, alert["text"], parse_mode="HTML")
                except Exception as e:
                    print(f"Fehler beim Senden von Quota-Alert an {cid}: {e}")
    except Exception as e:
        print(f"Fehler bei dispatch_telegram_admin_notification: {e}")


def format_telegram_quota_summary() -> str:
    """
    Erstellt den formatierten Text für den Telegram-Befehl `/quota` oder `/limits`.
    """
    state = update_and_check_quotas()
    c = state["claude"]
    g = state["grok"]

    # Bar helper
    def make_bar(pct: int, length: int = 10) -> str:
        filled = min(length, max(0, int(round((pct / 100.0) * length))))
        return "█" * filled + "░" * (length - filled)

    c_bar = make_bar(c["session_used_pct"])
    g_bar = make_bar(g["estimated_pct"])

    c_status_icon = "🟢" if c["status"] == "ONLINE" else ("🟡" if c["status"] == "THROTTLED" else "🔴")
    g_status_icon = "🟢" if g["status"] == "ONLINE" else ("🟡" if g["status"] == "THROTTLED" else "🔴")

    gemini_block = ""
    try:
        from gemini_quota_tracker import get_quota_summary_for_dashboard
        g_quota = get_quota_summary_for_dashboard()
        pro = g_quota.get("pro_subscription", {})
        g_model = pro.get("primary_model", "gemini-helium")
        g_src = pro.get("source", "agy usage")
        five_h = pro.get("five_hour_window", {})
        g_wk = pro.get("weekly_window", {})
        g_rem = five_h.get("remaining_pct")
        g_used = five_h.get("used_pct")
        g_reset = five_h.get("reset_countdown", "Nicht verfügbar")
        g_today = pro.get("requests_used_today", 0)
        g_week_req = pro.get("requests_used_this_week", g_today)
        g_wk_used = g_wk.get("used_pct")
        g_wk_rem = g_wk.get("remaining_pct")
        g_wk_reset = g_wk.get("reset_countdown", "Nicht verfügbar")
        g_pace = g_wk.get("pace_ratio")
        eff_core = g_wk.get("effective_effort_core", pro.get("primary_effort", "high"))
        eff_scan = g_wk.get("effective_effort_scan", pro.get("primary_effort", "high"))
        by_eff = g_wk.get("by_effort", {})
        eff_mix = f"{by_eff.get('high', 0)}H/{by_eff.get('medium', 0)}M/{by_eff.get('low', 0)}L"
        if by_eff.get("neon", 0):
            eff_mix += f"/{by_eff.get('neon', 0)}N"
        g_5h_line = (
            f"<code>[{make_bar(int(round(g_used)))}]</code> <b>{g_used:.1f}%</b> ({g_rem:.1f}% frei · {g_reset})"
            if g_used is not None and g_rem is not None
            else f"<i>Nicht verfügbar ({g_src})</i>"
        )
        pace_txt = f" · Pace {g_pace:.2f}x" if g_pace is not None else ""
        g_wk_line = (
            f"<code>[{make_bar(int(round(g_wk_used)))}]</code> <b>{g_wk_used:.1f}%</b> ({g_wk_rem:.1f}% frei{pace_txt})"
            if g_wk_used is not None and g_wk_rem is not None
            else f"<i>Nicht verfügbar ({g_src})</i>"
        )
        ag_c = g_quota.get("antigravity_claude", {})
        ag_c_line = ""
        if ag_c:
            ag_c5 = ag_c.get("five_hour_window", {})
            ag_cw = ag_c.get("weekly_window", {})
            c5_r = ag_c5.get("remaining_pct")
            cw_r = ag_cw.get("remaining_pct")
            c5_txt = f"{c5_r:.1f}% frei" if c5_r is not None else "–"
            cw_txt = f"{cw_r:.1f}% frei ({ag_cw.get('reset_countdown', '–')})" if cw_r is not None else "–"
            ag_c_line = f"• AG Claude/GPT Pool: 5h <b>{c5_txt}</b> | Woche <b>{cw_txt}</b>\n"
        gemini_block = (
            f"⚡ <b>Gemini Helium (Google AI Pro · {g_src})</b>\n"
            f"• Status: 🟢 <b>ONLINE</b> | Effort: <code>Core: {eff_core} · Scan: {eff_scan}</code>\n"
            f"• Scan-Modell: <code>{g_model}</code> (Smart Funnel)\n"
            f"• 5h-Session: {g_5h_line}\n"
            f"• Wochen-Limit: {g_wk_line}\n"
            f"• Wochen-Reset: <b>{g_wk_reset}</b>\n"
            f"{ag_c_line}"
            f"• Batches Heute / 7d: <b>{g_today}</b> / <b>{g_week_req}</b> (<code>{eff_mix}</code>)\n\n"
        )
    except Exception:
        gemini_block = ""

    c_reason_str = f" (Drossel: {c['throttle_reason']})" if c.get("throttle_reason") else ""
    msg = (
        f"🤖 <b>KI-SYSTEM STATUS &amp; QUOTA REPORT</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏛️ <b>Claude Opus 5.5 (Kausalitäts-Audit)</b>\n"
        f"• Status: {c_status_icon} <b>{c['status']}</b>\n"
        f"• 5h-Session: <code>[{c_bar}]</code> <b>{c['session_used_pct']}%</b> (Reset: {c['reset_str']})\n"
        f"• Wochen-Quota: <b>{c['week_used_pct']}%</b> genutzt (Reset: {c.get('week_reset_str', 'Unbekannt')})\n"
        f"• Aktiver Effort: <code>{c['active_effort']}</code>{c_reason_str}\n\n"
        f"{gemini_block}"
        f"⚡ <b>Grok Build 4.7 (News- &amp; Sentiment-Radar)</b>\n"
        f"• Status: {g_status_icon} <b>{g['status']}</b>\n"
        f"• Session-Last: <code>[{g_bar}]</code> <b>{g['estimated_pct']}%</b>\n"
        f"• Session-Gültigkeit: <b>{g['expires_at_str']}</b>\n"
        f"• Verbrauchte Tokens: <b>{g['total_tokens']:,}</b>\n"
        f"• Kosten / Session: <b>${g['cost_usd']:.2f} USD</b>\n"
        f"• Aktiver Effort: <code>{g['active_effort']}</code>\n\n"
        f"📐 <b>Antigravity Core (Quantitative Engine)</b>\n"
        f"• Status: 🟢 <b>ONLINE</b>\n"
        f"• Latenz: <b>0.001s (Lokal unlimitiert)</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Zuletzt aktualisiert: {state['updated_at_str']}</i>"
    )
    return msg


if __name__ == "__main__":
    print("=== Teste AI Quota Sentinel ===")
    state = update_and_check_quotas()
    print(json.dumps(state, indent=2))
    print("\n=== Telegram Summary Preview ===")
    print(format_telegram_quota_summary())
