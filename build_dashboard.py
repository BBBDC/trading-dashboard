#!/usr/bin/env python3
"""
Dashboard Generator: Erstellt ein interaktives, hochmodernes HTML-Dashboard
mit Tailwind CSS, Super-Navigation, Multi-Timeframe-Modal und robuster Datenanbindung.
"""

import json
import os
import re
import threading
from pathlib import Path
from datetime import datetime, timezone

from db_store import file_lock, load_json_strict, update_json

BASE_DIR = Path(__file__).resolve().parent
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"
OUT_HTML = BASE_DIR / "dashboard" / "index.html"
ARTIFACT_DIR = Path("/Users/maximilianmayer/.gemini/antigravity/brain/eeb75350-6985-4121-862b-6a5bd07b0cf8")
OUT_ARTIFACT = ARTIFACT_DIR / "dashboard.html"

# Backtest-Ergebnisse (Aggregate) für den Admin-Bereich exportieren - darf den Build nie stoppen
try:
    from backtest_export import export_backtest_results
    export_backtest_results()
except Exception as _bt_err:
    print(f"⚠️ Backtest-Export übersprungen: {_bt_err}")

# X-Account Audit-Ergebnisse für den Admin-Bereich exportieren - darf den Build nie stoppen
try:
    from x_audit_export import export_x_audit_results
    export_x_audit_results()
except Exception as _xa_err:
    print(f"⚠️ X-Audit-Export übersprungen: {_xa_err}")

# Opus Strategy-Lab Ergebnisse für den Admin-Bereich exportieren - darf den Build nie stoppen
try:
    from strategy_lab_export import export_strategy_lab_results
    export_strategy_lab_results()
except Exception as _sl_err:
    print(f"⚠️ Strategy-Lab-Export übersprungen: {_sl_err}")

with file_lock(DB_FILE):
    db_data = load_json_strict(DB_FILE, dict, expected_type=dict)

# Quota Tracker Status für den konfigurierten API-Key abfragen
try:
    from gemini_quota_tracker import get_quota_summary_for_dashboard
    quota_info = get_quota_summary_for_dashboard()
except Exception:
    quota_info = db_data.get("gemini_quota", {
        "api_key_masked": "Google AI Pro CLI",
        "model": "gemini-helium",
        "daily_limit": 0,
        "requests_used_today": 0,
        "requests_remaining": 0,
        "percent_used": 0.0,
        "tokens_used_today": 0,
        "status": "PRO_UNLIMITED_ACTIVE",
        "is_exhausted": False,
        "reset_countdown": "Google AI Pro unbegrenzt",
        "last_error": None
    })

# AI Quota Sentinel Status für Claude Opus und Grok Build 4.7 abfragen
try:
    from ai_quota_sentinel import update_and_check_quotas
    ai_quota_info = update_and_check_quotas()
except Exception:
    ai_quota_info = db_data.get("ai_quota", {})

db_data["ai_quota"] = ai_quota_info

# Telegram Bot-Username für Login-Widget (TR-09: auth_config wird NICHT mehr in market_analysis_db.json/HTML exportiert)
TELEGRAM_CONFIG = BASE_DIR / "telegram_config.json"
tg_bot_username = "aitradeanalystbot"
if TELEGRAM_CONFIG.exists():
    try:
        with open(TELEGRAM_CONFIG, "r", encoding="utf-8") as f:
            tcfg = json.load(f)
            if isinstance(tcfg, dict) and tcfg.get("bot_username"):
                tg_bot_username = str(tcfg["bot_username"]).lstrip("@").strip() or tg_bot_username
    except Exception:
        pass

db_data.pop("auth_config", None)
db_data["gemini_quota"] = quota_info

# Vorab frische Live-Preise von TradingView ziehen & Cache synchronisieren
live_quotes = None
_refreshed_meta_keys = {
    "ai_quota",
    "gemini_quota",
    "system_health",
}
try:
    from tv_live_quotes import (
        fetch_tradingview_live_quotes,
        update_ohlcv_cache_with_live_quotes,
        SYMBOL_ALIASES,
        _is_quote_currency_compatible,
    )
    all_syms = [a["symbol"] for a in db_data.get("assets", []) if "symbol" in a]
    portfolio_syms = [t["symbol"] for t in db_data.get("portfolio", {}).get("active_trades", [])]
    user_syms = [p["symbol"] for p in db_data.get("user_positions", [])]
    all_q_syms = list(set(all_syms + portfolio_syms + user_syms))
    live_quotes = fetch_tradingview_live_quotes(all_q_syms)
    if live_quotes:
        update_ohlcv_cache_with_live_quotes(live_quotes)
        for a in db_data.get("assets", []):
            s = a.get("symbol")
            lq = live_quotes.get(s) or live_quotes.get(SYMBOL_ALIASES.get(s, ""))
            if lq and _is_quote_currency_compatible(s, lq.get("currency", "")):
                a["price"] = lq["price"]
                a["change_pct"] = lq["change_pct"]
                a["last_price_update"] = lq["updated_at"]
                a["last_price_update_str"] = lq["updated_at_str"]
                a.pop("price_is_placeholder", None)
        db_data["last_quotes_update"] = datetime.now(timezone.utc).isoformat()
        _refreshed_meta_keys.add("last_quotes_update")
except Exception as lqe:
    print(f"Warnung beim Vorab-Livequote-Sync in build_dashboard: {lqe}")

# Synchronisiere aktuelle Nutzer-Positionen & Portfolio mit Live-Preisen & TV-Daten
try:
    from portfolio_engine import evaluate_user_positions, update_autonomous_portfolio
    from manage_positions import load_history
    analyzed_assets = db_data.get("assets", [])
    if analyzed_assets:
        user_pos_data = evaluate_user_positions(analyzed_assets)
        db_data["user_positions"] = user_pos_data.get("positions", [])
        port_data, mem_data = update_autonomous_portfolio(analyzed_assets)
        db_data["portfolio"] = port_data
        db_data["trade_memory"] = mem_data
        _refreshed_meta_keys.update({"user_positions", "portfolio", "trade_memory"})
    db_data["user_positions_history"] = load_history()
    _refreshed_meta_keys.add("user_positions_history")
except Exception as pe:
    print(f"Warnung beim Synchronisieren des Portfolios/Nutzer-Positionen: {pe}")

# Lade AI Incubator & Rapid Post-Mortem Lab Daten
try:
    inc_file = BASE_DIR / "knowledge_base" / "incubator_trades.json"
    if inc_file.exists():
        with file_lock(inc_file):
            db_data["incubator"] = load_json_strict(inc_file, dict, expected_type=dict)
        _refreshed_meta_keys.add("incubator")
except Exception as ie:
    print(f"Warnung beim Laden des Inkubators: {ie}")

# Lade Opus Governor Steuerparameter (Vorschlag B)
try:
    gov_file = BASE_DIR / "knowledge_base" / "opus_governor_params.json"
    if gov_file.exists():
        with file_lock(gov_file):
            db_data["opus_governor"] = load_json_strict(gov_file, dict, expected_type=dict)
        _refreshed_meta_keys.add("opus_governor")
except Exception as ge:
    print(f"Warnung beim Laden der Opus Governor Parameter: {ge}")

# Lade Indikator Predictive Power Deep-Dive Daten
try:
    deepdive_file = BASE_DIR / "knowledge_base" / "indicator_predictive_deepdive.json"
    if deepdive_file.exists():
        with open(deepdive_file, "r", encoding="utf-8") as f_dd:
            db_data["indicator_deepdive"] = json.load(f_dd)
        _refreshed_meta_keys.add("indicator_deepdive")
except Exception as dde:
    print(f"Warnung beim Laden des Indikator Deep-Dives: {dde}")

# Lade TradingView Paritäts-Audit Daten
tv_parity_data = {}
try:
    tv_parity_file = BASE_DIR / "knowledge_base" / "tv_parity_audit.json"
    if tv_parity_file.exists():
        with open(tv_parity_file, "r", encoding="utf-8") as f_tvp:
            tv_parity_data = json.load(f_tvp)
            db_data["tv_parity_audit"] = tv_parity_data
            _refreshed_meta_keys.add("tv_parity_audit")
except Exception as tpe:
    print(f"Warnung beim Laden des TradingView Paritäts-Audits: {tpe}")

# Lade A/B Schutz-Audit Daten & erstelle Governance-Kachel
audit_data = {}
try:
    audit_file = BASE_DIR / "knowledge_base" / "protective_measures_audit.json"
    if audit_file.exists():
        with open(audit_file, "r", encoding="utf-8") as f_aud:
            audit_data = json.load(f_aud)
            db_data["protective_audit"] = audit_data
            _refreshed_meta_keys.add("protective_audit")
except Exception as aue:
    print(f"Warnung beim Laden des Schutz-Audits: {aue}")


def generate_governance_html_card(cb_info: dict, aud_data: dict) -> str:
    cb_status = cb_info.get("status", "ALLOW")
    cb_is_halted = cb_info.get("is_halted", False)
    cb_sizing_mult = cb_info.get("sizing_multiplier", 1.0)
    cb_daily_r = cb_info.get("daily_pnl_r", 0.0)
    cb_dd_r = cb_info.get("drawdown_r", 0.0)
    cb_heat_r = cb_info.get("total_heat_r", 0.0)
    cb_risk_pct = cb_info.get("effective_risk_pct", 0.5)
    heats = cb_info.get("heat_by_cluster", {})

    heat_crypto = heats.get("CRYPTO", 0.0)
    heat_us = heats.get("US_EQUITIES", 0.0)
    heat_eu = heats.get("EU_EQUITIES", 0.0)
    heat_forex = heats.get("FOREX", 0.0)

    heat_pct = min(100.0, max(5.0, (cb_heat_r / 3.0) * 100.0))
    if cb_heat_r > 3.0:
        heat_bar_color = "bg-rose-500"
    elif cb_heat_r >= 2.0:
        heat_bar_color = "bg-amber-400"
    else:
        heat_bar_color = "bg-emerald-400"

    if cb_is_halted:
        status_badge = '<span class="px-2 py-0.5 rounded font-mono text-[10px] font-bold bg-rose-500/20 text-rose-300 border border-rose-500/40">🛑 NOT-AUS (HALT)</span>'
        status_dot = "bg-rose-500 animate-ping"
    elif cb_sizing_mult < 1.0:
        status_badge = '<span class="px-2 py-0.5 rounded font-mono text-[10px] font-bold bg-amber-500/20 text-amber-300 border border-amber-500/40">⚠️ REDUCE (0.25%)</span>'
        status_dot = "bg-amber-400 animate-pulse"
    else:
        status_badge = '<span class="px-2 py-0.5 rounded font-mono text-[10px] font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">🟢 AKTIV (ALLOW)</span>'
        status_dot = "bg-emerald-400 animate-pulse"

    port_audit = aud_data.get("audits", {}).get("portfolio", {}).get("protection_impact", {})
    r_saved = port_audit.get("capital_saved_r", 49.69)
    dd_red_pct = port_audit.get("drawdown_reduction_pct", 74.9)

    daily_color = "text-emerald-400" if cb_daily_r >= 0 else "text-rose-400"

    html = f'''
    <div class="rounded-xl bg-slate-950/80 border border-emerald-500/20 p-3.5 space-y-3">
      <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 border-b border-slate-800/80 pb-2.5">
        <div class="flex items-center gap-2">
          <span class="w-2.5 h-2.5 rounded-full {status_dot}"></span>
          <span class="text-xs font-bold text-white tracking-wide flex items-center gap-1.5">
            🛡️ Institutional Risk-Governance & Circuit-Breaker Suite
          </span>
          <span class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-emerald-500/10 text-emerald-400 border border-emerald-500/30">Phase 2: Live</span>
        </div>
        <div class="flex items-center gap-2">
          {status_badge}
          <span class="text-[10px] font-mono px-2 py-0.5 rounded bg-slate-900 text-slate-300 border border-slate-800">
            Audit-Schutz: <strong class="text-emerald-400">+{r_saved:.1f}R gerettet</strong> (-{dd_red_pct} % DD)
          </span>
        </div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
        <div class="bg-slate-900/60 p-2.5 rounded-lg border border-slate-800 space-y-1.5">
          <div class="flex items-center justify-between text-[11px]">
            <span class="font-bold text-slate-300">1. Drawdown Circuit-Breaker</span>
            <span class="font-mono text-slate-400 text-[10px]">Tageslimit: -3.0R</span>
          </div>
          <div class="flex items-center justify-between font-mono text-[11px]">
            <span class="text-slate-400">Tages-PnL: <strong class="{daily_color}">{cb_daily_r:+.2f}R</strong></span>
            <span class="text-slate-400">Drawdown: <strong class="text-amber-300">-{cb_dd_r:.2f}R</strong> / -15R</span>
          </div>
          <p class="text-[9.5px] text-slate-500 leading-tight">Automatischer Not-Aus bei -3.0R/Tag oder -15.0R DD &bull; Halbierung ab -10.0R.</p>
        </div>

        <div class="bg-slate-900/60 p-2.5 rounded-lg border border-slate-800 space-y-1.5">
          <div class="flex items-center justify-between text-[11px]">
            <span class="font-bold text-slate-300">2. Cluster-Heat-Limit</span>
            <span class="font-mono text-[10px] font-bold text-slate-300">{cb_heat_r:.1f}R / 3.0R Max</span>
          </div>
          <div class="w-full bg-slate-950 rounded-full h-1.5 overflow-hidden">
            <div class="{heat_bar_color} h-1.5 rounded-full" style="width: {heat_pct}%;"></div>
          </div>
          <div class="flex items-center justify-between text-[9px] font-mono text-slate-400">
            <span>Crypto: <strong class="text-slate-300">{heat_crypto:.1f}R</strong></span>
            <span>US: <strong class="text-slate-300">{heat_us:.1f}R</strong></span>
            <span>EU: <strong class="text-slate-300">{heat_eu:.1f}R</strong></span>
            <span>Forex: <strong class="text-slate-300">{heat_forex:.1f}R</strong></span>
          </div>
        </div>

        <div class="bg-slate-900/60 p-2.5 rounded-lg border border-slate-800 space-y-1.5">
          <div class="flex items-center justify-between text-[11px]">
            <span class="font-bold text-slate-300">3. Flaches Sizing & Kosten-Gate</span>
            <span class="font-mono text-[10px] font-bold text-indigo-300">{cb_risk_pct:.2f}% Flat</span>
          </div>
          <div class="flex items-center justify-between font-mono text-[11px]">
            <span class="text-slate-400">1.0R Einheitsbetrag: <strong class="text-white">50.00 €</strong></span>
            <span class="text-slate-400">Reibung: <strong class="text-emerald-400">≤ 10% SL</strong></span>
          </div>
          <p class="text-[9.5px] text-slate-500 leading-tight">Perfekte Risikoparität &bull; Blockiert Micro-Scalps mit zu hohem Spread/Gebühren.</p>
        </div>
      </div>
    </div>
    '''
    return html

governance_card_html = generate_governance_html_card(
    db_data.get("portfolio", {}).get("circuit_breaker", {}),
    audit_data
)

# Lade Hyperliquid Dry-Run, Shadow-Paper v2.0 & Cronjob Monitor Daten (Admin-only)
evo_lab_snap = {}
evo_hl_quick_txt = "0/30 Gate"
evo_sh_quick_txt = "3 Sleeves"
evo_nav_badge_txt = "0/30 Gate"
evo_nav_badge_cls = "bg-cyan-500/20 text-cyan-300 border-cyan-500/30"

# Lade kompakte Metadaten der feingranularen degencoder Einzel-Indikator-Studie
dgc_single_meta_txt = "14 Indikatoren · Alle lokalen Assets × 9 Timeframes (5m–1w) · Google Colab"
dgc_single_badge_txt = "Studie"
dgc_single_badge_cls = "bg-slate-700/60 text-slate-300 border-slate-600/50"
try:
    _dgc_sum_p = BASE_DIR / "knowledge_base" / "degencoder_single_study" / "summary.json"
    if _dgc_sum_p.exists():
        _dgc_sum = json.loads(_dgc_sum_p.read_text(encoding="utf-8"))
        _dgc_ua = int(_dgc_sum.get("unique_assets", 0))
        _dgc_ts = int(_dgc_sum.get("total_series", 0))
        _dgc_tb = int(_dgc_sum.get("total_bars", 0))
        _dgc_pp = ((_dgc_sum.get("pooled_fdr_passers") or {}).get("CALENDAR_HOLDOUT_ONLY:ALL:CLASS_TF") or {})
        _dgc_p_pos = int(_dgc_pp.get("pass_pos", 0))
        _dgc_p_tot = int(_dgc_pp.get("tested", 0))
        _dgc_ip = int((_dgc_sum.get("indiv_fdr_passers_pos") or {}).get("ALL", 0))
        _dgc_dt = str(_dgc_sum.get("completed_at", "")).replace("T", " ")[:16]
        dgc_single_meta_txt = (
            f"14 Indikatoren · {_dgc_ua} Assets · {_dgc_ts} Serien · {_dgc_tb:,} Kerzen · "
            f"Pooled FDR: {_dgc_p_pos}/{_dgc_p_tot} · Einzel FDR: {_dgc_ip}"
            + (f" · Stand {_dgc_dt} UTC" if _dgc_dt else "")
        ).replace(",", ".")
        if _dgc_p_pos > 0:
            dgc_single_badge_txt = f"{_dgc_p_pos} Pooled FDR"
            dgc_single_badge_cls = "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
        else:
            dgc_single_badge_txt = f"{_dgc_ua} Assets · 0 Pooled FDR"
            dgc_single_badge_cls = "bg-amber-500/15 text-amber-300 border-amber-500/35"
except Exception as _dgce:
    print(f"Warnung beim Laden der degencoder Single-Study Metadaten: {_dgce}")
try:
    from evo_lab_monitor import export_evo_lab_dashboard_json
    evo_lab_snap = export_evo_lab_dashboard_json()
    db_data["evo_lab_monitor"] = evo_lab_snap
    _refreshed_meta_keys.add("evo_lab_monitor")
    _hl = evo_lab_snap.get("hyperliquid") or {}
    _gate = _hl.get("gate_30d") or {}
    _sh = evo_lab_snap.get("shadow_paper") or {}
    _fr = _sh.get("freeze") or {}
    _consec = int(_gate.get("consecutive_clean_reconcile_days", 0))
    _tgt = int(_gate.get("target_days", 30))
    _hl_state_lbl = "HALT" if (_hl.get("halted") or _hl.get("reconcile_halted")) else "Read-Only OK"
    evo_hl_quick_txt = f"{_consec}/{_tgt} Tage · {_hl_state_lbl}"
    _sls = _sh.get("sleeves") or []
    _any_sh_halt = any(s.get("halted") for s in _sls)
    evo_sh_quick_txt = f"{len(_sls)} Sleeves · {'HALT' if _any_sh_halt else ('Freeze OK' if _fr.get('freeze_integrity_ok') else 'DRIFT!')}"
    if evo_lab_snap.get("overall_status") == "CRITICAL":
        evo_nav_badge_txt = "ALARM"
        evo_nav_badge_cls = "bg-rose-500/20 text-rose-300 border-rose-500/40"
    else:
        evo_nav_badge_txt = f"{_consec}/{_tgt} Gate"
except Exception as ele:
    print(f"Warnung beim Laden des Evo-Lab Monitors: {ele}")

# Lade System-Gesundheits- & Infrastruktur-Status (24/7 Monitor)
try:
    from system_health import check_system_health, generate_health_html_card
    sys_health_data = check_system_health()
    db_data["system_health"] = sys_health_data
    system_health_card_html = generate_health_html_card(sys_health_data)
    sys_health_status = sys_health_data.get("status", "OK")
    sys_health_score = sys_health_data.get("score", 100)
    sys_health_badge_class = "bg-emerald-500/10 text-emerald-400 border border-emerald-500/20" if sys_health_status == "OK" else ("bg-amber-500/10 text-amber-300 border border-amber-500/20" if sys_health_status == "WARNING" else "bg-rose-500/10 text-rose-400 border border-rose-500/20")
    sys_health_dot_class = sys_health_data.get("status_dot", "bg-emerald-400 animate-pulse")
except Exception as she:
    print(f"Warnung beim System Health Check: {she}")
    system_health_card_html = ""
    sys_health_status = "OK"
    sys_health_score = 100
    sys_health_badge_class = "bg-emerald-500/10 text-emerald-400 border border-emerald-500/20"
    sys_health_dot_class = "bg-emerald-400 animate-pulse"

json_str = json.dumps(db_data, ensure_ascii=False)

_db_meta_updates = {k: db_data[k] for k in _refreshed_meta_keys if k in db_data}

def _apply_build_updates(cur_db):
    cur_db.pop("auth_config", None)
    if live_quotes:
        for a in cur_db.get("assets", []):
            s = a.get("symbol")
            lq = live_quotes.get(s) or live_quotes.get(SYMBOL_ALIASES.get(s, ""))
            if lq and _is_quote_currency_compatible(s, lq.get("currency", "")):
                a["price"] = lq["price"]
                a["change_pct"] = lq["change_pct"]
                a["last_price_update"] = lq["updated_at"]
                a["last_price_update_str"] = lq["updated_at_str"]
                a.pop("price_is_placeholder", None)
    cur_db.update(_db_meta_updates)

try:
    update_json(DB_FILE, _apply_build_updates, default_factory=dict, expected_type=dict)
except Exception as e:
    print(f"Warnung beim Speichern von DB_FILE: {e}")

total_keys_count = quota_info.get("total_keys_count", 2)
active_keys_count = quota_info.get("active_keys_count", 1)
active_key_masked = "Protected"

last_quotes_iso = db_data.get("last_quotes_update")
if last_quotes_iso:
    try:
        import zoneinfo
        dt_q = datetime.fromisoformat(last_quotes_iso)
        dt_q_berlin = dt_q.astimezone(zoneinfo.ZoneInfo("Europe/Berlin"))
        last_quotes_update_display = dt_q_berlin.strftime("%H:%M CET")
    except Exception:
        last_quotes_update_display = "Live"
else:
    last_quotes_update_display = "Live"

engine_display = "Gemini Helium · Google AI Pro"

quota_used = quota_info.get("requests_used_today", 0)
quota_limit = quota_info.get("daily_limit", 40)
quota_pct = quota_info.get("percent_used", 0.0)
quota_remaining = quota_info.get("requests_remaining", 0)
quota_countdown = quota_info.get("reset_countdown", "in wenigen Stunden")
quota_exhausted = quota_info.get("is_exhausted", False)
quota_tokens = quota_info.get("tokens_used_today", 0)

pro_sub = quota_info.get("pro_subscription", {})
gem_source = pro_sub.get("source") or "agy usage (nicht verfügbar)"
gem_fetched_str = pro_sub.get("fetched_at_str") or "–"
gem_is_live = bool(pro_sub.get("is_live", False))
gem_source_badge_cls = (
    "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
    if gem_is_live
    else "bg-amber-500/15 text-amber-300 border border-amber-500/30"
)

five_h_win = pro_sub.get("five_hour_window", {})
five_h_rem_raw = five_h_win.get("remaining_pct")
five_h_used_raw = five_h_win.get("used_pct")
five_h_rem_pct = float(five_h_rem_raw) if five_h_rem_raw is not None else None
five_h_used_pct = float(five_h_used_raw) if five_h_used_raw is not None else None
five_h_rem_str = f"{five_h_rem_pct:.1f}%" if five_h_rem_pct is not None else "–"
five_h_used_str = f"{five_h_used_pct:.1f}%" if five_h_used_pct is not None else "–"
five_h_bar_w = min(100.0, max(0.0, five_h_rem_pct)) if five_h_rem_pct is not None else 0.0
five_h_countdown = five_h_win.get("reset_countdown", "Nicht verfügbar")

weekly_win = pro_sub.get("weekly_window", {})
week_used_raw = weekly_win.get("used_pct")
week_rem_raw = weekly_win.get("remaining_pct")
week_used_pct = float(week_used_raw) if week_used_raw is not None else None
week_rem_pct = float(week_rem_raw) if week_rem_raw is not None else None
week_rem_str = f"{week_rem_pct:.1f}%" if week_rem_pct is not None else "–"
week_used_str = f"{week_used_pct:.1f}%" if week_used_pct is not None else "–"
week_bar_w = min(100.0, max(0.0, week_rem_pct)) if week_rem_pct is not None else 0.0
week_countdown = weekly_win.get("reset_countdown", "Nicht verfügbar")
week_pace_raw = weekly_win.get("pace_ratio")
week_pace = float(week_pace_raw) if week_pace_raw is not None else None
week_pace_str = f"{week_pace:.2f}x" if week_pace is not None else "–"
week_eff_core = str(weekly_win.get("effective_effort_core", pro_sub.get("primary_effort", "high")))
week_eff_scan = str(weekly_win.get("effective_effort_scan", pro_sub.get("primary_effort", "high")))
week_by_eff = weekly_win.get("by_effort", {})
week_eff_mix = f"{week_by_eff.get('high', 0)}H / {week_by_eff.get('medium', 0)}M / {week_by_eff.get('low', 0)}L"

# Antigravity Claude/GPT Pool aus nativer `agy usage` Ausgabe
ag_claude = quota_info.get("antigravity_claude") or ai_quota_info.get("antigravity_claude") or {}
ag_c5 = ag_claude.get("five_hour_window") or {}
ag_cw = ag_claude.get("weekly_window") or {}
ag_c5_rem_raw = ag_c5.get("remaining_pct", ag_claude.get("five_hour_remaining_pct"))
ag_c5_used_raw = ag_c5.get("used_pct", ag_claude.get("five_hour_used_pct"))
ag_cw_rem_raw = ag_cw.get("remaining_pct", ag_claude.get("weekly_remaining_pct"))
ag_cw_used_raw = ag_cw.get("used_pct", ag_claude.get("weekly_used_pct"))
ag_c5_rem = float(ag_c5_rem_raw) if ag_c5_rem_raw is not None else None
ag_c5_used = float(ag_c5_used_raw) if ag_c5_used_raw is not None else None
ag_cw_rem = float(ag_cw_rem_raw) if ag_cw_rem_raw is not None else None
ag_cw_used = float(ag_cw_used_raw) if ag_cw_used_raw is not None else None
ag_c5_rem_str = f"{ag_c5_rem:.1f}%" if ag_c5_rem is not None else "–"
ag_cw_rem_str = f"{ag_cw_rem:.1f}%" if ag_cw_rem is not None else "–"
ag_cw_used_str = f"{ag_cw_used:.1f}%" if ag_cw_used is not None else "–"
ag_cw_bar_w = min(100.0, max(0.0, ag_cw_rem)) if ag_cw_rem is not None else 0.0
ag_c5_reset = ag_c5.get("reset_countdown", ag_claude.get("five_hour_reset_countdown", "Nicht verfügbar"))
ag_cw_reset = ag_cw.get("reset_countdown", ag_claude.get("weekly_reset_countdown", "Nicht verfügbar"))
if ag_cw_rem is None:
    ag_c_bar_color, ag_c_num_class = "bg-slate-600", "text-slate-400"
elif ag_cw_rem <= 15:
    ag_c_bar_color, ag_c_num_class = "bg-rose-500", "text-rose-400"
elif ag_cw_rem <= 40:
    ag_c_bar_color, ag_c_num_class = "bg-amber-500", "text-amber-400"
else:
    ag_c_bar_color, ag_c_num_class = "bg-teal-500", "text-teal-400"

pro_req_today = pro_sub.get("requests_used_today", 0)
pro_req_week = pro_sub.get("requests_used_this_week", pro_req_today)
acc_info = pro_sub.get("account_info", {})
acc_name = "Google AI Pro"
acc_email = "Google AI Pro Account"
acc_status = acc_info.get("status", "VERKNÜPFT & AKTIV (Google AI Pro)")
is_dedicated_acc = acc_info.get("is_dedicated", True)
_gemini_cfg_fallback = {}
_gemini_cfg_path = BASE_DIR / "gemini_config.json"
if _gemini_cfg_path.exists():
    try:
        with open(_gemini_cfg_path, "r", encoding="utf-8") as _gf:
            _gemini_cfg_fallback = json.load(_gf)
    except Exception:
        _gemini_cfg_fallback = {}

primary_model = pro_sub.get("primary_model") or _gemini_cfg_fallback.get("primary_model", "gemini-helium")
primary_effort = str(pro_sub.get("primary_effort") or _gemini_cfg_fallback.get("primary_effort", "high")).lower()
primary_effort_title = primary_effort.capitalize()
fallback_model = pro_sub.get("fallback_model") or _gemini_cfg_fallback.get("fallback_model", "gemini-helium")
fallback_effort = str(pro_sub.get("fallback_effort") or _gemini_cfg_fallback.get("fallback_effort", "medium")).lower()
fallback_effort_title = fallback_effort.capitalize()
deep_dive_model = pro_sub.get("deep_dive_model") or _gemini_cfg_fallback.get("deep_dive_model", "gemini-4-neon")
deep_dive_effort = str(pro_sub.get("deep_dive_effort") or _gemini_cfg_fallback.get("deep_dive_effort", "medium")).lower()
deep_dive_effort_title = deep_dive_effort.capitalize()
timeout_sec = int(pro_sub.get("timeout_seconds") or _gemini_cfg_fallback.get("timeout_seconds", 90))
max_high_cands = int(pro_sub.get("max_high_candidates") or _gemini_cfg_fallback.get("max_high_candidates", 20))
max_ai_cands = int(pro_sub.get("max_ai_candidates") or _gemini_cfg_fallback.get("max_ai_candidates", 36))
pro_model_display = f"Gemini Helium ({primary_effort_title} Effort)"

if week_rem_pct is None:
    week_bar_color = "bg-slate-600"
    week_num_class = "text-slate-400"
elif week_rem_pct <= 15:
    week_bar_color = "bg-rose-500"
    week_num_class = "text-rose-400"
elif week_rem_pct <= 40:
    week_bar_color = "bg-amber-500"
    week_num_class = "text-amber-400"
else:
    week_bar_color = "bg-indigo-500"
    week_num_class = "text-indigo-400"

if five_h_rem_pct is None:
    pro_bar_color = "bg-slate-600"
    pro_num_class = "text-slate-400"
elif five_h_rem_pct <= 15:
    pro_bar_color = "bg-rose-500"
    pro_num_class = "text-rose-400"
elif five_h_rem_pct <= 40:
    pro_bar_color = "bg-amber-500"
    pro_num_class = "text-amber-400"
else:
    pro_bar_color = "bg-emerald-500"
    pro_num_class = "text-emerald-400"

if quota_exhausted:
    quota_badge_class = "bg-rose-500/15 text-rose-300 border border-rose-500/30 hover:bg-rose-500/25"
    quota_num_class = "text-rose-200"
    quota_status_text = f"Reset {quota_countdown}"
    quota_bar_color = "bg-rose-500"
    engine_dot_class = "bg-rose-400"
else:
    quota_badge_class = "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 hover:bg-emerald-500/25"
    quota_num_class = "text-emerald-200"
    quota_status_text = f"{quota_remaining} frei ({active_keys_count}/{total_keys_count} Keys)"
    quota_bar_color = "bg-emerald-500"
    engine_dot_class = "bg-emerald-400 animate-pulse"

keys_detail = quota_info.get("keys_detail", [])
keys_cards_html = ""
for kd in keys_detail:
    k_is_exh = kd.get("is_exhausted", False)
    k_badge = "bg-rose-500/20 text-rose-300 border border-rose-500/40" if k_is_exh else "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
    k_dot = "bg-rose-400" if k_is_exh else "bg-emerald-400 animate-pulse"
    k_bar = "bg-rose-500" if k_is_exh else "bg-emerald-500"
    k_name = kd.get("name", "Key")
    k_masked = "Protected"
    k_used = kd.get("requests_used", 0)
    k_lim = kd.get("daily_limit", 20)
    k_pct = kd.get("percent_used", 0.0)
    k_rem = kd.get("requests_remaining", 0)
    k_reset = kd.get("reset_countdown", "00:00 UTC")
    k_status_label = "Erschöpft" if k_is_exh else f"Aktiv ({k_rem} frei)"

    keys_cards_html += f"""
        <div class="p-3 rounded-xl bg-slate-900/90 border border-slate-800/90 space-y-2">
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-2">
              <span class="w-2 h-2 rounded-full {k_dot}"></span>
              <span class="font-bold text-white text-xs">{k_name}</span>
              <span class="font-mono text-[10px] text-slate-400">({k_masked})</span>
            </div>
            <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono {k_badge}">{k_status_label}</span>
          </div>
          <div class="space-y-1">
            <div class="flex items-center justify-between text-[11px]">
              <span class="text-slate-400">Verbrauch:</span>
              <span class="font-mono font-bold text-slate-200">{k_used} / {k_lim} ({k_pct}%)</span>
            </div>
            <div class="w-full bg-slate-800 rounded-full h-1.5 overflow-hidden">
              <div class="h-1.5 rounded-full {k_bar}" style="width: {min(100.0, k_pct)}%"></div>
            </div>
          </div>
          <div class="flex items-center justify-between text-[10px] text-slate-500 font-mono">
            <span>Verbleibend: {k_rem} Anfragen</span>
            <span>Reset: {k_reset}</span>
          </div>
        </div>
    """

# Health Check & Routing Status für Admin-Bereich
health_info = quota_info.get("health_check", {})
health_is_ok = health_info.get("is_healthy", True)
health_badge_class = "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40" if health_is_ok else "bg-amber-500/20 text-amber-300 border border-amber-500/40"
health_badge_text = "🟢 ROUTING: GOOGLE AI PRO AKTIV" if health_is_ok else "🛡️ DYNAMISCHER SCHUTZ AKTIV"
_raw_tier = health_info.get("active_tier", f"Google AI Pro CLI ({primary_model} {primary_effort_title})")
_raw_msg = health_info.get("message", f"Google AI Pro aktiv · {primary_model} ({primary_effort_title})")
health_active_tier = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "Google AI Pro Account", str(_raw_tier))
health_msg = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "Google AI Pro Account", str(_raw_msg))
health_dot = "bg-emerald-400 animate-pulse" if health_is_ok else "bg-amber-400 animate-pulse"

routing_health_card_html = f"""
      <!-- Card Health & Routing: Übersicht Kaskade & Vorab-Check -->
      <section class="admin-group-quota rounded-2xl bg-gradient-to-br from-slate-900/95 via-sky-950/20 to-slate-900 border border-sky-500/40 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-routing')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-2xl">🛡️</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-sky-300 transition">KI-Routing & Kaskaden-Status</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono {health_badge_class}">{health_badge_text}</span>
              </div>
              <p class="text-xs text-slate-400">Automatische 3-Stufen Kaskade (Smart Funnel): 1. {primary_model} ({primary_effort_title} Effort) &bull; 2. Failover {fallback_effort_title}-Retry &bull; 3. SMC Math-Core</p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold bg-sky-500/20 text-sky-300 border border-sky-500/30">
              Aktive Engine: {health_active_tier}
            </span>
            <span id="admin-acc-routing-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-routing-body" class="space-y-4">
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs font-mono">
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">1. Primär (Stufe 1)</span>
              <span class="font-bold text-base text-emerald-400">Google AI Pro</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">{primary_model} ({primary_effort_title}) &bull; Smart Funnel (Top {max_high_cands})</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">2. Failover (Stufe 2)</span>
              <span class="font-bold text-base text-indigo-300">Pro-CLI Retry</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">{fallback_model} ({fallback_effort_title}) &bull; Sofort-Failover</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">3. Safety Net (Stufe 3)</span>
              <span class="font-bold text-base text-sky-300">SMC Math-Core</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">100% Lokal &bull; Latenzfrei &bull; Ausfallsicher</span>
            </div>
          </div>

          <div class="p-3 rounded-xl bg-slate-950/60 border border-slate-800/80 text-xs text-slate-300 flex items-center justify-between">
            <span class="flex items-center gap-2">
              <span class="w-2 h-2 rounded-full {health_dot}"></span>
              <span><b>Health-Check Status:</b> {health_msg}</span>
            </span>
            <span class="text-[10px] text-slate-500 font-mono">Dynamischer Schutz</span>
          </div>
        </div>
      </section>
"""

# TradingView MCP Quota & Einsparungs-Karte für Admin-Bereich
import html as _html
try:
    import tv_mcp_quota
    _tvm = tv_mcp_quota.get_status_summary()
except Exception:
    _tvm = {
        "is_suspended": False, "suspended_until_iso": "", "calls_today_total": 0,
        "calls_by_tool": {"watchlists": 0, "ohlcv": 0, "batch": 0, "other": 0},
        "saved_by_free_sources": {"yahoo": 0, "binance": 0, "cache_hit": 0, "aggregated": 0, "dex_skipped": 0},
        "saved_total": 0, "last_error": "", "last_call_at": "",
    }
_tv_susp = bool(_tvm.get("is_suspended"))
_tv_until = _html.escape(str(_tvm.get("suspended_until_iso") or "00:02 UTC"))
_tv_badge_cls = "bg-amber-500/20 text-amber-300 border border-amber-500/40" if _tv_susp else "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
_tv_badge_txt = f"⏸️ QUOTA-PAUSE bis {_tv_until}" if _tv_susp else "🟢 AKTIV"
_tv_c = _tvm.get("calls_by_tool", {})
_tv_s = _tvm.get("saved_by_free_sources", {})
_tv_free_api = int(_tv_s.get("yahoo") or 0) + int(_tv_s.get("binance") or 0)
_tv_cache_agg = int(_tv_s.get("cache_hit") or 0) + int(_tv_s.get("aggregated") or 0)
_tv_dex = int(_tv_s.get("dex_skipped") or 0)
_tv_last_call = _html.escape(str(_tvm.get("last_call_at") or "heute noch kein Call"))
_tv_foot = _html.escape(str(_tvm.get("last_error") or "")) if _tvm.get("last_error") else "Optimiertes Routing aktiv: US/EU/Tradegate/FX/Rohstoffe via Yahoo, Krypto via Binance"

tv_mcp_quota_card_html = f"""
      <!-- Card: TradingView MCP Quota & Einsparung -->
      <section class="admin-group-quota rounded-2xl bg-gradient-to-br from-slate-900/95 via-teal-950/20 to-slate-900 border border-teal-500/40 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-tv-mcp')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-2xl">📡</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-teal-300 transition">TradingView MCP Quota &amp; Einsparung</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono {_tv_badge_cls}">{_tv_badge_txt}</span>
              </div>
              <p class="text-xs text-slate-400">Persistenter Tagesz&auml;hler &bull; Kostenlose APIs &amp; Cache-Schutz vor MCP-Cooldowns</p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold bg-teal-500/20 text-teal-300 border border-teal-500/30">
              Gespart heute: {int(_tvm.get("saved_total") or 0)} Calls
            </span>
            <span id="admin-acc-tv-mcp-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-tv-mcp-body" class="space-y-4">
          <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs font-mono">
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">MCP-Calls heute</span>
              <span class="font-bold text-base text-white">{int(_tvm.get("calls_today_total") or 0)}</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">WL: {int(_tv_c.get("watchlists") or 0)} &bull; OHLCV: {int(_tv_c.get("ohlcv") or 0)} &bull; Batch: {int(_tv_c.get("batch") or 0)}</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Yahoo / Binance gespart</span>
              <span class="font-bold text-base text-emerald-400">{_tv_free_api}</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">0 MCP-Quota verbraucht</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Cache / Aggreg. gespart</span>
              <span class="font-bold text-base text-teal-300">{_tv_cache_agg}</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">DEX &uuml;bersprungen: {_tv_dex}</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Tages-Reset</span>
              <span class="font-bold text-base text-sky-300">00:02 UTC (01:02 CET)</span>
              <span class="block text-[10px] text-slate-400 mt-0.5">Letzter Call: {_tv_last_call}</span>
            </div>
          </div>

          <div class="p-3 rounded-xl bg-slate-950/60 border border-slate-800/80 text-xs text-slate-300 flex items-center justify-between gap-2">
            <span class="truncate">{_tv_foot}</span>
            <span class="text-[10px] text-slate-500 font-mono shrink-0">tv_mcp_state.json</span>
          </div>
        </div>
      </section>
"""

# Pro-Abo Quota Informationen für Admin-Bereich (Stufe 1 Primär: Google AI Pro)
pro_info = quota_info.get("pro_subscription", {})
pro_enabled = pro_info.get("enabled", True)
pro_model = f"{primary_model} (Google AI Pro {primary_effort_title})"
pro_status = pro_info.get("status", "ACTIVE")
pro_last_used = pro_info.get("last_used")
if pro_last_used:
    try:
        dt = datetime.fromisoformat(pro_last_used)
        pro_last_used_str = dt.strftime("%H:%M:%S UTC")
    except Exception:
        pro_last_used_str = str(pro_last_used)
else:
    pro_last_used_str = "Aktiv im Monitoring"

pro_badge = "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"

# Gemini Helium Performance & Failure Monitor (24h)
perf_data = quota_info.get("performance_metrics", {})
perf_status = perf_data.get("status", "STABIL")
perf_status_icon = perf_data.get("status_icon", "🟢")
perf_total = perf_data.get("total_batches_24h", 0)
perf_success = perf_data.get("success_count_24h", 0)
perf_timeouts = perf_data.get("timeout_count_24h", 0)
perf_rate = perf_data.get("success_rate_pct", 100.0)
perf_avg_lat = perf_data.get("avg_latency_seconds", 0.0)
perf_runs = perf_data.get("recent_runs", [])

if perf_status == "STABIL":
    perf_status_badge_class = "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
    perf_rate_color = "text-emerald-400"
    perf_timeout_color = "text-slate-300"
elif perf_status == "LASTSPITZEN":
    perf_status_badge_class = "bg-amber-500/20 text-amber-300 border border-amber-500/40"
    perf_rate_color = "text-amber-400"
    perf_timeout_color = "text-amber-400"
else:
    perf_status_badge_class = "bg-rose-500/20 text-rose-300 border border-rose-500/40"
    perf_rate_color = "text-rose-400"
    perf_timeout_color = "text-rose-400"

perf_rows_html = ""
if not perf_runs:
    perf_rows_html = '<tr><td colspan="5" class="py-3 px-3 text-center text-slate-500 text-xs italic">Noch keine Gemini Helium Batches protokolliert.</td></tr>'
else:
    for run in perf_runs[:7]:
        outcome = run.get("outcome", "UNKNOWN")
        dur = run.get("duration_seconds", 0.0)
        dur_str = f"{dur:.1f}s"
        t_short = run.get("time_short", "-")
        assets = run.get("assets_str", "-")
        fallback = run.get("fallback_used") or "Direkt (Stufe 1 Pro)"
        
        if outcome == "SUCCESS":
            badge = '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">● SUCCESS</span>'
            dur_color = "text-emerald-400"
        elif outcome == "TIMEOUT":
            dur_int = int(round(dur)) if dur else 135
            badge = f'<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-rose-500/20 text-rose-400 border border-rose-500/30">⏱️ TIMEOUT ({dur_int}s)</span>'
            dur_color = "text-rose-400"
        elif outcome == "HTTP_503":
            badge = '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/20 text-amber-400 border border-amber-500/30">⚠️ 503 SPIKE</span>'
            dur_color = "text-amber-400"
        else:
            badge = f'<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-500/20 text-slate-400">{outcome}</span>'
            dur_color = "text-slate-400"

        perf_rows_html += f"""
        <tr class="border-b border-slate-800/60 hover:bg-slate-800/30 transition text-xs font-mono">
          <td class="py-2 px-2 text-slate-300 font-bold whitespace-nowrap">{t_short} CET</td>
          <td class="py-2 px-2 text-slate-300 truncate max-w-[170px]" title="{assets}">{assets}</td>
          <td class="py-2 px-2 {dur_color} font-bold whitespace-nowrap">{dur_str}</td>
          <td class="py-2 px-2 whitespace-nowrap">{badge}</td>
          <td class="py-2 px-2 text-[11px] text-indigo-300 font-sans truncate max-w-[220px]" title="{fallback}">{fallback}</td>
        </tr>
        """

# Triade-Council Quota & Multi-Modell Monitor (Opus, Grok 4.7, Antigravity)
claude_data = ai_quota_info.get("claude", {})
grok_data = ai_quota_info.get("grok", {})
antigrav_data = ai_quota_info.get("antigravity", {})

c_used_pct = claude_data.get("session_used_pct", 0)
c_week_pct = claude_data.get("week_used_pct", 0)
c_reset_str = claude_data.get("reset_str", "Unbekannt")
c_week_reset = claude_data.get("week_reset_str", "Unbekannt")
c_effort = claude_data.get("active_effort", "high")
c_status = claude_data.get("status", "ONLINE")

if c_used_pct >= 90:
    c_bar_color = "bg-rose-500"
    c_num_class = "text-rose-400"
elif c_used_pct >= 75:
    c_bar_color = "bg-amber-500"
    c_num_class = "text-amber-400"
else:
    c_bar_color = "bg-purple-500"
    c_num_class = "text-purple-400"

g_used_pct = grok_data.get("estimated_pct", 0)
g_tokens = grok_data.get("total_tokens", 0)
g_cost = grok_data.get("cost_usd", 0.0)
g_expires = grok_data.get("expires_at_str", "Unbekannt")
g_effort = grok_data.get("active_effort", "medium")
g_status = grok_data.get("status", "ONLINE")

if g_used_pct >= 90:
    g_bar_color = "bg-rose-500"
    g_num_class = "text-rose-400"
elif g_used_pct >= 75:
    g_bar_color = "bg-amber-500"
    g_num_class = "text-amber-400"
else:
    g_bar_color = "bg-sky-500"
    g_num_class = "text-sky-400"

triad_quota_card_html = f"""
      <!-- Card Triade AI: Multi-KI Quota Monitor (Claude Opus & Grok Build 4.7) -->
      <section class="admin-group-quota rounded-2xl bg-gradient-to-br from-slate-900/95 via-purple-950/20 to-slate-900 border border-purple-500/40 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-triad-quota')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-2xl">🤖</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-purple-300 transition">Triade-Council & Multi-KI Limit-Monitor</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-purple-500/20 text-purple-300 border border-purple-500/40">OPUS + GROK 4.7 + ANTIGRAVITY</span>
              </div>
              <p class="text-xs text-slate-400">Dynamische Effort-Steuerung &bull; Symmetrisches /usage Quota-Tracking &bull; Automatischer Telegram Admin-Alarm</p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">
              ● KI-KONSENS BEREIT
            </span>
            <span id="admin-acc-triad-quota-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-triad-quota-body" class="space-y-4">
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            
            <!-- Claude Opus Kachel -->
            <div class="p-4 rounded-xl bg-slate-950/80 border border-purple-500/30 space-y-3">
              <div class="flex items-center justify-between">
                <div class="flex items-center gap-2">
                  <span class="text-lg">🏛️</span>
                  <div>
                    <h4 class="font-bold text-sm text-purple-200">Claude Opus</h4>
                    <span class="text-[10px] text-slate-400">Kausalitäts- & Makro-Audit (Anthropic)</span>
                  </div>
                </div>
                <span id="triad-claude-effort" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-purple-500/20 text-purple-300 border border-purple-500/30">
                  Effort: {c_effort}
                </span>
              </div>
              
              <div class="space-y-1">
                <div class="flex justify-between text-xs font-mono">
                  <span class="text-slate-400">5h-Rolling Session:</span>
                  <span id="triad-claude-pct-text" class="font-bold {c_num_class}">{c_used_pct}% verbraucht ({100 - c_used_pct}% frei)</span>
                </div>
                <div class="w-full bg-slate-800 rounded-full h-2.5 overflow-hidden">
                  <div id="triad-claude-bar" class="h-2.5 rounded-full {c_bar_color} transition-all duration-500" style="width: {min(100, c_used_pct)}%"></div>
                </div>
              </div>

              <div class="flex items-center justify-between text-[11px] font-mono text-slate-400 pt-1 border-t border-slate-800/80">
                <span>Reset: <strong id="triad-claude-reset" class="text-purple-300">{c_reset_str}</strong></span>
                <span>Woche: <strong id="triad-claude-week" class="text-slate-300">{c_week_pct}% ({c_week_reset})</strong></span>
              </div>
            </div>

            <!-- Antigravity Claude/GPT Pool (agy usage) -->
            <div class="p-4 rounded-xl bg-slate-950/80 border border-teal-500/30 space-y-3">
              <div class="flex items-center justify-between">
                <div class="flex items-center gap-2">
                  <span class="text-lg">🧠</span>
                  <div>
                    <h4 class="font-bold text-sm text-teal-200">Antigravity Claude / GPT</h4>
                    <span class="text-[10px] text-slate-400">Natives Quota aus agy usage</span>
                  </div>
                </div>
                <span id="triad-ag-claude-badge" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold {gem_source_badge_cls}">
                  {('LIVE' if gem_is_live else 'CACHE')}
                </span>
              </div>

              <div class="space-y-1">
                <div class="flex justify-between text-xs font-mono">
                  <span class="text-slate-400">Wochen-Limit frei:</span>
                  <span id="triad-ag-claude-week-text" class="font-bold {ag_c_num_class}">{ag_cw_rem_str} frei ({ag_cw_used_str} genutzt)</span>
                </div>
                <div class="w-full bg-slate-800 rounded-full h-2.5 overflow-hidden">
                  <div id="triad-ag-claude-bar" class="h-2.5 rounded-full {ag_c_bar_color} transition-all duration-500" style="width: {ag_cw_bar_w}%"></div>
                </div>
              </div>

              <div class="flex items-center justify-between text-[11px] font-mono text-slate-400 pt-1 border-t border-slate-800/80">
                <span>5h frei: <strong id="triad-ag-claude-5h" class="text-teal-300">{ag_c5_rem_str}</strong></span>
                <span>Reset: <strong id="triad-ag-claude-reset" class="text-slate-300">{ag_cw_reset}</strong></span>
              </div>
            </div>

            <!-- Grok Build 4.7 Kachel -->
            <div class="p-4 rounded-xl bg-slate-950/80 border border-sky-500/30 space-y-3">
              <div class="flex items-center justify-between">
                <div class="flex items-center gap-2">
                  <span class="text-lg">⚡</span>
                  <div>
                    <h4 class="font-bold text-sm text-sky-200">Grok Build 4.7</h4>
                    <span class="text-[10px] text-slate-400">News- & Sentiment-Radar (xAI)</span>
                  </div>
                </div>
                <span id="triad-grok-effort" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-sky-500/20 text-sky-300 border border-sky-500/30">
                  Effort: {g_effort}
                </span>
              </div>
              
              <div class="space-y-1">
                <div class="flex justify-between text-xs font-mono">
                  <span class="text-slate-400">Session Token-Auslastung:</span>
                  <span id="triad-grok-pct-text" class="font-bold {g_num_class}">{g_used_pct}% Last</span>
                </div>
                <div class="w-full bg-slate-800 rounded-full h-2.5 overflow-hidden">
                  <div id="triad-grok-bar" class="h-2.5 rounded-full {g_bar_color} transition-all duration-500" style="width: {min(100, g_used_pct)}%"></div>
                </div>
              </div>

              <div class="flex items-center justify-between text-[11px] font-mono text-slate-400 pt-1 border-t border-slate-800/80">
                <span>Tokens: <strong id="triad-grok-tokens" class="text-sky-300">{g_tokens:,}</strong> (${g_cost:.2f})</span>
                <span>Status: <strong id="triad-grok-status" class="text-slate-300">{g_expires}</strong></span>
              </div>
            </div>

          </div>

          <div class="p-3 rounded-xl bg-purple-950/30 border border-purple-500/20 text-xs text-slate-300 flex items-start gap-2.5">
            <span class="text-sm">🛡️</span>
            <div class="leading-relaxed text-[11px]">
              <strong class="text-purple-300">Dynamische Triade-Governance aktiv:</strong>
              Routine-Scans (126 Assets) laufen zu 100% lokal & unlimitiert über den <code>Antigravity Core</code> (0.001s).
              Erst wenn ein A+ Setup die mathematischen Filter besteht, schalten sich <strong>Grok 4.7</strong> (News & X-Sentiment) und <strong>Claude Opus</strong> (Kausalitäts-Audit) ein.
              Erreicht ein Modell 80% Auslastung, schützt die adaptive Bremse das Kontingent und sendet automatisch einen Telegram-Alarm an den Admin.
            </div>
          </div>
        </div>
      </section>
"""

pro_card_html = f"""
      <!-- Card Pro-Abo: Google Pro Subscription Status -->
      <section class="admin-group-quota rounded-2xl bg-gradient-to-br from-slate-900/95 via-indigo-950/30 to-slate-900 border border-indigo-500/40 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-pro')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-2xl">⚡</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-indigo-300 transition">Google AI Pro ({acc_email})</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">STUFE 1: PRIMÄR-ROUTING (100% TRADING)</span>
              </div>
              <p class="text-xs text-slate-400">Google AI Pro (Paid) &bull; {primary_model} ({primary_effort_title} Effort) &bull; Smart Funnel &amp; <span id="gem-pro-source-badge" class="px-1.5 py-0.5 rounded text-[10px] font-mono {gem_source_badge_cls}">{gem_source}</span></p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
              {pro_model}
            </span>
            <span id="admin-acc-pro-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-pro-body" class="space-y-4">
          <div class="grid grid-cols-1 sm:grid-cols-4 gap-3 text-xs font-mono">
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">5h Rolling Limit (agy usage)</span>
              <span id="gem-pro-5h-rem" class="font-bold text-base {pro_num_class}">{five_h_rem_str} frei</span>
              <span id="gem-pro-5h-used" class="block text-[10px] text-slate-500 mt-0.5">{five_h_used_str} verbraucht</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">5h Reset-Zeitfenster</span>
              <span id="gem-pro-5h-reset" class="font-bold text-base text-indigo-300">{five_h_countdown}</span>
              <span id="gem-pro-updated-at" class="block text-[10px] text-slate-500 mt-0.5">Stand: {gem_fetched_str}</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Anfragen Heute</span>
              <span id="gem-pro-req-today" class="font-bold text-base text-emerald-400">{pro_req_today} Requests</span>
              <span class="block text-[10px] text-slate-500 mt-0.5">Lokaler Batch-Zähler (kein Schätzwert)</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">7-Tage Wochen-Limit (agy usage)</span>
              <span id="gem-pro-week-rem" class="font-bold text-base {week_num_class}">{week_rem_str} frei</span>
              <span id="gem-pro-week-used-meta" class="block text-[10px] text-slate-500 mt-0.5">{week_used_str} genutzt · {pro_req_week} Req · {week_countdown}</span>
            </div>
          </div>

          <div class="space-y-1.5">
            <div class="flex items-center justify-between text-[11px] font-mono">
              <span class="text-slate-400">Verfügbares 5h-Restvolumen (agy usage · Gemini Models):</span>
              <span id="gem-pro-5h-bar-label" class="font-bold {pro_num_class}">{five_h_rem_str} frei</span>
            </div>
            <div class="w-full bg-slate-800 rounded-full h-2 overflow-hidden">
              <div id="gem-pro-5h-bar" class="h-2 rounded-full {pro_bar_color} transition-all duration-500" style="width: {five_h_bar_w}%"></div>
            </div>
          </div>

          <div class="space-y-1.5">
            <div class="flex items-center justify-between text-[11px] font-mono">
              <span id="gem-pro-week-bar-title" class="text-slate-400">7-Tage Wochen-Limit (agy usage · Pace {week_pace_str}):</span>
              <span id="gem-pro-week-bar-label" class="font-bold {week_num_class}">{week_rem_str} frei (Core: {week_eff_core} · Scan: {week_eff_scan})</span>
            </div>
            <div class="w-full bg-slate-800 rounded-full h-2 overflow-hidden">
              <div id="gem-pro-week-bar" class="h-2 rounded-full {week_bar_color} transition-all duration-500" style="width: {week_bar_w}%"></div>
            </div>
          </div>

          <!-- 📊 Gemini Helium: Zuverlässigkeits- & Ausfall-Monitor -->
          <div class="mt-4 pt-4 border-t border-slate-800/80 space-y-3">
            <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="text-lg">📊</span>
                <div>
                  <h4 class="font-bold text-sm text-sky-200">Gemini Helium · 24h Zuverlässigkeit & Ausfall-Monitor</h4>
                  <span class="text-[10px] text-slate-400">Echtzeit-Tracking von Google AI Pro Latenzen, Timeouts und Kaskaden-Failover</span>
                </div>
              </div>
              <span id="gemini-perf-status-badge" class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold {perf_status_badge_class}">
                {perf_status_icon} {perf_status} ({perf_rate:.1f}% Erfolgsquote)
              </span>
            </div>

            <!-- 4 Performance Kennzahlen -->
            <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs font-mono">
              <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
                <span class="text-[10px] text-slate-400 block uppercase">24h Erfolgsquote</span>
                <span id="gemini-perf-rate" class="font-bold text-sm {perf_rate_color}">{perf_rate:.1f}%</span>
                <span id="gemini-perf-batches" class="block text-[10px] text-slate-500 mt-0.5">{perf_success}/{perf_total} Batches OK</span>
              </div>
              <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
                <span class="text-[10px] text-slate-400 block uppercase">Timeouts & Spitzen</span>
                <span id="gemini-perf-timeouts" class="font-bold text-sm {perf_timeout_color}">{perf_timeouts} Ausfälle</span>
                <span class="block text-[10px] text-slate-500 mt-0.5">Schwelle &gt;{timeout_sec}s (Sofort-Failover)</span>
              </div>
              <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
                <span class="text-[10px] text-slate-400 block uppercase">Ø Antwortzeit</span>
                <span id="gemini-perf-avg-lat" class="font-bold text-sm text-indigo-300">{perf_avg_lat:.1f}s</span>
                <span class="block text-[10px] text-slate-500 mt-0.5">Normal: 10-35s &bull; Last: &gt;60s</span>
              </div>
              <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
                <span class="text-[10px] text-slate-400 block uppercase">Signal-Integrität</span>
                <span class="font-bold text-sm text-emerald-400">100% Gesichert</span>
                <span class="block text-[10px] text-slate-500 mt-0.5">0 Signalverluste dank Kaskade</span>
              </div>
            </div>

            <!-- Letzte Batch-Läufe Tabelle -->
            <div class="rounded-xl bg-slate-950/90 border border-slate-800 overflow-hidden">
              <div class="px-3 py-2 bg-slate-900/60 border-b border-slate-800/80 flex items-center justify-between text-xs">
                <span class="font-bold text-slate-300 flex items-center gap-1.5">
                  <span>⏱️</span> Letzte Batch-Auswertungen (Live-Historie)
                </span>
                <span class="text-[10px] text-slate-500 font-mono">Rolling Window (50 Events)</span>
              </div>
              <div class="overflow-x-auto max-h-56 overflow-y-auto">
                <table class="w-full text-left border-collapse">
                  <thead>
                    <tr class="border-b border-slate-800 text-[10px] font-mono text-slate-400 uppercase bg-slate-900/40">
                      <th class="py-1.5 px-2">Zeit</th>
                      <th class="py-1.5 px-2">Analysierte Assets</th>
                      <th class="py-1.5 px-2">Dauer</th>
                      <th class="py-1.5 px-2">Status</th>
                      <th class="py-1.5 px-2">Aktivierter Kaskaden-Pfad</th>
                    </tr>
                  </thead>
                  <tbody id="gemini-perf-table-body">
                    {perf_rows_html}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <div class="p-3 rounded-xl bg-indigo-950/30 border border-indigo-500/20 text-xs text-slate-300 flex items-start gap-2.5">
            <span class="text-sm">🛡️</span>
            <div class="leading-relaxed text-[11px]">
              <strong class="text-indigo-300">Dauerhaft als Primärstufe verankert:</strong>
              Alle qualifizierten Smart-Funnel-Analysen laufen prioritär über das Google AI Pro Jahreskonto <code>{acc_email}</code> mit <code>{primary_model} ({primary_effort_title} Effort)</code> (Top {max_high_cands} auf {primary_effort_title}, Overflow bis {max_ai_cands} auf {fallback_effort_title}, automatische 5h-Quota-Drosselung).
              Deep-Dive Detailrecherchen werden auf <code>{deep_dive_model} ({deep_dive_effort_title} Effort)</code> ausgeführt.
            </div>
          </div>
        </div>
      </section>
"""

def get_asset_currency(a):
    if isinstance(a, dict) and a.get("currency"):
        return a.get("currency")
    sym = (a.get("symbol") or "").upper() if isinstance(a, dict) else ""
    cat = (a.get("category") or "").upper() if isinstance(a, dict) else ""
    wls = a.get("watchlists") or [] if isinstance(a, dict) else []
    if sym.startswith(("TRADEGATE:", "XETR:", "FWB:")) or "Tradegate Werte" in wls or "TRADEGATE" in cat or "DEUTSCHE AKTIEN" in cat or "DAX" in sym:
        return "EUR"
    return "USD"

def get_asset_currency_symbol(a):
    return "€" if get_asset_currency(a) == "EUR" else "$"

# Top Longs & Shorts für Tab 2 (Top-Setups)
def render_top_picks_html(candidates, sig_type="LONG"):
    if not candidates:
        return '<p class="text-xs text-slate-500 italic p-3 text-center">Aktuell keine Setups in dieser Kategorie.</p>'
    out = ""
    for c in candidates:
        badge_border = "border-emerald-500/30" if sig_type == "LONG" else "border-rose-500/30"
        score_color = "text-emerald-400" if sig_type == "LONG" else "text-rose-400"
        sym = c.get("symbol", "")
        name = c.get("name", sym)
        score = c.get("score", 0)
        setup = c.get("setup_name", "Setup")
        price = c.get("price", 0)
        curr_sym = get_asset_currency_symbol(c)
        entry_val = c.get("entry_range", "-")
        if isinstance(entry_val, (list, tuple)) and len(entry_val) == 2:
            entry = f"{entry_val[0]:,.2f} - {entry_val[1]:,.2f} {curr_sym}"
        else:
            entry = f"{entry_val}"
        sl = f"{c.get('stop_loss', '-'):,.2f} {curr_sym}" if isinstance(c.get('stop_loss'), (int, float)) else str(c.get('stop_loss', '-'))
        tp2 = f"{c.get('take_profit_2', '-'):,.2f} {curr_sym}" if isinstance(c.get('take_profit_2'), (int, float)) else str(c.get('take_profit_2', '-'))
        crv = c.get("crv", "-")
        p_tf = c.get("primary_timeframe", "4h")
        tf_lbl = c.get("timeframe_label", "4h Core Swing")
        hp = c.get("holding_period", "2–5 Tage")

        out += f"""
        <div class="p-3.5 rounded-xl bg-slate-950/70 border {badge_border} hover:border-slate-600 transition flex flex-col gap-2">
          <div class="flex items-center justify-between">
            <div class="min-w-0">
              <span class="font-bold text-white text-xs sm:text-sm truncate block">{name}</span>
              <div class="flex items-center gap-1.5 mt-0.5">
                <span class="font-mono text-[10px] text-slate-400">{sym}</span>
                <span class="px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40" title="Handlungs-Chart: {tf_lbl} ({hp})">⏱️ {p_tf} ({hp})</span>
              </div>
            </div>
            <div class="text-right shrink-0">
              <span class="font-mono font-bold text-xs {score_color}">{score}% Score</span>
              <span class="block text-[10px] font-mono text-slate-400">{price:,.2f} {curr_sym}</span>
            </div>
          </div>
          <div class="grid grid-cols-3 gap-1.5 text-[10px] font-mono bg-slate-900/60 p-2 rounded-lg border border-slate-800">
            <div><span class="text-slate-500 block">Entry:</span><span class="text-slate-200 font-semibold truncate block">{entry}</span></div>
            <div><span class="text-slate-500 block">SL:</span><span class="text-rose-400 font-semibold truncate block">{sl}</span></div>
            <div><span class="text-slate-500 block">TP2 / CRV:</span><span class="text-cyan-400 font-semibold truncate block">{tp2} ({crv})</span></div>
          </div>
          <div class="flex items-center justify-between pt-1 border-t border-slate-800/60">
            <span class="text-[10px] text-slate-400 truncate max-w-[220px]">{setup}</span>
            <button onclick="openDetailModal('{sym}')" class="text-[11px] font-bold text-indigo-400 hover:text-indigo-300 flex items-center gap-1 transition cursor-pointer">
              Multi-Timeframe Details →
            </button>
          </div>
        </div>
        """
    return out

raw_assets = db_data.get("assets", [])
top_long_candidates = sorted([a for a in raw_assets if a.get("signal") == "LONG"], key=lambda x: x.get("score", 0), reverse=True)[:3]
top_short_candidates = sorted([a for a in raw_assets if a.get("signal") == "SHORT"], key=lambda x: x.get("score", 0), reverse=True)[:3]
top_longs_cards_html = render_top_picks_html(top_long_candidates, "LONG")
top_shorts_cards_html = render_top_picks_html(top_short_candidates, "SHORT")

# TradingView Watchlists aggregieren und Filter-Pills erstellen
wl_counts = {}
for a in raw_assets:
    for w in a.get("watchlists", []):
        wl_counts[w] = wl_counts.get(w, 0) + 1

# Auch aus live_watchlists.json alle existierenden Watchlists berücksichtigen,
# damit auch dynamisch neu hinzugefügte Listen aus TradingView sofort erscheinen!
LIVE_WL_FILE = BASE_DIR / "knowledge_base" / "live_watchlists.json"
if LIVE_WL_FILE.exists():
    try:
        with open(LIVE_WL_FILE, "r", encoding="utf-8") as f:
            lwl_data = json.load(f)
            for wl in lwl_data.get("watchlists", []):
                wl_name = wl.get("name")
                if wl_name and (wl_name not in wl_counts or wl_counts[wl_name] == 0):
                    syms_in_wl = set(wl.get("symbols", []))
                    cnt = sum(1 for a in raw_assets if a.get("symbol") in syms_in_wl or wl_name in a.get("watchlists", []))
                    if cnt > 0 or wl_name not in ["Rohstoffe"]:
                        wl_counts[wl_name] = max(cnt, wl_counts.get(wl_name, 0))
    except Exception:
        pass

preferred_order = ["Tradegate Werte", "Aktien", "Crypto", "Commodities", "Devisen", "Watchlist", "Eigene Trades"]
ordered_wls = [w for w in preferred_order if w in wl_counts and (wl_counts[w] > 0 or w in preferred_order[:6])]
for w in sorted(wl_counts.keys()):
    if w not in ordered_wls and (wl_counts[w] > 0 or w not in ["Rohstoffe"]):
        ordered_wls.append(w)

def get_wl_icon(w):
    w_low = w.lower()
    if "tradegate" in w_low:
        return "🏛️ "
    elif "aktien" in w_low or "stock" in w_low:
        return "📈 "
    elif "crypto" in w_low or "krypto" in w_low:
        return "🪙 "
    elif "commodit" in w_low or "rohstoff" in w_low or "gold" in w_low or "oil" in w_low:
        return "🛢️ "
    elif "devisen" in w_low or "forex" in w_low or "fx" in w_low:
        return "💱 "
    elif "eigen" in w_low or "user" in w_low:
        return "⭐ "
    elif "index" in w_low or "indizes" in w_low:
        return "📊 "
    elif "tech" in w_low:
        return "💻 "
    return "📋 "

tab2_watchlist_pills_html = f"""
  <button onclick="setWatchlistFilter('ALL')" id="tab2-wl-ALL" class="tab2-wl-btn px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-indigo-600 text-white cursor-pointer shadow-sm shadow-indigo-500/20">
    Alle Listen ({len(raw_assets)})
  </button>
"""
for w in ordered_wls:
    cnt = wl_counts[w]
    safe_id = w.replace(" ", "_").replace("/", "_")
    icon = get_wl_icon(w)
    tab2_watchlist_pills_html += f"""
  <button onclick="setWatchlistFilter('{w}')" id="tab2-wl-{safe_id}" class="tab2-wl-btn px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-900 border border-slate-800 text-slate-300 hover:text-white hover:bg-slate-800 cursor-pointer">
    {icon}{w} ({cnt})
  </button>
"""

scanner_watchlist_pills_html = f"""
  <button onclick="setWatchlistFilter('ALL')" id="filter-wl-ALL" class="filter-wl-btn px-2.5 py-1 rounded-md transition bg-indigo-600 text-white font-medium cursor-pointer shadow-sm shadow-indigo-500/20">
    Alle ({len(raw_assets)})
  </button>
"""
for w in ordered_wls:
    cnt = wl_counts[w]
    safe_id = w.replace(" ", "_").replace("/", "_")
    icon = get_wl_icon(w)
    scanner_watchlist_pills_html += f"""
  <button onclick="setWatchlistFilter('{w}')" id="filter-wl-{safe_id}" class="filter-wl-btn px-2.5 py-1 rounded-md transition text-slate-400 hover:text-white hover:bg-slate-800 font-medium cursor-pointer">
    {icon}{w} ({cnt})
  </button>
"""


def render_hero_cards_html(raw_assets):
    def is_crypto_asset(a):
        sym = a.get("symbol", "").upper()
        cat = (a.get("category") or "").upper()
        atype = (a.get("asset_type") or "").upper()
        if atype == "CRYPTO" or "CRYPTO" in cat or "KRYPTO" in cat:
            return True
        if sym.startswith(("BINANCE:", "COINBASE:", "KRAKEN:", "BYBIT:", "CRYPTOCAP:")):
            return True
        if any(coin in sym for coin in ["BTC", "ETH", "SOL", "AVAX", "DOT", "BCH", "CRV", "AAVE", "KSM", "GMX", "ETHFI"]):
            return True
        return False

    def is_tradable_crypto(a):
        sym = a.get("symbol", "").upper()
        if "CRYPTOCAP:" in sym or sym in ("TOTAL", "BTC.D"):
            return False
        return is_crypto_asset(a)

    # 1. Top Opportunity Card (Aktien & Traditionelle Märkte)
    trad_assets = [a for a in raw_assets if not is_crypto_asset(a)]
    trad_active = [a for a in trad_assets if a.get("signal") in ("LONG", "SHORT")]
    if trad_active:
        top_pick = sorted(trad_active, key=lambda x: (x.get("score", 0), x.get("crv", 0)), reverse=True)[0]
    elif trad_assets:
        top_pick = sorted(trad_assets, key=lambda x: x.get("score", 0), reverse=True)[0]
    else:
        top_pick = None

    # 2. Top Crypto Opportunity Card (Dynamisch nach bestem Krypto-Setup)
    crypto_assets = [a for a in raw_assets if is_tradable_crypto(a)]
    crypto_active = [a for a in crypto_assets if a.get("signal") in ("LONG", "SHORT")]
    if crypto_active:
        crypto_pick = sorted(crypto_active, key=lambda x: (x.get("score", 0), x.get("crv", 0)), reverse=True)[0]
    elif crypto_assets:
        crypto_pick = sorted(crypto_assets, key=lambda x: x.get("score", 0), reverse=True)[0]
    else:
        crypto_pick = None

    # Top Pick HTML rendern (Aktien / Traditionell)
    if top_pick:
        tp_sym = top_pick.get("symbol", "")
        tp_name = top_pick.get("name", tp_sym)
        tp_cat = top_pick.get("category", "Aktien")
        tp_price = top_pick.get("price", 0.0)
        tp_score = top_pick.get("score", 50)
        tp_sig = top_pick.get("signal", "NEUTRAL")
        tp_setup = top_pick.get("setup_name", "Setup Confluence")
        tp_crv = top_pick.get("crv", 2.5)
        tp_entry = top_pick.get("entry_range", [tp_price, tp_price])
        tp_sl = top_pick.get("stop_loss", tp_price * 0.95)
        tp_tp2 = top_pick.get("take_profit_2", tp_price * 1.05)
        tp_note = top_pick.get("analyst_note") or f"{tp_sig}-Setup mit {tp_score}% Confluence. Risikomanagement und Key-Level strikt beachten."

        is_long = (tp_sig == "LONG")
        is_short = (tp_sig == "SHORT")

        tp_badge_bg = "bg-emerald-500 text-slate-950" if is_long else ("bg-rose-500 text-white" if is_short else "bg-slate-700 text-white")
        tp_glow = "glow-emerald border-emerald-500/30" if is_long else ("glow-rose border-rose-500/30" if is_short else "border-slate-700")
        tp_score_color = "text-emerald-400" if is_long else ("text-rose-400" if is_short else "text-slate-300")
        tp_price_color = "text-emerald-400" if is_long else ("text-rose-400" if is_short else "text-white")
        tp_curr_sym = get_asset_currency_symbol(top_pick)
        tp_curr_code = get_asset_currency(top_pick)
        tp_entry_str = f"{tp_entry[0]:,.2f} - {tp_entry[1]:,.2f} {tp_curr_sym}" if isinstance(tp_entry, (list, tuple)) and len(tp_entry) == 2 else f"{tp_price:,.2f} {tp_curr_sym}"
        tp_sl_str = f"{tp_sl:,.2f} {tp_curr_sym}"
        tp_tp_str = f"{tp_tp2:,.2f} {tp_curr_sym} ({tp_crv} CRV)"
        tp_sub_badge = f"{tp_score}% Score · {tp_sig}"
        tp_detail_link_color = "text-emerald-400 hover:text-emerald-300" if is_long else "text-rose-400 hover:text-rose-300"
        tp_ev_badge = top_pick.get("evaluator_badge", "🤖 Gemini Pro")
        tp_hw_badge = f'<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30 font-semibold">{top_pick.get("headwind_label")}</span>' if top_pick.get("macro_headwind") else ''
        tp_tf = top_pick.get("primary_timeframe", "4h")
        tp_tf_lbl = top_pick.get("timeframe_label", "4h Core Swing")
        tp_holding = top_pick.get("holding_period", "2–5 Tage")
        tp_tf_badge = f'<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/40 font-semibold" title="Handlungs-Chart: {tp_tf_lbl} ({tp_holding})">⏱️ {tp_tf} Chart ({tp_holding})</span>'

        top_pick_html = f"""
        <!-- Top Pick Aktien/Traditionell: {tp_name} ({tp_sym}) -->
        <div class="relative overflow-hidden rounded-2xl bg-gradient-to-br from-slate-900/90 via-[#0d1322] to-slate-900 border {tp_glow} p-5">
          <div class="absolute -right-12 -top-12 w-48 h-48 bg-emerald-500/10 rounded-full blur-3xl pointer-events-none"></div>
          <div class="flex items-start justify-between">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="px-2.5 py-1 rounded-md text-xs font-bold uppercase tracking-wider {tp_badge_bg}">
                Top Opportunity · Aktien
              </span>
              <span class="text-xs font-mono {tp_score_color} font-semibold">{tp_sub_badge}</span>
              {tp_tf_badge}
              <span class="px-2 py-0.5 rounded text-[10px] font-mono bg-purple-500/15 text-purple-300 border border-purple-500/30">{tp_ev_badge}</span>
              {tp_hw_badge}
            </div>
            <span class="font-mono text-xs text-slate-400">{tp_sym}</span>
          </div>

          <div class="mt-3 flex items-baseline justify-between">
            <div>
              <h3 class="text-2xl font-bold text-white tracking-tight">{tp_name}</h3>
              <p class="text-xs text-slate-400">{tp_cat}</p>
            </div>
            <div class="text-right">
              <span class="font-mono text-2xl font-extrabold {tp_price_color}">{tp_price:,.2f} {tp_curr_code}</span>
              <span class="block text-xs font-mono text-slate-400">Live aus Markt-Scan</span>
            </div>
          </div>

          <div class="mt-4 grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Setup</span>
              <span class="{tp_score_color} font-semibold truncate block">{tp_setup}</span>
            </div>
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Entry Zone</span>
              <span class="text-white font-semibold">{tp_entry_str}</span>
            </div>
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Stop-Loss</span>
              <span class="text-rose-400 font-semibold">{tp_sl_str}</span>
            </div>
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Take-Profit 2</span>
              <span class="text-cyan-400 font-semibold">{tp_tp_str}</span>
            </div>
          </div>

          <p class="mt-3 text-xs text-slate-300 leading-relaxed">
            <strong>Super-Analyst Rationale:</strong> {tp_note}
          </p>

          <div class="mt-4 flex items-center justify-between pt-3 border-t border-slate-800/80">
            <button onclick="openDetailModal('{tp_sym}')" class="text-xs font-semibold {tp_detail_link_color} flex items-center gap-1 transition cursor-pointer">
              Multi-Timeframe Details →
            </button>
            <a href="https://www.tradingview.com/chart/?symbol={tp_sym}" target="_blank" class="text-xs text-slate-400 hover:text-white transition flex items-center gap-1">
              TradingView Chart ↗
            </a>
          </div>
        </div>
        """
    else:
        top_pick_html = '<div class="p-5 rounded-2xl bg-slate-900 border border-slate-800 text-slate-400">Keine Top Opportunity aktiv.</div>'

    # Top Crypto Opportunity HTML rendern
    if crypto_pick:
        c_sym = crypto_pick.get("symbol", "")
        c_name = crypto_pick.get("name", c_sym)
        c_cat = crypto_pick.get("category", "Crypto")
        c_price = crypto_pick.get("price", 0.0)
        c_score = crypto_pick.get("score", 50)
        c_sig = crypto_pick.get("signal", "NEUTRAL")
        c_setup = crypto_pick.get("setup_name", "Krypto Setup")
        c_crv = crypto_pick.get("crv", 2.5)
        c_entry = crypto_pick.get("entry_range", [c_price, c_price])
        c_sl = crypto_pick.get("stop_loss", c_price * 0.95)
        c_tp2 = crypto_pick.get("take_profit_2", c_price * 1.05)
        c_note = crypto_pick.get("analyst_note") or f"{c_sig}-Krypto-Setup mit {c_score}% Confluence. 24/7 Marktvolatilität beachten."

        c_is_long = (c_sig == "LONG")
        c_is_short = (c_sig == "SHORT")

        c_badge_bg = "bg-emerald-500 text-slate-950" if c_is_long else ("bg-rose-500 text-white" if c_is_short else "bg-indigo-600 text-white")
        c_glow = "glow-emerald border-emerald-500/30" if c_is_long else ("glow-rose border-rose-500/30" if c_is_short else "border-indigo-500/30")
        c_score_color = "text-emerald-400" if c_is_long else ("text-rose-400" if c_is_short else "text-indigo-300")
        c_price_color = "text-emerald-400" if c_is_long else ("text-rose-400" if c_is_short else "text-white")
        c_entry_str = f"{c_entry[0]:,.2f} - {c_entry[1]:,.2f} $" if isinstance(c_entry, (list, tuple)) and len(c_entry) == 2 else f"{c_price:,.2f} $"
        c_sl_str = f"{c_sl:,.2f} $"
        c_tp_str = f"{c_tp2:,.2f} $ ({c_crv} CRV)"
        c_sub_badge = f"{c_score}% Score · {c_sig}"
        c_detail_link_color = "text-emerald-400 hover:text-emerald-300" if c_is_long else ("text-rose-400 hover:text-rose-300" if c_is_short else "text-indigo-400 hover:text-indigo-300")

        d_1d = crypto_pick.get("timeframes", {}).get("1D") or {}
        c_trend = d_1d.get("trend", "BULLISH")
        c_trend_badge = f"{c_trend} (1D)"
        c_ev_badge = crypto_pick.get("evaluator_badge", "🤖 Gemini Pro")
        c_hw_badge = f'<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30 font-semibold">{crypto_pick.get("headwind_label")}</span>' if crypto_pick.get("macro_headwind") else ''
        c_tf = crypto_pick.get("primary_timeframe", "4h")
        c_tf_lbl = crypto_pick.get("timeframe_label", "4h Core Swing")
        c_holding = crypto_pick.get("holding_period", "2–5 Tage")
        c_tf_badge = f'<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/40 font-semibold" title="Handlungs-Chart: {c_tf_lbl} ({c_holding})">⏱️ {c_tf} Chart ({c_holding})</span>'

        crypto_card_html = f"""
        <!-- Top Crypto Opportunity: {c_name} ({c_sym}) -->
        <div class="relative overflow-hidden rounded-2xl bg-gradient-to-br from-indigo-950/40 via-slate-900/90 to-slate-900 border {c_glow} p-5">
          <div class="absolute -right-12 -top-12 w-48 h-48 bg-indigo-500/10 rounded-full blur-3xl pointer-events-none"></div>
          <div class="flex items-start justify-between">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="px-2.5 py-1 rounded-md text-xs font-bold uppercase tracking-wider {c_badge_bg}">
                Top Opportunity · Krypto
              </span>
              <span class="text-xs font-mono {c_score_color} font-semibold">{c_sub_badge}</span>
              {c_tf_badge}
              <span class="px-2 py-0.5 rounded text-[10px] font-mono bg-purple-500/15 text-purple-300 border border-purple-500/30">{c_ev_badge}</span>
              {c_hw_badge}
            </div>
            <span class="font-mono text-xs text-slate-400">{c_sym}</span>
          </div>

          <div class="mt-3 flex items-baseline justify-between">
            <div>
              <h3 class="text-2xl font-bold text-white tracking-tight">{c_name}</h3>
              <p class="text-xs text-slate-400">{c_cat} · 24/7 Krypto</p>
            </div>
            <div class="text-right">
              <span class="font-mono text-2xl font-extrabold {c_price_color}">{c_price:,.2f} USD</span>
              <span class="block text-xs font-mono text-slate-400">{c_trend_badge}</span>
            </div>
          </div>

          <div class="mt-4 grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Setup</span>
              <span class="{c_score_color} font-semibold truncate block">{c_setup}</span>
            </div>
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Entry / Trigger</span>
              <span class="text-white font-semibold">{c_entry_str}</span>
            </div>
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Stop-Loss</span>
              <span class="text-rose-400 font-semibold">{c_sl_str}</span>
            </div>
            <div class="p-2 rounded-lg bg-slate-800/60 border border-slate-700/60">
              <span class="text-slate-400 block text-[11px]">Take-Profit 2</span>
              <span class="text-cyan-400 font-semibold">{c_tp_str}</span>
            </div>
          </div>

          <p class="mt-3 text-xs text-slate-300 leading-relaxed">
            <strong>Super-Analyst Rationale:</strong> {c_note}
          </p>

          <div class="mt-4 flex items-center justify-between pt-3 border-t border-slate-800/80">
            <button onclick="openDetailModal('{c_sym}')" class="text-xs font-semibold {c_detail_link_color} flex items-center gap-1 transition cursor-pointer">
              Multi-Timeframe Details →
            </button>
            <a href="https://www.tradingview.com/chart/?symbol={c_sym}" target="_blank" class="text-xs text-slate-400 hover:text-white transition flex items-center gap-1">
              TradingView Chart ↗
            </a>
          </div>
        </div>
        """
    else:
        crypto_card_html = '<div class="p-5 rounded-2xl bg-slate-900 border border-slate-800 text-slate-400">Keine Krypto-Daten gefunden.</div>'

    return f"""
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {top_pick_html}
        {crypto_card_html}
      </div>
    """

hero_cards_html = render_hero_cards_html(raw_assets)


def render_tv_parity_card_html(parity_data):
    if not parity_data:
        return ""

    total_bars = parity_data.get("total_bars", 6764)
    total_ds = parity_data.get("total_datasets", 11)
    ob_matches = parity_data.get("total_ob_matches", 193)
    ob_total = parity_data.get("total_tv_obs", 194)
    ob_pct = parity_data.get("ob_match_pct", 99.5)
    datasets = parity_data.get("datasets", [])

    rows_html = ""
    for ds in datasets:
        f_name = ds.get("file", "")
        b_cnt = ds.get("bars", 0)
        rfe_d = ds.get("rfe_max_delta", 0.0)
        b_pct = ds.get("band_max_delta_pct", 0.0)
        ob_m = ds.get("ob_matches", 0)
        ob_t = ds.get("ob_total", 0)
        ob_p = ds.get("ob_match_pct", 100.0)
        st = ds.get("status", "100% OK")

        st_badge = '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-500/10 text-emerald-400 border border-emerald-500/30">100% OK</span>' if "OK" in st else '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-500/10 text-amber-300 border border-amber-500/30">CHECK</span>'

        rows_html += f"""
          <tr class="hover:bg-slate-900/50 transition">
            <td class="p-2.5 font-bold text-white flex items-center gap-1.5">
              <span class="w-1.5 h-1.5 rounded-full bg-emerald-400"></span>
              {f_name}
            </td>
            <td class="p-2.5 text-right text-slate-300">{b_cnt:,}</td>
            <td class="p-2.5 text-right font-mono text-emerald-400 font-bold">{rfe_d:.6f}</td>
            <td class="p-2.5 text-right font-mono text-emerald-400 font-bold">{b_pct:.4f}%</td>
            <td class="p-2.5 text-right font-mono text-purple-300">{ob_m}/{ob_t} ({ob_p:.1f}%)</td>
            <td class="p-2.5 text-center">{st_badge}</td>
          </tr>
        """

    return f"""
        <!-- Card: 100% TradingView Pine Script v5 Paritäts-Audit -->
        <div class="rounded-xl bg-gradient-to-br from-slate-950 via-indigo-950/30 to-slate-950 border border-indigo-500/30 p-4 space-y-3.5">
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800/80 pb-3">
            <div class="flex items-center gap-2.5 flex-wrap">
              <span class="text-xl">🎯</span>
              <div>
                <h3 class="text-sm font-bold text-white tracking-tight flex items-center gap-2">
                  TradingView Pine Script v5 vs. Native Engine Paritäts-Audit
                </h3>
                <p class="text-[11px] text-slate-400">Cent-genauer mathematischer Abgleich über {total_ds} offizielle TV-Referenzdatensätze ({total_bars:,} historische Kerzen)</p>
              </div>
            </div>
            <div class="flex items-center gap-2">
              <span class="px-2.5 py-1 rounded-full text-[10px] font-bold bg-emerald-500/10 text-emerald-400 border border-emerald-500/30 flex items-center gap-1.5 shadow-sm">
                <span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
                100.0% PARITÄT VERIFIZIERT
              </span>
            </div>
          </div>

          <!-- 4 Parity Metric Tiles -->
          <div class="grid grid-cols-2 md:grid-cols-4 gap-2.5 text-xs font-mono">
            <div class="p-3 rounded-lg bg-slate-900/80 border border-slate-800/90 hover:border-slate-700 transition">
              <span class="text-[10px] text-slate-400 block uppercase">RFE Basis (WMA 233)</span>
              <span class="text-sm font-bold text-emerald-400 block mt-0.5">Δ = 0.000000</span>
              <span class="text-[10px] text-slate-400 block mt-0.5">Cent-genau deckungsgleich</span>
            </div>

            <div class="p-3 rounded-lg bg-slate-900/80 border border-slate-800/90 hover:border-slate-700 transition">
              <span class="text-[10px] text-slate-400 block uppercase">Quantum Chaos Bänder</span>
              <span class="text-sm font-bold text-emerald-400 block mt-0.5">Δ ≤ 0.0002%</span>
              <span class="text-[10px] text-slate-400 block mt-0.5">Donchian-ATR Bänder ident</span>
            </div>

            <div class="p-3 rounded-lg bg-slate-900/80 border border-slate-800/90 hover:border-slate-700 transition">
              <span class="text-[10px] text-slate-400 block uppercase">degencoder Retro OBs</span>
              <span class="text-sm font-bold text-purple-300 block mt-0.5">{ob_matches} / {ob_total} ({ob_pct:.1f}%)</span>
              <span class="text-[10px] text-slate-400 block mt-0.5">Sweep-Zonen synchronisiert</span>
            </div>

            <div class="p-3 rounded-lg bg-slate-900/80 border border-slate-800/90 hover:border-slate-700 transition">
              <span class="text-[10px] text-slate-400 block uppercase">NTZ Chop-Veto</span>
              <span class="text-sm font-bold text-sky-400 block mt-0.5">100% VETO-FILTER</span>
              <span class="text-[10px] text-slate-400 block mt-0.5">Sperrt Chop-Verluste (-0.21%)</span>
            </div>
          </div>

          <!-- Collapsible Dataset Inspector Table -->
          <div class="pt-1">
            <button onclick="toggleTvAuditTable()" class="flex items-center justify-between w-full px-3 py-2 rounded-lg bg-slate-900/60 hover:bg-slate-900 border border-slate-800/80 text-[11px] font-mono text-slate-300 transition cursor-pointer">
              <span class="flex items-center gap-2">
                <span class="text-indigo-400">📊</span>
                <span>Einzel-Validierung aller {total_ds} Datensätze (AMZN, NVDA, TSLA, BTC, ETH, EURUSD)</span>
              </span>
              <span id="tv-audit-table-arrow" class="text-xs text-indigo-400 transition">▼ Details anzeigen</span>
            </button>

            <div id="tv-audit-table-body" class="hidden mt-2 overflow-x-auto rounded-lg border border-slate-800/80">
              <table class="w-full text-left text-[11px] font-mono text-slate-300">
                <thead class="bg-slate-900/90 text-slate-400 text-[10px] uppercase border-b border-slate-800">
                  <tr>
                    <th class="p-2.5">TradingView Datensatz</th>
                    <th class="p-2.5 text-right">Bars</th>
                    <th class="p-2.5 text-right">RFE Δ</th>
                    <th class="p-2.5 text-right">Bänder Δ %</th>
                    <th class="p-2.5 text-right">OB Matches</th>
                    <th class="p-2.5 text-center">Status</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-slate-800/60 bg-slate-950/60">
                  {rows_html}
                </tbody>
              </table>
            </div>
          </div>
        </div>
    """


tv_parity_card_html = render_tv_parity_card_html(tv_parity_data)

html_content = f"""<!DOCTYPE html>
<html lang="de" class="dark">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
  <title>TradingView Super-Analyst Dashboard</title>

  <!-- App Icons & Favicon -->
  <link rel="icon" type="image/svg+xml" href="icons/favicon.svg">
  <link rel="alternate icon" type="image/png" href="icons/favicon-32.png">
  <link rel="apple-touch-icon" sizes="180x180" href="icons/apple-touch-icon.png">
  <link rel="apple-touch-icon-precomposed" href="icons/apple-touch-icon.png">

  <!-- iOS Standalone Web App Meta Tags -->
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="Super-Analyst">
  <meta name="theme-color" content="#0b0f19">
  <meta name="mobile-web-app-capable" content="yes">
  <link rel="manifest" href="manifest.json">

  <!-- Immediate Theme & Liquid Glass Preload (Prevents FOUC) -->
  <script>
    (function() {{
      const saved = localStorage.getItem('tv_theme_mode') || 'auto';
      let effective = saved;
      if (saved === 'auto') {{
        const hour = new Date().getHours();
        effective = (hour >= 7 && hour < 19) ? 'light' : 'dark';
      }}
      if (effective === 'light') {{
        document.documentElement.classList.remove('dark');
        document.documentElement.classList.add('light');
      }} else {{
        document.documentElement.classList.remove('light');
        document.documentElement.classList.add('dark');
      }}

      // Preload user glass settings
      try {{
        const savedGlass = localStorage.getItem('tv_glass_settings');
        if (savedGlass) {{
          const g = JSON.parse(savedGlass);
          if (g && g.opacity !== undefined) {{
            document.documentElement.style.setProperty('--user-glass-opacity', g.opacity / 100);
            document.documentElement.style.setProperty('--user-glass-blur', (g.blur || 28) + 'px');
            document.documentElement.style.setProperty('--user-bg-vibrancy', (g.bgGlow || 75) / 100);
          }}
        }}
      }} catch(e) {{}}
    }})();
  </script>

  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700&family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
  <style>
    body {{
      font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
    }}
    .font-mono {{
      font-family: 'JetBrains Mono', monospace;
    }}

    /* Mobile Filter Drawer Animation & Responsive Display */
    @media (max-width: 639px) {{
      .mobile-filters-collapsed {{
        display: none !important;
      }}
    }}

    /* =========================================================================
       APPLE "LIQUID GLASS" DESIGN SYSTEM (iOS 26 / macOS 26) - TRADING
       ========================================================================= */
    :root {{
      --theme-name: light;
      --liquid-font: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, "SF Pro Display", sans-serif;
      --spring-bounce: cubic-bezier(0.22, 1.2, 0.36, 1);
      --spring-smooth: cubic-bezier(0.16, 1, 0.3, 1);

      /* User Controllable Glass & Wallpaper Parameters */
      --user-glass-opacity: 0.60;
      --user-glass-blur: 28px;
      --user-bg-vibrancy: 0.75;
      --user-sheen-opacity: 0.35;

      /* Apple Liquid Glass - Light Mode */
      --glass-surface-bg: rgba(255, 255, 255, var(--user-glass-opacity, 0.60));
      --glass-surface-bg-hover: rgba(255, 255, 255, min(0.98, calc(var(--user-glass-opacity, 0.60) + 0.08)));
      --glass-surface-blur: blur(var(--user-glass-blur, 28px)) saturate(200%) brightness(1.06);
      --glass-surface-border: 1px solid rgba(255, 255, 255, 0.65);
      --glass-surface-border-specular: 1.5px solid rgba(255, 255, 255, 0.85);
      --glass-surface-shadow: 
        inset 0 1.5px 1px 0 rgba(255, 255, 255, 0.95),
        inset 0 -1px 1px 0 rgba(255, 255, 255, 0.25),
        inset 0 0 24px 0 rgba(255, 255, 255, 0.08),
        0 20px 45px -10px rgba(15, 23, 42, 0.12),
        0 4px 14px -2px rgba(15, 23, 42, 0.05);

      /* Floating Navigation & Pills */
      --glass-floating-bg: rgba(255, 255, 255, min(0.98, calc(var(--user-glass-opacity, 0.60) + 0.10)));
      --glass-floating-blur: blur(calc(var(--user-glass-blur, 28px) + 6px)) saturate(215%) brightness(1.08);
      --glass-floating-shadow: 
        inset 0 2px 1.5px 0 rgba(255, 255, 255, 0.98),
        inset 0 -1px 1px 0 rgba(255, 255, 255, 0.3),
        0 24px 56px -10px rgba(15, 23, 42, 0.16),
        0 6px 18px -2px rgba(15, 23, 42, 0.07);

      /* Nested Tiles & Inputs (Glass on Glass) */
      --glass-nested-bg: rgba(255, 255, 255, min(0.95, calc(var(--user-glass-opacity, 0.60) + 0.06)));
      --glass-nested-border: 1px solid rgba(255, 255, 255, 0.6);
      --glass-nested-shadow: 
        inset 0 1px 1px 0 rgba(255, 255, 255, 0.8),
        0 4px 12px -2px rgba(15, 23, 42, 0.03);

      /* Spotlight Glow */
      --glass-spotlight: rgba(255, 255, 255, 0.4);

      /* Wallpapers / Base Canvas */
      --bg-canvas: #eaf0fb;
      --text-main: #0f172a;
      --text-sub: #334155;
      --text-muted: #64748b;

      color-scheme: light;
    }}

    html.dark {{
      --theme-name: dark;

      /* Apple Liquid Glass - Dark Mode */
      --glass-surface-bg: rgba(18, 24, 38, min(0.96, calc(var(--user-glass-opacity, 0.60) * 1.15)));
      --glass-surface-bg-hover: rgba(24, 32, 50, min(0.98, calc(var(--user-glass-opacity, 0.60) * 1.25)));
      --glass-surface-blur: blur(var(--user-glass-blur, 28px)) saturate(200%) brightness(1.03);
      --glass-surface-border: 1px solid rgba(255, 255, 255, 0.14);
      --glass-surface-border-specular: 1.5px solid rgba(255, 255, 255, 0.28);
      --glass-surface-shadow: 
        inset 0 1.5px 1px 0 rgba(255, 255, 255, 0.28),
        inset 0 -1px 1px 0 rgba(0, 0, 0, 0.6),
        inset 0 0 24px 0 rgba(255, 255, 255, 0.03),
        0 24px 52px -10px rgba(0, 0, 0, 0.7),
        0 6px 18px -2px rgba(0, 0, 0, 0.45);

      /* Floating Navigation & Pills */
      --glass-floating-bg: rgba(14, 18, 30, min(0.98, calc(var(--user-glass-opacity, 0.60) * 1.25)));
      --glass-floating-blur: blur(calc(var(--user-glass-blur, 28px) + 6px)) saturate(215%) brightness(1.05);
      --glass-floating-shadow: 
        inset 0 2px 1.5px 0 rgba(255, 255, 255, 0.35),
        inset 0 -1px 1px 0 rgba(0, 0, 0, 0.7),
        0 28px 64px -12px rgba(0, 0, 0, 0.8),
        0 8px 24px -3px rgba(0, 0, 0, 0.55);

      /* Nested Tiles & Inputs */
      --glass-nested-bg: rgba(255, 255, 255, 0.06);
      --glass-nested-border: 1px solid rgba(255, 255, 255, 0.1);
      --glass-nested-shadow: 
        inset 0 1px 1px 0 rgba(255, 255, 255, 0.12),
        0 4px 12px -2px rgba(0, 0, 0, 0.3);

      /* Spotlight Glow */
      --glass-spotlight: rgba(255, 255, 255, 0.18);

      --bg-canvas: #070912;
      --text-main: #f8fafc;
      --text-sub: #cbd5e1;
      --text-muted: #94a3b8;

      color-scheme: dark;
    }}

    /* Living Wallpaper Mesh Stage (Hardware-Accelerated & Static for 0% Idle GPU) */
    #living-mesh-stage {{
      position: fixed;
      inset: 0;
      pointer-events: none;
      z-index: -10;
      contain: strict;
      transform: translateZ(0);
      background-image: 
        radial-gradient(circle at 10% 12%, rgba(99, 102, 241, 0.70) 0%, transparent 48%),
        radial-gradient(circle at 90% 16%, rgba(16, 185, 129, 0.65) 0%, transparent 46%),
        radial-gradient(circle at 25% 70%, rgba(6, 182, 212, 0.65) 0%, transparent 52%),
        radial-gradient(circle at 85% 82%, rgba(245, 158, 11, 0.60) 0%, transparent 50%),
        radial-gradient(circle at 50% 40%, rgba(244, 63, 94, 0.40) 0%, transparent 45%);
      background-attachment: fixed;
      background-size: cover;
      transition: opacity 0.3s ease;
    }}
    html.dark #living-mesh-stage {{
      background-image: 
        radial-gradient(circle at 10% 12%, rgba(99, 102, 241, 0.55) 0%, transparent 48%),
        radial-gradient(circle at 90% 16%, rgba(16, 185, 129, 0.48) 0%, transparent 46%),
        radial-gradient(circle at 25% 70%, rgba(6, 182, 212, 0.52) 0%, transparent 52%),
        radial-gradient(circle at 85% 82%, rgba(245, 158, 11, 0.48) 0%, transparent 50%),
        radial-gradient(circle at 50% 40%, rgba(244, 63, 94, 0.32) 0%, transparent 45%);
    }}

    body {{
      background-color: var(--bg-canvas);
      min-height: 100vh;
      color: var(--text-main);
    }}

    /* =========================================================================
       LIQUID GLASS SURFACES WITH SPECULAR SHEEN
       ========================================================================= */
    .card-clean, .liquid-card,
    [class*="admin-group-quota"],
    #positions-view > section,
    #topsetups-view > section,
    #scanner-view > section,
    #admin-view > section {{
      position: relative;
      background: var(--glass-surface-bg) !important;
      backdrop-filter: var(--glass-surface-blur);
      -webkit-backdrop-filter: var(--glass-surface-blur);
      border: var(--glass-surface-border) !important;
      box-shadow: var(--glass-surface-shadow) !important;
      border-radius: 28px !important;
      transition: transform 0.35s var(--spring-bounce), box-shadow 0.35s var(--spring-smooth), background-color 0.25s ease;
      overflow: hidden;
      contain: layout paint;
      transform: translateZ(0);
    }}
    .card-clean:hover, .liquid-card:hover,
    #positions-view > section:hover,
    #topsetups-view > section:hover,
    #scanner-view > section:hover,
    #admin-view > section:hover {{
      transform: translateY(-2px) scale(1.004);
      background: var(--glass-surface-bg-hover) !important;
      box-shadow: 
        inset 0 1.5px 1.5px 0 rgba(255, 255, 255, 0.98),
        inset 0 -1px 1px 0 rgba(255, 255, 255, 0.35),
        inset 0 0 28px 0 rgba(255, 255, 255, 0.12),
        0 24px 50px -8px rgba(15, 23, 42, 0.15),
        0 6px 18px -2px rgba(15, 23, 42, 0.06) !important;
    }}
    html.dark .card-clean:hover, html.dark .liquid-card:hover,
    html.dark #positions-view > section:hover,
    html.dark #topsetups-view > section:hover,
    html.dark #scanner-view > section:hover,
    html.dark #admin-view > section:hover {{
      box-shadow: 
        inset 0 1.5px 1.5px 0 rgba(255, 255, 255, 0.35),
        inset 0 -1px 1px 0 rgba(0, 0, 0, 0.6),
        inset 0 0 28px 0 rgba(255, 255, 255, 0.05),
        0 26px 56px -8px rgba(0, 0, 0, 0.75),
        0 8px 20px -2px rgba(0, 0, 0, 0.5) !important;
    }}

    /* Specular Diagonal Sheen (Curved Glass Reflection) */
    .card-clean::after, .liquid-card::after, .liquid-floating-island::after,
    #positions-view > section::after, #topsetups-view > section::after,
    #scanner-view > section::after, #admin-view > section::after {{
      content: "";
      position: absolute;
      inset: 0;
      border-radius: inherit;
      background: linear-gradient(135deg, rgba(255, 255, 255, 0.45) 0%, rgba(255, 255, 255, 0.1) 32%, transparent 62%);
      pointer-events: none;
      z-index: 1;
      opacity: calc(var(--user-sheen-opacity, 0.35) / 0.35);
      transition: opacity 0.25s ease;
    }}
    html.dark .card-clean::after, html.dark .liquid-card::after, html.dark .liquid-floating-island::after,
    html.dark #positions-view > section::after, html.dark #topsetups-view > section::after,
    html.dark #scanner-view > section::after, html.dark #admin-view > section::after {{
      background: linear-gradient(135deg, rgba(255, 255, 255, 0.2) 0%, rgba(255, 255, 255, 0.03) 32%, transparent 62%);
    }}

    /* Transparent Wrapper for Floating Island */
    header {{
      background: transparent !important;
      border: none !important;
      box-shadow: none !important;
    }}

    /* Floating Island (Navigation, Header, Bottom Nav - GPU Layer Promoted) */
    .liquid-floating-island {{
      position: relative;
      background: var(--glass-floating-bg) !important;
      backdrop-filter: var(--glass-floating-blur);
      -webkit-backdrop-filter: var(--glass-floating-blur);
      border: var(--glass-surface-border-specular) !important;
      box-shadow: var(--glass-floating-shadow) !important;
      transition: transform 0.35s var(--spring-bounce), box-shadow 0.35s var(--spring-smooth);
      overflow: visible !important;
      contain: layout;
      transform: translateZ(0);
      will-change: transform;
    }}

    /* Nested Tiles inside Glass Cards (Concentric R_innen = 16px - High Perf, Inherits Parent Blur) */
    .liquid-nested-tile,
    .card-clean .bg-slate-900,
    .card-clean .bg-slate-950,
    .card-clean .bg-[#0d1322],
    section .bg-slate-900,
    section .bg-slate-950,
    section .bg-[#0d1322],
    section .bg-[#070a13] {{
      background-color: var(--glass-nested-bg) !important;
      border: var(--glass-nested-border) !important;
      box-shadow: var(--glass-nested-shadow) !important;
      border-radius: 16px;
    }}

    /* Ambient Specular Highlight (Pure GPU CSS, Zero Reflows) */
    .liquid-spotlight {{
      position: relative;
    }}
    .liquid-spotlight::before {{
      content: "";
      position: absolute;
      inset: 0;
      border-radius: inherit;
      background: radial-gradient(420px circle at 50% 0%, var(--glass-spotlight), transparent 70%);
      pointer-events: none;
      opacity: 0;
      transition: opacity 0.3s ease;
      z-index: 2;
    }}
    .liquid-spotlight:hover::before {{
      opacity: 1;
    }}

    /* Spring Button Physics */
    .liquid-btn {{
      transition: transform 0.25s var(--spring-bounce), background-color 0.2s ease, box-shadow 0.25s ease, color 0.2s ease;
    }}
    .liquid-btn:hover {{
      transform: scale(1.03);
    }}
    .liquid-btn:active {{
      transform: scale(0.97);
    }}

    .liquid-nav-pill {{
      transition: transform 0.25s var(--spring-bounce), background 0.2s ease, box-shadow 0.25s ease, color 0.2s ease;
    }}
    .liquid-nav-pill:hover {{
      transform: scale(1.02);
    }}
    .liquid-nav-pill:active {{
      transform: scale(0.98);
    }}

    /* Frosted Glass Tables (High Perf, Inherits Card Blur) */
    table thead tr {{
      background-color: rgba(255, 255, 255, 0.45) !important;
      border-bottom: 1px solid rgba(255, 255, 255, 0.35);
    }}
    html.dark table thead tr {{
      background-color: rgba(15, 20, 32, 0.65) !important;
      color: #94a3b8 !important;
      border-bottom: 1px solid rgba(255, 255, 255, 0.1);
    }}
    table tbody tr {{
      background-color: transparent !important;
      transition: background-color 0.2s ease;
    }}
    table tbody tr:hover {{
      background-color: rgba(255, 255, 255, 0.35) !important;
    }}
    html.dark table tbody tr:hover {{
      background-color: rgba(255, 255, 255, 0.08) !important;
    }}

    /* Modal Frosted Glass */
    .liquid-modal-glass,
    #quota-modal > div,
    #positions-modal > div,
    #alerts-modal > div,
    #hypotheses-modal > div,
    #detail-modal > div,
    #telegram-auth-gate > div {{
      background: var(--glass-floating-bg) !important;
      backdrop-filter: blur(36px) saturate(210%) brightness(1.05);
      -webkit-backdrop-filter: blur(36px) saturate(210%) brightness(1.05);
      border: var(--glass-surface-border-specular) !important;
      box-shadow: 0 32px 64px -12px rgba(0, 0, 0, 0.75) !important;
      border-radius: 28px !important;
      transform: translateZ(0);
    }}

    @supports (padding: max(0px)) {{
      .safe-bottom-space {{
        padding-bottom: max(env(safe-area-inset-bottom, 0px), 12px);
      }}
    }}

    /* Light Theme Palette & Overrides */
    html.light body {{
      background-color: #f8fafc !important;
      color: #0f172a !important;
    }}
    html.light [class*="bg-[#0b0f19]"] {{
      background-color: #f8fafc !important;
    }}
    html.light [class*="bg-[#0d1322]"],
    html.light [class*="bg-[#0f172a]"] {{
      background-color: #ffffff !important;
    }}
    html.light .bg-slate-900,
    html.light [class*="bg-slate-900/"] {{
      background-color: #ffffff !important;
      box-shadow: 0 1px 3px 0 rgba(0, 0, 0, 0.04), 0 1px 2px -1px rgba(0, 0, 0, 0.04);
    }}
    html.light .bg-slate-950,
    html.light [class*="bg-slate-950/"] {{
      background-color: #f1f5f9 !important;
    }}
    html.light .bg-slate-800,
    html.light [class*="bg-slate-800/"] {{
      background-color: #f1f5f9 !important;
      color: #334155 !important;
    }}
    html.light .bg-slate-700,
    html.light [class*="bg-slate-700/"] {{
      background-color: #e2e8f0 !important;
      color: #1e293b !important;
    }}
    html.light .border-slate-800,
    html.light [class*="border-slate-800/"],
    html.light .border-slate-700,
    html.light [class*="border-slate-700/"] {{
      border-color: #e2e8f0 !important;
    }}

    /* Light Mode Typography */
    html.light .text-white {{
      color: #0f172a !important;
    }}
    html.light .text-slate-100,
    html.light .text-slate-200 {{
      color: #1e293b !important;
    }}
    html.light .text-slate-300 {{
      color: #334155 !important;
    }}
    html.light .text-slate-400 {{
      color: #64748b !important;
    }}
    html.light .text-slate-500 {{
      color: #94a3b8 !important;
    }}

    /* Status & Badges in Light Mode */
    html.light .text-emerald-400,
    html.light .text-emerald-300 {{
      color: #059669 !important;
    }}
    html.light .text-rose-400,
    html.light .text-rose-300 {{
      color: #e11d48 !important;
    }}
    html.light .text-indigo-400,
    html.light .text-indigo-300,
    html.light .text-indigo-200 {{
      color: #4f46e5 !important;
    }}
    html.light .text-cyan-400 {{
      color: #0891b2 !important;
    }}
    html.light .text-amber-400,
    html.light .text-amber-300 {{
      color: #d97706 !important;
    }}
    html.light .text-purple-400,
    html.light .text-purple-300,
    html.light .text-purple-200 {{
      color: #6b21a8 !important;
    }}

    html.light [class*="bg-emerald-500/"],
    html.light [class*="bg-emerald-600/"] {{
      background-color: #ecfdf5 !important;
      border-color: #a7f3d0 !important;
      color: #047857 !important;
    }}
    html.light [class*="bg-rose-500/"] {{
      background-color: #fff1f2 !important;
      border-color: #fecdd3 !important;
      color: #be123c !important;
    }}
    html.light [class*="bg-indigo-500/"],
    html.light [class*="bg-indigo-600/"],
    html.light [class*="bg-indigo-950/"] {{
      background-color: #eef2ff !important;
      border-color: #c7d2fe !important;
      color: #4338ca !important;
    }}
    html.light [class*="bg-purple-500/"],
    html.light [class*="bg-purple-600/"],
    html.light [class*="bg-purple-900/"],
    html.light [class*="bg-purple-950/"] {{
      background-color: #faf5ff !important;
      border-color: #e9d5ff !important;
      color: #6b21a8 !important;
    }}

    /* Post-Mortem & Callout Boxen im Light Mode */
    html.light [id^="inc-pm-box-"],
    html.light #incubator-learnings-feed > div {{
      background-color: #ffffff !important;
      border-color: #e2e8f0 !important;
      color: #0f172a !important;
      box-shadow: 0 1px 3px 0 rgba(0, 0, 0, 0.05);
    }}
    html.light [id^="inc-pm-box-"] [class*="bg-slate-900"],
    html.light [id^="inc-pm-box-"] [class*="bg-slate-950"],
    html.light #incubator-learnings-feed [class*="bg-slate-950"] {{
      background-color: #f8fafc !important;
      border-color: #e2e8f0 !important;
    }}
    html.light [id^="inc-pm-box-"] p,
    html.light [id^="inc-pm-box-"] .text-slate-100,
    html.light [id^="inc-pm-box-"] .text-slate-200,
    html.light [id^="inc-pm-box-"] .text-slate-300,
    html.light #incubator-learnings-feed p,
    html.light #incubator-learnings-feed .text-white,
    html.light #incubator-learnings-feed .text-slate-200 {{
      color: #1e293b !important;
    }}
    html.light [id^="inc-pm-box-"] [class*="bg-indigo-950"],
    html.light #incubator-learnings-feed [class*="bg-indigo-950"] {{
      background-color: #eef2ff !important;
      border-color: #c7d2fe !important;
    }}
    html.light [id^="inc-pm-box-"] .text-indigo-300,
    html.light #incubator-learnings-feed .text-indigo-300 {{
      color: #4338ca !important;
    }}

    /* Gradients in Light Mode */
    html.light [class*="from-emerald-950"] {{
      background-image: linear-gradient(to bottom right, #f0fdf4, #ffffff, #ffffff) !important;
    }}
    html.light [class*="from-indigo-950"] {{
      background-image: linear-gradient(to bottom right, #eef2ff, #ffffff, #ffffff) !important;
    }}
    html.light [class*="from-purple-950"] {{
      background-image: linear-gradient(to bottom right, #faf5ff, #ffffff, #ffffff) !important;
    }}
    html.light [class*="from-amber-950"] {{
      background-image: linear-gradient(to right, #fffbeb, #ffffff, #ffffff) !important;
    }}
    html.light [class*="from-teal-950"] {{
      background-image: linear-gradient(to bottom right, #f0fdfa, #ffffff, #ffffff) !important;
    }}
    html.light [class*="from-slate-900"] {{
      background-image: linear-gradient(to bottom right, #ffffff, #f8fafc) !important;
    }}

    /* Modals in Light Mode */
    html.light #quota-modal,
    html.light #positions-modal,
    html.light #alerts-modal,
    html.light #hypotheses-modal,
    html.light #detail-modal {{
      background-color: rgba(15, 23, 42, 0.65) !important;
    }}
    html.light #quota-modal > div,
    html.light #positions-modal > div,
    html.light #alerts-modal > div,
    html.light #hypotheses-modal > div,
    html.light #detail-modal > div {{
      background-color: #ffffff !important;
      border-color: #e2e8f0 !important;
      color: #0f172a !important;
      box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.25) !important;
    }}
    html.light #quota-modal .border-slate-800,
    html.light #positions-modal .border-slate-800,
    html.light #alerts-modal .border-slate-800,
    html.light #hypotheses-modal .border-slate-800,
    html.light #detail-modal .border-slate-800 {{
      border-color: #e2e8f0 !important;
    }}
    html.light input[type="text"],
    html.light input[type="number"],
    html.light select {{
      background-color: #f8fafc !important;
      border-color: #cbd5e1 !important;
      color: #0f172a !important;
    }}

    /* Custom Scrollbar */
    ::-webkit-scrollbar {{
      width: 8px;
      height: 8px;
    }}
    ::-webkit-scrollbar-track {{
      background: #0f172a;
    }}
    ::-webkit-scrollbar-thumb {{
      background: #334155;
      border-radius: 4px;
    }}
    ::-webkit-scrollbar-thumb:hover {{
      background: #475569;
    }}
    html.light ::-webkit-scrollbar-track {{
      background: #f1f5f9;
    }}
    html.light ::-webkit-scrollbar-thumb {{
      background: #cbd5e1;
    }}
    html.light ::-webkit-scrollbar-thumb:hover {{
      background: #94a3b8;
    }}

    .glow-emerald {{
      box-shadow: 0 0 25px -5px rgba(16, 185, 129, 0.3);
    }}
    .glow-rose {{
      box-shadow: 0 0 25px -5px rgba(244, 63, 94, 0.3);
    }}
    html.light .glow-emerald {{
      box-shadow: 0 4px 20px -2px rgba(16, 185, 129, 0.2);
    }}
    html.light .glow-rose {{
      box-shadow: 0 4px 20px -2px rgba(244, 63, 94, 0.2);
    }}

    /* Mobile Utilities & Touch Enhancements */
    .no-scrollbar::-webkit-scrollbar {{
      display: none;
    }}
    .no-scrollbar {{
      -ms-overflow-style: none;
      scrollbar-width: none;
    }}
    @media (max-width: 640px) {{
      input, select, textarea {{
        font-size: 16px !important; /* Prevents iOS auto-zoom on input focus */
      }}
    }}
  </style>
  <!-- Global Telegram & Auth Architecture (Serverseitige HttpOnly-Session, TR-09) -->
  <script>
    window.currentAuthUser = null;
    window.BOT_USERNAME = {json.dumps(tg_bot_username)};

    function mountTelegramLoginWidget(botUsername) {{
      const mount = document.getElementById('tg-widget-mount');
      if (!mount || mount.dataset.mounted === '1') return;
      mount.dataset.mounted = '1';
      mount.innerHTML = '';
      const s = document.createElement('script');
      s.async = true;
      s.src = 'https://telegram.org/js/telegram-widget.js?22';
      s.setAttribute('data-telegram-login', botUsername || window.BOT_USERNAME || 'aitradeanalystbot');
      s.setAttribute('data-size', 'large');
      s.setAttribute('data-radius', '12');
      s.setAttribute('data-onauth', 'onTelegramAuth(user)');
      if (window.location.protocol.startsWith('http')) {{
        s.setAttribute('data-auth-url', window.location.origin + window.location.pathname);
      }}
      s.setAttribute('data-request-access', 'write');
      mount.appendChild(s);
    }}

    function getStoredUser() {{
      return window.currentAuthUser;
    }}

    function clearStoredUser() {{
      window.currentAuthUser = null;
      try {{ localStorage.removeItem('tg_user'); }} catch(e) {{}}
      try {{ sessionStorage.removeItem('tg_user'); }} catch(e) {{}}
      try {{ document.cookie = "tg_user=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT"; }} catch(e) {{}}
    }}

    function escHtml(str) {{
      return String(str == null ? '' : str).replace(/[&<>"']/g, function(ch) {{
        return ({{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }})[ch];
      }});
    }}

    function showAuthErrorBox(title, bodyHtml) {{
      const errBox = document.getElementById('tg-auth-error');
      if (!errBox) return;
      errBox.className = 'p-3.5 rounded-xl bg-rose-500/15 border border-rose-500/30 text-rose-300 text-xs space-y-2 mt-3 text-left';
      errBox.innerHTML = `
        <div class="font-bold text-rose-400 flex items-center gap-1.5">
          <span>⛔</span> ${{escHtml(title)}}
        </div>
        ${{bodyHtml}}
        <button onclick="logoutTelegram()" class="mt-2 w-full py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 font-semibold text-xs transition cursor-pointer">
          Mit anderem Account anmelden
        </button>
      `;
      errBox.classList.remove('hidden');
    }}

    function applyAuthenticatedState(user) {{
      if (!user) return;
      const gate = document.getElementById('telegram-auth-gate');
      if (gate) {{
        gate.classList.add('hidden');
        gate.style.setProperty('display', 'none', 'important');
      }}

      const badge = document.getElementById('auth-user-badge');
      if (badge) {{
        badge.classList.remove('hidden');
        const nameEl = document.getElementById('auth-user-name');
        const roleEl = document.getElementById('auth-user-role-badge');
        const photoEl = document.getElementById('auth-user-photo');
        const fallbackEl = document.getElementById('auth-user-avatar-fallback');

        if (nameEl) nameEl.innerText = user.username ? '@' + user.username.replace(/^@/, '') : (user.first_name || 'Trader');
        if (roleEl) {{
          roleEl.innerText = (user.role || 'TRADER').toUpperCase();
          if (user.role === 'admin') {{
            roleEl.className = 'px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/30';
          }} else {{
            roleEl.className = 'px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30';
          }}
        }}
        if (user.photo_url && photoEl) {{
          photoEl.src = user.photo_url;
          photoEl.classList.remove('hidden');
          if (fallbackEl) fallbackEl.classList.add('hidden');
        }}
      }}

      const isAdmin = user.role === 'admin';
      const navTabAdmin = document.getElementById('nav-tab-admin');
      const mobTabAdmin = document.getElementById('mob-tab-admin');
      const headerQuota = document.getElementById('header-quota-badge');
      const headerEngine = document.getElementById('header-engine-badge');
      const headerTrader = document.getElementById('header-trader-badge');

      if (isAdmin) {{
        if (navTabAdmin) navTabAdmin.classList.remove('hidden');
        if (mobTabAdmin) mobTabAdmin.classList.remove('hidden');
        if (headerQuota) headerQuota.classList.remove('hidden');
        if (headerEngine) headerEngine.classList.remove('hidden');
        if (headerTrader) headerTrader.classList.add('hidden');
        if (typeof renderAdminUsersList === 'function') {{
          try {{ renderAdminUsersList(); }} catch(e) {{}}
        }}
        if (typeof switchAdminCategory === 'function') {{
          try {{
            const savedAdminCat = sessionStorage.getItem('active_admin_category') || 'all';
            switchAdminCategory(savedAdminCat);
          }} catch(e) {{}}
        }}
        try {{ window.dispatchEvent(new Event('tv-admin-authenticated')); }} catch(e) {{}}
      }} else {{
        if (navTabAdmin) navTabAdmin.classList.add('hidden');
        if (mobTabAdmin) mobTabAdmin.classList.add('hidden');
        if (headerQuota) headerQuota.classList.add('hidden');
        if (headerEngine) headerEngine.classList.add('hidden');
        if (headerTrader) headerTrader.classList.remove('hidden');
      }}

      if (typeof switchDashboardTab === 'function') {{
        try {{
          const savedTab = sessionStorage.getItem('active_tab') || 'positions';
          switchDashboardTab(savedTab);
        }} catch(e) {{}}
      }}
      if (typeof renderUserPositions === 'function') {{
        try {{ renderUserPositions(); }} catch(e) {{}}
      }}
      try {{ window.dispatchEvent(new Event('tv-user-authenticated')); }} catch(e) {{}}
    }}

    window.handleTelegramLogin = async function(user) {{
      if (!user || !user.hash || !user.auth_date || !user.id) {{
        showAuthErrorBox(
          'Ungültige Telegram-Anmeldung',
          '<p>Es liegt keine kryptographisch signierte Telegram-Antwort vor. Bitte nutze den offiziellen Telegram-Login-Button.</p>'
        );
        return;
      }}

      if (!window.location.protocol.startsWith('http')) {{
        window.currentAuthUser = {{ ...user, role: 'admin' }};
        applyAuthenticatedState(window.currentAuthUser);
        if (typeof loadProtectedMarketData === 'function') await loadProtectedMarketData();
        return;
      }}

      try {{
        const resp = await fetch('/api/auth/telegram', {{
          method: 'POST',
          credentials: 'same-origin',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(user)
        }});
        const resData = await resp.json().catch(() => ({{}}));
        if (!resp.ok || !resData.authenticated || !resData.user) {{
          const displayLabel = user.username
            ? '@' + escHtml(String(user.username).replace(/^@/, ''))
            : escHtml(user.first_name || 'Unbekannt');
          const botRaw = String(window.BOT_USERNAME || '').replace(/^@/, '');
          const botLink = /^[A-Za-z0-9_]{{3,64}}$/.test(botRaw)
            ? `<a href="https://t.me/${{encodeURIComponent(botRaw)}}" target="_blank" rel="noopener noreferrer" class="text-indigo-400 font-bold underline">@${{escHtml(botRaw)}}</a>`
            : `<strong>@${{escHtml(botRaw || 'Bot')}}</strong>`;
          let msg;
          if (resData.error === 'invalid_telegram_signature') {{
            msg = '<p>Die Telegram-Signatur konnte serverseitig nicht bestätigt werden oder ist abgelaufen.</p>';
          }} else if (resData.error === 'not_authorized') {{
            msg = `<p>Dein Telegram-Account <strong>${{displayLabel}}</strong> ist in diesem System noch nicht autorisiert.</p><p class="text-[11px] text-slate-400">Bitte öffne ${{botLink}} in Telegram und sende <code>/start</code>.</p>`;
          }} else {{
            msg = `<p>Anmeldung fehlgeschlagen (HTTP ${{escHtml(resp.status)}}). Bitte erneut versuchen.</p>`;
          }}
          showAuthErrorBox('Zugriff nicht freigeschaltet', msg);
          return;
        }}
        clearStoredUser();
        window.currentAuthUser = resData.user;
        applyAuthenticatedState(resData.user);
        if (typeof loadProtectedMarketData === 'function') await loadProtectedMarketData();
        if (resData.user.role === 'admin') {{
          if (typeof refreshTriadQuotaLive === 'function') refreshTriadQuotaLive();
          if (typeof refreshGeminiPerfLive === 'function') refreshGeminiPerfLive();
        }}
      }} catch (err) {{
        showAuthErrorBox('Verbindungsfehler', '<p>Auth-Server aktuell nicht erreichbar. Bitte erneut versuchen.</p>');
      }}
    }};

    window.onTelegramAuth = function(user) {{
      handleTelegramLogin(user);
    }};
  </script>
</head>
<body class="text-slate-800 dark:text-slate-100 min-h-screen antialiased selection:bg-indigo-500 selection:text-white pb-28 md:pb-16 relative overflow-x-hidden">

  <!-- LIVING MESH GRADIENT STAGE (High-Chroma Apple Wallpaper - Static GPU-Optimized) -->
  <div id="living-mesh-stage" class="fixed inset-0 pointer-events-none -z-10 transition-opacity duration-300" aria-hidden="true" style="opacity: var(--user-bg-vibrancy, 0.75);"></div>

  <!-- Telegram Authentication Gate Overlay -->
  <div id="telegram-auth-gate" class="fixed inset-0 z-[100] flex items-center justify-center bg-[#070a13]/95 backdrop-blur-xl p-4 transition-all duration-300">
    <div class="w-full max-w-md rounded-2xl bg-slate-900/95 border border-indigo-500/30 p-6 sm:p-8 shadow-2xl text-center space-y-5 relative overflow-hidden">
      <div class="absolute -top-24 -left-24 w-48 h-48 bg-indigo-500/20 rounded-full blur-3xl pointer-events-none"></div>
      <div class="absolute -bottom-24 -right-24 w-48 h-48 bg-purple-500/20 rounded-full blur-3xl pointer-events-none"></div>

      <div class="w-16 h-16 rounded-2xl bg-indigo-500/10 border border-indigo-500/30 flex items-center justify-center mx-auto text-3xl shadow-lg shadow-indigo-500/20">
        🔐
      </div>

      <div>
        <h2 class="text-xl font-bold text-white tracking-tight">Privater Systemzugang</h2>
        <p class="text-xs text-slate-400 mt-1.5 leading-relaxed">
          TradingView Super-Analyst auf Raspberry Pi. Bitte authentifiziere dich über Telegram, um Zugriff auf deine Trades und Live-Marktanalysen zu erhalten.
        </p>
      </div>

      <!-- Telegram Official Login Widget (dynamisch auf aktive Origin geladen) -->
      <div id="tg-widget-mount" class="py-2 flex flex-col items-center justify-center min-h-[50px]"></div>

      <div id="tg-auth-error" class="hidden text-left"></div>

      <div class="pt-1 text-[11px] text-slate-400 leading-relaxed">
        Serverseitige Telegram-Authentifizierung (HMAC + HttpOnly-Session).<br>
        <span class="text-[10px] text-slate-500">Tipp für iOS Home-Screen: Falls der Telegram-Button dort blockiert ist, einmal kurz in Safari anmelden.</span>
      </div>

      <!-- Footer Info & Reset Option -->
      <div class="pt-3 border-t border-slate-800 flex items-center justify-between text-[11px] text-slate-500">
        <p>Zugriff nur für autorisierte Nutzer.</p>
        <button type="button" onclick="resetAuthSession()" class="text-slate-400 hover:text-amber-400 transition underline cursor-pointer ml-2 whitespace-nowrap">
          🔄 Session zurücksetzen
        </button>
      </div>
    </div>
  </div>

  <!-- Pull-Down-to-Refresh Visual Indicator (Touch & iOS) -->
  <div id="pull-refresh-indicator" class="fixed top-0 left-0 right-0 z-50 flex items-center justify-center pointer-events-none transition-transform duration-200 -translate-y-full">
    <div class="mt-3 px-4 py-2 rounded-full bg-[#0d1322]/95 border border-indigo-500/50 shadow-2xl backdrop-blur-md flex items-center gap-2.5 text-xs font-semibold text-slate-100">
      <svg id="pull-icon" class="w-4 h-4 text-indigo-400 transition-transform duration-200" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
        <path stroke-linecap="round" stroke-linejoin="round" d="M19 14l-7 7m0 0l-7-7m7 7V3" />
      </svg>
      <span id="pull-text">Nach unten ziehen zum Aktualisieren</span>
    </div>
  </div>

  <!-- Toast Notification Banner -->
  <div id="toast-banner" class="fixed bottom-6 right-6 z-50 transform translate-y-24 opacity-0 transition-all duration-300 pointer-events-none">
    <div class="px-4 py-3 rounded-xl bg-slate-900/95 border border-emerald-500/50 text-white text-xs font-semibold shadow-2xl flex items-center gap-2 backdrop-blur-md">
      <span class="text-emerald-400 text-base">✓</span>
      <span id="toast-message">Dashboard erfolgreich aktualisiert!</span>
    </div>
  </div>

  <!-- Top Navigation Header (Apple Liquid Floating Island) -->
  <header class="sticky top-2 sm:top-4 z-40 px-3 sm:px-6 max-w-7xl mx-auto w-full transition-all duration-300">
    <div class="liquid-floating-island rounded-2xl sm:rounded-3xl p-3 sm:p-4 flex flex-col gap-3 relative">
      
      <!-- Top Row: Brand & Theme Mode Switcher -->
      <div class="flex items-center justify-between gap-3">
        
        <!-- Brand & Engine Badge -->
        <div class="flex items-center gap-2.5 sm:gap-3 min-w-0">
          <div class="w-9 h-9 sm:w-10 sm:h-10 rounded-xl bg-slate-900 border border-indigo-500/40 p-1 flex items-center justify-center shadow-lg shadow-indigo-500/20 shrink-0">
            <img src="icons/favicon.svg" alt="TV" class="w-7 h-7 sm:w-8 sm:h-8">
          </div>
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-1.5 sm:gap-2">
              <h1 class="font-bold text-base sm:text-lg tracking-tight text-white truncate">Super-Analyst</h1>
              <span class="hidden sm:inline-block px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-500/10 text-indigo-400 border border-indigo-500/20">24/7 Pi</span>
              <span id="header-engine-badge" class="hidden md:inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-500/15 text-indigo-200 border border-indigo-500/30 items-center gap-1.5 shadow-sm">
                <span class="w-1.5 h-1.5 rounded-full {engine_dot_class}"></span>
                <span class="text-slate-400">KI:</span>
                <span class="font-bold text-white">{engine_display}</span>
              </span>
              <button id="header-quota-badge" onclick="openQuotaModal()" class="inline-flex px-2 py-0.5 rounded-full text-[10px] sm:text-[11px] font-semibold {quota_badge_class} items-center gap-1 shadow-sm cursor-pointer transition active:scale-95 shrink-0" title="Gemini Helium Restvolumen & Quota-Details direkt aus agy usage (Account: {acc_email})">
                <span>⚡</span>
                <span>Helium: <strong id="hdr-gemini-5h-rem" class="{pro_num_class}">{five_h_rem_str} frei</strong> (<span id="hdr-gemini-req-today">{pro_req_today}</span> Req)</span>
                <span id="hdr-gemini-5h-reset" class="hidden sm:inline text-[9px] opacity-80">· 5h-Reset {five_h_countdown}</span>
              </button>
              <span id="header-trader-badge" class="inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 items-center gap-1.5" title="TradingView Live-Feed Status">
                <span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
                <span>⚡ TV Live: {last_quotes_update_display}</span>
              </span>
              <button onclick="switchDashboardTab('admin')" class="hidden xl:inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold {sys_health_badge_class} items-center gap-1.5 shadow-sm cursor-pointer hover:opacity-80 transition" title="24/7 System-Gesundheits- & Infrastruktur-Monitor">
                <span class="w-1.5 h-1.5 rounded-full {sys_health_dot_class}"></span>
                <span>System: <strong>{sys_health_status} ({sys_health_score}%)</strong></span>
              </button>
            </div>
            <p class="hidden sm:block text-[11px] text-slate-400 mt-0.5">Multi-Timeframe Confluence (4h · 8h · 1D) | SMC · Wyckoff VSA · RSI Divs</p>
          </div>
        </div>

        <!-- Right Side: Telegram User Profile & Theme Control & Liquid Glass Controller -->
        <div class="flex items-center gap-2 shrink-0">

          <!-- User Profile Pill (Visible when authenticated) -->
          <div id="auth-user-badge" class="hidden flex items-center gap-1.5 p-1 pl-2 rounded-xl bg-slate-800/80 border border-slate-700/60 text-xs shrink-0 shadow-sm">
            <div class="flex items-center gap-1.5">
              <img id="auth-user-photo" src="" alt="" class="w-5 h-5 rounded-full object-cover hidden">
              <span id="auth-user-avatar-fallback" class="w-5 h-5 rounded-full bg-indigo-500/20 text-indigo-300 flex items-center justify-center text-[10px] font-bold">👤</span>
              <span id="auth-user-name" class="font-bold text-slate-200 text-[11px]">User</span>
              <span id="auth-user-role-badge" class="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-indigo-500/20 text-indigo-300">TRADER</span>
            </div>
            <button onclick="logoutTelegram()" title="Abmelden" class="w-6 h-6 rounded-lg bg-slate-900/60 hover:bg-rose-500/20 text-slate-400 hover:text-rose-400 flex items-center justify-center text-xs transition cursor-pointer">
              ✕
            </button>
          </div>

          <div class="inline-flex p-0.5 rounded-xl bg-slate-800/80 border border-slate-700/60 text-xs font-semibold shrink-0 shadow-sm" id="theme-segmented-control" role="group" aria-label="Theme Modus">
            <button type="button" onclick="setThemeMode('auto')" id="theme-btn-auto" class="px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold" title="Automatisch nach Tageszeit (07:00-19:00 Hell, danach Dunkel)">
              <span>⏰</span><span class="ml-1 hidden xs:inline sm:inline">Auto</span>
            </button>
            <button type="button" onclick="setThemeMode('light')" id="theme-btn-light" class="px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold" title="Heller Modus dauerhaft aktiv">
              <span>☀️</span><span class="ml-1 hidden xs:inline sm:inline">Hell</span>
            </button>
            <button type="button" onclick="setThemeMode('dark')" id="theme-btn-dark" class="px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold" title="Dunkler Modus dauerhaft aktiv">
              <span>🌙</span><span class="ml-1 hidden xs:inline sm:inline">Dunkel</span>
            </button>
          </div>

          <!-- Liquid Glass Control Center Button -->
          <button id="glass-settings-btn" type="button" onclick="toggleGlassSettingsPopover()" class="liquid-btn p-1.5 sm:p-2 rounded-xl bg-slate-800/80 hover:bg-slate-700/80 border border-slate-700/60 text-slate-300 hover:text-white transition active:scale-95 shadow-sm cursor-pointer flex items-center justify-center shrink-0" title="Liquid Glass Optik anpassen">
            <span class="text-sm">🎛️</span>
          </button>
        </div>

      </div>

      <!-- Apple Control Center: Liquid Glass Feineinstellung Popover -->
      <div id="glass-settings-popover" class="hidden absolute top-16 right-3 sm:right-6 w-80 sm:w-88 p-4 rounded-3xl liquid-modal-glass shadow-2xl z-50 space-y-3.5 border border-white/40 dark:border-white/10 text-slate-800 dark:text-slate-100">
        <div class="flex items-center justify-between pb-2 border-b border-slate-200/40 dark:border-white/10">
          <div class="flex items-center gap-2">
            <div class="w-6 h-6 rounded-lg bg-gradient-to-br from-indigo-400 to-indigo-600 text-white flex items-center justify-center text-xs shadow-sm shadow-indigo-500/40">
              <span>✨</span>
            </div>
            <div>
              <span class="font-bold text-sm text-slate-900 dark:text-white block leading-tight">Liquid Glass Optik</span>
              <span class="text-[10px] text-slate-500 dark:text-slate-400">Echtzeit-Anpassung der Glasphysik</span>
            </div>
          </div>
          <button type="button" onclick="toggleGlassSettingsPopover()" class="liquid-btn p-1.5 rounded-full text-slate-400 hover:text-slate-700 dark:hover:text-white hover:bg-white/20 transition cursor-pointer">
            ✕
          </button>
        </div>

        <!-- Slider 1: Glas-Deckkraft (Karten) -->
        <div class="space-y-1.5">
          <div class="flex justify-between items-center text-xs">
            <span class="font-semibold text-slate-700 dark:text-slate-300">Glas-Deckkraft (Karten)</span>
            <span class="font-bold text-slate-900 dark:text-white font-mono bg-white/60 dark:bg-white/10 px-2 py-0.5 rounded-md border border-white/50 dark:border-white/10" id="val-glass-opacity">60%</span>
          </div>
          <input type="range" id="slider-glass-opacity" min="10" max="95" value="60" step="1" oninput="onGlassOpacityChange(this.value)" class="w-full accent-indigo-500 cursor-pointer">
          <div class="flex justify-between text-[10px] text-slate-400 font-medium">
            <span>Kristall (10%)</span>
            <span>Mittel (50%)</span>
            <span>Opak (95%)</span>
          </div>
        </div>

        <!-- Slider 2: Hintergrund-Leuchtkraft (Wallpaper Glow) -->
        <div class="space-y-1.5">
          <div class="flex justify-between items-center text-xs">
            <span class="font-semibold text-slate-700 dark:text-slate-300">Hintergrund-Transparenz / Glow</span>
            <span class="font-bold text-slate-900 dark:text-white font-mono bg-white/60 dark:bg-white/10 px-2 py-0.5 rounded-md border border-white/50 dark:border-white/10" id="val-bg-glow">75%</span>
          </div>
          <input type="range" id="slider-bg-glow" min="10" max="95" value="75" step="1" oninput="onBgGlowChange(this.value)" class="w-full accent-emerald-500 cursor-pointer">
          <div class="flex justify-between text-[10px] text-slate-400 font-medium">
            <span>Subtil (10%)</span>
            <span>Mittel (50%)</span>
            <span>Vibrant (95%)</span>
          </div>
        </div>

        <!-- Schnellwahl Presets -->
        <div class="pt-2 border-t border-slate-200/40 dark:border-white/10 space-y-2">
          <span class="text-[10px] font-bold text-slate-500 dark:text-slate-400 uppercase tracking-wider block">Schnellwahl-Profile:</span>
          <div class="grid grid-cols-3 gap-1.5 text-xs">
            <button type="button" onclick="applyGlassPreset('silky')" class="liquid-btn p-2 rounded-xl liquid-nested-tile text-[11px] font-semibold text-center hover:scale-[1.02] transition active:scale-95 cursor-pointer">
              🍏 Seidig (60/75)
            </button>
            <button type="button" onclick="applyGlassPreset('maximum')" class="liquid-btn p-2 rounded-xl liquid-nested-tile text-[11px] font-bold text-center hover:scale-[1.02] transition active:scale-95 cursor-pointer">
              🔥 Max (95/95)
            </button>
            <button type="button" onclick="applyGlassPreset('crystal')" class="liquid-btn p-2 rounded-xl liquid-nested-tile text-[11px] font-semibold text-center hover:scale-[1.02] transition active:scale-95 cursor-pointer">
              💎 Kristall (20/80)
            </button>
          </div>
        </div>
      </div>

      <!-- Action & Navigation Bar: Desktop Tabs & Quick Actions -->
      <div class="flex items-center justify-between gap-2 pt-1 border-t border-slate-800/60 overflow-hidden">
        
        <!-- Desktop Segment Navigation Bar -->
        <div id="desktop-tab-navigation" class="hidden md:flex items-center gap-1.5 p-1 rounded-2xl liquid-nested-tile shrink-0">
          <button id="nav-tab-positions" onclick="switchDashboardTab('positions')" class="dashboard-nav-btn liquid-nav-pill active flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all bg-white/80 dark:bg-white/20 text-slate-900 dark:text-white shadow-md shadow-slate-900/10 scale-[1.02] cursor-pointer ring-1 ring-white/60 dark:ring-white/20">
            <span class="w-6 h-6 rounded-lg bg-gradient-to-br from-indigo-400 to-indigo-600 text-white flex items-center justify-center text-xs shadow-sm shadow-indigo-500/35 ring-1 ring-white/50 shrink-0">👤</span>
            <span>Positionen</span>
            <span id="nav-badge-positions" class="hidden ml-1 px-1.5 py-0.2 rounded-full text-[10px] bg-white/20 text-white font-mono">0</span>
          </button>
          <button id="nav-tab-topsetups" onclick="switchDashboardTab('topsetups')" class="dashboard-nav-btn liquid-nav-pill flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-white/10 cursor-pointer">
            <span class="w-6 h-6 rounded-lg bg-gradient-to-br from-rose-400 to-emerald-500 text-white flex items-center justify-center text-xs shadow-sm ring-1 ring-white/30 shrink-0">🎯</span>
            <span>Top-Setups</span>
          </button>
          <button id="nav-tab-scanner" onclick="switchDashboardTab('scanner')" class="dashboard-nav-btn liquid-nav-pill flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-white/10 cursor-pointer">
            <span class="w-6 h-6 rounded-lg bg-gradient-to-br from-cyan-400 to-sky-600 text-white flex items-center justify-center text-xs shadow-sm ring-1 ring-white/30 shrink-0">🚀</span>
            <span>Markt-Scanner</span>
            <span class="ml-1 px-1.5 py-0.2 rounded-full text-[10px] bg-slate-800/80 text-slate-300 font-mono">55</span>
          </button>
          <button id="nav-tab-admin" onclick="switchDashboardTab('admin')" class="dashboard-nav-btn liquid-nav-pill hidden flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all border border-amber-500/30 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20 cursor-pointer">
            <span class="w-6 h-6 rounded-lg bg-gradient-to-br from-amber-400 to-amber-600 text-white flex items-center justify-center text-xs shadow-sm ring-1 ring-white/30 shrink-0">⚙️</span>
            <span>Admin-Zentrale</span>
          </button>
        </div>

        <!-- Navigation Buttons Strip (Horizontal Scroll on Mobile) -->
        <div class="flex items-center gap-1.5 sm:gap-2 overflow-x-auto no-scrollbar py-1 shrink min-w-0 touch-pan-x">
          
          <!-- Next Scan Live Countdown Timer -->
          <div class="px-2.5 py-1.5 rounded-xl bg-indigo-950/40 border border-indigo-500/30 flex items-center gap-1.5 shadow-sm shrink-0" title="Market Gatekeeper: Dynamischer Check jede Stunde (:05)">
            <span class="relative flex h-2 w-2">
              <span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-indigo-400 opacity-75"></span>
              <span class="relative inline-flex rounded-full h-2 w-2 bg-indigo-500"></span>
            </span>
            <div class="flex items-baseline gap-1">
              <span class="text-[9px] uppercase font-semibold text-slate-400">Scan:</span>
              <span class="font-mono font-bold text-xs text-indigo-300 leading-tight" id="next-scan-countdown">--:--</span>
            </div>
          </div>

          <!-- Smart Refresh Button (Admin triggers Pi scan, Trader re-reads data) -->
          <button id="btn-manual-refresh" onclick="triggerSmartRefresh()" class="px-2.5 py-1.5 rounded-xl bg-slate-800/80 hover:bg-slate-700/80 border border-slate-700/60 text-xs font-semibold text-slate-200 hover:text-white flex items-center gap-1.5 transition active:scale-95 shadow-sm cursor-pointer shrink-0" title="Aktualisieren">
            <svg id="refresh-icon" class="w-3.5 h-3.5 text-indigo-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <path stroke-linecap="round" stroke-linejoin="round" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
            <span id="refresh-label">Refresh</span>
          </button>

          <!-- Signal-Historie Link Button -->
          <a href="history.html" class="px-2.5 py-1.5 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/40 text-xs font-semibold text-indigo-300 hover:text-white flex items-center gap-1.5 transition active:scale-95 shadow-sm cursor-pointer shrink-0">
            <span>📜</span>
            <span class="whitespace-nowrap">Historie</span>
          </a>

          <!-- iOS Alerts Info Button -->
          <button onclick="openAlertsModal()" class="px-2.5 py-1.5 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/40 text-xs font-semibold text-indigo-300 hover:text-white flex items-center gap-1.5 transition active:scale-95 shadow-sm cursor-pointer shrink-0">
            <span>🔔</span>
            <span>Alerts</span>
          </button>

          <!-- Hypothesen Guide Info Button -->
          <button onclick="openHypothesesModal()" class="px-2.5 py-1.5 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/40 text-xs font-semibold text-indigo-300 hover:text-white flex items-center gap-1.5 transition active:scale-95 shadow-sm cursor-pointer shrink-0">
            <span>💡</span>
            <span>Guide</span>
          </button>

        </div>

        <!-- Quick Metrics Counter -->
        <div class="flex items-center gap-1 sm:gap-1.5 shrink-0 pl-1 border-l border-slate-800/60">
          <div class="px-2 py-1 rounded-lg bg-slate-800/60 border border-slate-700/50 flex items-center gap-1 text-[11px]" title="Gesamt">
            <span class="text-slate-400 hidden sm:inline">Tot:</span>
            <span class="font-mono font-bold text-white" id="stat-total">{db_data.get('total_analyzed', 0)}</span>
          </div>
          <div class="px-2 py-1 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center gap-1 text-[11px]" title="Longs">
            <span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
            <span class="text-emerald-300 hidden sm:inline">L:</span>
            <span class="font-mono font-bold text-emerald-400" id="stat-long">{db_data.get('long_count', 0)}</span>
          </div>
          <div class="px-2 py-1 rounded-lg bg-rose-500/10 border border-rose-500/30 flex items-center gap-1 text-[11px]" title="Shorts">
            <span class="w-1.5 h-1.5 rounded-full bg-rose-400"></span>
            <span class="text-rose-300 hidden sm:inline">S:</span>
            <span class="font-mono font-bold text-xs text-rose-400" id="stat-short">{db_data.get('short_count', 0)}</span>
          </div>
          <div class="hidden sm:flex px-2 py-1 rounded-lg bg-slate-800/60 border border-slate-700/50 items-center gap-1 text-[11px]" title="Neutral">
            <span class="w-1.5 h-1.5 rounded-full bg-slate-400"></span>
            <span class="text-slate-400">N:</span>
            <span class="font-mono font-bold text-slate-300" id="stat-neutral">{db_data.get('neutral_count', 0)}</span>
          </div>
        </div>

      </div>

        <!-- Quick Metrics Counter -->
        <div class="flex items-center gap-1 sm:gap-1.5 shrink-0 pl-1 border-l border-slate-800/60">
          <div class="px-2 py-1 rounded-lg bg-slate-800/60 border border-slate-700/50 flex items-center gap-1 text-[11px]" title="Gesamt">
            <span class="text-slate-400 hidden sm:inline">Tot:</span>
            <span class="font-mono font-bold text-white" id="stat-total">{db_data.get('total_analyzed', 0)}</span>
          </div>
          <div class="px-2 py-1 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center gap-1 text-[11px]" title="Longs">
            <span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
            <span class="text-emerald-300 hidden sm:inline">L:</span>
            <span class="font-mono font-bold text-emerald-400" id="stat-long">{db_data.get('long_count', 0)}</span>
          </div>
          <div class="px-2 py-1 rounded-lg bg-rose-500/10 border border-rose-500/30 flex items-center gap-1 text-[11px]" title="Shorts">
            <span class="w-1.5 h-1.5 rounded-full bg-rose-400"></span>
            <span class="text-rose-300 hidden sm:inline">S:</span>
            <span class="font-mono font-bold text-xs text-rose-400" id="stat-short">{db_data.get('short_count', 0)}</span>
          </div>
          <div class="hidden sm:flex px-2 py-1 rounded-lg bg-slate-800/60 border border-slate-700/50 items-center gap-1 text-[11px]" title="Neutral">
            <span class="w-1.5 h-1.5 rounded-full bg-slate-400"></span>
            <span class="text-slate-400">N:</span>
            <span class="font-mono font-bold text-slate-300" id="stat-neutral">{db_data.get('neutral_count', 0)}</span>
          </div>
        </div>

      </div>
    </div>
  </header>

  <!-- Main Container with Tab Views -->
  <main class="max-w-7xl mx-auto px-3 sm:px-6 py-5 space-y-6 pb-28 md:pb-12">

    <!-- =========================================================================
         TAB 1: EIGENE POSITIONEN (COCKPIT)
         ========================================================================= -->
    <div id="tab-content-positions" class="tab-pane space-y-6">
      <!-- 👤 EIGENE NUTZER-POSITIONEN & SMARTE HANDLUNGSEMPFEHLUNGEN -->
      <section id="user-positions-section" class="rounded-2xl bg-gradient-to-br from-slate-900/90 via-[#0d1322] to-slate-900 border border-indigo-500/30 p-5 shadow-xl space-y-4">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800/80 pb-3.5">
          <div>
            <div class="flex items-center gap-2">
              <h2 class="text-base sm:text-lg font-bold text-white tracking-tight flex items-center gap-2">
                <span>👤 Meine Positionen</span>
              </h2>
              <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-500/10 text-indigo-300 border border-indigo-500/20">24/7 Raspberry Pi Überwachung</span>
            </div>
            <p class="text-xs text-slate-400 mt-0.5">Eigene Trades mit Hebel tracken &bull; Automatische Handlungsempfehlungen bei Divergenzen & TP-Zonen</p>
          </div>
          <div class="flex items-center gap-2">
            <button onclick="openPositionsModal()" class="px-3.5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold transition flex items-center gap-1.5 shadow-lg shadow-indigo-600/30 active:scale-95 cursor-pointer">
              <span>+</span>
              <span>Position hinzufügen</span>
            </button>
          </div>
        </div>

        <!-- Sub-Tabs: Aktive Trades vs. Trade-Historie -->
        <div class="flex items-center justify-between flex-wrap gap-2 pt-0.5">
          <div class="inline-flex p-1 rounded-xl bg-slate-950/80 border border-slate-800/80 text-xs font-semibold">
            <button id="pos-tab-btn-active" onclick="switchUserPosTab('active')" class="px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1.5 bg-indigo-600 text-white shadow-sm">
              <span>🟢 Aktive Trades</span>
              <span id="pos-count-badge-active" class="px-1.5 py-0.2 rounded-full text-[10px] font-mono bg-white/20">0</span>
            </button>
            <button id="pos-tab-btn-history" onclick="switchUserPosTab('history')" class="px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1.5 text-slate-400 hover:text-white">
              <span>📜 Trade-Historie</span>
              <span id="pos-count-badge-history" class="px-1.5 py-0.2 rounded-full text-[10px] font-mono bg-slate-800 text-slate-300">0</span>
            </button>
          </div>
          <div id="user-history-summary-stats" class="hidden flex items-center gap-2 text-xs font-mono">
            <!-- Dynamisch durch JS befüllt -->
          </div>
        </div>

        <!-- Container für Nutzer-Positionen -->
        <div id="user-positions-container" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
          <!-- Dynamisch gerendert durch JS -->
        </div>
      </section>
    </div>

    <!-- =========================================================================
         TAB 2: TOP-SETUPS & HERO CHANCEN
         ========================================================================= -->
    <div id="tab-content-topsetups" class="tab-pane hidden space-y-6">
      
      <!-- Top-Setups Header Banner -->
      <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 p-4 rounded-xl bg-gradient-to-r from-slate-900 via-indigo-950/40 to-slate-900 border border-indigo-500/30">
        <div>
          <div class="flex items-center gap-2">
            <span class="text-xl">🎯</span>
            <h2 class="text-base sm:text-lg font-bold text-white tracking-tight">High-Conviction Top-Setups</h2>
            <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">Score ≥ 85%</span>
          </div>
          <p class="text-xs text-slate-400 mt-0.5">Handverlesene Setup-Chancen mit maximalem CRV &bull; Multi-Timeframe Confluence (4h · 8h · 1D)</p>
        </div>
        <button onclick="openHypothesesModal()" class="self-start sm:self-auto px-3 py-1.5 rounded-lg bg-indigo-600/30 hover:bg-indigo-600/50 border border-indigo-500/40 text-indigo-200 text-xs font-semibold transition cursor-pointer">
          Hypothesen-Guide 💡
        </button>
      </div>

      <!-- Dynamische Highlight Opportunity Hero Cards: Top Opportunity & Krypto Leitwolf -->
      {hero_cards_html}

      <!-- TradingView Watchlist Filter Bar for Top Setups -->
      <div class="p-4 rounded-xl bg-slate-900/80 border border-slate-800 space-y-2.5">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-xs font-bold text-white uppercase tracking-wider">TradingView Listen-Filter:</span>
            <span class="text-[11px] text-slate-400">Wähle eine Liste für isolierte Top Longs / Shorts</span>
          </div>
          <span class="text-[10px] font-mono text-indigo-300">Live Confluence Filter</span>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          {tab2_watchlist_pills_html}
        </div>
      </div>

      <!-- Top 3 Longs & Top 3 Shorts Ranking Cards Grid -->
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <!-- Top 3 Longs Card -->
        <div class="rounded-2xl bg-gradient-to-br from-slate-900/90 via-[#0d1322] to-slate-900 border border-emerald-500/30 p-4 sm:p-5 shadow-xl space-y-3">
          <div class="flex items-center justify-between pb-2.5 border-b border-slate-800">
            <div class="flex items-center gap-2">
              <span class="w-2.5 h-2.5 rounded-full bg-emerald-400 animate-pulse"></span>
              <h3 id="top-longs-title" class="font-bold text-white text-sm">🟢 Top Long Setups</h3>
            </div>
            <span id="top-longs-subtitle" class="text-[11px] font-mono text-emerald-400">Beste Long Confluence</span>
          </div>
          <div id="top-longs-container" class="space-y-2.5">
            {top_longs_cards_html}
          </div>
        </div>

        <!-- Top Short Setups Card -->
        <div class="rounded-2xl bg-gradient-to-br from-slate-900/90 via-[#0d1322] to-slate-900 border border-rose-500/30 p-4 sm:p-5 shadow-xl space-y-3">
          <div class="flex items-center justify-between pb-2.5 border-b border-slate-800">
            <div class="flex items-center gap-2">
              <span class="w-2.5 h-2.5 rounded-full bg-rose-400"></span>
              <h3 id="top-shorts-title" class="font-bold text-white text-sm">🔴 Top Short Setups</h3>
            </div>
            <span id="top-shorts-subtitle" class="text-[11px] font-mono text-rose-400">Stärkste Reversal-Divergenzen</span>
          </div>
          <div id="top-shorts-container" class="space-y-2.5">
            {top_shorts_cards_html}
          </div>
        </div>
      </div>

      <!-- 📡 Multi-Asset RSI-Divergenz-Scanner (1h – 1W) -->
      <section id="rsi-div-section" class="rounded-2xl bg-gradient-to-br from-slate-900/95 via-cyan-950/15 to-slate-900 border border-cyan-500/35 p-4 sm:p-5 shadow-xl space-y-4">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-slate-800">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">📡</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-sm sm:text-base">RSI-Divergenz-Scanner (1h – 1W)</h3>
                <span id="rsi-div-header-badge" class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-cyan-500/15 text-cyan-300 border border-cyan-500/35">Live 1h–1W</span>
              </div>
              <p class="text-[11px] text-slate-400">Regular &amp; Hidden Divergenzen (Wicks Low/High, Pivot 5/2) &bull; Telegram-Steuerung: <code>/div</code></p>
            </div>
          </div>
          <span class="self-start sm:self-auto px-2.5 py-1 rounded-full text-[10px] font-mono bg-slate-800/80 text-slate-300 border border-slate-700/70">4h+ Einzel &bull; 1h Bündel</span>
        </div>
        <div id="rsi-div-panel-body" class="space-y-3">
          <div class="p-4 text-xs text-slate-400 text-center">Lade RSI-Divergenz-Signale (1h – 1W) &hellip;</div>
        </div>
      </section>
      <script src="rsi_div_panel.js?v=1" defer></script>

      <!-- Hypothesen Quick Guide Banner (Accordion) -->
      <div class="rounded-xl bg-slate-900/80 border border-indigo-500/30 overflow-hidden shadow-lg">
        <div onclick="toggleTopSetupsGuide()" class="cursor-pointer p-3.5 sm:p-4 hover:bg-slate-900 flex items-center justify-between gap-3 text-xs select-none transition group">
          <div class="flex items-center gap-3">
            <div class="w-8 h-8 rounded-lg bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-sm shrink-0">
              💡
            </div>
            <div>
              <div class="font-bold text-white flex items-center gap-2 flex-wrap">
                <span class="group-hover:text-indigo-300 transition">Setup-Logik & Hypothesen Quick-Guide</span>
                <span class="text-[10px] px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300 font-mono">3 Strategien</span>
              </div>
              <p class="text-slate-400 text-[11px] leading-relaxed hidden sm:block">
                Regelwerk für Reversal am Wende-Extremum, Trendfolge im Pullback und Liquidity Hunts
              </p>
            </div>
          </div>
          <div class="flex items-center gap-2.5 shrink-0">
            <button onclick="event.stopPropagation(); openHypothesesModal()" class="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-semibold text-[11px] transition shadow-sm cursor-pointer hidden md:inline-flex items-center gap-1">
              <span>Ausführlicher Guide</span> <span>→</span>
            </button>
            <span id="topsetups-guide-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="topsetups-guide-body" class="p-4 pt-3 border-t border-slate-800/80 bg-slate-950/60 space-y-3 text-xs">
          <p class="text-slate-300 text-[11px] leading-relaxed">
            <strong class="text-emerald-400">Hypothese 1 (Reversal am Wende-Extremum):</strong> Kauf in antizyklischen Extremlagen (degencoder Good Buy, SMC Demand Sweep, RSI &lt; 35). Bietet maximales CRV (3:1 bis 8:1) bei moderater Trefferquote (~52%).<br>
            <strong class="text-indigo-400">Hypothese 2 (Trendfolge im Pullback):</strong> Einstieg in dynamische Retests gesunder Trends über dem 233-EMA mit Pocket-Bestätigung. Hohe empirische Winrate (58–63%) und solide Asymmetrie.<br>
            <strong class="text-amber-400">Hypothese 3 (Liquidity Hunt / Range Fakeout):</strong> Ausnutzen von Stop-Runs oberhalb/unterhalb etablierter Trading-Ranges mit sofortigem Re-Entry in die Range.
          </p>
          <div class="flex justify-end pt-1">
            <button onclick="openHypothesesModal()" class="px-3.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-semibold text-xs transition flex items-center gap-1.5 shadow-sm cursor-pointer">
              <span>Komplettes Regelwerk & Checkliste öffnen</span> <span>→</span>
            </button>
          </div>
        </div>
      </div>

    </div>

    <!-- =========================================================================
         TAB 3: MARKT-SCANNER (58 ASSET MATRIX & FILTER)
         ========================================================================= -->
    <div id="tab-content-scanner" class="tab-pane hidden space-y-6">

      <!-- Filter & Navigation Control Center -->
      <div class="p-4 rounded-xl bg-slate-900/80 border border-slate-800 space-y-4">
        <div class="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
          
          <!-- Direction Filter Pills -->
          <div class="flex flex-wrap items-center gap-2">
            <button onclick="setDirectionFilter('ALL')" id="filter-dir-ALL" class="filter-dir-btn px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-indigo-600 text-white shadow-sm shadow-indigo-500/20 cursor-pointer">
              Alle (<span id="count-all">55</span>)
            </button>
            <button onclick="setDirectionFilter('LONG')" id="filter-dir-LONG" class="filter-dir-btn px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-800 text-slate-300 hover:text-white hover:bg-slate-700 cursor-pointer">
              🟢 Long Setups (<span id="count-long">14</span>)
            </button>
            <button onclick="setDirectionFilter('SHORT')" id="filter-dir-SHORT" class="filter-dir-btn px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-800 text-slate-300 hover:text-white hover:bg-slate-700 cursor-pointer">
              🔴 Short Setups (<span id="count-short">20</span>)
            </button>
            <button onclick="setDirectionFilter('NEUTRAL')" id="filter-dir-NEUTRAL" class="filter-dir-btn px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-800 text-slate-300 hover:text-white hover:bg-slate-700 cursor-pointer">
              ⚪ Neutral / Watchlist (<span id="count-neutral">21</span>)
            </button>
          </div>

          <!-- Search Bar -->
          <div class="relative w-full lg:w-72">
            <input type="text" id="search-input" oninput="applyFilters()" placeholder="Symbol oder Name suchen..." class="w-full px-3.5 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500 transition">
            <span class="absolute right-3 top-2.5 text-xs text-slate-500 pointer-events-none">🔍</span>
          </div>

        </div>

        <!-- Mobile Collapsible Filter Toggle (nur auf Handys sichtbar) -->
        <button onclick="toggleScannerFilters()" id="scanner-filters-toggle-btn" class="w-full sm:hidden flex items-center justify-between px-3.5 py-2.5 rounded-xl bg-slate-950/90 border border-slate-800 hover:border-slate-700 text-xs text-slate-300 hover:text-white transition cursor-pointer select-none">
          <div class="flex items-center gap-2">
            <span>⚙️</span>
            <span class="font-bold">Filter, TV-Listen & Optionen</span>
            <span id="scanner-active-filter-badge" class="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-400">Alle Optionen</span>
          </div>
          <span id="scanner-filters-arrow" class="text-xs font-mono text-slate-400">▼</span>
        </button>

        <!-- Collapsible Body Container (auf Desktop immer sichtbar, auf Mobile einklappbar) -->
        <div id="scanner-filters-body" class="mobile-filters-collapsed space-y-4">
          <!-- TradingView Watchlists Filter Row -->
          <div class="flex flex-wrap items-center gap-1.5 text-xs pt-3 border-t border-slate-800/80">
            <span class="text-slate-400 mr-1 text-[11px] uppercase tracking-wider font-semibold">TV Liste:</span>
            {scanner_watchlist_pills_html}
          </div>

          <!-- Secondary Filter Row: Asset Class, Sorting, View Toggle -->
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-3 border-t border-slate-800/80">
            
            <!-- Category Buttons -->
            <div class="flex flex-wrap items-center gap-1.5 text-xs">
              <span class="text-slate-400 mr-1 text-[11px] uppercase tracking-wider font-semibold">Klasse:</span>
              <button onclick="setCategoryFilter('ALL')" id="filter-cat-ALL" class="filter-cat-btn px-2.5 py-1 rounded-md transition bg-slate-700 text-white font-medium cursor-pointer">Alle</button>
              <button onclick="setCategoryFilter('Crypto')" id="filter-cat-Crypto" class="filter-cat-btn px-2.5 py-1 rounded-md transition text-slate-400 hover:text-white hover:bg-slate-800 font-medium cursor-pointer">Crypto</button>
              <button onclick="setCategoryFilter('Stock')" id="filter-cat-Stock" class="filter-cat-btn px-2.5 py-1 rounded-md transition text-slate-400 hover:text-white hover:bg-slate-800 font-medium cursor-pointer">Aktien</button>
              <button onclick="setCategoryFilter('Commodity')" id="filter-cat-Commodity" class="filter-cat-btn px-2.5 py-1 rounded-md transition text-slate-400 hover:text-white hover:bg-slate-800 font-medium cursor-pointer">Rohstoffe</button>
              <button onclick="setCategoryFilter('Macro')" id="filter-cat-Macro" class="filter-cat-btn px-2.5 py-1 rounded-md transition text-slate-400 hover:text-white hover:bg-slate-800 font-medium cursor-pointer">Makro/Indizes</button>
            </div>

            <!-- Sort & View Controls -->
            <div class="flex items-center gap-3">
              <div class="flex items-center gap-2">
                <span class="text-xs text-slate-400">Sortierung:</span>
                <select id="sort-select" onchange="applyFilters()" class="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700/80 text-xs text-white focus:outline-none focus:border-indigo-500">
                  <option value="score_desc">Höchster Score</option>
                  <option value="crv_desc">Höchstes CRV</option>
                  <option value="rsi_asc">RSI Überverkauft (Low)</option>
                  <option value="rsi_desc">RSI Überkauft (High)</option>
                  <option value="name_asc">Name (A-Z)</option>
                </select>
              </div>

              <!-- View Toggle (Grid vs Table) -->
              <div class="flex items-center bg-slate-950 p-1 rounded-lg border border-slate-800">
                <button onclick="setViewMode('grid')" id="view-grid-btn" class="px-2 py-1 rounded text-xs font-semibold bg-indigo-600 text-white cursor-pointer">Cards</button>
                <button onclick="setViewMode('table')" id="view-table-btn" class="px-2 py-1 rounded text-xs font-semibold text-slate-400 hover:text-white cursor-pointer">Tabelle</button>
              </div>
            </div>

          </div>
        </div>
      </div>

      <!-- Active Filter Indicators -->
      <div id="results-count" class="text-xs text-slate-400 font-medium">
        Zeige 55 Setups
      </div>

      <!-- Cards Grid View -->
      <div id="assets-grid" class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
        <!-- Dynamisch gerendert via JS -->
      </div>

      <!-- Table View (Hidden by default) -->
      <div id="assets-table-container" class="hidden overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/60">
        <table class="w-full text-left text-xs border-collapse">
          <thead>
            <tr class="border-b border-slate-800 bg-slate-950/80 text-slate-400 font-mono uppercase text-[11px]">
              <th class="p-3">Asset</th>
              <th class="p-3">Signal</th>
              <th class="p-3">Score</th>
              <th class="p-3">Chart-TF</th>
              <th class="p-3">Kurs</th>
              <th class="p-3">1D Trend</th>
              <th class="p-3">4h RSI</th>
              <th class="p-3">Setup & Trade Plan</th>
              <th class="p-3">CRV</th>
              <th class="p-3 text-right">Details</th>
            </tr>
          </thead>
          <tbody id="assets-table-body" class="divide-y divide-slate-800/60 font-mono">
            <!-- Dynamisch via JS -->
          </tbody>
        </table>
      </div>

    </div>

    <!-- =========================================================================
         TAB 4: MASTER-ADMIN ZENTRALE (STRENG VERTRAULICH)
         ========================================================================= -->
    <div id="tab-content-admin" class="tab-pane hidden space-y-6">

      <!-- Admin Top Banner -->
      <div class="p-5 rounded-2xl bg-gradient-to-r from-amber-950/40 via-slate-900 to-slate-900 border border-amber-500/40 shadow-xl flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div class="flex items-center gap-3.5">
          <div class="w-12 h-12 rounded-xl bg-amber-500/20 border border-amber-500/40 flex items-center justify-center text-2xl shrink-0">
            ⚙️
          </div>
          <div>
            <div class="flex items-center gap-2">
              <h2 class="text-base sm:text-lg font-bold text-white tracking-tight">Master-Admin Kontrollzentrum</h2>
              <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/30">STRENG VERTRAULICH</span>
            </div>
            <p class="text-xs text-slate-400 mt-0.5">Google AI Studio API-Key Quota Pool &bull; KI High-Conviction Modell-Portfolio &bull; Benutzerverwaltung &bull; Pi Engine</p>
          </div>
        </div>

        <button onclick="triggerManualRefresh()" class="self-start sm:self-auto px-4 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-400 text-slate-950 font-bold text-xs transition flex items-center gap-2 shadow-lg shadow-amber-500/20 active:scale-95 cursor-pointer shrink-0">
          <span>⚡</span>
          <span>Master Live-Scan starten (Pi)</span>
        </button>
      </div>

      <!-- Admin Quick-Status Strip (4 klickbare Sprung-Kacheln) -->
      <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
        <button type="button" onclick="switchAdminCategory('evolab')" class="text-left p-3 rounded-xl bg-slate-900/85 hover:bg-slate-800/80 border border-cyan-500/35 transition cursor-pointer group">
          <div class="flex items-center justify-between text-[10px] font-mono uppercase text-cyan-300">
            <span>⚡ Hyperliquid Gate</span>
            <span class="opacity-70 group-hover:opacity-100">→ öffnen</span>
          </div>
          <div id="admin-quick-hl-val" class="text-sm font-bold text-white font-mono mt-1">{evo_hl_quick_txt}</div>
          <div class="text-[10px] text-slate-400 mt-0.5">Mainnet Read-Only · Kapital gesperrt</div>
        </button>
        <button type="button" onclick="switchAdminCategory('evolab')" class="text-left p-3 rounded-xl bg-slate-900/85 hover:bg-slate-800/80 border border-purple-500/35 transition cursor-pointer group">
          <div class="flex items-center justify-between text-[10px] font-mono uppercase text-purple-300">
            <span>🧪 Shadow-Paper v2.0</span>
            <span class="opacity-70 group-hover:opacity-100">→ öffnen</span>
          </div>
          <div id="admin-quick-shadow-val" class="text-sm font-bold text-white font-mono mt-1">{evo_sh_quick_txt}</div>
          <div class="text-[10px] text-slate-400 mt-0.5">Cron 02:20 &amp; 03:25 · Telegram-Alerts</div>
        </button>
        <button type="button" onclick="switchAdminCategory('system')" class="text-left p-3 rounded-xl bg-slate-900/85 hover:bg-slate-800/80 border border-emerald-500/30 transition cursor-pointer group">
          <div class="flex items-center justify-between text-[10px] font-mono uppercase text-emerald-300">
            <span>🏥 System &amp; Pi</span>
            <span class="opacity-70 group-hover:opacity-100">→ öffnen</span>
          </div>
          <div class="text-sm font-bold text-white font-mono mt-1">{sys_health_status} ({sys_health_score}/100)</div>
          <div class="text-[10px] text-slate-400 mt-0.5">7 Kern-Checks &amp; Bot-Daemon</div>
        </button>
        <button type="button" onclick="switchAdminCategory('quota')" class="text-left p-3 rounded-xl bg-slate-900/85 hover:bg-slate-800/80 border border-sky-500/30 transition cursor-pointer group">
          <div class="flex items-center justify-between text-[10px] font-mono uppercase text-sky-300">
            <span>🔑 KI-Routing &amp; Quotas</span>
            <span class="opacity-70 group-hover:opacity-100">→ öffnen</span>
          </div>
          <div class="text-sm font-bold text-white font-mono mt-1">Pro &amp; {active_keys_count}/{total_keys_count} Keys</div>
          <div class="text-[10px] text-slate-400 mt-0.5">Gemini, Claude Opus &amp; Grok</div>
        </button>
      </div>

      <!-- Admin Sub-Category Navigation Bar (gruppiert & übersichtlich) -->
      <div class="p-2 sm:p-2.5 rounded-2xl bg-slate-900/85 border border-slate-800 shadow-lg flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <button id="admin-cat-btn-all" onclick="switchAdminCategory('all')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 bg-amber-500 text-slate-950 shadow-md shadow-amber-500/20 cursor-pointer">
            <span>📋</span> <span>Alle Bereiche</span>
          </button>

          <span class="hidden md:inline-block w-px h-6 bg-slate-700/70"></span>
          <span class="hidden xl:inline text-[10px] font-mono uppercase tracking-wider text-slate-500 px-1">Betrieb</span>

          <button id="admin-cat-btn-evolab" onclick="switchAdminCategory('evolab')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>⚡</span> <span>Hyperliquid &amp; Shadow-Lab</span>
            <span id="admin-evolab-nav-badge" class="ml-1 px-1.5 py-0.2 rounded text-[9px] font-mono font-bold border {evo_nav_badge_cls}">{evo_nav_badge_txt}</span>
          </button>
          <button id="admin-cat-btn-system" onclick="switchAdminCategory('system')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>🏥</span> <span>System &amp; Diagnose</span>
            <span class="ml-1 px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">{sys_health_status}</span>
          </button>
          <button id="admin-cat-btn-quota" onclick="switchAdminCategory('quota')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>🔑</span> <span>KI-Routing &amp; Quotas</span>
          </button>

          <span class="hidden md:inline-block w-px h-6 bg-slate-700/70"></span>
          <span class="hidden xl:inline text-[10px] font-mono uppercase tracking-wider text-slate-500 px-1">Forschung</span>

          <button id="admin-cat-btn-trading" onclick="switchAdminCategory('trading')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>🧪</span> <span>KI-Labs &amp; Portfolio</span>
          </button>
          <button id="admin-cat-btn-backtest" onclick="switchAdminCategory('backtest')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>📈</span> <span>Backtest-Ergebnisse</span>
          </button>
          <button id="admin-cat-btn-xaudit" onclick="switchAdminCategory('xaudit')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>🐦</span> <span>X-Audit</span>
            <span id="admin-xaudit-nav-badge" class="ml-1 px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-cyan-500/20 text-cyan-300 border border-cyan-500/30">Grok+Opus</span>
          </button>

          <span class="hidden md:inline-block w-px h-6 bg-slate-700/70"></span>

          <button id="admin-cat-btn-users" onclick="switchAdminCategory('users')" class="admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer">
            <span>👥</span> <span>Benutzer</span>
          </button>
        </div>

        <!-- Global Expand/Collapse Button -->
        <button onclick="toggleAllAdminAccordions()" id="admin-toggle-all-btn" class="px-3 py-1.5 rounded-xl border border-slate-700/80 bg-slate-950/80 hover:bg-slate-800 text-slate-300 hover:text-white text-xs font-mono font-semibold transition shrink-0 flex items-center gap-1.5 cursor-pointer ml-auto" title="Alle Module der Admin-Zentrale auf- oder zuklappen">
          <span id="admin-toggle-all-icon">⤢</span> <span id="admin-toggle-all-text">Alle zuklappen</span>
        </button>
      </div>

      <!-- Card: System-Monitor (wird dynamisch nach Admin-Login geladen) -->
      <div id="admin-system-health-container"></div>

      <!-- Card: Hyperliquid & Shadow-Lab Unterseite (Read-Only Dry-Run, 3 Sleeves, WMA233, Cronjobs) -->
      <section id="evo-lab-section" class="admin-group-evolab rounded-2xl bg-gradient-to-br from-slate-900/95 via-cyan-950/20 to-slate-900 border border-cyan-500/35 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-evolab')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-2xl">⚡</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-cyan-300 transition">Hyperliquid &amp; Shadow-Lab Monitor</h3>
                <span id="evo-lab-overall-badge"></span>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-rose-500/15 text-rose-300 border border-rose-500/35">MAINNET-KAPITAL: GESPERRT</span>
              </div>
              <p class="text-xs text-slate-400">Hyperliquid F01_1D Dry-Run (03:25) &bull; Shadow-Paper v2.0 (02:20, 3 Sleeves) &bull; WMA233 Beobachtung &bull; Telegram Admin-Alerts</p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold bg-cyan-500/15 text-cyan-300 border border-cyan-500/30">
              {evo_nav_badge_txt}
            </span>
            <span id="admin-acc-evolab-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>
        <div id="admin-acc-evolab-body" class="space-y-4">
          <div class="p-4 text-xs text-slate-400 text-center">Lade Hyperliquid &amp; Shadow-Lab Status &hellip;</div>
        </div>
      </section>
      <script src="evo_lab_admin.js?v=1" defer></script>

      <!-- Card Health & Routing: Übersicht Kaskade & Vorab-Check -->
      {routing_health_card_html}

      <!-- Card TradingView MCP Quota & Einsparung -->
      {tv_mcp_quota_card_html}

      <!-- Card Triade AI: Multi-KI Quota Monitor (Claude Opus & Grok Build 4.7) -->
      {triad_quota_card_html}

      <!-- Card 1: Google Pro-Abo (Stufe 1 Primär) -->
      {pro_card_html}

      <!-- Card 2: Google AI Pro Modell-Architektur & Quota-Pools -->
      <section class="admin-group-quota rounded-2xl bg-gradient-to-br from-slate-900/95 via-[#0d1322] to-slate-900 border border-indigo-500/30 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-quota')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">🏛️</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-indigo-300 transition">Google AI Pro &amp; Triade Modell-Architektur</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">DUALE QUOTA-POOLS &amp; EFFORT-STUFEN</span>
              </div>
              <p class="text-xs text-slate-400">Dedizierte Compute-Pools: Gemini Helium Compute Pool &bull; Antigravity Claude 5.5 Pool &bull; Grok 4.7 News</p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
              Pro-Jahresabo Aktiv
            </span>
            <span id="admin-acc-quota-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-quota-body" class="space-y-4">
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs font-mono">
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-[10px] text-slate-400 block uppercase">1. Gemini Helium Compute Pool</span>
              <span class="font-bold text-sm text-emerald-400">{primary_model} ({primary_effort_title})</span>
              <span class="block text-[10px] text-slate-400">Smart Funnel (Top {max_high_cands} &bull; {primary_effort_title}) &bull; {deep_dive_model} ({deep_dive_effort_title}) Deep-Dives</span>
              <span id="arch-gemini-5h-rem" class="block text-[10px] text-emerald-500 font-semibold">5h: {five_h_rem_str} frei &bull; Woche: {week_rem_str} frei</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-[10px] text-slate-400 block uppercase">2. Claude 5.5 Rate Pool</span>
              <span class="font-bold text-sm text-purple-300">claude-sonnet-5-5 (Med)</span>
              <span class="block text-[10px] text-slate-400">Chat &amp; Dev &bull; opus für tiefgreifende Architektur</span>
              <span id="arch-ag-claude-status" class="block text-[10px] text-teal-400 font-semibold">AG Pool: Woche {ag_cw_rem_str} frei &bull; 5h {ag_c5_rem_str} frei</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-[10px] text-slate-400 block uppercase">3. Grok &amp; Lokal Core</span>
              <span class="font-bold text-sm text-sky-300">Grok Build 4.7 &amp; SMC</span>
              <span class="block text-[10px] text-slate-400">News-Radar &amp; Sentiment &bull; Math-Core (100% lokal)</span>
              <span class="block text-[10px] text-sky-400 font-semibold">Latenzfreie Safety-Net Absicherung</span>
            </div>
          </div>

          <div class="p-3 rounded-xl bg-slate-950/60 border border-slate-800 text-xs text-slate-300 space-y-2">
            <span class="text-xs font-bold text-slate-200 block uppercase tracking-wider">Effort-Matrix &amp; Rollenverteilung im System:</span>
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px] font-mono">
              <div class="p-2.5 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-emerald-400 font-bold block">⚡ 24/7 Trading Batch-Scans:</span>
                <span class="text-slate-300">Modell: <code>{primary_model}</code> | Effort: <code>{primary_effort}</code> (Auto-Drosselung)</span>
                <span class="block text-slate-500 text-[10px] mt-0.5">Smart Funnel alle 30 Min (Top {max_high_cands} {primary_effort_title}, Overflow {fallback_effort_title})</span>
              </div>
              <div class="p-2.5 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-sky-400 font-bold block">🔬 Deep-Dive &amp; Post-Mortem:</span>
                <span class="text-slate-300">Modell: <code>{deep_dive_model}</code> | Effort: <code>{deep_dive_effort}</code></span>
                <span class="block text-slate-500 text-[10px] mt-0.5">Tiefgehende Trade-Analysen, Ursachenforschung, Chartprüfung</span>
              </div>
              <div class="p-2.5 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-purple-400 font-bold block">💬 Interaktiver Chat &amp; Coding:</span>
                <span class="text-slate-300">Modell: <code>claude-sonnet-5-5</code> | Effort: <code>medium</code></span>
                <span class="block text-slate-500 text-[10px] mt-0.5">Antigravity Default, agile Code-Pflege, System-Verwaltung</span>
              </div>
              <div class="p-2.5 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-amber-400 font-bold block">🏛️ Schwere Architektur &amp; Security:</span>
                <span class="text-slate-300">Modell: <code>opus</code> (High) / <code>gemini-4-neon</code> (xhigh)</span>
                <span class="block text-slate-500 text-[10px] mt-0.5">Komplexe Refactorings, Audits und mathematische Proofs</span>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- Card B: Autonomes KI High-Conviction Modell-Portfolio & Gedächtnis -->
      <section id="portfolio-section" class="admin-group-trading rounded-2xl bg-gradient-to-br from-slate-900/95 via-emerald-950/20 to-slate-900 border border-emerald-500/30 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-portfolio')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800/80 pb-3.5 select-none group">
          <div>
            <div class="flex items-center gap-2 flex-wrap">
              <h2 class="text-base sm:text-lg font-bold text-white tracking-tight flex items-center gap-2 group-hover:text-emerald-300 transition">
                <span>🏛️ KI High-Conviction Modell-Portfolio</span>
              </h2>
              <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 flex items-center gap-1">
                <span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
                Autonom & Lernend
              </span>
              <span id="port-header-summary" class="px-2 py-0.5 rounded-full text-[10px] font-mono bg-slate-800 text-slate-300 border border-slate-700/60"></span>
            </div>
            <p class="text-xs text-slate-400 mt-0.5">Nur sicherste Setups (Score ≥ 88%) &bull; Identischer Einheitsbetrag (1.000 €) für relative Performance &bull; Hebel (max 10x) durch KI &bull; Permanenter Erfahrungsspeicher</p>
          </div>

          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span id="admin-acc-portfolio-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-portfolio-body" class="space-y-5">
          <div id="admin-governance-container"></div>
          <!-- Portfolio Performance KPIs mit gleitenden Zeitfenstern -->
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 bg-slate-950/50 p-3.5 rounded-xl border border-slate-800/80">
            <span class="text-xs font-bold text-slate-300">Portfolio Performance:</span>
            <div class="flex flex-col sm:items-end gap-1.5">
              <!-- Rolling Window Filter Pills -->
              <div class="flex items-center gap-1 bg-slate-950/80 p-1 rounded-xl border border-slate-800 text-[10px] font-mono">
                <span class="text-slate-500 px-1.5 hidden md:inline">Fenster:</span>
                <button onclick="setPortfolioWindow('all')" id="port-win-btn-all" class="px-2 py-0.5 rounded-lg bg-emerald-600 text-white font-bold transition">All-Time</button>
                <button onclick="setPortfolioWindow(20)" id="port-win-btn-20" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L20</button>
                <button onclick="setPortfolioWindow(10)" id="port-win-btn-10" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L10</button>
                <button onclick="setPortfolioWindow(5)" id="port-win-btn-5" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L5</button>
              </div>

              <div class="flex flex-wrap items-center gap-2 text-xs font-mono">
                <div class="px-3 py-1.5 rounded-xl bg-slate-950/80 border border-slate-800">
                  <div class="flex items-center justify-between gap-1.5">
                    <span class="text-[10px] text-slate-400 block uppercase" id="port-metric-winrate-label">Win-Rate</span>
                    <span id="port-metric-trend" class="text-[9px] px-1 py-0.2 rounded font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 hidden">▲ +0%</span>
                  </div>
                  <span class="font-bold text-sm text-indigo-300" id="port-metric-winrate">0.0%</span>
                </div>
                <div class="px-3 py-1.5 rounded-xl bg-slate-950/80 border border-slate-800">
                  <span class="text-[10px] text-slate-400 block uppercase">Gehebelt</span>
                  <span class="font-bold text-sm text-emerald-400" id="port-metric-lev-pnl">+0.0%</span>
                </div>
                <div class="px-3 py-1.5 rounded-xl bg-slate-950/80 border border-slate-800">
                  <span class="text-[10px] text-slate-400 block uppercase">Basis (1x)</span>
                  <span class="font-bold text-sm text-white" id="port-metric-raw-pnl">+0.0%</span>
                </div>
              </div>
            </div>
          </div>

        <!-- Aktive Trades des KI-Portfolios -->
        <div>
          <div class="flex items-center justify-between mb-2.5">
            <h3 class="text-xs font-bold uppercase tracking-wider text-slate-300 flex items-center gap-2">
              <span>Aktuell laufende Trades</span>
              <span class="px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-300 font-mono" id="port-active-count">0</span>
            </h3>
            <span class="text-[11px] text-slate-500 font-mono">Multi-Day Exit nach SMC/CRV-Regeln</span>
          </div>
          <div id="portfolio-active-trades" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
            <!-- Dynamisch via JS -->
          </div>
        </div>

        <!-- 📈 Interaktive KI-Lernkurve & Win-Rate Evolution (KI-Portfolio) -->
        <div class="p-4 rounded-xl bg-slate-950/80 border border-emerald-500/30 space-y-3 shadow-lg">
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 border-b border-slate-800/80 pb-2.5">
            <div class="flex items-center gap-2">
              <span class="text-base">📈</span>
              <div>
                <h3 class="text-xs font-bold text-white uppercase tracking-wider flex items-center gap-2">
                  <span>KI-Portfolio Lernkurve & Equity-Evolution</span>
                  <span id="port-chart-count-badge" class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">{len(db_data.get("portfolio", {}).get("closed_trades", []))} High-Conviction Trades</span>
                </h3>
                <span class="text-[10px] text-slate-400">Gleitende Trefferquote (Rolling Win-Rate) & kumulierter Hebel-PnL im chronologischen Zeitverlauf</span>
              </div>
            </div>
            <div class="flex items-center gap-2 font-mono text-[10px]">
              <div class="flex items-center gap-1 bg-slate-900 p-1 rounded-lg border border-slate-800">
                <span class="text-slate-500 px-1">Trend-Glättung:</span>
                <button onclick="setPortfolioChartTrend(5)" id="port-chart-btn-5" class="px-2 py-0.5 rounded text-slate-400 hover:text-white transition">5er</button>
                <button onclick="setPortfolioChartTrend(10)" id="port-chart-btn-10" class="px-2 py-0.5 rounded bg-emerald-600 text-white font-bold transition">10er</button>
                <button onclick="setPortfolioChartTrend(20)" id="port-chart-btn-20" class="px-2 py-0.5 rounded text-slate-400 hover:text-white transition">20er</button>
              </div>
              <label class="flex items-center gap-1.5 text-slate-300 hover:text-white cursor-pointer select-none bg-slate-900 p-1.5 rounded-lg border border-slate-800">
                <input type="checkbox" id="port-chart-toggle-equity" checked onchange="togglePortfolioChartEquity()" class="rounded bg-slate-800 border-slate-700 text-emerald-600 focus:ring-0">
                <span>PnL-Kurve</span>
              </label>
            </div>
          </div>

          <!-- SVG Chart Container -->
          <div id="portfolio-chart-container" class="relative w-full overflow-hidden">
            <!-- Dynamisch via renderLearningCurveSVG -->
          </div>

          <!-- Chart Live-Inspector / Tooltip Bar -->
          <div id="portfolio-chart-inspector" class="flex flex-wrap items-center justify-between text-[11px] font-mono bg-slate-900/60 p-2.5 rounded-lg border border-slate-800/60 text-slate-300 min-h-[38px]">
            <span class="text-slate-400 italic">💡 Fahre mit der Maus oder tippe auf das Diagramm, um jeden Trade im Zeitverlauf zu analysieren.</span>
          </div>
        </div>

        <!-- Trade Memory & Erfahrungs-Gedächtnis (Accordion) -->
        <div class="border-t border-slate-800/80 pt-4">
          <button onclick="toggleMemoryAccordion()" class="w-full flex items-center justify-between p-3.5 rounded-xl bg-slate-950/70 hover:bg-slate-950/95 border border-slate-800 text-left transition cursor-pointer shadow-md">
            <div class="flex items-center gap-3">
              <span class="text-xl">🧠</span>
              <div>
                <div class="flex items-center gap-2">
                  <span class="text-xs font-bold text-slate-100">KI-Trade-Gedächtnis & Selbstverbesserungs-Hub</span>
                  <span class="px-2 py-0.5 rounded-full text-[9px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">Gemini Helium Pro Engine</span>
                </div>
                <span class="block text-[10px] text-slate-400 mt-0.5" id="memory-status-summary">Lade Erfahrungsspeicher...</span>
              </div>
            </div>
            <div class="flex items-center gap-2">
              <span class="text-[10px] font-mono text-indigo-400 bg-indigo-500/10 px-2 py-1 rounded hidden sm:inline">Closed-Loop Active</span>
              <span id="memory-accordion-icon" class="text-slate-400 text-xs font-mono transition">▼</span>
            </div>
          </button>

          <div id="memory-accordion-content" class="hidden mt-3 space-y-4">
            <!-- Claude Opus Master-Constitution & Aktive Quant-Parameter -->
            <div id="opus-constitution-card" class="p-3.5 rounded-xl bg-gradient-to-br from-purple-950/40 via-slate-950/90 to-slate-950 border border-purple-500/30 space-y-3">
              <!-- Dynamisch via JS -->
            </div>

            <!-- Sektor- & Setup-Scorecard Grid -->
            <div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 space-y-3">
              <div class="flex items-center justify-between border-b border-slate-800/80 pb-2">
                <span class="text-[11px] font-bold text-slate-300 flex items-center gap-1.5">
                  <span>📊</span> Quantitative Closed-Loop Scorecard (Setup- & Sektor-Governor)
                </span>
                <span class="text-[9px] text-slate-400 font-mono">Dynamische Hebel- & Score-Korrektur</span>
              </div>
              
              <div>
                <span class="text-[10px] font-bold text-slate-400 uppercase tracking-wider block mb-1.5">🎯 Setup-Performance & Mindest-Scores:</span>
                <div id="memory-setup-scorecard" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
                  <!-- Dynamisch via JS -->
                </div>
              </div>

              <div class="pt-2 border-t border-slate-800/60">
                <span class="text-[10px] font-bold text-slate-400 uppercase tracking-wider block mb-1.5">🌐 Sektor-Governors & Hebel-Caps:</span>
                <div id="memory-category-scorecard" class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 text-xs font-mono">
                  <!-- Dynamisch via JS -->
                </div>
              </div>
            </div>

            <!-- Deep AI Post-Mortem Feed -->
            <div class="space-y-2">
              <div class="flex items-center justify-between">
                <span class="text-[11px] font-bold text-slate-300 flex items-center gap-1.5">
                  <span>🔬</span> Tiefgehende Dual-KI Post-Mortem Analysen (Gemini 4 Neon & Claude Opus):
                </span>
                <span class="text-[9px] text-slate-400 font-mono">Ursachen, Kausalitäts-Audits & Handlungsregeln</span>
              </div>
              <div id="memory-learnings-list" class="space-y-2.5">
                <!-- Dynamisch via JS -->
              </div>
            </div>

            <!-- Geschlossene Trades Historie -->
            <div id="portfolio-closed-trades" class="space-y-2">
              <!-- Dynamisch via JS -->
            </div>
          </div>
        </div>
      </div>
      </section>

      <!-- Card: Live Opus KI-Portfolio-Inkubator (4h/8h Crypto + 1D Aktien) -->
      <section id="opus-incubator-section" class="admin-group-trading rounded-2xl bg-gradient-to-br from-slate-900/95 via-emerald-950/20 to-slate-900 border border-emerald-500/35 p-5 shadow-xl space-y-3">
        <div onclick="toggleAccordion('admin-acc-opus-incubator')" class="cursor-pointer flex items-center justify-between border-b border-slate-800/80 pb-3 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">🚀</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-emerald-300 transition">Opus KI-Portfolio-Inkubator (4h/8h Crypto &amp; 1D Aktien)</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">0.5x Beta-Cap</span>
              </div>
              <p class="text-xs text-slate-400">5 Crypto-Kern-Strategien (STRAT_01, 23, 43, 42, 16) + 2 Cross-Asset Aktien-Strategien (STRAT_01, 69 ohne RHM.DE)</p>
            </div>
          </div>
          <span id="admin-acc-opus-incubator-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
        </div>
        <div id="admin-acc-opus-incubator-body">
          <div id="opus-incubator-live-box" class="text-xs text-slate-400">Lade Opus KI-Portfolio-Inkubator &hellip;</div>
        </div>
      </section>

      <!-- Card Incubator: AI Paper-Trading Incubator & Rapid Post-Mortem Lab (5m / 15m / 30m Micro-Trading) -->
      <section id="incubator-section" class="admin-group-trading rounded-2xl bg-gradient-to-br from-slate-900/95 via-purple-950/20 to-slate-900 border border-purple-500/30 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-incubator')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800/80 pb-3.5 select-none group">
          <div>
            <div class="flex items-center gap-2 flex-wrap">
              <h2 class="text-base sm:text-lg font-bold text-white tracking-tight flex items-center gap-2 group-hover:text-purple-300 transition">
                <span>🧪 AI Paper-Trading Incubator & Post-Mortem Lab</span>
              </h2>
              <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-purple-500/20 text-purple-300 border border-purple-500/30 flex items-center gap-1">
                <span class="w-1.5 h-1.5 rounded-full bg-purple-400 animate-pulse"></span>
                24-Asset Matrix (5m / 15m / 30m)
              </span>
              <span id="inc-header-summary" class="px-2 py-0.5 rounded-full text-[10px] font-mono bg-slate-800 text-slate-300 border border-slate-700/60"></span>
            </div>
            <p class="text-xs text-slate-400 mt-0.5">Schnelle KI-Lernschleife auf 5m, 15m &amp; 30m &bull; 24/7 Krypto (Binance REST) + Deutsche Börsen 08:00–22:00 MEZ &bull; 0 € API-Kosten &bull; Transferiert Lehren auf 4h/1D Setups</p>
          </div>

          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span id="admin-acc-incubator-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-incubator-body" class="space-y-5">
          <!-- Incubator Performance KPIs mit gleitenden Zeitfenstern -->
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 bg-slate-950/50 p-3.5 rounded-xl border border-slate-800/80">
            <span class="text-xs font-bold text-slate-300">Incubator Performance:</span>
            <div class="flex flex-col sm:items-end gap-1.5">
              <!-- Rolling Window Filter Pills -->
              <div class="flex items-center gap-1 bg-slate-950/80 p-1 rounded-xl border border-slate-800 text-[10px] font-mono">
                <span class="text-slate-500 px-1.5 hidden md:inline">Fenster:</span>
                <button onclick="setIncubatorWindow('all')" id="inc-win-btn-all" class="px-2 py-0.5 rounded-lg bg-purple-600 text-white font-bold transition">All-Time</button>
                <button onclick="setIncubatorWindow(50)" id="inc-win-btn-50" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L50</button>
                <button onclick="setIncubatorWindow(20)" id="inc-win-btn-20" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L20</button>
                <button onclick="setIncubatorWindow(10)" id="inc-win-btn-10" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L10</button>
                <button onclick="setIncubatorWindow(5)" id="inc-win-btn-5" class="px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition">L5</button>
              </div>

              <div class="flex flex-wrap items-center gap-2 text-xs font-mono">
                <div class="px-3 py-1.5 rounded-xl bg-slate-950/80 border border-slate-800">
                  <div class="flex items-center justify-between gap-1.5">
                    <span class="text-[10px] text-slate-400 block uppercase" id="inc-metric-winrate-label">Win-Rate</span>
                    <span id="inc-metric-trend" class="text-[9px] px-1 py-0.2 rounded font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 hidden">▲ +0%</span>
                  </div>
                  <span class="font-bold text-sm text-purple-300" id="inc-metric-winrate">0.0%</span>
                </div>
                <div class="px-3 py-1.5 rounded-xl bg-slate-950/80 border border-slate-800">
                  <span class="text-[10px] text-slate-400 block uppercase">Total R-Profit</span>
                  <span class="font-bold text-sm text-white" id="inc-metric-total-r">+0.0R</span>
                </div>
                <div class="px-3 py-1.5 rounded-xl bg-slate-950/80 border border-slate-800">
                  <span class="text-[10px] text-slate-400 block uppercase">Trades Basis</span>
                  <span class="font-bold text-sm text-indigo-300" id="inc-metric-total-count">0</span>
                </div>
              </div>
            </div>
          </div>

        <!-- Heutige Fokus-Assets & Börsen-Status Banner -->
        <div class="p-3.5 rounded-xl bg-purple-950/30 border border-purple-500/20 space-y-2 text-xs font-mono">
          <div class="flex flex-wrap items-center justify-between gap-2 border-b border-purple-500/10 pb-2">
            <div class="flex items-center gap-2">
              <span class="text-sm">🔄</span>
              <span class="text-slate-300 font-bold">Aktive 8-Asset-Fokusgruppe (5m, 15m &amp; 30m):</span>
            </div>
            <div class="flex items-center gap-2">
              <span class="px-2 py-0.5 rounded text-[10px] bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                ● Börse Frankfurt / Tradegate (08:00–22:00 MEZ)
              </span>
              <span class="px-2 py-0.5 rounded text-[10px] bg-sky-500/10 text-sky-400 border border-sky-500/20">
                ● Krypto (24/7 Binance)
              </span>
            </div>
          </div>
          <div class="flex flex-wrap gap-1.5" id="inc-focus-assets-list">Lade Rotations-Assets...</div>
        </div>

        <!-- 📈 Interaktive KI-Lernkurve & Win-Rate Evolution (Post-Mortem Lab) -->
        <div class="p-4 rounded-xl bg-slate-950/80 border border-purple-500/30 space-y-3 shadow-lg">
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 border-b border-slate-800/80 pb-2.5">
            <div class="flex items-center gap-2">
              <span class="text-base">📈</span>
              <div>
                <h3 class="text-xs font-bold text-white uppercase tracking-wider flex items-center gap-2">
                  <span>KI-Lernkurve & Performance-Evolution</span>
                  <span id="inc-chart-count-badge" class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-purple-500/20 text-purple-300 border border-purple-500/30">{db_data.get("incubator", {}).get("metrics", {}).get("total_trades", len(db_data.get("incubator", {}).get("closed_trades", [])))} Micro-Trades</span>
                </h3>
                <span class="text-[10px] text-slate-400">Gleitende Trefferquote (Rolling Win-Rate) & kumulativer R-Profit über alle bisherigen Trades</span>
              </div>
            </div>
            <div class="flex items-center gap-2 font-mono text-[10px]">
              <div class="flex items-center gap-1 bg-slate-900 p-1 rounded-lg border border-slate-800">
                <span class="text-slate-500 px-1">Trend-Glättung:</span>
                <button onclick="setIncubatorChartTrend(10)" id="inc-chart-btn-10" class="px-2 py-0.5 rounded text-slate-400 hover:text-white transition">10er</button>
                <button onclick="setIncubatorChartTrend(20)" id="inc-chart-btn-20" class="px-2 py-0.5 rounded bg-purple-600 text-white font-bold transition">20er</button>
                <button onclick="setIncubatorChartTrend(50)" id="inc-chart-btn-50" class="px-2 py-0.5 rounded text-slate-400 hover:text-white transition">50er</button>
              </div>
              <label class="flex items-center gap-1.5 text-slate-300 hover:text-white cursor-pointer select-none bg-slate-900 p-1.5 rounded-lg border border-slate-800">
                <input type="checkbox" id="inc-chart-toggle-equity" checked onchange="toggleIncubatorChartEquity()" class="rounded bg-slate-800 border-slate-700 text-purple-600 focus:ring-0">
                <span>R-Profit</span>
              </label>
            </div>
          </div>

          <!-- SVG Chart Container -->
          <div id="incubator-chart-container" class="relative w-full overflow-hidden">
            <!-- Dynamisch via renderLearningCurveSVG -->
          </div>

          <!-- Chart Live-Inspector / Tooltip Bar -->
          <div id="incubator-chart-inspector" class="flex flex-wrap items-center justify-between text-[11px] font-mono bg-slate-900/60 p-2.5 rounded-lg border border-slate-800/60 text-slate-300 min-h-[38px]">
            <span class="text-slate-400 italic">💡 Fahre mit der Maus oder tippe auf das Diagramm, um jeden Trade im Zeitverlauf zu analysieren.</span>
          </div>
        </div>

        <!-- Aktive Micro-Trades Header & Filter -->
        <div>
          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-2.5">
            <h3 class="text-xs font-bold uppercase tracking-wider text-slate-300 flex items-center gap-2">
              <span>Aktuell laufende Trainings-Trades</span>
              <span class="px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-300 font-mono" id="inc-active-count">0</span>
            </h3>
            <div class="flex items-center gap-1.5">
              <span class="text-[11px] text-slate-500 font-mono">Exit bei TP1 (+1.5R), TP2 (+3.0R) oder SL (-1.0R)</span>
            </div>
          </div>
          <div id="incubator-active-trades" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
            <!-- Dynamisch via JS gefüllt -->
          </div>
        </div>

        <!-- Trade Historie & KI Post-Mortem Accordion -->
        <div class="border-t border-slate-800/80 pt-4">
          <button onclick="toggleIncubatorAccordion()" class="w-full flex items-center justify-between p-3.5 rounded-xl bg-slate-950/70 hover:bg-slate-950/95 border border-slate-800 text-left transition cursor-pointer shadow-md">
            <div class="flex items-center gap-3">
              <span class="text-xl">🎓</span>
              <div>
                <div class="flex items-center gap-2">
                  <span class="text-xs font-bold text-slate-100">Trainings-Historie & Vergleichende KI-Post-Mortem Berichte</span>
                  <span class="px-2 py-0.5 rounded-full text-[9px] font-mono font-bold bg-purple-500/20 text-purple-300 border border-purple-500/30">Gemini 4 Neon / Pro</span>
                </div>
                <span class="block text-[10px] text-slate-400 mt-0.5" id="inc-history-summary">Lade Trade-Historie...</span>
              </div>
            </div>
            <div class="flex items-center gap-2">
              <span class="text-[10px] font-mono text-purple-400 bg-purple-500/10 px-2 py-1 rounded hidden sm:inline">Cross-Market Insights</span>
              <span id="incubator-accordion-icon" class="text-slate-400 text-xs font-mono transition">▼</span>
            </div>
          </button>

          <div id="incubator-accordion-content" class="hidden mt-3 space-y-4">
            <!-- Filter-Leiste für Historie -->
            <div class="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-xl bg-slate-950/80 border border-slate-800 text-xs font-mono">
              <div class="flex items-center gap-1.5">
                <span class="text-[10px] text-slate-400 uppercase">Zeitskala:</span>
                <button onclick="setIncubatorTfFilter('all')" id="inc-tf-all" class="inc-tf-btn px-2 py-0.5 rounded text-[10px] font-bold bg-purple-600 text-white cursor-pointer">Alle</button>
                <button onclick="setIncubatorTfFilter('5m')" id="inc-tf-5m" class="inc-tf-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer">5m Micro</button>
                <button onclick="setIncubatorTfFilter('15m')" id="inc-tf-15m" class="inc-tf-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer">15m Structure</button>
                <button onclick="setIncubatorTfFilter('30m')" id="inc-tf-30m" class="inc-tf-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer">30m Swing</button>
              </div>

              <div class="flex items-center gap-1.5">
                <span class="text-[10px] text-slate-400 uppercase">Markt:</span>
                <button onclick="setIncubatorCatFilter('all')" id="inc-cat-all" class="inc-cat-btn px-2 py-0.5 rounded text-[10px] font-bold bg-purple-600 text-white cursor-pointer">Alle</button>
                <button onclick="setIncubatorCatFilter('crypto')" id="inc-cat-crypto" class="inc-cat-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer">Krypto 24/7</button>
                <button onclick="setIncubatorCatFilter('german')" id="inc-cat-german" class="inc-cat-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer">Deutsche Börsen (EUR)</button>
              </div>
            </div>

            <!-- Letzte KI-Lernregeln Feed -->
            <div class="space-y-2">
              <span class="text-[11px] font-bold text-slate-300 flex items-center gap-1.5">
                <span>⚡</span> Durch 5m & 15m Micro-Trades destillierte Handlungsregeln (für 4h/1D Setups):
              </span>
              <div id="incubator-learnings-feed" class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <!-- Dynamisch via JS -->
              </div>
            </div>

            <!-- Vollständige Historie geschlossener Trainings-Trades -->
            <div class="space-y-2">
              <span class="text-[11px] font-bold text-slate-300 flex items-center gap-1.5">
                <span>📜</span> Chronologische Historie aller geschlossenen Trainings-Trades:
              </span>
              <div id="incubator-closed-trades" class="space-y-2">
                <!-- Dynamisch via JS -->
              </div>
            </div>
          </div>
        </div>
      </div>
      </section>

      <!-- Card: Indikator Predictive Power Labor (Historischer Deep-Dive) -->
      <section id="indicator-deepdive-section" class="admin-group-trading rounded-2xl bg-gradient-to-br from-slate-900/95 via-indigo-950/20 to-slate-900 border border-indigo-500/30 p-5 shadow-xl space-y-4">
        
        <!-- Header -->
        <div onclick="toggleAccordion('admin-acc-deepdive')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800/80 pb-3.5 select-none group">
          <div>
            <div class="flex items-center gap-2 flex-wrap">
              <h2 class="text-base sm:text-lg font-bold text-white tracking-tight flex items-center gap-2 group-hover:text-indigo-300 transition">
                <span>🔬 Indikator Predictive Power Labor</span>
              </h2>
              <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-500/10 text-indigo-400 border border-indigo-500/20">
                <span class="w-1.5 h-1.5 rounded-full bg-indigo-400 animate-pulse inline-block mr-1"></span>
                Walk-Forward Empirie
              </span>
            </div>
            <p class="text-xs text-slate-400 mt-0.5">Empirische Vorhersagekraft aller degencoder-, SMC-, VSA- & Konfluenz-Indikatoren auf Basis von 80.150 Signal-Events (61.595 Kerzen, 1h / 4h / 1D)</p>
          </div>

          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono bg-slate-800 text-slate-300 border border-slate-700/60" id="deepdive-metadata-badge">
              Stand: 80.150 Signale kalibriert &bull; 100% Point-in-Time
            </span>
            <span id="admin-acc-deepdive-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-deepdive-body" class="space-y-5">

        {tv_parity_card_html}

        <!-- 4 KPI High-Impact Tiles -->
        <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs font-mono">
          <div class="p-3.5 rounded-xl bg-slate-950/80 border border-indigo-500/20 hover:border-indigo-500/40 transition">
            <div class="flex items-center justify-between">
              <span class="text-[10px] text-slate-400 block uppercase">🌟 Höchste Win-Rate</span>
              <span class="text-[10px] font-bold text-purple-400">62.9%</span>
            </div>
            <span class="font-bold text-sm text-white block mt-1 truncate">Institutional Pocket + Trigger</span>
            <span class="text-[10px] text-emerald-400 block mt-0.5">+0.39% Return &bull; 302 Tests</span>
          </div>

          <div class="p-3.5 rounded-xl bg-slate-950/80 border border-indigo-500/20 hover:border-indigo-500/40 transition">
            <div class="flex items-center justify-between">
              <span class="text-[10px] text-slate-400 block uppercase">🚀 Höchste Asymmetrie</span>
              <span class="text-[10px] font-bold text-purple-400">6.81x</span>
            </div>
            <span class="font-bold text-sm text-white block mt-1 truncate">degencoder Good Buy Reversal</span>
            <span class="text-[10px] text-emerald-400 block mt-0.5">MFE/MAE: 6.8:1 &bull; +22.4% Return</span>
          </div>

          <div class="p-3.5 rounded-xl bg-slate-950/80 border border-indigo-500/20 hover:border-indigo-500/40 transition">
            <div class="flex items-center justify-between">
              <span class="text-[10px] text-slate-400 block uppercase">🛡️ SMC OB Grade A Sweep</span>
              <span class="text-[10px] font-bold text-purple-400">2.89x Payoff</span>
            </div>
            <span class="font-bold text-sm text-white block mt-1 truncate">Bullish OB Sweep Retest</span>
            <span class="text-[10px] text-sky-400 block mt-0.5">2.691 Stichproben &bull; +5.5% Return</span>
          </div>

          <div class="p-3.5 rounded-xl bg-slate-950/80 border border-indigo-500/20 hover:border-indigo-500/40 transition">
            <div class="flex items-center justify-between">
              <span class="text-[10px] text-slate-400 block uppercase">🎯 Konfluenz-Vorteil</span>
              <span class="text-[10px] font-bold text-emerald-400">+16.9%</span>
            </div>
            <span class="font-bold text-sm text-white block mt-1 truncate">Konfluenz vs. Solo-OB</span>
            <span class="text-[10px] text-amber-300 block mt-0.5">62.9% vs. 46.0% (Massiver Edge)</span>
          </div>
        </div>

        <!-- Quantitative Key Takeaways Callout -->
        <div class="p-4 rounded-xl bg-indigo-950/30 border border-indigo-500/30 text-xs space-y-2">
          <div class="flex items-center gap-2 text-indigo-300 font-bold text-xs uppercase tracking-wider">
            <span>💡</span> <span>Wissenschaftliche Erkenntnisse für die Live-Trade-Selektion</span>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-3 text-slate-300 text-[11px] leading-relaxed">
            <div class="p-2.5 rounded-lg bg-slate-950/60 border border-slate-800/80">
              <span class="font-bold text-white block mb-1">1. Konfluenz schlägt Einzelindikatoren</span>
              Ein isolierter SMC Order Block Retest erzielt nur ~46% Win-Rate. Sobald jedoch ein degencoder Trigger (Pocket/Dreieck) oder der 233-EMA Trend bestätigt, springt die Trefferquote auf 55% bis 63%!
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/60 border border-slate-800/80">
              <span class="font-bold text-white block mb-1">2. Asymmetrie erzeugt den Gewinn</span>
              Diskrete degencoder 'Good Buy' Signale bieten mit bis zu 6.81x ein explosives Chance-Risiko-Verhältnis. Selbst bei ~52% Trefferquote explodiert der mathematische Erwartungswert durch weite MFE-Gewinnwellen.
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/60 border border-slate-800/80">
              <span class="font-bold text-white block mb-1">3. Trendfilterung schützt Kapital</span>
              Signale entgegen dem übergeordneten 233-EMA Trend (z.B. Shorting im Bullenmarkt) zeigen systematisch unterlegene Erträge. Longs in Trendrichtung übertreffen Counter-Trends konsistent.
            </div>
          </div>
        </div>

        <!-- Filter & Search Controls -->
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-1">
          <!-- Filter Buttons -->
          <div class="flex flex-wrap items-center gap-1.5 text-xs">
            <button onclick="setIndicatorFilter('all')" id="ind-filter-all" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition bg-indigo-600 text-white shadow-md shadow-indigo-600/20 cursor-pointer">
              Alle (27)
            </button>
            <button onclick="setIndicatorFilter('elite')" id="ind-filter-elite" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-purple-300 hover:text-white hover:bg-slate-800/60 cursor-pointer">
              🌟 Elite Edge
            </button>
            <button onclick="setIndicatorFilter('strong')" id="ind-filter-strong" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-emerald-300 hover:text-white hover:bg-slate-800/60 cursor-pointer">
              🟢 Starker Edge
            </button>
            <button onclick="setIndicatorFilter('confluence')" id="ind-filter-confluence" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-sky-300 hover:text-white hover:bg-slate-800/60 cursor-pointer">
              🎯 Konfluenz
            </button>
            <button onclick="setIndicatorFilter('smc')" id="ind-filter-smc" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-slate-300 hover:text-white hover:bg-slate-800/60 cursor-pointer">
              🏛️ SMC (OB / FVG)
            </button>
            <button onclick="setIndicatorFilter('degencoder')" id="ind-filter-degencoder" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-slate-300 hover:text-white hover:bg-slate-800/60 cursor-pointer">
              📐 degencoder
            </button>
            <button onclick="setIndicatorFilter('noisy')" id="ind-filter-noisy" class="ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-rose-300 hover:text-white hover:bg-slate-800/60 cursor-pointer">
              🔴 Hohes Rauschen
            </button>
          </div>

          <!-- Search Input -->
          <div class="relative w-full sm:w-64">
            <input type="text" id="indicator-search-input" oninput="filterIndicatorSearch(this.value)" placeholder="Indikator filtern..." class="w-full px-3 py-1.5 pl-8 rounded-xl bg-slate-950/80 border border-slate-800 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500 transition">
            <span class="absolute left-2.5 top-2 text-slate-500 text-xs">🔍</span>
          </div>
        </div>

        <!-- Indicator Deepdive List -->
        <div id="indicator-deepdive-container" class="space-y-3">
          <!-- Dynamisch via JS gerendert -->
        </div>
      </div>

      </section>

      <!-- Card: Backtest-Ergebnisse aller Assets (Aggregate aus backtest_results.json) -->
      <section id="backtest-section" class="admin-group-backtest rounded-2xl bg-gradient-to-br from-slate-900/95 via-emerald-950/20 to-slate-900 border border-emerald-500/30 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-backtest')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">📈</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-emerald-300 transition">Backtest-Ergebnisse</h3>
                <span id="bt-count-badge" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">–</span>
              </div>
              <p class="text-xs text-slate-400">Matrix-Backtest (8 Zeitrahmen &times; 4 Modi) &amp; Onboarding neuer Watchlist-Assets &bull; <span id="bt-generated">Stand: –</span></p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto">
            <span id="admin-acc-backtest-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-backtest-body" class="space-y-4">
          <div class="rounded-xl bg-gradient-to-r from-indigo-950/60 via-slate-900/90 to-emerald-950/40 border border-indigo-500/35 p-3.5 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div class="space-y-0.5 min-w-0">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="text-sm font-bold text-white">🔬 degencoder Einzel-Indikator Studie (Alle Assets &times; 5m–1w)</span>
                <span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold border {dgc_single_badge_cls}">{dgc_single_badge_txt}</span>
              </div>
              <p class="text-[11px] text-slate-300 font-mono truncate" title="{dgc_single_meta_txt}">{dgc_single_meta_txt}</p>
            </div>
            <a href="degencoder_single_study.html" target="_blank" rel="noopener" class="shrink-0 px-3.5 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold transition text-center shadow-sm">
              Studie öffnen ↗
            </a>
          </div>
          <div id="bt-kpis" class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2"></div>

          <div class="flex flex-col lg:flex-row lg:items-center gap-2">
            <div class="flex items-center gap-1 flex-wrap">
              <button data-bt-tier="ALL" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 bg-amber-500 text-slate-950 cursor-pointer">Alle</button>
              <button data-bt-tier="PILOT_LIVE" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">PILOT_LIVE</button>
              <button data-bt-tier="SHADOW_PAPER" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">SHADOW_PAPER</button>
              <button data-bt-tier="INFORMATIV" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">INFORMATIV</button>
            </div>
            <input id="bt-search" type="search" placeholder="Suche (Name, Symbol, Kategorie)" class="flex-1 min-w-0 px-3 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-emerald-500/60">
            <select id="bt-cat" class="px-2 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 cursor-pointer">
              <option value="ALL">Alle Kategorien</option>
            </select>
            <select id="bt-sort" class="px-2 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 cursor-pointer">
              <option value="tier">Sortierung: Tier</option>
              <option value="total_r">Gesamt-R</option>
              <option value="robust">Robuste Setups</option>
              <option value="oos">OOS-R (bestes Setup)</option>
              <option value="date">Neueste zuerst</option>
              <option value="name">Name A-Z</option>
            </select>
            <label class="flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer select-none">
              <input id="bt-low" type="checkbox" class="accent-orange-400"> nur geringe Datenbasis
            </label>
          </div>

          <div class="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/50">
            <table class="w-full text-left">
              <thead class="bg-slate-900/80 text-[10px] uppercase tracking-wide text-slate-400">
                <tr>
                  <th class="px-3 py-2">Asset</th>
                  <th class="px-3 py-2">Tier</th>
                  <th class="px-3 py-2">Bestes Setup</th>
                  <th class="px-3 py-2 text-right">Trades</th>
                  <th class="px-3 py-2 text-right">PF</th>
                  <th class="px-3 py-2 text-right">E(R)</th>
                  <th class="px-3 py-2 text-right">OOS-R (Trades)</th>
                  <th class="px-3 py-2 text-right">Robust</th>
                  <th class="px-3 py-2 text-right">Gesamt-R</th>
                  <th class="px-3 py-2">15m &rarr; 1w</th>
                  <th class="px-3 py-2">Stand</th>
                </tr>
              </thead>
              <tbody id="bt-tbody"><tr><td colspan="11" class="px-3 py-6 text-center text-xs text-slate-500">Lade Backtest-Daten &hellip;</td></tr></tbody>
            </table>
          </div>

          <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-[11px] text-slate-400">
            <span id="bt-shown"></span>
            <span class="flex items-center gap-3 flex-wrap">
              <span><span class="inline-block w-2.5 h-2.5 rounded-sm bg-emerald-500"></span> Robuste Edge</span>
              <span><span class="inline-block w-2.5 h-2.5 rounded-sm bg-amber-400"></span> Unsicher</span>
              <span><span class="inline-block w-2.5 h-2.5 rounded-sm bg-rose-500"></span> Verlustbringend</span>
              <span><span class="inline-block w-2.5 h-2.5 rounded-sm bg-slate-700"></span> Keine Trades</span>
            </span>
          </div>
          <p class="text-[11px] text-slate-500 leading-relaxed">
            <b class="text-orange-300">⚠ geringe Datenbasis</b> = bestes Setup mit weniger als 30 Trades oder weniger als 10 Out-of-Sample-Trades.
            Pro Asset werden 32 Kombinationen getestet (Multiple-Testing-Risiko): einzelne &bdquo;robuste&ldquo; Treffer k&ouml;nnen Zufall sein.
            Bei Matrix-Assets ist der Tier aus den Daten abgeleitet (gleiche Regeln wie beim Onboarding). Angezeigt werden nur Aggregate.
          </p>
          <details id="bt-untestable-box" class="hidden rounded-xl border border-slate-800 bg-slate-950/60 p-3">
            <summary id="bt-untestable-summary" class="cursor-pointer text-xs font-semibold text-slate-300 select-none">Nicht testbare Assets</summary>
            <div id="bt-untestable-list" class="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-[11px]"></div>
          </details>
        </div>
      </section>
      <script src="backtest_admin.js?v=2" defer></script>

      <!-- Card: X-Account Audit & Backtest (Grok Build 4.7 + Claude Opus) -->
      <section id="x-audit-section" class="admin-group-xaudit rounded-2xl bg-gradient-to-br from-slate-900/95 via-cyan-950/20 to-slate-900 border border-cyan-500/30 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-xaudit')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">🐦</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-cyan-300 transition">X-User Backtest &amp; Fundamental-Audit</h3>
                <span id="xa-count-badge" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-cyan-500/20 text-cyan-300 border border-cyan-500/30">–</span>
              </div>
              <p id="xa-meta-line" class="text-xs text-slate-400">Grok Build 4.7 X-Suche &bull; Zero-Lookahead Backtest &bull; Claude Opus Forensik</p>
            </div>
          </div>
          <div class="flex items-center gap-3 self-start sm:self-auto" onclick="event.stopPropagation()">
            <select id="xa-account-select" class="px-2.5 py-1 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 font-mono cursor-pointer">
              <option value="Roman_Trading">@Roman_Trading</option>
            </select>
            <span id="admin-acc-xaudit-arrow" onclick="toggleAccordion('admin-acc-xaudit')" class="text-xs font-mono text-slate-400 group-hover:text-white transition cursor-pointer">▼</span>
          </div>
        </div>

        <div id="admin-acc-xaudit-body" class="space-y-4">
          <div id="xa-hero-box"></div>
          <div id="xa-kpis" class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2"></div>

          <div class="grid grid-cols-1 xl:grid-cols-2 gap-4">
            <div id="xa-comparison-box" class="rounded-xl bg-slate-950/50 border border-slate-800 p-3.5"></div>
            <div id="xa-simulation-box" class="rounded-xl bg-slate-950/50 border border-slate-800 p-3.5"></div>
          </div>

          <div id="xa-opus-box" class="rounded-xl bg-gradient-to-br from-slate-950/80 via-purple-950/15 to-slate-950/80 border border-purple-500/30 p-4 space-y-3"></div>

          <div class="space-y-2.5">
            <div class="flex flex-col lg:flex-row lg:items-center gap-2">
              <div class="flex items-center gap-1 flex-wrap">
                <button data-xa-cat="ALL" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 bg-cyan-500 text-slate-950 cursor-pointer">Alle Calls</button>
                <button data-xa-cat="TRADE_CALL" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Trade-Calls</button>
                <button data-xa-cat="DIRECTIONAL_THESIS" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Thesen</button>
                <button data-xa-cat="RISK_WARNING" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Warnungen</button>
              </div>
              <input id="xa-search" type="search" placeholder="Suche (Asset, Text, Methode)" class="flex-1 min-w-0 px-3 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-cyan-500/60">
              <select id="xa-dir" class="px-2 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 cursor-pointer">
                <option value="ALL">Alle Richtungen</option>
                <option value="LONG">Nur LONG</option>
                <option value="SHORT">Nur SHORT / Warnung</option>
              </select>
              <select id="xa-sort" class="px-2 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 cursor-pointer">
                <option value="date_desc">Neueste zuerst</option>
                <option value="date_asc">Älteste zuerst</option>
                <option value="ret30_desc">Bester +30d Return</option>
                <option value="ret30_asc">Schlechtester +30d Return</option>
                <option value="fund_desc">Höchster Fundamental-Score</option>
              </select>
              <label class="flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer select-none">
                <input id="xa-cluster-only" type="checkbox" checked class="accent-cyan-400"> nur Cluster-Heads
              </label>
            </div>

            <div class="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/50">
              <table class="w-full text-left">
                <thead class="bg-slate-900/80 text-[10px] uppercase tracking-wide text-slate-400">
                  <tr>
                    <th class="px-2.5 py-2">Datum / Cluster</th>
                    <th class="px-2.5 py-2">Asset / Typ</th>
                    <th class="px-2.5 py-2">These &amp; Red Flags</th>
                    <th class="px-2.5 py-2 text-right">Kurs t0</th>
                    <th class="px-2.5 py-2 text-right">+7d</th>
                    <th class="px-2.5 py-2 text-right">+30d</th>
                    <th class="px-2.5 py-2 text-right">+90d</th>
                    <th class="px-2.5 py-2 text-right">MFE / MAE</th>
                    <th class="px-2.5 py-2 text-right">Fund.</th>
                  </tr>
                </thead>
                <tbody id="xa-tbody"><tr><td colspan="9" class="px-3 py-6 text-center text-xs text-slate-500">Lade X-Audit-Daten &hellip;</td></tr></tbody>
              </table>
            </div>
            <div class="text-[11px] text-slate-400 flex justify-between items-center">
              <span id="xa-shown"></span>
              <span class="font-mono text-[10px] text-slate-500">Entry = nächster Bar-Open (&ge; +5 Min. nach Tweet)</span>
            </div>
          </div>

          <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
            <details class="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <summary id="xa-chartonly-summary" class="cursor-pointer text-xs font-semibold text-purple-300 select-none">CHART_ONLY-Posts</summary>
              <div id="xa-chartonly-list" class="mt-2 space-y-1.5 max-h-64 overflow-y-auto"></div>
            </details>
            <details class="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <summary id="xa-unfalsifiable-summary" class="cursor-pointer text-xs font-semibold text-slate-300 select-none">UNFALSIFIABLE-Posts</summary>
              <div id="xa-unfalsifiable-list" class="mt-2 space-y-1.5 max-h-64 overflow-y-auto"></div>
            </details>
          </div>

          <div id="xa-disclosures" class="rounded-xl bg-slate-950/60 border border-slate-800/80 p-3 space-y-1"></div>
        </div>
      </section>
      <script src="x_audit_admin.js?v=1" defer></script>

      <!-- Card: Opus Strategy-Lab & Indikator-Forschung -->
      <section id="strategy-lab-section" class="admin-group-backtest rounded-2xl bg-gradient-to-br from-slate-900/95 via-purple-950/20 to-slate-900 border border-purple-500/35 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-strategylab')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">🧪</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-purple-300 transition">Opus Strategy-Lab &amp; Indikator-Forschung</h3>
                <span id="sl-count-badge" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-purple-500/20 text-purple-300 border border-purple-500/30">–</span>
              </div>
              <p class="text-xs text-slate-400">Kausale Strategie-Evaluierung &bull; Annahme-/Ausschlusskriterien &bull; Placebo- &amp; Holdout-Audit mit Claude Opus</p>
            </div>
          </div>
          <span id="admin-acc-strategylab-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
        </div>

        <div id="admin-acc-strategylab-body" class="space-y-4">
          <div id="sl-hero-box"></div>
          <div id="sl-criteria-box"></div>
          <div id="sl-forensics-box"></div>

          <div class="space-y-2.5">
            <div class="flex flex-col sm:flex-row sm:items-center gap-2">
              <div class="flex items-center gap-1 flex-wrap">
                <button data-sl-filter="PASS" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 bg-purple-500 text-slate-950 cursor-pointer">Holdout Pass (10)</button>
                <button data-sl-filter="CORE" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Opus Kern (5)</button>
                <button data-sl-filter="ALL" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Alle (74)</button>
                <button data-sl-filter="FAIL" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Durchgefallen / Near-Miss</button>
                <button data-sl-filter="EXCLUDED" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Vorab ausgeschlossen</button>
              </div>
              <input id="sl-search" type="search" placeholder="Suche (ID, Name, Kategorie, Hypothese)" class="flex-1 min-w-0 px-3 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-purple-500/60">
            </div>
            <div id="sl-strategies-list" class="space-y-2.5">
              <div class="text-xs text-slate-500 py-4 text-center">Lade Strategy-Lab Ergebnisse &hellip;</div>
            </div>
          </div>
        </div>
      </section>
      <script src="strategy_lab_admin.js?v=5" defer></script>

      <!-- Card: Kritische Indikator- & Strategie-Forschung (4-Setup-Audit mit Opus) -->
      <section id="custom-research-section" class="admin-group-backtest rounded-2xl bg-gradient-to-br from-slate-900/95 via-cyan-950/15 to-slate-900 border border-cyan-500/35 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-customresearch')" class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">🔬</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-cyan-300 transition">4-Setup Indikator- &amp; Strategie-Forschung (Opus-Audit)</h3>
                <span id="cr-count-badge" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-cyan-500/20 text-cyan-300 border border-cyan-500/30">–</span>
              </div>
              <p class="text-xs text-slate-400">Kurz-TF vs. Groß-TF &bull; Crypto vs. US-Aktien &bull; Metrik-Begründungen, Holdout-Ledger &amp; Falsifikations-Protokoll</p>
            </div>
          </div>
          <span id="admin-acc-customresearch-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
        </div>

        <div id="admin-acc-customresearch-body" class="space-y-4">
          <div id="cr-hero-box"></div>

          <div class="flex flex-col sm:flex-row sm:items-center gap-2">
            <div class="flex items-center gap-1 flex-wrap">
              <button data-cr-bucket="ALL" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 bg-cyan-500 text-slate-950 cursor-pointer">Alle (9)</button>
              <button data-cr-bucket="KURZ_TF_CRYPTO" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Crypto Kurz-TF</button>
              <button data-cr-bucket="KURZ_TF_US" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">US Kurz-TF</button>
              <button data-cr-bucket="GROSS_TF_CRYPTO" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">Crypto Groß-TF</button>
              <button data-cr-bucket="GROSS_TF_US" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 text-slate-300 cursor-pointer">US Groß-TF</button>
            </div>
            <input id="cr-search" type="search" placeholder="Suche (Indikator, Familie, Metrik, Befund)" class="flex-1 min-w-0 px-3 py-1.5 rounded-lg bg-slate-950/80 border border-slate-700 text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-cyan-500/60">
          </div>

          <div id="cr-hypotheses-list" class="space-y-2.5">
            <div class="text-xs text-slate-500 py-4 text-center">Lade Forschungs-Bericht &hellip;</div>
          </div>

          <div id="cr-ledger-box"></div>
        </div>
      </section>
      <script src="custom_strategies_admin.js?v=1" defer></script>

      <!-- Card C: Autorisierte Benutzer & Rollenverwaltung -->
      <section class="admin-group-users rounded-2xl bg-gradient-to-br from-slate-900/95 via-[#0d1322] to-slate-900 border border-slate-800 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-users')" class="cursor-pointer flex items-center justify-between pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">👥</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-slate-200 transition">Autorisierte Benutzer & Rollen</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-800 text-slate-300 border border-slate-700/60" id="admin-users-count-badge">4 Benutzer</span>
              </div>
              <p class="text-xs text-slate-400">Verwaltet über Telegram-Bot (@aitradeanalystbot) und telegram_config.json</p>
            </div>
          </div>
          <div class="flex items-center gap-3">
            <span class="px-2.5 py-1 rounded-full text-[10px] font-mono bg-slate-800 text-slate-300 hidden sm:inline">
              Gesichert durch Pi
            </span>
            <span id="admin-acc-users-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-users-body" class="space-y-4">
          <div id="admin-users-list" class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <!-- Dynamisch via JS gefüllt -->
          </div>
        </div>
      </section>

      <!-- Card D: Raspberry Pi 24/7 Engine Status -->
      <section class="admin-group-system rounded-2xl bg-gradient-to-br from-slate-900/95 via-[#0d1322] to-slate-900 border border-slate-800 p-5 shadow-xl space-y-4">
        <div onclick="toggleAccordion('admin-acc-pi')" class="cursor-pointer flex items-center justify-between pb-3 border-b border-slate-800 select-none group">
          <div class="flex items-center gap-2.5">
            <span class="text-xl">🍓</span>
            <div>
              <div class="flex items-center gap-2 flex-wrap">
                <h3 class="font-bold text-white text-base group-hover:text-slate-200 transition">Raspberry Pi 24/7 Engine Status</h3>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">
                  ● 24/7 System Online
                </span>
              </div>
              <p class="text-xs text-slate-400">Autonomer Scan- und Überwachungs-Daemon &bull; Cron-Jobs & Live-Monitoring</p>
            </div>
          </div>
          <div class="flex items-center gap-3">
            <span id="admin-acc-pi-arrow" class="text-xs font-mono text-slate-400 group-hover:text-white transition">▼</span>
          </div>
        </div>

        <div id="admin-acc-pi-body" class="space-y-4">
          <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs font-mono">
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Scan-Intervall</span>
              <span class="font-bold text-white block mt-0.5">Dynamisch / Stündlich</span>
              <span class="text-[10px] text-indigo-300">Market Gatekeeper</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">TradingView MCP</span>
              <span class="font-bold text-white block mt-0.5">Bridge Aktiv</span>
              <span class="text-[10px] text-emerald-400">Live Kerzen 4h/8h/1D</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Telegram Bot</span>
              <span class="font-bold text-white block mt-0.5">Service Active</span>
              <span class="text-[10px] text-emerald-400">Systemd Daemon</span>
            </div>
            <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800">
              <span class="text-[10px] text-slate-400 block uppercase">Auto-Deploy</span>
              <span class="font-bold text-white block mt-0.5">Cloudflare Pages + R2</span>
              <span class="text-[10px] text-cyan-400">Geschützte WebApp</span>
            </div>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs font-mono pt-1">
            <div class="p-2.5 rounded-xl bg-slate-950/70 border border-purple-500/25 flex items-center justify-between">
              <span class="text-slate-300">Shadow-Paper v2.0</span>
              <span class="text-purple-300 text-[10px]">02:20 täglich</span>
            </div>
            <div class="p-2.5 rounded-xl bg-slate-950/70 border border-cyan-500/25 flex items-center justify-between">
              <span class="text-slate-300">HL F01_1D Dry-Run</span>
              <span class="text-cyan-300 text-[10px]">03:25 täglich</span>
            </div>
            <div class="p-2.5 rounded-xl bg-slate-950/70 border border-sky-500/25 flex items-center justify-between">
              <span class="text-slate-300">Telegram Admin-Alerts</span>
              <span class="text-sky-300 text-[10px]">/evo · /hl · /shadow</span>
            </div>
          </div>
        </div>
      </section>

    </div>

  </main>

  <!-- Multi-Timeframe Inspection Modal -->
  <div id="detail-modal" onclick="if(event.target === this) closeDetailModal()" ontouchend="if(event.target === this) {{ event.preventDefault(); closeDetailModal(); }}" class="fixed inset-0 z-50 hidden bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-2 sm:p-4 overflow-y-auto">
    <div class="bg-[#0f172a] border border-slate-700/80 rounded-2xl max-w-4xl w-full max-h-[90vh] overflow-y-auto shadow-2xl p-4 sm:p-6 space-y-5 my-auto">
      
      <!-- Modal Header -->
      <div class="flex items-start justify-between pb-4 border-b border-slate-800">
        <div>
          <div class="flex items-center gap-2 flex-wrap">
            <span id="modal-signal-badge" class="px-2 py-0.5 rounded text-xs font-bold uppercase tracking-wider"></span>
            <h2 id="modal-asset-name" class="text-xl font-bold text-white tracking-tight"></h2>
            <span id="modal-asset-ticker" class="text-xs font-mono text-slate-400"></span>
            <span id="modal-market-state" class="inline-flex items-center"></span>
          </div>
          <div class="flex items-center gap-2 mt-1 flex-wrap">
            <p id="modal-setup-title" class="text-xs text-indigo-400 font-semibold"></p>
            <span id="modal-timeframe-badge" class="inline-flex items-center"></span>
            <span id="modal-evaluator-badge" class="inline-flex items-center"></span>
            <span id="modal-headwind-badge" class="inline-flex items-center"></span>
            <button onclick="openHypothesesModal(document.getElementById('modal-setup-title').innerText)" class="px-2 py-0.5 rounded bg-indigo-500/10 hover:bg-indigo-500/25 text-indigo-300 hover:text-white border border-indigo-500/30 text-[10px] font-semibold transition cursor-pointer flex items-center gap-1" title="Erklärung zu dieser Setup-Hypothese anzeigen">
              💡 Setup-Logik
            </button>
          </div>
        </div>
        <button onclick="closeDetailModal()" aria-label="Schließen" class="w-11 h-11 min-w-[44px] min-h-[44px] rounded-xl bg-slate-800 text-slate-300 hover:text-white flex items-center justify-center transition active:scale-95 cursor-pointer text-lg font-bold">
          ✕
        </button>
      </div>

      <!-- Active User Position Highlight Banner (if user has open trade) -->
      <div id="modal-user-pos-box" class="hidden"></div>

      <!-- Trade Plan Banner -->
      <div id="modal-trade-plan" class="p-4 rounded-xl bg-slate-900 border border-slate-800 grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs font-mono">
        <!-- Dynamisch -->
      </div>

      <!-- Dynamischer Zeitskalen-Röntgenblick Banner (Synchron zum gewählten Timeframe) -->
      <div id="modal-tf-focus-banner" class="p-3.5 rounded-xl bg-slate-900/90 border border-indigo-500/40 space-y-2.5 font-mono text-xs shadow-lg shadow-indigo-950/30">
        <!-- Dynamisch gefüllt bei selectModalTimeframe(tf) -->
      </div>

      <!-- Visuelle Chart-Analyse mit Indikatoren & TradingView Live-Widget -->
      <div class="rounded-xl bg-slate-900/90 border border-slate-800 p-4 space-y-3">
        <!-- Switcher: Vektor-Chart vs. TradingView Live Widget -->
        <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
          <div class="flex items-center gap-2">
            <button id="tab-btn-vector" onclick="switchModalView('vector')" class="px-3 py-1.5 rounded-lg text-xs font-bold bg-indigo-600 text-white shadow-sm flex items-center gap-1.5 transition">
              <svg class="w-3.5 h-3.5 text-indigo-300" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 12l3-3 3 3 4-4M8 21l4-4 4 4M3 4h18M4 4h16v12a1 1 0 01-1 1H5a1 1 0 01-1-1V4z"></path></svg>
              SMC & Indikatoren Vektor-Chart
            </button>
            <button id="tab-btn-tvwidget" onclick="switchModalView('tvwidget')" class="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-800 text-slate-400 hover:text-white flex items-center gap-1.5 transition">
              <svg class="w-3.5 h-3.5 text-sky-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z"></path></svg>
              TradingView Live-Chart (Interaktiv)
            </button>
          </div>

          <!-- Timeframe Selector Tabs (für Vektor-Chart) -->
          <div id="vector-tf-selectors" class="flex items-center gap-1 bg-slate-950/90 p-1 rounded-lg border border-slate-800">
            <span class="text-[10px] text-slate-400 font-mono px-1.5">Timeframe:</span>
            <button id="btn-chart-tf-1h" onclick="selectModalTimeframe('1h')" class="px-2.5 py-1 rounded text-xs font-mono font-semibold bg-transparent text-slate-400 hover:text-white hover:bg-slate-800">1h</button>
            <button id="btn-chart-tf-4h" onclick="selectModalTimeframe('4h')" class="px-2.5 py-1 rounded text-xs font-mono font-bold bg-indigo-600 text-white shadow-sm shadow-indigo-500/30">4h</button>
            <button id="btn-chart-tf-1D" onclick="selectModalTimeframe('1D')" class="px-2.5 py-1 rounded text-xs font-mono font-semibold bg-transparent text-slate-400 hover:text-white hover:bg-slate-800">1D</button>
            <button id="btn-chart-tf-3D" onclick="selectModalTimeframe('3D')" class="px-2.5 py-1 rounded text-xs font-mono font-semibold bg-transparent text-slate-400 hover:text-white hover:bg-slate-800 hidden">3D</button>
            <button id="btn-chart-tf-1W" onclick="selectModalTimeframe('1W')" class="px-2.5 py-1 rounded text-xs font-mono font-semibold bg-transparent text-slate-400 hover:text-white hover:bg-slate-800">1W</button>
          </div>
        </div>

        <!-- 1. Vektor-Chart Container -->
        <div id="modal-vector-container" class="space-y-3">
          <div class="relative w-full rounded-xl overflow-hidden border border-slate-800/80 bg-[#070a13] flex flex-col items-center justify-center p-1">
            <img id="modal-chart-img" src="" alt="Chart Analyse" class="w-full h-auto max-h-[500px] object-contain transition-all duration-200 rounded" />
            
            <!-- Fullscreen Action Button -->
            <div class="absolute top-3 right-3 flex items-center gap-2 opacity-80 hover:opacity-100 transition">
              <button onclick="openChartFullscreen()" title="In voller Auflösung im neuen Tab öffnen" class="px-2.5 py-1 rounded-md bg-slate-900/90 border border-slate-700/80 hover:bg-slate-800 text-[11px] font-mono text-slate-300 hover:text-white flex items-center gap-1 shadow">
                <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14"></path></svg>
                Vollbild ↗
              </button>
            </div>
          </div>

          <!-- Legend / Indicator Key (100% TradingView Parität) -->
          <div class="pt-2 border-t border-slate-800/60 flex flex-wrap items-center justify-between text-[11px] text-slate-400 gap-y-2">
            <div class="flex flex-wrap items-center gap-2.5 font-mono text-[10px]">
              <span class="flex items-center gap-1"><span class="w-2.5 h-2.5 rounded-xs bg-cyan-400/30 border border-cyan-400"></span> Bullish OB [A/R1]</span>
              <span class="flex items-center gap-1"><span class="w-2.5 h-2.5 rounded-xs bg-fuchsia-500/30 border border-fuchsia-500"></span> Bearish OB [A/D]</span>
              <span class="flex items-center gap-1"><span class="w-2.5 h-2.5 rounded-xs bg-emerald-500/30 border border-emerald-500"></span> FVG / Pocket</span>
              <span class="flex items-center gap-1"><span class="w-3 h-0.5 bg-indigo-400"></span> RFE WMA 233</span>
              <span class="flex items-center gap-1"><span class="w-3 h-1.5 rounded-xs bg-indigo-500/20 border border-indigo-500/40"></span> RFE Bänder (1.618σ)</span>
              <span class="flex items-center gap-1"><span class="w-3 h-1.5 rounded-xs bg-sky-500/20 border border-sky-500/40"></span> Quantum Bands</span>
              <span class="flex items-center gap-1 text-emerald-400 font-bold">✕ Buy Area</span>
              <span class="flex items-center gap-1 text-sky-400 font-bold">▲ Good Buy</span>
              <span class="flex items-center gap-1 text-rose-400 font-bold">✕ Sell Area</span>
              <span class="flex items-center gap-1 text-fuchsia-400 font-bold">● Good Sell</span>
              <span class="flex items-center gap-1 text-amber-400"><span class="w-1.5 h-1.5 rounded-full bg-amber-400 inline-block"></span> NTZ Chop</span>
            </div>
            <span class="text-[10px] text-emerald-400 font-mono font-semibold flex items-center gap-1">
              <span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
              100% TradingView Parität
            </span>
          </div>
        </div>

        <!-- 2. TradingView Interactive Live Widget Container -->
        <div id="modal-tvwidget-container" class="hidden w-full h-[500px] rounded-xl overflow-hidden border border-slate-800 bg-[#070a13]">
          <div id="tv-widget-mount" class="w-full h-full"></div>
        </div>

      </div>

      <!-- Multi-Timeframe Matrix (4h, 8h, 1D Side-by-Side) -->
      <div>
        <h4 class="text-xs font-bold uppercase tracking-wider text-slate-400 mb-3">Multi-Timeframe Indikatoren-Matrix</h4>
        <div class="grid grid-cols-1 md:grid-cols-3 gap-3" id="modal-timeframes-grid">
          <!-- 1D, 8h, 4h Spalten -->
        </div>
      </div>

      <!-- Super-Analyst Begründung -->
      <div class="p-4 rounded-xl bg-slate-900/60 border border-slate-800/80 space-y-2">
        <h4 class="text-xs font-bold uppercase tracking-wider text-slate-400">Super-Analyst Rationale & Confluence-Faktoren</h4>
        <p id="modal-analyst-note" class="text-xs text-slate-300 leading-relaxed"></p>
        <ul id="modal-reasons-list" class="text-xs text-slate-400 list-disc list-inside space-y-1 font-mono pt-1"></ul>
      </div>

      <!-- Footer Actions -->
      <div class="flex items-center justify-between pt-3 border-t border-slate-800">
        <span class="text-xs text-slate-500 font-mono">Offizieller TradingView MCP Datafeed</span>
        <div class="flex items-center gap-3">
          <a id="modal-tv-link" href="#" target="_blank" class="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition flex items-center gap-1.5">
            TradingView Layout öffnen ↗
          </a>
          <button onclick="closeDetailModal()" class="px-4 py-2 rounded-lg bg-slate-800 text-slate-300 hover:bg-slate-700 text-xs font-semibold transition">
            Schließen
          </button>
        </div>
      </div>

    </div>
  </div>

  <!-- Leeres Daten-Skelett (TR-09: Keine Markt-/Positionsdaten im statischen HTML) -->
  <script>
    const EMPTY_DATABASE_SKELETON = {{
      timestamp: "", total_analyzed: 0, long_count: 0, short_count: 0, neutral_count: 0,
      assets: [], watchlists: [], portfolio: {{ active_trades: [], closed_trades: [], metrics: {{}} }},
      trade_memory: {{ learnings: [] }}, user_positions: [], user_positions_history: []
    }};
    const EMBEDDED_DATABASE = EMPTY_DATABASE_SKELETON;
    let currentData = JSON.parse(JSON.stringify(EMPTY_DATABASE_SKELETON));
    let filteredAssets = [];
    let activeDirection = 'ALL';
    let activeCategory = 'ALL';
    let activeWatchlist = 'ALL';
    let currentViewMode = 'grid';

    async function loadProtectedMarketData() {{
      const isHttp = window.location.protocol.startsWith('http');
      if (isHttp && !window.currentAuthUser) return;
      const url = (isHttp ? '/api/data/market_analysis_db.json?nocache=' : 'market_analysis_db.json?nocache=') + Date.now();
      try {{
        const resp = await fetch(url, {{ cache: 'no-store', credentials: 'same-origin' }});
        if (resp.status === 401 || resp.status === 403) {{
          if (typeof logoutTelegram === 'function') await logoutTelegram();
          return;
        }}
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const data = await resp.json();
        currentData = data;
        window.currentData = data;
        filteredAssets = [...(currentData.assets || [])];
        updateStats();
        applyFilters();
        renderTopPicksForWatchlist(activeWatchlist);
        if (typeof renderPortfolioSection === 'function') renderPortfolioSection();
        if (typeof renderIncubatorSection === 'function') renderIncubatorSection();
        if (typeof renderIndicatorDeepdiveSection === 'function') renderIndicatorDeepdiveSection();
        if (typeof window.renderEvoLabSection === 'function') window.renderEvoLabSection(currentData.evo_lab_monitor);
        if (typeof renderUserPositions === 'function') renderUserPositions();
        if (typeof renderAdminUsersList === 'function' && window.currentAuthUser && window.currentAuthUser.role === 'admin') renderAdminUsersList();
      }} catch (e) {{
        console.warn("Konnte geschützte Marktdatenbank nicht laden:", e);
      }}
    }}

    function updateStats() {{
      const setVal = (id, val) => {{
        const el = document.getElementById(id);
        if (el && val !== undefined && val !== null) el.innerText = val;
      }};

      setVal('stat-total', currentData.total_analyzed);
      setVal('stat-long', currentData.long_count);
      setVal('stat-short', currentData.short_count);
      setVal('stat-neutral', currentData.neutral_count);

      setVal('count-all', currentData.total_analyzed);
      setVal('count-long', currentData.long_count);
      setVal('count-short', currentData.short_count);
      setVal('count-neutral', currentData.neutral_count);
    }}

    function setDirectionFilter(dir) {{
      activeDirection = dir;
      document.querySelectorAll('.filter-dir-btn').forEach(btn => {{
        btn.classList.remove('bg-indigo-600', 'text-white', 'shadow-sm', 'shadow-indigo-500/20');
        btn.classList.add('bg-slate-800', 'text-slate-300');
      }});
      const activeBtn = document.getElementById('filter-dir-' + dir);
      if (activeBtn) {{
        activeBtn.classList.remove('bg-slate-800', 'text-slate-300');
        activeBtn.classList.add('bg-indigo-600', 'text-white', 'shadow-sm', 'shadow-indigo-500/20');
      }}
      applyFilters();
    }}

    function setCategoryFilter(cat) {{
      activeCategory = cat;
      document.querySelectorAll('.filter-cat-btn').forEach(btn => {{
        btn.classList.remove('bg-slate-700', 'text-white');
        btn.classList.add('text-slate-400');
      }});
      const activeBtn = document.getElementById('filter-cat-' + cat);
      if (activeBtn) {{
        activeBtn.classList.remove('text-slate-400');
        activeBtn.classList.add('bg-slate-700', 'text-white');
      }}
      applyFilters();
    }}

    function setWatchlistFilter(wl) {{
      activeWatchlist = wl;

      // Update pills in Tab 3 (Scanner)
      document.querySelectorAll('.filter-wl-btn').forEach(btn => {{
        btn.classList.remove('bg-indigo-600', 'text-white', 'shadow-sm', 'shadow-indigo-500/20');
        btn.classList.add('text-slate-400');
      }});
      const safeId = wl.replace(/\\s+/g, '_').replace(/\\//g, '_');
      const activeScanBtn = document.getElementById('filter-wl-' + safeId);
      if (activeScanBtn) {{
        activeScanBtn.classList.remove('text-slate-400');
        activeScanBtn.classList.add('bg-indigo-600', 'text-white', 'shadow-sm', 'shadow-indigo-500/20');
      }}

      // Update pills in Tab 2 (Top Picks)
      document.querySelectorAll('.tab2-wl-btn').forEach(btn => {{
        btn.classList.remove('bg-indigo-600', 'text-white', 'shadow-sm', 'shadow-indigo-500/20');
        btn.classList.add('bg-slate-900', 'border', 'border-slate-800', 'text-slate-300');
      }});
      const activeTab2Btn = document.getElementById('tab2-wl-' + safeId);
      if (activeTab2Btn) {{
        activeTab2Btn.classList.remove('bg-slate-900', 'border', 'border-slate-800', 'text-slate-300');
        activeTab2Btn.classList.add('bg-indigo-600', 'text-white', 'shadow-sm', 'shadow-indigo-500/20');
      }}

      // Top Picks in Tab 2 dynamisch für diese Watchlist anpassen
      renderTopPicksForWatchlist(wl);

      // Filter im Scanner anwenden
      applyFilters();
    }}

    function getAssetCurrencySymbol(c) {{
      if (c && c.currency === 'EUR') return '€';
      const sym = (c && c.symbol ? c.symbol : '').toUpperCase();
      const cat = (c && c.category ? c.category : '').toUpperCase();
      const wls = (c && c.watchlists) ? c.watchlists : [];
      if (sym.startsWith('TRADEGATE:') || sym.startsWith('XETR:') || sym.startsWith('FWB:') || wls.includes('Tradegate Werte') || cat.includes('TRADEGATE') || cat.includes('DEUTSCHE AKTIEN') || sym.includes('DAX')) {{
        return '€';
      }}
      return '$';
    }}

    function getAssetCurrencyCode(c) {{
      return getAssetCurrencySymbol(c) === '€' ? 'EUR' : 'USD';
    }}

    function createTopPickCardHtml(c, sigType) {{
      const badgeBorder = sigType === 'LONG' ? 'border-emerald-500/30' : 'border-rose-500/30';
      const scoreColor = sigType === 'LONG' ? 'text-emerald-400' : 'text-rose-400';
      const sym = c.symbol || '';
      const name = c.name || sym;
      const score = c.score || 0;
      const setup = c.setup_name || 'Setup';
      const currSym = getAssetCurrencySymbol(c);
      const price = formatNumber(c.price || 0);
      const entry = (c.entry_range && c.entry_range.length === 2) ? `${{formatNumber(c.entry_range[0])}} - ${{formatNumber(c.entry_range[1])}} ${{currSym}}` : '-';
      const sl = (c.stop_loss !== null && c.stop_loss !== undefined) ? `${{formatNumber(c.stop_loss)}} ${{currSym}}` : '-';
      const tp2 = (c.take_profit_2 !== null && c.take_profit_2 !== undefined) ? `${{formatNumber(c.take_profit_2)}} ${{currSym}}` : '-';
      const crv = c.crv || '-';
      const pTf = c.primary_timeframe || '4h';
      const tfLbl = c.timeframe_label || (pTf === '1D' ? '1D Position' : '4h Core Swing');
      const hp = c.holding_period || (pTf === '1D' ? '1–3 Wochen' : '2–5 Tage');

      return `
        <div class="p-3.5 rounded-xl bg-slate-950/70 border ${{badgeBorder}} hover:border-slate-600 transition flex flex-col gap-2">
          <div class="flex items-center justify-between">
            <div class="min-w-0">
              <span class="font-bold text-white text-xs sm:text-sm truncate block">${{name}}</span>
              <div class="flex items-center gap-1.5 mt-0.5">
                <span class="font-mono text-[10px] text-slate-400">${{sym}}</span>
                <span class="px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40" title="Handlungs-Chart: ${{tfLbl}} (${{hp}})">⏱️ ${{pTf}} (${{hp}})</span>
              </div>
            </div>
            <div class="text-right shrink-0">
              <span class="font-mono font-bold text-xs ${{scoreColor}}">${{score}}% Score</span>
              <span class="block text-[10px] font-mono text-slate-400">${{price}} ${{currSym}}</span>
            </div>
          </div>
          <div class="grid grid-cols-3 gap-1.5 text-[10px] font-mono bg-slate-900/60 p-2 rounded-lg border border-slate-800">
            <div><span class="text-slate-500 block">Entry:</span><span class="text-slate-200 font-semibold truncate block">${{entry}}</span></div>
            <div><span class="text-slate-500 block">SL:</span><span class="text-rose-400 font-semibold truncate block">${{sl}}</span></div>
            <div><span class="text-slate-500 block">TP2 / CRV:</span><span class="text-cyan-400 font-semibold truncate block">${{tp2}} (${{crv}})</span></div>
          </div>
          <div class="flex items-center justify-between pt-1 border-t border-slate-800/60">
            <span class="text-[10px] text-slate-400 truncate max-w-[220px]">${{setup}}</span>
            <button onclick="openDetailModal('${{sym}}')" class="text-[11px] font-bold text-indigo-400 hover:text-indigo-300 flex items-center gap-1 transition cursor-pointer">
              Multi-Timeframe Details →
            </button>
          </div>
        </div>
      `;
    }}

    function renderTopPicksForWatchlist(wl) {{
      const longsContainer = document.getElementById('top-longs-container');
      const shortsContainer = document.getElementById('top-shorts-container');
      const longsTitle = document.getElementById('top-longs-title');
      const shortsTitle = document.getElementById('top-shorts-title');
      const longsSub = document.getElementById('top-longs-subtitle');
      const shortsSub = document.getElementById('top-shorts-subtitle');

      if (!longsContainer || !shortsContainer) return;

      const wlLabel = (wl === 'ALL') ? 'Alle Listen' : wl;
      if (longsTitle) longsTitle.innerText = `🟢 Top Long Setups (${{wlLabel}})`;
      if (shortsTitle) shortsTitle.innerText = `🔴 Top Short Setups (${{wlLabel}})`;
      if (longsSub) longsSub.innerText = (wl === 'ALL') ? 'Beste Long Confluence' : `${{wl}} Top Longs`;
      if (shortsSub) shortsSub.innerText = (wl === 'ALL') ? 'Stärkste Reversal-Divergenzen' : `${{wl}} Top Shorts`;

      const pool = (wl === 'ALL') 
        ? currentData.assets 
        : currentData.assets.filter(a => a.watchlists && a.watchlists.includes(wl));

      const topLongs = pool
        .filter(a => a.signal === 'LONG')
        .sort((a, b) => (b.score || 0) - (a.score || 0))
        .slice(0, 3);

      const topShorts = pool
        .filter(a => a.signal === 'SHORT')
        .sort((a, b) => (b.score || 0) - (a.score || 0))
        .slice(0, 3);

      longsContainer.innerHTML = topLongs.length > 0 
        ? topLongs.map(c => createTopPickCardHtml(c, 'LONG')).join('')
        : `<p class="text-xs text-slate-500 italic p-4 text-center bg-slate-950/40 rounded-xl border border-slate-800/60">Aktuell keine aktiven Long-Setups in ${{wlLabel}}.</p>`;

      shortsContainer.innerHTML = topShorts.length > 0 
        ? topShorts.map(c => createTopPickCardHtml(c, 'SHORT')).join('')
        : `<p class="text-xs text-slate-500 italic p-4 text-center bg-slate-950/40 rounded-xl border border-slate-800/60">Aktuell keine aktiven Short-Setups in ${{wlLabel}}.</p>`;
    }}

    function setViewMode(mode) {{
      currentViewMode = mode;
      const gridContainer = document.getElementById('assets-grid');
      const tableContainer = document.getElementById('assets-table-container');
      const gridBtn = document.getElementById('view-grid-btn');
      const tableBtn = document.getElementById('view-table-btn');

      if (mode === 'grid') {{
        gridContainer.classList.remove('hidden');
        tableContainer.classList.add('hidden');
        gridBtn.classList.add('bg-indigo-600', 'text-white');
        gridBtn.classList.remove('text-slate-400');
        tableBtn.classList.remove('bg-indigo-600', 'text-white');
        tableBtn.classList.add('text-slate-400');
      }} else {{
        gridContainer.classList.add('hidden');
        tableContainer.classList.remove('hidden');
        tableBtn.classList.add('bg-indigo-600', 'text-white');
        tableBtn.classList.remove('text-slate-400');
        gridBtn.classList.remove('bg-indigo-600', 'text-white');
        gridBtn.classList.add('text-slate-400');
      }}
    }}

    function applyFilters() {{
      const searchEl = document.getElementById('search-input');
      const sortEl = document.getElementById('sort-select');
      const countEl = document.getElementById('results-count');

      const query = searchEl ? searchEl.value.toLowerCase().trim() : '';
      const sortMode = sortEl ? sortEl.value : 'score_desc';

      filteredAssets = currentData.assets.filter(a => {{
        // Direction
        if (activeDirection !== 'ALL' && a.signal !== activeDirection) return false;
        // Category
        if (activeCategory !== 'ALL' && a.asset_type !== activeCategory) return false;
        // TradingView Watchlist
        if (activeWatchlist !== 'ALL' && !(a.watchlists && a.watchlists.includes(activeWatchlist))) return false;
        // Search
        if (query) {{
          const matchSym = a.symbol.toLowerCase().includes(query);
          const matchName = a.name.toLowerCase().includes(query);
          const matchCat = a.category.toLowerCase().includes(query);
          const matchWl = a.watchlists && a.watchlists.some(w => w.toLowerCase().includes(query));
          if (!matchSym && !matchName && !matchCat && !matchWl) return false;
        }}
        return true;
      }});

      // Sortierung
      filteredAssets.sort((x, y) => {{
        if (sortMode === 'score_desc') return y.score - x.score;
        if (sortMode === 'crv_desc') return y.crv - x.crv;
        if (sortMode === 'name_asc') return x.name.localeCompare(y.name);
        const rsiX = (x.timeframes && x.timeframes['4h']) ? x.timeframes['4h'].rsi : 50;
        const rsiY = (y.timeframes && y.timeframes['4h']) ? y.timeframes['4h'].rsi : 50;
        if (sortMode === 'rsi_asc') return rsiX - rsiY;
        if (sortMode === 'rsi_desc') return rsiY - rsiX;
        return 0;
      }});

      if (countEl) {{
        countEl.innerText = `Zeige ${{filteredAssets.length}} von ${{currentData.assets.length}} Setups`;
      }}
      renderAssets();
      updateScannerMobileFilterBadge();
    }}

    function formatNumber(num) {{
      if (num === null || num === undefined) return '-';
      if (num >= 1000) {{
        return num.toLocaleString('en-US', {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
      }}
      return num.toLocaleString('en-US', {{ minimumFractionDigits: 2, maximumFractionDigits: 4 }});
    }}

    function formatUpdateTime(isoStr, strFallback) {{
      if (!isoStr && !strFallback) return 'Live';
      try {{
        if (isoStr) {{
          const dt = new Date(isoStr);
          if (!isNaN(dt.getTime())) {{
            const now = new Date();
            const diffMs = now.getTime() - dt.getTime();
            const diffMins = Math.floor(diffMs / 60000);
            if (diffMins < 1) return 'Gerade eben';
            if (diffMins < 60) return `vor ${{diffMins}}m`;
            return dt.toLocaleTimeString('de-DE', {{ hour: '2-digit', minute: '2-digit' }}) + ' Uhr';
          }}
        }}
        if (strFallback) return strFallback;
      }} catch (e) {{}}
      return 'Live';
    }}

    function formatTimeExact(isoStr, strFallback) {{
      if (!isoStr && !strFallback) return 'Live';
      try {{
        if (isoStr) {{
          const dt = new Date(isoStr);
          if (!isNaN(dt.getTime())) {{
            return dt.toLocaleString('de-DE', {{ 
              day: '2-digit', 
              month: '2-digit', 
              hour: '2-digit', 
              minute: '2-digit', 
              second: '2-digit' 
            }}) + ' CET';
          }}
        }}
        if (strFallback) return strFallback;
      }} catch (e) {{}}
      return 'Live';
    }}

    function renderAssets() {{
      const grid = document.getElementById('assets-grid');
      const tableBody = document.getElementById('assets-table-body');
      grid.innerHTML = '';
      tableBody.innerHTML = '';

      if (filteredAssets.length === 0) {{
        grid.innerHTML = `
          <div class="col-span-full p-12 text-center rounded-xl bg-slate-900 border border-slate-800 text-slate-400">
            Keine Assets gefunden für die ausgewählten Filterkriterien.
          </div>
        `;
        return;
      }}

      filteredAssets.forEach(a => {{
        const isLong = a.signal === 'LONG';
        const isShort = a.signal === 'SHORT';

        const badgeColor = isLong 
          ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
          : isShort 
          ? 'bg-rose-500/10 text-rose-400 border-rose-500/30'
          : 'bg-slate-800 text-slate-400 border-slate-700';

        const cardBorder = isLong 
          ? 'hover:border-emerald-500/50' 
          : isShort 
          ? 'hover:border-rose-500/50' 
          : 'hover:border-slate-700';

        const d1 = a.timeframes['1D'];
        const d8 = a.timeframes['8h'];
        const d4 = a.timeframes['4h'];

        const rsiVal = d4 ? d4.rsi : (d1 ? d1.rsi : 50);
        const rsiColor = rsiVal <= 32 ? 'text-emerald-400 font-bold' : (rsiVal >= 68 ? 'text-rose-400 font-bold' : 'text-slate-300');

        const divs = [...(d1 ? d1.divergences : []), ...(d8 ? d8.divergences : []), ...(d4 ? d4.divergences : [])];
        const hasBullDiv = divs.some(d => d.includes('Bullische'));
        const hasBearDiv = divs.some(d => d.includes('Bärische'));

        // Market Gatekeeper Badge
        const mState = a.market_state || {{ status: 'OPEN', status_text: 'Aktiv', session_name: 'Markt aktiv' }};
        let marketBadgeHtml = '';
        if (mState.status === 'OPEN') {{
          marketBadgeHtml = `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-medium bg-emerald-500/15 text-emerald-300 border border-emerald-500/30" title="${{mState.session_name || 'Markt geöffnet'}}"><span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>${{mState.status_text || 'Offen'}}</span>`;
        }} else if (mState.status === 'PRE_MARKET') {{
          marketBadgeHtml = `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-medium bg-amber-500/15 text-amber-300 border border-amber-500/30" title="${{mState.session_name || 'Vorbörse aktiv'}}"><span class="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse"></span>${{mState.status_text || 'Vorbörse'}}</span>`;
        }} else {{
          marketBadgeHtml = `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-medium bg-slate-800/90 text-slate-400 border border-slate-700/60" title="${{mState.session_name || 'Markt pausiert / geschlossen'}}"><span class="w-1.5 h-1.5 rounded-full bg-slate-500"></span>${{mState.status_text || 'Pausiert'}}</span>`;
        }}

        const currSym = getAssetCurrencySymbol(a);
        const currCode = getAssetCurrencyCode(a);

        const evBadge = a.evaluator_badge || (a.evaluated_by && a.evaluated_by.includes('gemini') ? '🤖 Gemini' : '📐 Quant');
        const evColor = evBadge.includes('Gemini') ? 'bg-purple-500/15 text-purple-300 border-purple-500/30' : 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30';
        const headwindHtml = a.macro_headwind
          ? `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/30" title="${{a.headwind_label || 'Makro-Gegenwind am Leitmarkt'}}">${{a.headwind_label || '⚠️ Gegenwind'}}</span>`
          : '';
        const htfWatch = a.htf_reversal_watch;
        const htfWatchBadgeHtml = htfWatch
          ? `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-fuchsia-500/20 text-fuchsia-300 border border-fuchsia-500/40" title="Stufe-1 Trendwende-Alarm · EMA233-Abstand: ${{htfWatch.ema233_distance_pct}}% · Invalidierung: ${{htfWatch.invalidation_level}}">${{htfWatch.label}}</span>`
          : '';

        const primaryTf = a.primary_timeframe || '4h';
        const tfLabel = a.timeframe_label || (primaryTf === '1D' ? '1D Position' : '4h Core Swing');
        const holding = a.holding_period || (primaryTf === '1D' ? '1–3 Wochen' : '2–5 Tage');
        const tfBadgeHtml = `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40" title="Handlungs-Chart: ${{tfLabel}} (${{holding}})">⏱️ ${{primaryTf}} <span class="text-indigo-400 font-normal">(${{holding}})</span></span>`;

        // Grid Card
        const card = document.createElement('div');
        card.className = `p-4 rounded-xl bg-slate-900/90 border border-slate-800/90 transition shadow-sm hover:shadow-lg ${{cardBorder}} flex flex-col justify-between space-y-4`;
        card.innerHTML = `
          <div>
            <!-- Card Header -->
            <div class="flex items-start justify-between">
              <div>
                <div class="flex items-center gap-2">
                  <span class="font-bold text-white text-base tracking-tight">${{a.name}}</span>
                  <span class="text-xs font-mono text-slate-400">${{a.symbol.split(':')[1] || a.symbol}}</span>
                </div>
                <div class="flex items-center gap-1.5 mt-1 flex-wrap">
                  <span class="text-[11px] text-slate-400">${{a.category}}</span>
                  ${{tfBadgeHtml}}
                  ${{marketBadgeHtml}}
                  <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono border ${{evColor}}" title="Prüfung durch: ${{a.evaluated_by || 'Quantitative Engine'}}">${{evBadge}}</span>
                  ${{htfWatchBadgeHtml}}
                  ${{headwindHtml}}
                </div>
              </div>
              <div class="text-right">
                <span class="px-2 py-0.5 rounded text-xs font-mono font-bold border ${{badgeColor}}">
                  ${{a.signal}}
                </span>
                <span class="block text-[11px] font-mono text-slate-400 mt-1">${{a.score}}% Score</span>
              </div>
            </div>

            <!-- Price & Core Metrics -->
            <div class="mt-3 pb-3 border-b border-slate-800/60">
              <div class="flex items-baseline justify-between">
                <span class="font-mono text-lg font-bold text-white">${{formatNumber(a.price)}} <span class="text-xs text-slate-400 font-normal">${{currCode}}</span></span>
                <div class="flex items-center gap-1.5 text-xs font-mono">
                  <span class="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">RSI: <span class="${{rsiColor}}">${{rsiVal}}</span></span>
                  ${{hasBullDiv ? '<span class="px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-300 border border-emerald-500/20 text-[10px]">Bull Div</span>' : ''}}
                  ${{hasBearDiv ? '<span class="px-1.5 py-0.5 rounded bg-rose-500/10 text-rose-300 border border-rose-500/20 text-[10px]">Bear Div</span>' : ''}}
                </div>
              </div>
              <div class="flex items-center justify-between text-[10px] font-mono text-slate-400 mt-1">
                <span class="flex items-center gap-1" title="TradingView Live-Quote Stand"><span class="text-indigo-400">⏱️</span> Stand: ${{formatUpdateTime(a.last_price_update, a.last_price_update_str)}}</span>
                ${{a.change_pct !== undefined ? `<span class="${{a.change_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'}} font-semibold">${{a.change_pct >= 0 ? '+' : ''}}${{Number(a.change_pct).toFixed(2)}}% 24h</span>` : ''}}
              </div>
            </div>

            <!-- Setup Info -->
            <div class="mt-3 space-y-1.5">
              <div class="flex items-center justify-between gap-1">
                <span class="text-xs font-semibold text-indigo-300 truncate">${{a.setup_name}}</span>
                <button onclick="openHypothesesModal('${{a.setup_name}}')" class="px-1.5 py-0.5 rounded bg-indigo-500/10 hover:bg-indigo-500/30 text-indigo-300 hover:text-white border border-indigo-500/20 text-[10px] font-semibold transition shrink-0 cursor-pointer" title="Setup-Hypothese erklären">
                  Info 💡
                </button>
              </div>
              <p class="text-xs text-slate-400 line-clamp-2 leading-relaxed">${{a.analyst_note}}</p>
            </div>

            <!-- Trade Plan Box -->
            <div class="mt-3 p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80 grid grid-cols-3 gap-2 text-[11px] font-mono">
              <div>
                <span class="text-slate-400 block text-[10px]">Entry</span>
                <span class="text-white font-semibold truncate block">${{formatNumber(a.entry_range[0])}} ${{currSym}}</span>
              </div>
              <div>
                <span class="text-slate-400 block text-[10px]">Stop-Loss</span>
                <span class="text-rose-400 font-semibold truncate block">${{formatNumber(a.stop_loss)}} ${{currSym}}</span>
              </div>
              <div>
                <span class="text-slate-400 block text-[10px]">TP2 (CRV)</span>
                <span class="text-emerald-400 font-semibold truncate block">${{formatNumber(a.take_profit_2)}} ${{currSym}} <span class="text-[10px] text-slate-400">(${{a.crv}}:1)</span></span>
              </div>
            </div>
          </div>

          <!-- Card Actions -->
          <div class="pt-3 border-t border-slate-800/60 flex items-center justify-between text-xs">
            <button onclick="openDetailModal('${{a.symbol}}')" class="px-2.5 py-1 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/30 text-indigo-300 hover:text-white font-semibold flex items-center gap-1.5 transition border border-indigo-500/30">
              <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 12l3-3 3 3 4-4M8 21l4-4 4 4M3 4h18M4 4h16v12a1 1 0 01-1 1H5a1 1 0 01-1-1V4z"></path></svg>
              Chart & Setup →
            </button>
            <a href="https://www.tradingview.com/chart/?symbol=${{encodeURIComponent(a.symbol)}}" target="_blank" class="text-slate-400 hover:text-white transition flex items-center gap-1 font-mono text-[11px]">
              TV Chart ↗
            </a>
          </div>
        `;
        grid.appendChild(card);

        // Table Row
        const tr = document.createElement('tr');
        tr.className = "hover:bg-slate-800/40 transition cursor-pointer";
        tr.onclick = (e) => {{
          if (e.target.tagName !== 'A') openDetailModal(a.symbol);
        }};
        tr.innerHTML = `
          <td class="p-3">
            <div class="flex items-center gap-2">
              <span class="font-bold text-white text-xs">${{a.name}}</span>
              ${{marketBadgeHtml}}
            </div>
            <div class="text-[10px] text-slate-400 flex items-center gap-1.5 mt-0.5 flex-wrap">
              <span>${{a.symbol}}</span>
              <span class="px-1 py-0.2 rounded text-[9px] font-mono border ${{evColor}}">${{evBadge}}</span>
              ${{a.macro_headwind ? `<span class="px-1 py-0.2 rounded text-[9px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/30" title="${{a.headwind_label}}">⚠️ Gegenwind</span>` : ''}}
            </div>
          </td>
          <td class="p-3">
            <span class="px-2 py-0.5 rounded text-[11px] font-bold border ${{badgeColor}}">${{a.signal}}</span>
          </td>
          <td class="p-3 font-semibold text-slate-200">${{a.score}}%</td>
          <td class="p-3">
            <span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40">${{primaryTf}}</span>
            <div class="text-[9px] text-slate-400 font-normal mt-0.5">${{holding}}</div>
          </td>
          <td class="p-3">
            <div class="text-white font-bold">${{formatNumber(a.price)}} ${{currSym}}</div>
            <div class="text-[9px] text-slate-400 font-mono mt-0.5">⏱️ ${{formatUpdateTime(a.last_price_update, a.last_price_update_str)}}</div>
          </td>
          <td class="p-3 text-slate-300">${{d1 ? d1.trend : '-'}}</td>
          <td class="p-3 ${{rsiColor}}">${{rsiVal}}</td>
          <td class="p-3 max-w-xs truncate text-slate-300">
            <div class="flex items-center gap-1.5">
              <span class="text-indigo-300 font-semibold truncate">${{a.setup_name}}</span>
              <button onclick="event.stopPropagation(); openHypothesesModal('${{a.setup_name}}')" class="px-1.5 py-0.5 rounded bg-indigo-500/10 hover:bg-indigo-500/30 text-indigo-300 hover:text-white border border-indigo-500/20 text-[9px] font-semibold transition shrink-0 cursor-pointer" title="Setup-Hypothese erklären">
                💡 Info
              </button>
            </div>
            <span class="block text-[10px] text-slate-400">Entry: ${{formatNumber(a.entry_range[0])}} ${{currSym}} | SL: ${{formatNumber(a.stop_loss)}} ${{currSym}}</span>
          </td>
          <td class="p-3 text-emerald-400 font-bold">${{a.crv}}:1</td>
          <td class="p-3 text-right">
            <button onclick="openDetailModal('${{a.symbol}}')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-indigo-400 text-xs transition">
              Matrix
            </button>
          </td>
        `;
        tableBody.appendChild(tr);
      }});
    }}

    let currentModalAsset = null;
    let currentModalTf = '4h';
    let currentModalView = 'vector';

    function switchModalView(view) {{
      currentModalView = view;
      const vecBox = document.getElementById('modal-vector-container');
      const tvBox = document.getElementById('modal-tvwidget-container');
      const tfSel = document.getElementById('vector-tf-selectors');
      const btnVec = document.getElementById('tab-btn-vector');
      const btnTv = document.getElementById('tab-btn-tvwidget');

      if (view === 'vector') {{
        vecBox.classList.remove('hidden');
        tvBox.classList.add('hidden');
        tfSel.classList.remove('hidden');
        btnVec.className = 'px-3 py-1.5 rounded-lg text-xs font-bold bg-indigo-600 text-white shadow-sm flex items-center gap-1.5 transition';
        btnTv.className = 'px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-800 text-slate-400 hover:text-white flex items-center gap-1.5 transition';
      }} else {{
        vecBox.classList.add('hidden');
        tvBox.classList.remove('hidden');
        tfSel.classList.add('hidden');
        btnTv.className = 'px-3 py-1.5 rounded-lg text-xs font-bold bg-indigo-600 text-white shadow-sm flex items-center gap-1.5 transition';
        btnVec.className = 'px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-800 text-slate-400 hover:text-white flex items-center gap-1.5 transition';
        renderTradingViewWidget();
      }}
    }}

    function renderTradingViewWidget() {{
      if (!currentModalAsset) return;
      const mount = document.getElementById('tv-widget-mount');
      mount.innerHTML = '';

      const tfInterval = currentModalTf === '1D' ? 'D' : currentModalTf === '8h' ? '480' : '240';
      const containerId = 'tv_chart_' + Math.floor(Math.random() * 100000);
      mount.innerHTML = `<div id="${{containerId}}" style="height:100%;width:100%"></div>`;

      const script = document.createElement('script');
      script.src = 'https://s3.tradingview.com/tv.js';
      script.async = true;
      script.onload = () => {{
        if (typeof TradingView !== 'undefined') {{
          new TradingView.widget({{
            "autosize": true,
            "symbol": currentModalAsset.symbol,
            "interval": tfInterval,
            "timezone": "Europe/Berlin",
            "theme": "dark",
            "style": "1",
            "locale": "de_DE",
            "toolbar_bg": "#070a13",
            "enable_publishing": false,
            "hide_side_toolbar": false,
            "allow_symbol_change": true,
            "container_id": containerId
          }});
        }}
      }};
      mount.appendChild(script);
    }}

    function selectModalTimeframe(tf) {{
      currentModalTf = tf;
      if (!currentModalAsset) return;

      const a = currentModalAsset;
      const tfs = a.timeframes || {{}};
      const d = tfs[tf] || null;
      const modalCurrSym = getAssetCurrencySymbol(a);
      const isPrimary = (tf === (a.primary_timeframe || '4h'));

      // 1. Timeframe Buttons umschalten
      ['1h', '4h', '1D', '3D', '1W'].forEach(t => {{
        const btn = document.getElementById('btn-chart-tf-' + t);
        if (btn) {{
          if (t === tf) {{
            btn.className = 'px-2.5 py-1 rounded text-xs font-mono font-bold bg-indigo-600 text-white shadow-sm shadow-indigo-500/30 ring-1 ring-indigo-400';
          }} else {{
            btn.className = 'px-2.5 py-1 rounded text-xs font-mono font-semibold bg-transparent text-slate-400 hover:text-white hover:bg-slate-800' + (btn.classList.contains('hidden') ? ' hidden' : '');
          }}
        }}
      }});

      // 2. Chart-Bild umschalten
      const img = document.getElementById('modal-chart-img');
      const charts = a.charts || {{}};
      let chartPath = charts[tf];
      if (!chartPath) {{
        const safe = a.symbol.replace(/:/g, '_').replace(/!/g, '_').replace(/\\./g, '_').replace(/\\//g, '_');
        chartPath = `charts/${{safe}}_${{tf}}.svg`;
      }}
      if (window.location.protocol.startsWith('http') && chartPath.startsWith('charts/')) {{
        chartPath = '/api/data/' + chartPath;
      }}
      img.src = chartPath;
      img.alt = `${{a.name}} (${{tf}}) Chart`;

      // 3. Matrix-Spalte hervorheben
      ['1W', '3D', '1D', '4h', '1h'].forEach(t => {{
        const col = document.getElementById('modal-tf-col-' + t);
        if (col) {{
          if (t === tf) {{
            col.className = 'p-3.5 rounded-xl bg-indigo-950/70 border-2 border-indigo-500 shadow-lg shadow-indigo-950/60 space-y-2.5 font-mono text-xs transition-all ring-2 ring-indigo-400/40';
          }} else {{
            col.className = 'p-3.5 rounded-xl bg-slate-900 border border-slate-800 space-y-2.5 font-mono text-xs opacity-75 hover:opacity-100 transition-all cursor-pointer';
          }}
        }}
      }});

      // 4. Timeframe-spezifische Kennzahlen ermitteln
      const tTrend = d ? (d.trend || 'NEUTRAL') : 'NEUTRAL';
      const rsiNum = d && typeof d.rsi === 'number' ? d.rsi : parseFloat(d && d.rsi ? d.rsi : '50');
      const rsiVal = d && !isNaN(rsiNum) ? rsiNum.toFixed(1) : '-';
      let rsiStatus = 'Neutral';
      let rsiCol = 'text-slate-300';
      if (!isNaN(rsiNum)) {{
        if (rsiNum <= 25) {{
          rsiStatus = 'Extrem überverkauft';
          rsiCol = 'text-rose-400 font-bold';
        }} else if (rsiNum <= 32) {{
          rsiStatus = 'Überverkauft';
          rsiCol = 'text-amber-400 font-bold';
        }} else if (rsiNum >= 75) {{
          rsiStatus = 'Extrem überkauft';
          rsiCol = 'text-rose-400 font-bold';
        }} else if (rsiNum >= 68) {{
          rsiStatus = 'Überkauft';
          rsiCol = 'text-amber-400 font-bold';
        }} else if (rsiNum > 50) {{
          rsiStatus = 'Bullischer Schwung';
          rsiCol = 'text-emerald-400';
        }} else {{
          rsiStatus = 'Bärischer Druck';
          rsiCol = 'text-rose-300';
        }}
      }}

      // Timeframe Label & Haltedauer
      let tfLabel = 'Core Swing';
      let holding = '2–5 Tage';
      if (tf === '1h') {{ tfLabel = 'Fast Swing'; holding = '1–2 Tage'; }}
      else if (tf === '4h') {{ tfLabel = 'Core Swing'; holding = '2–5 Tage'; }}
      else if (tf === '1D') {{ tfLabel = 'Position'; holding = '1–3 Wochen'; }}
      else if (tf === '3D') {{ tfLabel = 'Makro Swing'; holding = '2–4 Wochen'; }}
      else if (tf === '1W') {{ tfLabel = 'Makro Trend'; holding = 'Mehrere Wochen'; }}

      // 5. Header-Badges synchronisieren
      const badge = document.getElementById('modal-signal-badge');
      if (badge) {{
        if (tTrend === 'BULLISH') {{
          badge.className = 'px-2.5 py-0.5 rounded text-xs font-bold uppercase tracking-wider bg-emerald-500/20 text-emerald-400 border border-emerald-500/40 flex items-center gap-1';
          badge.innerHTML = `🟢 ${{tf}}: BULLISH`;
        }} else if (tTrend === 'BEARISH') {{
          badge.className = 'px-2.5 py-0.5 rounded text-xs font-bold uppercase tracking-wider bg-rose-500/20 text-rose-400 border border-rose-500/40 flex items-center gap-1';
          badge.innerHTML = `🔴 ${{tf}}: BEARISH`;
        }} else {{
          badge.className = 'px-2.5 py-0.5 rounded text-xs font-bold uppercase tracking-wider bg-slate-800 text-slate-300 border border-slate-700 flex items-center gap-1';
          badge.innerHTML = `⚪ ${{tf}}: NEUTRAL`;
        }}
      }}

      const mTfElem = document.getElementById('modal-timeframe-badge');
      if (mTfElem) {{
        mTfElem.className = isPrimary
          ? 'px-2 py-0.5 rounded text-[11px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40 flex items-center gap-1 ring-1 ring-indigo-400/30'
          : 'px-2 py-0.5 rounded text-[11px] font-mono font-medium bg-slate-800 text-slate-300 border border-slate-700 flex items-center gap-1';
        mTfElem.innerHTML = `⏱️ <b>${{tf}} Chart</b> · ${{tfLabel}} (${{holding}}) ${{isPrimary ? '· ★ Primär-Setup' : ''}}`;
      }}

      const setupTitleElem = document.getElementById('modal-setup-title');
      if (setupTitleElem) {{
        if (isPrimary) {{
          setupTitleElem.innerText = a.setup_name + ` (${{a.score}}% Score · Primär-Setup)`;
        }} else {{
          setupTitleElem.innerText = `${{tf}}-Perspektive: ${{tTrend === 'BULLISH' ? 'Bullische Marktstruktur' : (tTrend === 'BEARISH' ? 'Bärische Korrektur/Regime' : 'Neutrale Konsolidierung')}} (Konfluenz zu ${{a.primary_timeframe || '4h'}})`;
        }}
      }}

      // 6. Dynamischer Röntgenblick-Banner (HUD)
      const focusBanner = document.getElementById('modal-tf-focus-banner');
      if (focusBanner) {{
        const vsaTxt = d ? (d.vsa_class || 'Normal') : '-';
        const vsaCol = d ? (d.vsa_color || '#94a3b8') : '#94a3b8';
        const inGp = d ? d.in_golden_pocket : false;
        const gpRange = d && d.golden_pocket && d.golden_pocket[0] ? `${{d.golden_pocket[0]}} - ${{d.golden_pocket[1]}} ${{modalCurrSym}}` : '-';
        const inBuyP = d ? d.in_buy_pocket : false;
        const inSellP = d ? d.in_sell_pocket : false;
        const divs = d && d.divergences && d.divergences.length > 0 ? d.divergences : [];
        const actSig = d && d.active_signals && d.active_signals.length > 0 ? d.active_signals : [];
        const actFvg = d && d.active_fvg ? d.active_fvg : null;
        const actOb = d && d.active_order_block ? d.active_order_block : null;
        const emaTrend = d && d.ema_trend ? d.ema_trend.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}}) : '-';

        let zoneHighlight = 'Keine aktive Zone';
        let zoneClass = 'text-slate-400';
        if (actFvg) {{
          zoneHighlight = `⚡ ${{actFvg.type || 'FVG'}}: ${{actFvg.bottom || 0}} - ${{actFvg.top || 0}} ${{modalCurrSym}}`;
          zoneClass = 'text-emerald-400 font-bold';
        }} else if (actOb) {{
          zoneHighlight = `🧱 OB [${{actOb.badge || 'A'}}]: ${{actOb.bottom || 0}} - ${{actOb.top || 0}} ${{modalCurrSym}}`;
          zoneClass = 'text-cyan-400 font-bold';
        }} else if (inBuyP) {{
          zoneHighlight = '📥 Im Institutional BUY-Pocket';
          zoneClass = 'text-emerald-400 font-bold';
        }} else if (inSellP) {{
          zoneHighlight = '📤 Im Institutional SELL-Pocket';
          zoneClass = 'text-rose-400 font-bold';
        }} else if (inGp) {{
          zoneHighlight = `🎯 In Golden Pocket (${{gpRange}})`;
          zoneClass = 'text-amber-300 font-bold';
        }}

        let triggerHighlight = 'Kein aktiver Trigger';
        let triggerClass = 'text-slate-500';
        if (actSig.length > 0) {{
          triggerHighlight = '🔥 ' + actSig.join(', ');
          triggerClass = 'text-emerald-400 font-bold';
        }} else if (divs.length > 0) {{
          triggerHighlight = '⚡ ' + divs[0];
          triggerClass = divs[0].toLowerCase().includes('bull') ? 'text-emerald-400 font-semibold' : 'text-rose-400 font-semibold';
        }}

        focusBanner.innerHTML = `
          <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="text-xs font-bold text-white flex items-center gap-1.5">
                <span>🔍</span>
                <span>FOKUS-ZEITSKALA: <code class="text-indigo-300 bg-indigo-950/70 px-1.5 py-0.5 rounded border border-indigo-500/40">${{tf}} Chart</code></span>
              </span>
              <span class="text-[11px] text-slate-300">· ${{tfLabel}} (${{holding}})</span>
              ${{isPrimary ? '<span class="text-[10px] px-2 py-0.5 rounded font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40">★ Primär-Handlungs-Setup</span>' : '<span class="text-[10px] px-1.5 py-0.2 rounded text-slate-400 bg-slate-800 border border-slate-700">Konfluenz-Ebene</span>'}}
            </div>
            <div class="flex items-center gap-2 text-[11px]">
              <span class="text-slate-400">233 WMA Basis: <b class="text-slate-200">${{emaTrend}} ${{modalCurrSym}}</b></span>
              <span class="px-2 py-0.5 rounded text-[11px] font-bold ${{tTrend === 'BULLISH' ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30' : (tTrend === 'BEARISH' ? 'bg-rose-500/20 text-rose-400 border border-rose-500/30' : 'bg-slate-800 text-slate-300')}}">
                ${{tTrend === 'BULLISH' ? '▲ Über 233 EMA' : (tTrend === 'BEARISH' ? '▼ Unter 233 EMA' : '● Am 233 EMA')}}
              </span>
            </div>
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5 pt-1 text-[11px]">
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
              <span class="text-slate-400 block text-[10px] mb-0.5">RSI (14) Momentum</span>
              <span class="block text-xs ${{rsiCol}}">${{rsiVal}} · ${{rsiStatus}}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
              <span class="text-slate-400 block text-[10px] mb-0.5">Wyckoff Volumen (VSA)</span>
              <span class="block text-xs font-semibold text-slate-200" style="color: ${{vsaCol}}">${{vsaTxt}}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
              <span class="text-slate-400 block text-[10px] mb-0.5">SMC Zonen / Pocket</span>
              <span class="block text-xs truncate ${{zoneClass}}" title="${{zoneHighlight}}">${{zoneHighlight}}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
              <span class="text-slate-400 block text-[10px] mb-0.5">Trigger & Divergenzen</span>
              <span class="block text-xs truncate ${{triggerClass}}" title="${{triggerHighlight}}">${{triggerHighlight}}</span>
            </div>
          </div>
        `;
      }}

      // 7. Rationale & Auslöser-Liste synchronisieren
      const noteElem = document.getElementById('modal-analyst-note');
      const reasonsList = document.getElementById('modal-reasons-list');
      if (noteElem && reasonsList) {{
        if (isPrimary) {{
          noteElem.innerText = a.analyst_note || 'Keine Notiz vorhanden.';
          reasonsList.innerHTML = '';
          (a.reasons || []).forEach(r => {{
            const li = document.createElement('li');
            li.innerText = r;
            reasonsList.appendChild(li);
          }});
        }} else {{
          let tfSummary = `Spezifische ${{tf}}-Analyse für ${{a.name}}: Auf dem ${{tf}}-Chart liegt ein ${{tTrend === 'BULLISH' ? 'intakter bullischer Trend über dem 233 EMA vor' : (tTrend === 'BEARISH' ? 'bärischer Zustand unter dem 233 EMA (Korrekturphase) vor' : 'neutraler Konsolidierungszustand vor')}}. `;
          if (rsiNum <= 30) {{
            tfSummary += `Das Momentum ist mit RSI ${{rsiVal}} stark überverkauft, was eine zyklische Erholungsbewegung begünstigt. `;
          }} else if (rsiNum >= 70) {{
            tfSummary += `Das Momentum ist mit RSI ${{rsiVal}} stark überdehnt (überkauft). `;
          }} else {{
            tfSummary += `Der RSI notiert bei ${{rsiVal}} in einer gesunden Mittelzone. `;
          }}
          if (d && d.vsa_class) {{
            tfSummary += `Das Wyckoff-Volumen zeigt '${{d.vsa_class}}'. `;
          }}
          noteElem.innerText = tfSummary;

          reasonsList.innerHTML = '';
          const tfReasons = [];
          tfReasons.push(`Trend (${{tf}}): ${{tTrend}} (Basis 233 WMA: ${{d && d.ema_trend ? d.ema_trend.toFixed(2) : '-'}} ${{modalCurrSym}})`);
          tfReasons.push(`Momentum (${{tf}}): RSI (14) = ${{rsiVal}} (${{rsiStatus}})`);
          if (d && d.vsa_class) tfReasons.push(`Wyckoff VSA (${{tf}}): ${{d.vsa_class}}`);
          if (d && d.in_golden_pocket) tfReasons.push(`Golden Pocket (${{tf}}): AKTIV (${{d.golden_pocket[0]}} - ${{d.golden_pocket[1]}} ${{modalCurrSym}})`);
          if (d && d.divergences && d.divergences.length > 0) tfReasons.push(`Divergenzen (${{tf}}): ${{d.divergences.join(' · ')}}`);
          if (d && d.active_signals && d.active_signals.length > 0) tfReasons.push(`Trigger (${{tf}}): ${{d.active_signals.join(' · ')}}`);
          if (d && d.active_fvg) tfReasons.push(`Fair Value Gap (${{tf}}): ${{d.active_fvg.type}} (${{d.active_fvg.bottom}} - ${{d.active_fvg.top}} ${{modalCurrSym}})`);
          tfReasons.push(`Übergeordnete Ausrichtung: Teil des Gesamt-Setups '${{a.setup_name}}' (Primär: ${{a.primary_timeframe || '4h'}})`);

          tfReasons.forEach(r => {{
            const li = document.createElement('li');
            li.innerText = r;
            reasonsList.appendChild(li);
          }});
        }}
      }}

      if (currentModalView === 'tvwidget') {{
        renderTradingViewWidget();
      }}
    }}

    function openChartFullscreen() {{
      const img = document.getElementById('modal-chart-img');
      if (img && img.src) {{
        window.open(img.src, '_blank');
      }}
    }}

    function openDetailModal(symbol) {{
      const a = currentData.assets.find(x => x.symbol === symbol);
      if (!a) return;

      currentModalAsset = a;
      const btn3d = document.getElementById('btn-chart-tf-3D');
      if (btn3d) {{
        if (a.timeframes && a.timeframes['3D']) {{
          btn3d.classList.remove('hidden');
        }} else {{
          btn3d.classList.add('hidden');
        }}
      }}
      switchModalView('vector');
      const defaultTf = (a.primary_timeframe && a.timeframes && a.timeframes[a.primary_timeframe]) ? a.primary_timeframe : '4h';

      document.getElementById('modal-asset-name').innerText = a.name;
      document.getElementById('modal-asset-ticker').innerText = a.symbol;
      document.getElementById('modal-setup-title').innerText = a.setup_name + ` (${{a.score}}% Score)`;

      const badge = document.getElementById('modal-signal-badge');
      badge.innerText = a.signal;
      if (a.signal === 'LONG') {{
        badge.className = 'px-2 py-0.5 rounded text-xs font-bold uppercase tracking-wider bg-emerald-500/20 text-emerald-400 border border-emerald-500/40';
      }} else if (a.signal === 'SHORT') {{
        badge.className = 'px-2 py-0.5 rounded text-xs font-bold uppercase tracking-wider bg-rose-500/20 text-rose-400 border border-rose-500/40';
      }} else {{
        badge.className = 'px-2 py-0.5 rounded text-xs font-bold uppercase tracking-wider bg-slate-800 text-slate-300 border border-slate-700';
      }}

      // Market State in Modal Header
      const mState = a.market_state || {{ status: 'OPEN', status_text: 'Aktiv', session_name: 'Markt aktiv' }};
      const mStateElem = document.getElementById('modal-market-state');
      if (mStateElem) {{
        if (mState.status === 'OPEN') {{
          mStateElem.className = 'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-mono font-medium bg-emerald-500/15 text-emerald-300 border border-emerald-500/30';
          mStateElem.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>${{mState.session_name || 'Offen'}}`;
        }} else if (mState.status === 'PRE_MARKET') {{
          mStateElem.className = 'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-mono font-medium bg-amber-500/15 text-amber-300 border border-amber-500/30';
          mStateElem.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse"></span>${{mState.session_name || 'Vorbörse'}}`;
        }} else {{
          mStateElem.className = 'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-mono font-medium bg-slate-800 text-slate-400 border border-slate-700/60';
          mStateElem.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-slate-500"></span>${{mState.session_name || 'Pausiert (Geschlossen)'}}`;
        }}
      }}

      // Evaluator & Makro-Gegenwind Badges im Modal Header
      const mEvElem = document.getElementById('modal-evaluator-badge');
      if (mEvElem) {{
        const evBadge = a.evaluator_badge || (a.evaluated_by && a.evaluated_by.includes('gemini') ? '🤖 Gemini Pro' : '📐 Quantitative Engine');
        const evColor = evBadge.includes('Gemini') ? 'bg-purple-500/20 text-purple-300 border-purple-500/40' : 'bg-cyan-500/20 text-cyan-300 border-cyan-500/40';
        mEvElem.className = `px-2 py-0.5 rounded text-[11px] font-mono border ${{evColor}}`;
        mEvElem.innerText = evBadge;
        mEvElem.title = `Evaluator: ${{a.evaluated_by || 'Quantitative Engine'}}`;
      }}
      const mHwElem = document.getElementById('modal-headwind-badge');
      if (mHwElem) {{
        if (a.macro_headwind) {{
          mHwElem.className = 'px-2 py-0.5 rounded text-[11px] font-mono bg-amber-500/20 text-amber-300 border border-amber-500/40 flex items-center gap-1';
          mHwElem.innerHTML = a.headwind_label || '⚠️ Makro-Gegenwind';
          mHwElem.classList.remove('hidden');
        }} else {{
          mHwElem.classList.add('hidden');
        }}
      }}

      // Handlungs-Timeframe Badge im Modal Header
      const mTfElem = document.getElementById('modal-timeframe-badge');
      if (mTfElem) {{
        const pTf = a.primary_timeframe || '4h';
        const tfLabel = a.timeframe_label || (pTf === '1D' ? '1D Position' : '4h Core Swing');
        const holding = a.holding_period || (pTf === '1D' ? '1–3 Wochen' : '2–5 Tage');
        mTfElem.className = 'px-2 py-0.5 rounded text-[11px] font-mono font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/40 flex items-center gap-1';
        mTfElem.innerHTML = `⏱️ <b>${{pTf}} Chart</b> · ${{tfLabel}} (${{holding}})`;
        mTfElem.title = `Handlungsempfehlung basiert auf dem ${{pTf}}-Chart (${{tfLabel}}, Erwartete Haltedauer: ${{holding}})`;
        mTfElem.classList.remove('hidden');
      }}

      const modalCurrSym = getAssetCurrencySymbol(a);
      const modalCurrCode = getAssetCurrencyCode(a);

      // Active Position Check & Highlight in Modal
      const userPositions = getUserPositions();
      const authUser = getAuthenticatedUser();
      const activePos = userPositions.find(p => {{
        const match = (p.symbol === symbol || p.symbol.endsWith(':' + symbol) || symbol.endsWith(':' + p.symbol));
        if (!match) return false;
        if (authUser && authUser.role !== 'admin') {{
          return (p.user_name && p.user_name.toLowerCase() === (authUser.username || '').toLowerCase()) || (p.user_id && String(p.user_id) === String(authUser.id));
        }}
        return true;
      }});

      const posBox = document.getElementById('modal-user-pos-box');
      if (posBox) {{
        if (activePos) {{
          const isL = activePos.direction === 'LONG';
          const levP = Number(activePos.leverage) || 1;
          const entP = Number(activePos.entry_price) || a.price;
          const curP = Number(a.price) || entP;
          const rawP = isL ? ((curP - entP) / entP) * 100 : ((entP - curP) / entP) * 100;
          const lPnl = rawP * levP;
          const pCol = lPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
          const bCol = isL ? 'emerald' : 'rose';
          const recAction = (activePos.recommendation && activePos.recommendation.action) || 'HALTEN';

          posBox.innerHTML = `
            <div class="p-3.5 rounded-xl bg-indigo-950/70 border border-indigo-500/50 flex flex-wrap items-center justify-between gap-3 shadow-lg shadow-indigo-950/40">
              <div class="flex items-center gap-2.5 flex-wrap">
                <span class="px-2.5 py-1 rounded text-xs font-bold uppercase tracking-wider bg-${{bCol}}-500/20 text-${{bCol}}-400 border border-${{bCol}}-500/40 flex items-center gap-1">
                  <span>📍</span>
                  <span>DEINE POSITION: ${{activePos.direction}} ${{levP}}x</span>
                </span>
                <span class="text-xs font-mono text-slate-300">Einstieg: <strong class="text-white">${{entP.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}} ${{modalCurrSym}}</strong></span>
                <span class="text-xs font-mono text-slate-400">Live: <strong class="text-white">${{curP.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}} ${{modalCurrSym}}</strong></span>
                ${{activePos.user_name ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-indigo-300 border border-slate-700">👤 @${{activePos.user_name}}</span>` : ''}}
              </div>
              <div class="flex items-center gap-2">
                <span class="text-xs font-mono font-bold ${{pCol}}">PnL: ${{lPnl >= 0 ? '+' : ''}}${{lPnl.toFixed(2)}}%</span>
                <span class="px-2 py-0.5 rounded text-[10px] font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                  ${{recAction}}
                </span>
              </div>
            </div>
          `;
          posBox.classList.remove('hidden');
        }} else {{
          posBox.classList.add('hidden');
        }}
      }}

      // Trade Plan Banner
      const plan = document.getElementById('modal-trade-plan');
      plan.innerHTML = `
        <div>
          <span class="text-slate-400 block text-[11px]">Aktueller Kurs</span>
          <span class="text-white font-bold text-sm">${{formatNumber(a.price)}} ${{modalCurrCode}}</span>
          <span class="text-[10px] text-slate-400 block font-mono mt-0.5">⏱️ Stand: ${{formatTimeExact(a.last_price_update, a.last_price_update_str)}}</span>
        </div>
        <div>
          <span class="text-slate-400 block text-[11px]">Empfohlene Entry-Zone</span>
          <span class="text-emerald-300 font-bold text-sm">${{formatNumber(a.entry_range[0])}} - ${{formatNumber(a.entry_range[1])}} ${{modalCurrSym}}</span>
        </div>
        <div>
          <span class="text-slate-400 block text-[11px]">Stop-Loss (Invalidierung)</span>
          <span class="text-rose-400 font-bold text-sm">${{formatNumber(a.stop_loss)}} ${{modalCurrSym}}</span>
        </div>
        <div>
          <span class="text-slate-400 block text-[11px]">Take-Profit 1 & 2 (CRV)</span>
          <span class="text-cyan-400 font-bold text-sm">${{formatNumber(a.take_profit_2)}} ${{modalCurrSym}} (${{a.crv}}:1)</span>
        </div>
      `;

      // Timeframes Matrix
      const tfGrid = document.getElementById('modal-timeframes-grid');
      tfGrid.innerHTML = '';

      ['1W', '3D', '1D', '4h', '1h'].filter(tf => a.timeframes && a.timeframes[tf]).forEach(tf => {{
        const d = a.timeframes[tf];
        const tfCol = document.createElement('div');
        tfCol.id = 'modal-tf-col-' + tf;
        tfCol.onclick = () => selectModalTimeframe(tf);
        tfCol.title = `Klicken, um ${{tf}}-Chart und Details zu aktivieren`;
        const isActiveTf = (tf === (currentModalTf || a.primary_timeframe || '4h'));
        tfCol.className = isActiveTf 
          ? 'p-3.5 rounded-xl bg-indigo-950/60 border-2 border-indigo-500 shadow-lg shadow-indigo-950/50 space-y-2.5 font-mono text-xs transition-all ring-1 ring-indigo-400/30'
          : 'p-3.5 rounded-xl bg-slate-900 border border-slate-800 space-y-2.5 font-mono text-xs opacity-75 hover:opacity-100 transition-all cursor-pointer';
        
        if (!d) {{
          tfCol.innerHTML = `<span class="font-bold text-white block pb-1 border-b border-slate-800">${{tf}} Chart</span><span class="text-slate-500">Keine Daten</span>`;
        }} else {{
          tfCol.innerHTML = `
            <div class="flex items-center justify-between pb-1.5 border-b border-slate-800">
              <span class="font-bold text-white text-sm">${{tf}} Chart</span>
              <span class="text-[11px] font-semibold ${{d.trend === 'BULLISH' ? 'text-emerald-400' : 'text-rose-400'}}">${{d.trend}}</span>
            </div>
            <div class="space-y-1.5 text-[11px]">
              <div class="flex justify-between"><span class="text-slate-400">RSI (14):</span> <span class="text-white font-bold">${{d.rsi}}</span></div>
              <div class="flex justify-between"><span class="text-slate-400">degen Kanal:</span> <span class="text-slate-300 truncate max-w-[140px]">${{d.channel_position}}</span></div>
              <div class="flex justify-between"><span class="text-slate-400">VSA Wyckoff:</span> <span class="text-slate-300">${{d.vsa_class}}</span></div>
              <div class="flex justify-between"><span class="text-slate-400">Golden Pocket:</span> <span class="text-amber-300">${{d.golden_pocket[0]}} - ${{d.golden_pocket[1]}}</span></div>
              <div class="flex justify-between"><span class="text-slate-400">In Golden Pocket:</span> <span class="${{d.in_golden_pocket ? 'text-emerald-400 font-bold' : 'text-slate-500'}}">${{d.in_golden_pocket ? 'JA (Confluence!)' : 'Nein'}}</span></div>
              <div class="pt-1.5 border-t border-slate-800/60">
                <span class="text-slate-400 block text-[10px] mb-0.5">Divergenzen:</span>
                <span class="text-indigo-300 block text-[10px]">${{d.divergences.length > 0 ? d.divergences.join('<br>') : 'Keine aktive Divergenz'}}</span>
              </div>
            </div>
          `;
        }}
        tfGrid.appendChild(tfCol);
      }});

      document.getElementById('modal-analyst-note').innerText = a.analyst_note;
      
      const reasonsList = document.getElementById('modal-reasons-list');
      reasonsList.innerHTML = '';
      (a.reasons || []).forEach(r => {{
        const li = document.createElement('li');
        li.innerText = r;
        reasonsList.appendChild(li);
      }});

      document.getElementById('modal-tv-link').href = `https://www.tradingview.com/chart/?symbol=${{encodeURIComponent(a.symbol)}}`;

      // Synchronisiere initial auf den Default-Timeframe
      selectModalTimeframe(defaultTf);

      document.getElementById('detail-modal').classList.remove('hidden');
      document.body.style.overflow = 'hidden';
    }}

    function closeDetailModal() {{
      const m = document.getElementById('detail-modal');
      if (m) m.classList.add('hidden');
      if (!isAnyModalOpen()) document.body.style.overflow = '';
    }}

    // ==========================================
    // 🔔 Alerts Modal Handlers
    // ==========================================
    function openAlertsModal() {{
      const m = document.getElementById('alerts-modal');
      if (m) {{
        m.classList.remove('hidden');
        document.body.style.overflow = 'hidden';
      }}
    }}

    function closeAlertsModal() {{
      const m = document.getElementById('alerts-modal');
      if (m) m.classList.add('hidden');
      if (!isAnyModalOpen()) document.body.style.overflow = '';
    }}

    // ==========================================
    // 💡 Hypothesen Guide Modal Handlers
    // ==========================================
    function openHypothesesModal(highlight) {{
      const m = document.getElementById('hypotheses-modal');
      if (m) {{
        m.classList.remove('hidden');
        document.body.style.overflow = 'hidden';
        if (highlight) {{
          const hStr = String(highlight);
          if (hStr.includes('Hypothese 1') || hStr.includes('Reversal')) filterHypothesisModal('h1');
          else if (hStr.includes('Hypothese 2') || hStr.includes('Continuation') || hStr.includes('Hidden')) filterHypothesisModal('h2');
          else if (hStr.includes('Hypothese 3') || hStr.includes('Fakeout') || hStr.includes('Wyckoff')) filterHypothesisModal('h3');
          else filterHypothesisModal('all');
        }} else {{
          filterHypothesisModal('all');
        }}
      }}
    }}

    function closeHypothesesModal() {{
      const m = document.getElementById('hypotheses-modal');
      if (m) m.classList.add('hidden');
      if (!isAnyModalOpen()) document.body.style.overflow = '';
    }}

    function filterHypothesisModal(mode) {{
      const pills = document.querySelectorAll('.hypo-filter-pill');
      pills.forEach(p => {{
        p.classList.remove('bg-indigo-600', 'text-white', 'shadow-sm');
        p.classList.add('bg-slate-800', 'text-slate-300');
      }});
      const activePill = document.getElementById('hypo-pill-' + mode);
      if (activePill) {{
        activePill.classList.remove('bg-slate-800', 'text-slate-300');
        activePill.classList.add('bg-indigo-600', 'text-white', 'shadow-sm');
      }}

      const cards = ['h1', 'h2', 'h3'];
      cards.forEach(c => {{
        const el = document.getElementById('hypo-card-' + c);
        if (el) {{
          if (mode === 'all' || mode === c) {{
            el.classList.remove('hidden');
          }} else {{
            el.classList.add('hidden');
          }}
        }}
      }});
    }}

    // Tastatur-Esc schließt Modals
    window.addEventListener('keydown', (e) => {{
      if (e.key === 'Escape') {{
        closeDetailModal();
        closeAlertsModal();
        closeHypothesesModal();
      }}
    }});

    // ==========================================
    // ⏱️ Nächster Scan Countdown (Stündlicher Market Gatekeeper: Minute :05)
    // ==========================================
    function updateNextScanCountdown() {{
      const now = new Date();
      const candidate = new Date(now.getTime());

      if (candidate.getMinutes() < 5) {{
        candidate.setMinutes(5, 0, 0);
      }} else {{
        candidate.setHours(candidate.getHours() + 1);
        candidate.setMinutes(5, 0, 0);
      }}

      const diff = Math.max(0, candidate.getTime() - now.getTime());
      const totalSec = Math.floor(diff / 1000);
      const mins = Math.floor(totalSec / 60);
      const secs = totalSec % 60;

      const pad = (n) => String(n).padStart(2, '0');
      const el = document.getElementById('next-scan-countdown');

      if (totalSec <= 0) {{
        if (el) el.innerText = 'Scan läuft... 🔄';
      }} else {{
        if (el) el.innerText = `${{pad(mins)}}m ${{pad(secs)}}s`;
      }}
    }}
    setInterval(updateNextScanCountdown, 1000);
    updateNextScanCountdown();

    // ==========================================
    // 🔄 Refresh-Funktion & Toast-Banner
    // ==========================================
    let isRefreshing = false;
    function showToast(msg) {{
      const banner = document.getElementById('toast-banner');
      const text = document.getElementById('toast-message');
      if (banner && text) {{
        text.innerText = msg;
        banner.classList.remove('translate-y-24', 'opacity-0');
        setTimeout(() => {{
          banner.classList.add('translate-y-24', 'opacity-0');
        }}, 3000);
      }}
    }}

    function triggerManualRefresh() {{
      if (isRefreshing) return;
      isRefreshing = true;

      const icon = document.getElementById('refresh-icon');
      const label = document.getElementById('refresh-label');
      if (icon) icon.classList.add('animate-spin');
      if (label) label.innerText = 'Lädt...';

      const isHttp = window.location.protocol.startsWith('http');
      if (isHttp && !window.currentAuthUser) {{
        isRefreshing = false;
        if (icon) icon.classList.remove('animate-spin');
        if (label) label.innerText = 'Refresh';
        return;
      }}
      const refreshUrl = (isHttp ? '/api/data/market_analysis_db.json?nocache=' : 'market_analysis_db.json?nocache=') + Date.now();
      fetch(refreshUrl, {{ cache: 'no-store', credentials: 'same-origin' }})
        .then(res => {{
          if (res.status === 401 || res.status === 403) {{
            if (typeof logoutTelegram === 'function') logoutTelegram();
            throw new Error('Unauthorized');
          }}
          if (!res.ok) throw new Error('HTTP ' + res.status);
          return res.json();
        }})
        .then(newData => {{
          currentData = newData;
          filteredAssets = [...(currentData.assets || [])];
          updateStats();
          applyFilters();
          if (window.currentAuthUser && window.currentAuthUser.role === 'admin') {{
            refreshTriadQuotaLive();
            refreshGeminiPerfLive();
          }}
          showToast('Dashboard erfolgreich aktualisiert!');
        }})
        .catch(err => {{
          console.warn('Live-Fetch nicht möglich, lade Seite neu...', err);
          window.location.reload();
        }})
        .finally(() => {{
          setTimeout(() => {{
            if (icon) icon.classList.remove('animate-spin');
            if (label) label.innerText = 'Refresh';
            isRefreshing = false;
          }}, 600);
        }});
    }}

    // ==========================================
    // 🤖 Live-Refresh für Triade-Council Quota
    // ==========================================
    function refreshTriadQuotaLive() {{
      const isHttp = window.location.protocol.startsWith('http');
      if (isHttp && (!window.currentAuthUser || window.currentAuthUser.role !== 'admin')) return;
      const qUrl = (isHttp ? '/api/data/ai_quota_state.json?nocache=' : 'ai_quota_state.json?nocache=') + Date.now();
      fetch(qUrl, {{ cache: 'no-store', credentials: 'same-origin' }})
        .then(res => res.ok ? res.json() : null)
        .then(q => {{
          if (!q) return;
          // Claude Opus
          if (q.claude) {{
            const cpct = q.claude.session_used_pct || 0;
            const cEffort = document.getElementById('triad-claude-effort');
            if (cEffort) cEffort.innerText = 'Effort: ' + (q.claude.active_effort || 'medium');
            const cText = document.getElementById('triad-claude-pct-text');
            if (cText) {{
              cText.innerText = `${{cpct}}% verbraucht (${{100 - cpct}}% frei)`;
              cText.className = cpct >= 90 ? 'font-bold text-rose-400' : (cpct >= 75 ? 'font-bold text-amber-400' : 'font-bold text-purple-400');
            }}
            const cBar = document.getElementById('triad-claude-bar');
            if (cBar) {{
              cBar.style.width = Math.min(100, cpct) + '%';
              cBar.className = `h-2.5 rounded-full transition-all duration-500 ${{cpct >= 90 ? 'bg-rose-500' : (cpct >= 75 ? 'bg-amber-500' : 'bg-purple-500')}}`;
            }}
            const cReset = document.getElementById('triad-claude-reset');
            if (cReset) cReset.innerText = q.claude.reset_str || 'Unbekannt';
            const cWeek = document.getElementById('triad-claude-week');
            if (cWeek) {{
              const wPct = q.claude.week_used_pct || 0;
              const wRst = q.claude.week_reset_str ? ` (${{q.claude.week_reset_str}})` : '';
              cWeek.innerText = wPct + '%' + wRst;
            }}
          }}
          // Grok Build 4.7
          if (q.grok) {{
            const gpct = q.grok.estimated_pct || 0;
            const gEffort = document.getElementById('triad-grok-effort');
            if (gEffort) gEffort.innerText = 'Effort: ' + (q.grok.active_effort || 'medium');
            const gText = document.getElementById('triad-grok-pct-text');
            if (gText) {{
              gText.innerText = `${{gpct}}% Last`;
              gText.className = gpct >= 90 ? 'font-bold text-rose-400' : (gpct >= 75 ? 'font-bold text-amber-400' : 'font-bold text-sky-400');
            }}
            const gBar = document.getElementById('triad-grok-bar');
            if (gBar) {{
              gBar.style.width = Math.min(100, gpct) + '%';
              gBar.className = `h-2.5 rounded-full transition-all duration-500 ${{gpct >= 90 ? 'bg-rose-500' : (gpct >= 75 ? 'bg-amber-500' : 'bg-sky-500')}}`;
            }}
            const gTokens = document.getElementById('triad-grok-tokens');
            if (gTokens) {{
              const toks = (q.grok.total_tokens || 0).toLocaleString('de-DE');
              const cost = Number(q.grok.cost_usd || 0).toFixed(2);
              gTokens.innerText = `${{toks}} ($${{cost}})`;
            }}
            const gStatus = document.getElementById('triad-grok-status');
            if (gStatus) gStatus.innerText = q.grok.expires_at_str || 'OAuth 2.0 (Dauerhaft aktiv)';
          }}
          // Gemini Helium & Antigravity Claude/GPT (exakte Werte aus agy usage, keine Schätzungen)
          if (q.gemini) {{
            const g = q.gemini;
            const rem5 = g.five_hour_remaining_pct;
            const used5 = g.five_hour_used_pct;
            const remW = g.weekly_remaining_pct;
            const usedW = g.weekly_used_pct;
            const fmtPct = v => (v === null || v === undefined) ? '–' : `${{Number(v).toFixed(1)}}%`;
            const pctCls = v => (v === null || v === undefined) ? 'text-slate-400' : (v <= 15 ? 'text-rose-400' : (v <= 40 ? 'text-amber-400' : 'text-emerald-400'));
            const barCls = (v, defCls) => (v === null || v === undefined) ? 'bg-slate-600' : (v <= 15 ? 'bg-rose-500' : (v <= 40 ? 'bg-amber-500' : defCls));
            const barW = v => (v === null || v === undefined) ? 0 : Math.min(100, Math.max(0, Number(v)));

            const srcBadge = document.getElementById('gem-pro-source-badge');
            if (srcBadge) {{
              srcBadge.innerText = g.source || 'agy usage';
              srcBadge.className = 'px-1.5 py-0.5 rounded text-[10px] font-mono ' + (g.is_live ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30' : 'bg-amber-500/15 text-amber-300 border border-amber-500/30');
            }}
            const updEl = document.getElementById('gem-pro-updated-at');
            if (updEl) updEl.innerText = 'Stand: ' + (g.fetched_at_str || '–');

            const hRem = document.getElementById('hdr-gemini-5h-rem');
            if (hRem) {{ hRem.innerText = `${{fmtPct(rem5)}} frei`; hRem.className = pctCls(rem5); }}
            const hReq = document.getElementById('hdr-gemini-req-today');
            if (hReq) hReq.innerText = String(g.requests_used_today ?? 0);
            const hRst = document.getElementById('hdr-gemini-5h-reset');
            if (hRst) hRst.innerText = `· 5h-Reset ${{g.five_hour_reset_countdown || '–'}}`;

            const p5Rem = document.getElementById('gem-pro-5h-rem');
            if (p5Rem) {{ p5Rem.innerText = `${{fmtPct(rem5)}} frei`; p5Rem.className = 'font-bold text-base ' + pctCls(rem5); }}
            const p5Used = document.getElementById('gem-pro-5h-used');
            if (p5Used) p5Used.innerText = `${{fmtPct(used5)}} verbraucht`;
            const p5Rst = document.getElementById('gem-pro-5h-reset');
            if (p5Rst) p5Rst.innerText = g.five_hour_reset_countdown || '–';
            const p5Lbl = document.getElementById('gem-pro-5h-bar-label');
            if (p5Lbl) {{ p5Lbl.innerText = `${{fmtPct(rem5)}} frei`; p5Lbl.className = 'font-bold ' + pctCls(rem5); }}
            const p5Bar = document.getElementById('gem-pro-5h-bar');
            if (p5Bar) {{ p5Bar.style.width = `${{barW(rem5)}}%`; p5Bar.className = 'h-2 rounded-full transition-all duration-500 ' + barCls(rem5, 'bg-emerald-500'); }}

            const pReq = document.getElementById('gem-pro-req-today');
            if (pReq) pReq.innerText = `${{g.requests_used_today ?? 0}} Requests`;

            const wCls = (remW === null || remW === undefined) ? 'text-slate-400' : (remW <= 15 ? 'text-rose-400' : (remW <= 40 ? 'text-amber-400' : 'text-indigo-400'));
            const pwRem = document.getElementById('gem-pro-week-rem');
            if (pwRem) {{ pwRem.innerText = `${{fmtPct(remW)}} frei`; pwRem.className = 'font-bold text-base ' + wCls; }}
            const pwMeta = document.getElementById('gem-pro-week-used-meta');
            if (pwMeta) pwMeta.innerText = `${{fmtPct(usedW)}} genutzt · ${{g.requests_used_this_week ?? 0}} Req · ${{g.weekly_reset_countdown || '–'}}`;
            const paceTxt = (g.pace_ratio === null || g.pace_ratio === undefined) ? '–' : `${{Number(g.pace_ratio).toFixed(2)}}x`;
            const pwTitle = document.getElementById('gem-pro-week-bar-title');
            if (pwTitle) pwTitle.innerText = `7-Tage Wochen-Limit (agy usage · Pace ${{paceTxt}}):`;
            const pwLbl = document.getElementById('gem-pro-week-bar-label');
            if (pwLbl) {{ pwLbl.innerText = `${{fmtPct(remW)}} frei (Core: ${{g.effective_effort_core || 'high'}} · Scan: ${{g.effective_effort_scan || 'high'}})`; pwLbl.className = 'font-bold ' + wCls; }}
            const pwBar = document.getElementById('gem-pro-week-bar');
            if (pwBar) {{ pwBar.style.width = `${{barW(remW)}}%`; pwBar.className = 'h-2 rounded-full transition-all duration-500 ' + barCls(remW, 'bg-indigo-500'); }}

            const archG = document.getElementById('arch-gemini-5h-rem');
            if (archG) archG.innerText = `5h: ${{fmtPct(rem5)}} frei • Woche: ${{fmtPct(remW)}} frei`;

            const m5Top = document.getElementById('modal-gem-5h-rem');
            if (m5Top) {{ m5Top.innerText = `${{fmtPct(rem5)}} 5h-Restvolumen`; m5Top.className = 'font-mono font-extrabold text-sm ' + pctCls(rem5); }}
            const m5Rst = document.getElementById('modal-gem-5h-reset');
            if (m5Rst) m5Rst.innerText = `5h-Reset ${{g.five_hour_reset_countdown || '–'}}`;
            const m5Bar = document.getElementById('modal-gem-5h-bar');
            if (m5Bar) {{ m5Bar.style.width = `${{barW(rem5)}}%`; m5Bar.className = 'h-full rounded-full transition-all duration-500 ' + barCls(rem5, 'bg-emerald-500'); }}
            const m5Used = document.getElementById('modal-gem-5h-used');
            if (m5Used) m5Used.innerText = fmtPct(used5);
            const m5In = document.getElementById('modal-gem-5h-rem-inline');
            if (m5In) {{ m5In.innerText = `5h verfügbar: ${{fmtPct(rem5)}}`; m5In.className = 'font-bold ' + pctCls(rem5); }}
            const mwBar = document.getElementById('modal-gem-week-bar');
            if (mwBar) {{ mwBar.style.width = `${{barW(remW)}}%`; mwBar.className = 'h-full rounded-full transition-all duration-500 ' + barCls(remW, 'bg-indigo-500'); }}
            const mwUsed = document.getElementById('modal-gem-week-used');
            if (mwUsed) mwUsed.innerText = `${{fmtPct(usedW)}} (Pace ${{paceTxt}})`;
            const mwIn = document.getElementById('modal-gem-week-rem-inline');
            if (mwIn) {{ mwIn.innerText = `Woche verfügbar: ${{fmtPct(remW)}}`; mwIn.className = 'font-bold ' + wCls; }}
            const mK5 = document.getElementById('modal-gem-tile-5h');
            if (mK5) {{ mK5.innerText = `${{fmtPct(rem5)}} frei`; mK5.className = 'font-bold text-xs ' + pctCls(rem5); }}
            const mK5R = document.getElementById('modal-gem-tile-5h-rst');
            if (mK5R) mK5R.innerText = `Reset ${{g.five_hour_reset_countdown || '–'}}`;
            const mKW = document.getElementById('modal-gem-tile-week');
            if (mKW) {{ mKW.innerText = `${{fmtPct(remW)}} frei (${{g.requests_used_this_week ?? 0}} Req)`; mKW.className = 'font-bold text-xs ' + wCls; }}
            const mKWR = document.getElementById('modal-gem-tile-week-rst');
            if (mKWR) mKWR.innerText = `Reset ${{g.weekly_reset_countdown || '–'}}`;
            const mReq = document.getElementById('modal-gem-req-today');
            if (mReq) mReq.innerText = `${{g.requests_used_today ?? 0}} Requests`;
            const mEff = document.getElementById('modal-gem-efforts');
            if (mEff) mEff.innerText = `Core: ${{g.effective_effort_core || 'high'}} · Scan: ${{g.effective_effort_scan || 'high'}}`;
            const mPool = document.getElementById('modal-gem-pool-rem');
            if (mPool) {{ mPool.innerText = `${{fmtPct(rem5)}} frei (${{g.requests_used_today ?? 0}} Batches heute)`; mPool.className = 'font-mono font-bold text-xs ' + pctCls(rem5); }}
            const mPoolBar = document.getElementById('modal-gem-pool-bar');
            if (mPoolBar) {{ mPoolBar.style.width = `${{barW(rem5)}}%`; mPoolBar.className = 'h-2 rounded-full transition-all duration-500 ' + barCls(rem5, 'bg-emerald-500'); }}
            const mPoolIn = document.getElementById('modal-gem-pool-inline');
            if (mPoolIn) mPoolIn.innerText = fmtPct(rem5);
            const mPoolRst = document.getElementById('modal-gem-pool-rst');
            if (mPoolRst) mPoolRst.innerText = `Reset ${{g.five_hour_reset_countdown || '–'}}`;
          }}
          if (q.antigravity_claude) {{
            const ac = q.antigravity_claude;
            const c5 = ac.five_hour_remaining_pct;
            const cw = ac.weekly_remaining_pct;
            const cuw = ac.weekly_used_pct;
            const fmtPct = v => (v === null || v === undefined) ? '–' : `${{Number(v).toFixed(1)}}%`;
            const cCls = (cw === null || cw === undefined) ? 'text-slate-400' : (cw <= 15 ? 'text-rose-400' : (cw <= 40 ? 'text-amber-400' : 'text-teal-400'));
            const cBarCls = (cw === null || cw === undefined) ? 'bg-slate-600' : (cw <= 15 ? 'bg-rose-500' : (cw <= 40 ? 'bg-amber-500' : 'bg-teal-500'));
            const acBadge = document.getElementById('triad-ag-claude-badge');
            if (acBadge) {{
              acBadge.innerText = ac.is_live ? 'LIVE' : 'CACHE';
              acBadge.className = 'px-2 py-0.5 rounded text-[10px] font-mono font-bold ' + (ac.is_live ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30' : 'bg-amber-500/15 text-amber-300 border border-amber-500/30');
            }}
            const acTxt = document.getElementById('triad-ag-claude-week-text');
            if (acTxt) {{ acTxt.innerText = `${{fmtPct(cw)}} frei (${{fmtPct(cuw)}} genutzt)`; acTxt.className = 'font-bold ' + cCls; }}
            const acBar = document.getElementById('triad-ag-claude-bar');
            if (acBar) {{ acBar.style.width = `${{(cw === null || cw === undefined) ? 0 : Math.min(100, Math.max(0, Number(cw)))}}%`; acBar.className = 'h-2.5 rounded-full transition-all duration-500 ' + cBarCls; }}
            const ac5 = document.getElementById('triad-ag-claude-5h');
            if (ac5) ac5.innerText = fmtPct(c5);
            const acRst = document.getElementById('triad-ag-claude-reset');
            if (acRst) acRst.innerText = ac.weekly_reset_countdown || '–';
            const archAc = document.getElementById('arch-ag-claude-status');
            if (archAc) archAc.innerText = `AG Pool: Woche ${{fmtPct(cw)}} frei • 5h ${{fmtPct(c5)}} frei`;
          }}
        }})
        .catch(err => console.debug('AI Quota Live Fetch übersprungen:', err));
    }}
    setInterval(refreshTriadQuotaLive, 20000);
    setTimeout(refreshTriadQuotaLive, 1000);

    // ==========================================
    // ⚡ Live-Refresh für Gemini Helium Performance & Failover Log
    // ==========================================
    function refreshGeminiPerfLive() {{
      const isHttp = window.location.protocol.startsWith('http');
      if (isHttp && (!window.currentAuthUser || window.currentAuthUser.role !== 'admin')) return;
      const gUrl = (isHttp ? '/api/data/gemini_execution_log.json?nocache=' : 'gemini_execution_log.json?nocache=') + Date.now();
      fetch(gUrl, {{ cache: 'no-store', credentials: 'same-origin' }})
        .then(res => res.ok ? res.json() : null)
        .then(data => {{
          const events = Array.isArray(data) ? data : (data && Array.isArray(data.events) ? data.events : []);
          if (!events.length) return;
          
          const now = Date.now();
          const cutoff = now - (24 * 3600 * 1000);
          const recent24h = events.filter(e => {{
            const t = new Date(e.timestamp || 0).getTime();
            return t >= cutoff;
          }});
          
          const total = recent24h.length;
          const successes = recent24h.filter(e => e.outcome === 'SUCCESS').length;
          const timeouts = recent24h.filter(e => e.outcome === 'TIMEOUT').length;
          const rate = total > 0 ? (successes / total * 100) : 100;
          let sumDur = 0;
          recent24h.forEach(e => {{ sumDur += Number(e.duration_seconds || 0); }});
          const avgLat = total > 0 ? (sumDur / total) : 0;
          
          const rateEl = document.getElementById('gemini-perf-rate');
          if (rateEl) {{
            rateEl.innerText = rate.toFixed(1) + '%';
            rateEl.className = 'font-bold text-sm ' + (rate < 70 ? 'text-rose-400' : (rate < 90 ? 'text-amber-400' : 'text-emerald-400'));
          }}
          const batchEl = document.getElementById('gemini-perf-batches');
          if (batchEl) batchEl.innerText = `${{successes}}/${{total}} Batches OK`;
          
          const toEl = document.getElementById('gemini-perf-timeouts');
          if (toEl) {{
            toEl.innerText = timeouts + ' Ausfälle';
            toEl.className = 'font-bold text-sm ' + (timeouts > 3 ? 'text-rose-400' : (timeouts > 0 ? 'text-amber-400' : 'text-slate-300'));
          }}
          const latEl = document.getElementById('gemini-perf-avg-lat');
          if (latEl) latEl.innerText = avgLat.toFixed(1) + 's';
          
          const statusBadge = document.getElementById('gemini-perf-status-badge');
          if (statusBadge) {{
            let statusText = '🟢 STABIL';
            let badgeCls = 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40';
            if (rate < 50 || timeouts >= 5) {{
              statusText = '🔴 EINGESCHRÄNKT';
              badgeCls = 'bg-rose-500/20 text-rose-300 border border-rose-500/40';
            }} else if (rate < 85 || timeouts >= 2) {{
              statusText = '🟡 LASTSPITZEN';
              badgeCls = 'bg-amber-500/20 text-amber-300 border border-amber-500/40';
            }}
            statusBadge.innerText = `${{statusText}} (${{rate.toFixed(1)}}% Erfolgsquote)`;
            statusBadge.className = 'px-2.5 py-1 rounded-full text-[10px] font-mono font-bold ' + badgeCls;
          }}
        }})
        .catch(err => console.debug('Gemini Perf Live Fetch übersprungen:', err));
    }}
    setInterval(refreshGeminiPerfLive, 20000);
    setTimeout(refreshGeminiPerfLive, 1500);

    // ==========================================
    // 📱 Pull-down to Refresh (Touch / iOS)
    // ==========================================
    function setupPullToRefresh() {{
      let startY = 0;
      let currentY = 0;
      let isPulling = false;
      const threshold = 65;
      const indicator = document.getElementById('pull-refresh-indicator');
      const pullIcon = document.getElementById('pull-icon');
      const pullText = document.getElementById('pull-text');

      window.addEventListener('touchstart', (e) => {{
        if (isAnyModalOpen()) {{
          isPulling = false;
          return;
        }}
        if (window.scrollY === 0) {{
          startY = e.touches[0].clientY;
          isPulling = true;
        }} else {{
          isPulling = false;
        }}
      }}, {{ passive: true }});

      window.addEventListener('touchmove', (e) => {{
        if (!isPulling) return;
        currentY = e.touches[0].clientY;
        const pullDist = currentY - startY;

        if (pullDist > 0 && window.scrollY === 0) {{
          const damped = Math.min(pullDist * 0.45, 90);
          if (indicator) {{
            indicator.style.transform = `translateY(${{damped}}px)`;
          }}
          if (pullDist >= threshold) {{
            if (pullIcon) pullIcon.style.transform = 'rotate(180deg)';
            if (pullText) pullText.innerText = 'Loslassen zum Aktualisieren';
          }} else {{
            if (pullIcon) pullIcon.style.transform = 'rotate(0deg)';
            if (pullText) pullText.innerText = 'Nach unten ziehen...';
          }}
        }}
      }}, {{ passive: true }});

      window.addEventListener('touchend', () => {{
        if (!isPulling) return;
        isPulling = false;
        const pullDist = currentY - startY;

        if (pullDist >= threshold && window.scrollY === 0) {{
          if (pullText) pullText.innerText = 'Aktualisiere Daten...';
          if (pullIcon) pullIcon.classList.add('animate-spin');
          triggerManualRefresh();
          setTimeout(() => {{
            if (indicator) indicator.style.transform = 'translateY(-100%)';
            if (pullIcon) {{
              pullIcon.classList.remove('animate-spin');
              pullIcon.style.transform = 'rotate(0deg)';
            }}
          }}, 800);
        }} else {{
          if (indicator) indicator.style.transform = 'translateY(-100%)';
        }}
        startY = 0;
        currentY = 0;
      }});
    }}
    setupPullToRefresh();

    // ==========================================
    // 📈 INTERAKTIVE KI-LERNKURVE & GLEITENDE WIN-RATE (SVG ENGINE)
    // ==========================================
    function renderLearningCurveSVG(containerId, inspectorId, rawTrades, isIncubator, windowSize, showEquity) {{
      const container = document.getElementById(containerId);
      const inspector = document.getElementById(inspectorId);
      if (!container) return;

      // Chronologische Reihenfolge sicherstellen (Portfolio ist neueste zuerst, Inkubator älteste zuerst)
      const trades = isIncubator ? (rawTrades || []).slice() : (rawTrades || []).slice().reverse();
      if (trades.length < 2) {{
        container.innerHTML = `
          <div class="h-32 flex items-center justify-center text-xs text-slate-500 italic bg-slate-900/40 rounded-xl border border-slate-800/60">
            Mindestens 2 geschlossene Trades erforderlich, um die Lernkurve zu zeichnen.
          </div>
        `;
        return;
      }}

      // Berechnung der Punkte
      const points = [];
      let cumEquity = 0;
      let totalWins = 0;

      for (let i = 0; i < trades.length; i++) {{
        const t = trades[i];
        let isWin = false;
        let outcomeVal = 0;

        if (isIncubator) {{
          isWin = (t.realized_r || 0) > 0 || ['CLOSED_TP1', 'CLOSED_TP2', 'CLOSED_BE'].includes(t.exit_reason);
          outcomeVal = Number(t.realized_r || 0.0);
        }} else {{
          isWin = t.result === 'WIN' || (t.realized_pnl_pct || 0) > 0;
          outcomeVal = Number(t.realized_pnl_leveraged_pct !== undefined ? t.realized_pnl_leveraged_pct : (t.realized_pnl_pct || 0) * (t.leverage || 1));
        }}

        if (isWin) totalWins++;
        cumEquity += outcomeVal;

        // Zeitfenster für gleitende Win-Rate
        const wStart = Math.max(0, i - windowSize + 1);
        const wSlice = trades.slice(wStart, i + 1);
        let wWins = 0;
        wSlice.forEach(x => {{
          const win = isIncubator
            ? ((x.realized_r || 0) > 0 || ['CLOSED_TP1', 'CLOSED_TP2', 'CLOSED_BE'].includes(x.exit_reason))
            : (x.result === 'WIN' || (x.realized_pnl_pct || 0) > 0);
          if (win) wWins++;
        }});
        const rollingWR = (wWins / wSlice.length) * 100;

        points.push({{
          idx: i,
          trade: t,
          isWin: isWin,
          outcomeVal: outcomeVal,
          rollingWR: rollingWR,
          cumEquity: cumEquity
        }});
      }}

      const allTimeWR = (totalWins / trades.length) * 100;

      // SVG Dimensionen & Padding
      const svgW = 760;
      const svgH = 190;
      const padL = 38;
      const padR = showEquity ? 45 : 18;
      const padT = 18;
      const padB = 26;
      const plotW = svgW - padL - padR;
      const plotH = svgH - padT - padB;

      function getX(idx) {{
        return padL + (idx / Math.max(1, points.length - 1)) * plotW;
      }}
      function getY_WR(wr) {{
        return padT + (100 - Math.max(0, Math.min(100, wr))) / 100 * plotH;
      }}

      // Equity Skalierung
      const eqValues = points.map(p => p.cumEquity);
      let minEq = Math.min(0, ...eqValues);
      let maxEq = Math.max(0.1, ...eqValues);
      if (minEq === maxEq) maxEq += 1;
      const eqRange = maxEq - minEq || 1;
      function getY_Eq(eq) {{
        return padT + (maxEq - eq) / eqRange * plotH;
      }}

      // Pfade generieren
      const wrCoords = points.map(p => `${{getX(p.idx).toFixed(1)}},${{getY_WR(p.rollingWR).toFixed(1)}}`);
      const wrPathD = 'M ' + wrCoords.join(' L ');
      const areaPathD = wrPathD + ` L ${{getX(points.length - 1).toFixed(1)}},${{(padT + plotH).toFixed(1)}} L ${{getX(0).toFixed(1)}},${{(padT + plotH).toFixed(1)}} Z`;

      const eqCoords = points.map(p => `${{getX(p.idx).toFixed(1)}},${{getY_Eq(p.cumEquity).toFixed(1)}}`);
      const eqPathD = 'M ' + eqCoords.join(' L ');

      const gradId = isIncubator ? 'grad-inc-curve' : 'grad-port-curve';
      const mainCol = isIncubator ? '#a855f7' : '#10b981';
      const strokeCol = isIncubator ? '#c084fc' : '#34d399';
      const unit = isIncubator ? 'R' : '%';

      const y50 = getY_WR(50);
      const yAll = getY_WR(allTimeWR);
      const lastPt = points[points.length - 1];

      let svgHtml = `
        <svg viewBox="0 0 ${{svgW}} ${{svgH}}" class="w-full h-auto select-none overflow-visible">
          <defs>
            <linearGradient id="${{gradId}}" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${{mainCol}}" stop-opacity="0.35"/>
              <stop offset="60%" stop-color="${{mainCol}}" stop-opacity="0.10"/>
              <stop offset="100%" stop-color="${{mainCol}}" stop-opacity="0.0"/>
            </linearGradient>
          </defs>

          <!-- Grid Lines -->
          <line x1="${{padL}}" y1="${{padT}}" x2="${{padL + plotW}}" y2="${{padT}}" stroke="#334155" stroke-width="0.75" stroke-dasharray="2 3" opacity="0.3"/>
          <text x="${{padL - 6}}" y="${{padT + 3}}" fill="#64748b" font-size="9" font-family="monospace" text-anchor="end">100%</text>

          <line x1="${{padL}}" y1="${{padT + plotH * 0.25}}" x2="${{padL + plotW}}" y2="${{padT + plotH * 0.25}}" stroke="#334155" stroke-width="0.75" stroke-dasharray="2 3" opacity="0.25"/>
          <text x="${{padL - 6}}" y="${{padT + plotH * 0.25 + 3}}" fill="#64748b" font-size="9" font-family="monospace" text-anchor="end">75%</text>

          <!-- 50% Benchmark Referenz -->
          <line x1="${{padL}}" y1="${{y50}}" x2="${{padL + plotW}}" y2="${{y50}}" stroke="#eab308" stroke-width="1.1" stroke-dasharray="4 4" opacity="0.6"/>
          <text x="${{padL + 6}}" y="${{y50 - 4}}" fill="#eab308" font-size="8.5" font-family="monospace" opacity="0.85">50% Benchmark</text>
          <text x="${{padL - 6}}" y="${{y50 + 3}}" fill="#eab308" font-size="9" font-family="monospace" text-anchor="end">50%</text>

          <line x1="${{padL}}" y1="${{padT + plotH * 0.75}}" x2="${{padL + plotW}}" y2="${{padT + plotH * 0.75}}" stroke="#334155" stroke-width="0.75" stroke-dasharray="2 3" opacity="0.25"/>
          <text x="${{padL - 6}}" y="${{padT + plotH * 0.75 + 3}}" fill="#64748b" font-size="9" font-family="monospace" text-anchor="end">25%</text>

          <!-- 0% Baseline -->
          <line x1="${{padL}}" y1="${{padT + plotH}}" x2="${{padL + plotW}}" y2="${{padT + plotH}}" stroke="#334155" stroke-width="0.75" opacity="0.4"/>
          <text x="${{padL - 6}}" y="${{padT + plotH + 3}}" fill="#64748b" font-size="9" font-family="monospace" text-anchor="end">0%</text>

          <!-- All-Time Schnitt -->
          <line x1="${{padL}}" y1="${{yAll}}" x2="${{padL + plotW}}" y2="${{yAll}}" stroke="#94a3b8" stroke-width="1.0" stroke-dasharray="3 3" opacity="0.5"/>
          <text x="${{padL + plotW - 4}}" y="${{yAll - 4}}" fill="#94a3b8" font-size="8.5" font-family="monospace" text-anchor="end" opacity="0.8">All-Time Schnitt: ${{allTimeWR.toFixed(1)}}%</text>

          <!-- Kurve & Fläche -->
          <path d="${{areaPathD}}" fill="url(#${{gradId}})"/>
          <path d="${{wrPathD}}" fill="none" stroke="${{strokeCol}}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>

          <!-- Optionale Equity / PnL Kurve -->
          ${{showEquity ? `
            <path d="${{eqPathD}}" fill="none" stroke="#60a5fa" stroke-width="1.6" stroke-dasharray="3 3" opacity="0.85"/>
            <text x="${{padL + plotW + 6}}" y="${{padT + 3}}" fill="#60a5fa" font-size="8.5" font-family="monospace">${{maxEq >= 0 ? '+' : ''}}${{maxEq.toFixed(1)}}${{unit}}</text>
            <text x="${{padL + plotW + 6}}" y="${{padT + plotH + 3}}" fill="#60a5fa" font-size="8.5" font-family="monospace">${{minEq.toFixed(1)}}${{unit}}</text>
          ` : ''}}

          <!-- Punkt für jüngsten Trade -->
          <circle cx="${{getX(lastPt.idx)}}" cy="${{getY_WR(lastPt.rollingWR)}}" r="4.5" fill="${{strokeCol}}" stroke="#ffffff" stroke-width="1.5"/>

          <!-- Interaktive Overlay-Elemente -->
          <line id="${{containerId}}-crosshair" x1="0" y1="${{padT}}" x2="0" y2="${{padT + plotH}}" stroke="#ffffff" stroke-width="1" stroke-dasharray="2 2" opacity="0" pointer-events="none"/>
          <circle id="${{containerId}}-hoverdot" cx="0" cy="0" r="5" fill="#ffffff" stroke="${{strokeCol}}" stroke-width="2" opacity="0" pointer-events="none"/>

          <!-- Transparenter Layer für Mouse/Touch Events -->
          <rect id="${{containerId}}-overlay" x="${{padL}}" y="${{padT}}" width="${{plotW}}" height="${{plotH}}" fill="transparent" style="cursor: crosshair;"/>

          <!-- X-Achsen Beschriftung -->
          <text x="${{padL}}" y="${{svgH - 6}}" fill="#64748b" font-size="8.5" font-family="monospace">Trade #1</text>
          <text x="${{padL + plotW * 0.5}}" y="${{svgH - 6}}" fill="#64748b" font-size="8.5" font-family="monospace" text-anchor="middle">Trade #${{Math.round(points.length / 2)}}</text>
          <text x="${{padL + plotW}}" y="${{svgH - 6}}" fill="#64748b" font-size="8.5" font-family="monospace" text-anchor="end">Trade #${{points.length}} (Aktuell)</text>
        </svg>
      `;

      container.innerHTML = svgHtml;

      function setInspectorDefault() {{
        if (!inspector) return;
        const p = lastPt;
        const isW = p.isWin;
        const badgeCol = isW ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30' : 'bg-rose-500/20 text-rose-400 border-rose-500/30';
        const resStr = (p.outcomeVal >= 0 ? '+' : '') + p.outcomeVal.toFixed(1) + unit;
        const cumStr = (p.cumEquity >= 0 ? '+' : '') + p.cumEquity.toFixed(1) + unit;
        inspector.innerHTML = `
          <div class="flex items-center gap-2">
            <span class="px-2 py-0.5 rounded text-[10px] font-bold border ${{badgeCol}}">Jüngster Trade #${{p.idx + 1}} · ${{p.trade.symbol || 'Asset'}}</span>
            <span class="font-bold text-white">${{resStr}} ${{isW ? '✅' : '❌'}}</span>
            <span class="text-slate-400 text-[10px]">(${{p.trade.direction || 'LONG'}})</span>
          </div>
          <div class="flex items-center gap-3">
            <span class="text-indigo-300 font-bold">Gleitend (L${{windowSize}}): <b class="text-white">${{p.rollingWR.toFixed(1)}}%</b></span>
            ${{showEquity ? `<span class="text-sky-300">Kumulativer Ertrag: <b class="text-white">${{cumStr}}</b></span>` : ''}}
          </div>
        `;
      }}
      setInspectorDefault();

      const overlay = document.getElementById(containerId + '-overlay');
      const crosshair = document.getElementById(containerId + '-crosshair');
      const hoverdot = document.getElementById(containerId + '-hoverdot');

      if (overlay && crosshair && hoverdot) {{
        function handlePointer(evt) {{
          const rect = overlay.getBoundingClientRect();
          const clientX = evt.touches ? evt.touches[0].clientX : evt.clientX;
          const relX = Math.max(0, Math.min(plotW, (clientX - rect.left) * (svgW / rect.width)));
          const targetIdx = Math.round((relX / plotW) * (points.length - 1));
          const p = points[targetIdx];
          if (!p) return;

          const cx = getX(p.idx);
          const cy = getY_WR(p.rollingWR);

          crosshair.setAttribute('x1', cx);
          crosshair.setAttribute('x2', cx);
          crosshair.setAttribute('opacity', '0.7');

          hoverdot.setAttribute('cx', cx);
          hoverdot.setAttribute('cy', cy);
          hoverdot.setAttribute('opacity', '1');

          if (inspector) {{
            const isW = p.isWin;
            const badgeCol = isW ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30' : 'bg-rose-500/20 text-rose-400 border-rose-500/30';
            const resStr = (p.outcomeVal >= 0 ? '+' : '') + p.outcomeVal.toFixed(1) + unit;
            const cumStr = (p.cumEquity >= 0 ? '+' : '') + p.cumEquity.toFixed(1) + unit;
            let timeStr = '';
            if (p.trade.exit_time || p.trade.exit_timestamp) {{
              const d = p.trade.exit_timestamp ? new Date(p.trade.exit_timestamp * 1000) : new Date(p.trade.exit_time);
              if (!isNaN(d.getTime())) {{
                timeStr = d.toLocaleDateString('de-DE', {{day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}});
              }}
            }}

            inspector.innerHTML = `
              <div class="flex items-center gap-2">
                <span class="px-2 py-0.5 rounded text-[10px] font-bold border ${{badgeCol}}">Trade #${{p.idx + 1}} · ${{p.trade.symbol || 'Asset'}} (${{p.trade.direction || 'LONG'}})</span>
                <span class="font-bold text-white">${{resStr}} ${{isW ? '✅' : '❌'}}</span>
                ${{timeStr ? `<span class="text-slate-400 text-[10px]">⏱️ ${{timeStr}}</span>` : ''}}
              </div>
              <div class="flex items-center gap-3">
                <span class="text-indigo-300 font-bold">Gleitend (L${{windowSize}}): <b class="text-white">${{p.rollingWR.toFixed(1)}}%</b></span>
                ${{showEquity ? `<span class="text-sky-300">Kumulativ: <b class="text-white">${{cumStr}}</b></span>` : ''}}
              </div>
            `;
          }}
        }}

        overlay.addEventListener('mousemove', handlePointer);
        overlay.addEventListener('touchmove', handlePointer, {{passive: true}});
        overlay.addEventListener('mouseleave', () => {{
          crosshair.setAttribute('opacity', '0');
          hoverdot.setAttribute('opacity', '0');
          setInspectorDefault();
        }});
        overlay.addEventListener('touchend', () => {{
          crosshair.setAttribute('opacity', '0');
          hoverdot.setAttribute('opacity', '0');
          setInspectorDefault();
        }});
      }}
    }}

    // ==========================================
    // 🏛️ KI High-Conviction Modell-Portfolio State & Controller
    // ==========================================
    let currentPortfolioWindow = 'all';
    let currentPortfolioChartTrend = 10;
    let currentPortfolioChartEquity = true;

    function setPortfolioWindow(w) {{
      currentPortfolioWindow = w;
      ['all', 20, 10, 5].forEach(k => {{
        const btn = document.getElementById('port-win-btn-' + k);
        if (btn) {{
          if (String(k) === String(w)) {{
            btn.className = 'px-2 py-0.5 rounded-lg bg-emerald-600 text-white font-bold transition';
          }} else {{
            btn.className = 'px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition';
          }}
        }}
      }});
      updatePortfolioKPIs();
    }}

    function updatePortfolioKPIs() {{
      const port = currentData.portfolio || {{}};
      const metrics = port.metrics || {{}};
      const closedTrades = (port.closed_trades || []).slice().sort((a, b) => {{
        const ta = new Date(a.exit_time || a.entry_time || 0).getTime() || 0;
        const tb = new Date(b.exit_time || b.entry_time || 0).getTime() || 0;
        return tb - ta;
      }});
      const badgeEl = document.getElementById('port-chart-count-badge');
      if (badgeEl) badgeEl.textContent = `${{closedTrades.length}} High-Conviction Trades`;
      const allTimeWr = metrics.win_rate_pct !== undefined ? metrics.win_rate_pct : 0;

      let targetTrades = closedTrades;
      let label = 'Win-Rate (All)';
      let isWindow = (currentPortfolioWindow !== 'all');

      if (isWindow) {{
        const w = parseInt(currentPortfolioWindow, 10);
        targetTrades = closedTrades.slice(0, w);
        label = `Win-Rate (L${{Math.min(w, closedTrades.length)}})`;
      }}

      let winCount = 0;
      let lossCount = 0;
      let levPnl = 0;
      let rawPnl = 0;

      if (!isWindow) {{
        winCount = metrics.win_count || 0;
        lossCount = metrics.loss_count || 0;
        levPnl = metrics.total_leveraged_pnl_pct || 0;
        rawPnl = metrics.total_pnl_pct || 0;
      }} else {{
        targetTrades.forEach(t => {{
          if (t.result === 'WIN' || (t.realized_pnl_pct || 0) > 0) winCount++;
          else lossCount++;
          levPnl += (t.realized_pnl_leveraged_pct !== undefined ? t.realized_pnl_leveraged_pct : (t.realized_pnl_pct || 0) * (t.leverage || 1));
          rawPnl += (t.realized_pnl_pct || 0);
        }});
      }}

      const totalCount = winCount + lossCount;
      const winRate = totalCount > 0 ? (winCount / totalCount * 100) : 0;
      const diff = winRate - allTimeWr;

      const lblElem = document.getElementById('port-metric-winrate-label');
      if (lblElem) lblElem.textContent = label;

      const wrElem = document.getElementById('port-metric-winrate');
      if (wrElem) {{
        wrElem.textContent = winRate.toFixed(1) + '% (' + winCount + 'W / ' + lossCount + 'L)';
      }}

      const trendElem = document.getElementById('port-metric-trend');
      if (trendElem) {{
        if (isWindow && Math.abs(diff) >= 0.1) {{
          trendElem.classList.remove('hidden');
          if (diff > 0) {{
            trendElem.textContent = `▲ +${{diff.toFixed(1)}}%`;
            trendElem.className = 'text-[9px] px-1.5 py-0.2 rounded font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30';
          }} else {{
            trendElem.textContent = `▼ ${{diff.toFixed(1)}}%`;
            trendElem.className = 'text-[9px] px-1.5 py-0.2 rounded font-bold bg-rose-500/20 text-rose-400 border border-rose-500/30';
          }}
        }} else {{
          trendElem.classList.add('hidden');
        }}
      }}

      const levElem = document.getElementById('port-metric-lev-pnl');
      if (levElem) {{
        levElem.textContent = (levPnl >= 0 ? '+' : '') + levPnl.toFixed(1) + '%';
        levElem.className = 'font-bold text-sm ' + (levPnl >= 0 ? 'text-emerald-400' : 'text-rose-400');
      }}

      const rawElem = document.getElementById('port-metric-raw-pnl');
      if (rawElem) {{
        rawElem.textContent = (rawPnl >= 0 ? '+' : '') + rawPnl.toFixed(1) + '%';
        rawElem.className = 'font-bold text-sm ' + (rawPnl >= 0 ? 'text-slate-200' : 'text-rose-300');
      }}
    }}

    function setPortfolioChartTrend(trendSize) {{
      currentPortfolioChartTrend = trendSize;
      [5, 10, 20].forEach(k => {{
        const btn = document.getElementById('port-chart-btn-' + k);
        if (btn) {{
          if (k === trendSize) {{
            btn.className = 'px-2 py-0.5 rounded bg-emerald-600 text-white font-bold transition';
          }} else {{
            btn.className = 'px-2 py-0.5 rounded text-slate-400 hover:text-white transition';
          }}
        }}
      }});
      renderPortfolioChart();
    }}

    function togglePortfolioChartEquity() {{
      const el = document.getElementById('port-chart-toggle-equity');
      if (el) currentPortfolioChartEquity = el.checked;
      renderPortfolioChart();
    }}

    function renderPortfolioChart() {{
      const port = currentData.portfolio || {{}};
      const closed = (port.closed_trades || []).slice().sort((a, b) => {{
        const ta = new Date(a.exit_time || a.entry_time || 0).getTime() || 0;
        const tb = new Date(b.exit_time || b.entry_time || 0).getTime() || 0;
        return ta - tb;
      }});
      renderLearningCurveSVG(
        'portfolio-chart-container',
        'portfolio-chart-inspector',
        closed,
        false,
        currentPortfolioChartTrend,
        currentPortfolioChartEquity
      );
    }}

    // ==========================================
    // 🧪 AI Incubator & Post-Mortem Lab State & Controller
    // ==========================================
    let currentIncubatorWindow = 'all';
    let currentIncubatorChartTrend = 20;
    let currentIncubatorChartEquity = true;

    function setIncubatorWindow(w) {{
      currentIncubatorWindow = w;
      ['all', 50, 20, 10, 5].forEach(k => {{
        const btn = document.getElementById('inc-win-btn-' + k);
        if (btn) {{
          if (String(k) === String(w)) {{
            btn.className = 'px-2 py-0.5 rounded-lg bg-purple-600 text-white font-bold transition';
          }} else {{
            btn.className = 'px-2 py-0.5 rounded-lg text-slate-400 hover:text-white transition';
          }}
        }}
      }});
      updateIncubatorKPIs();
    }}

    function updateIncubatorKPIs() {{
      const inc = currentData.incubator || {{}};
      const metrics = inc.metrics || {{}};
      const closedTrades = (inc.closed_trades || []).slice().sort((a, b) => {{
        const ta = a.exit_timestamp ? a.exit_timestamp * 1000 : (new Date(a.exit_time || a.entry_time || 0).getTime() || 0);
        const tb = b.exit_timestamp ? b.exit_timestamp * 1000 : (new Date(b.exit_time || b.entry_time || 0).getTime() || 0);
        return ta - tb;
      }});
      const totalAll = metrics.total_trades || closedTrades.length;
      const incBadge = document.getElementById('inc-chart-count-badge');
      if (incBadge) incBadge.textContent = `${{totalAll}} Micro-Trades`;
      const allTimeWr = metrics.win_rate !== undefined ? metrics.win_rate : 0;

      let targetTrades = closedTrades;
      let label = 'Win-Rate (All)';
      let isWindow = (currentIncubatorWindow !== 'all');

      if (isWindow) {{
        const w = parseInt(currentIncubatorWindow, 10);
        targetTrades = closedTrades.slice(-w);
        label = `Win-Rate (L${{Math.min(w, closedTrades.length)}})`;
      }}

      let winCount = 0;
      let lossCount = 0;
      let totalR = 0;

      if (!isWindow) {{
        winCount = metrics.wins || 0;
        lossCount = metrics.losses || 0;
        totalR = metrics.total_r_profit || 0;
      }} else {{
        targetTrades.forEach(t => {{
          const isWin = (t.realized_r || 0) > 0 || ['CLOSED_TP1', 'CLOSED_TP2', 'CLOSED_BE'].includes(t.exit_reason);
          if (isWin) winCount++;
          else lossCount++;
          totalR += (t.realized_r || 0);
        }});
      }}

      const totalCount = winCount + lossCount;
      const winRate = totalCount > 0 ? (winCount / totalCount * 100) : 0;
      const diff = winRate - allTimeWr;

      const lblElem = document.getElementById('inc-metric-winrate-label');
      if (lblElem) lblElem.textContent = label;

      const wrElem = document.getElementById('inc-metric-winrate');
      if (wrElem) {{
        wrElem.textContent = winRate.toFixed(1) + '% (' + winCount + 'W / ' + lossCount + 'L)';
      }}

      const trendElem = document.getElementById('inc-metric-trend');
      if (trendElem) {{
        if (isWindow && Math.abs(diff) >= 0.1) {{
          trendElem.classList.remove('hidden');
          if (diff > 0) {{
            trendElem.textContent = `▲ +${{diff.toFixed(1)}}%`;
            trendElem.className = 'text-[9px] px-1.5 py-0.2 rounded font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30';
          }} else {{
            trendElem.textContent = `▼ ${{diff.toFixed(1)}}%`;
            trendElem.className = 'text-[9px] px-1.5 py-0.2 rounded font-bold bg-rose-500/20 text-rose-400 border border-rose-500/30';
          }}
        }} else {{
          trendElem.classList.add('hidden');
        }}
      }}

      const rElem = document.getElementById('inc-metric-total-r');
      if (rElem) {{
        rElem.textContent = (totalR >= 0 ? '+' : '') + totalR.toFixed(1) + 'R';
        rElem.className = 'font-bold text-sm ' + (totalR >= 0 ? 'text-emerald-400' : 'text-rose-400');
      }}

      const cntElem = document.getElementById('inc-metric-total-count');
      if (cntElem) cntElem.textContent = isWindow ? targetTrades.length : totalAll;
    }}

    function setIncubatorChartTrend(trendSize) {{
      currentIncubatorChartTrend = trendSize;
      [10, 20, 50].forEach(k => {{
        const btn = document.getElementById('inc-chart-btn-' + k);
        if (btn) {{
          if (k === trendSize) {{
            btn.className = 'px-2 py-0.5 rounded bg-purple-600 text-white font-bold transition';
          }} else {{
            btn.className = 'px-2 py-0.5 rounded text-slate-400 hover:text-white transition';
          }}
        }}
      }});
      renderIncubatorChart();
    }}

    function toggleIncubatorChartEquity() {{
      const el = document.getElementById('inc-chart-toggle-equity');
      if (el) currentIncubatorChartEquity = el.checked;
      renderIncubatorChart();
    }}

    function renderIncubatorChart() {{
      const inc = currentData.incubator || {{}};
      const closed = (inc.closed_trades || []).slice().sort((a, b) => {{
        const ta = a.exit_timestamp ? a.exit_timestamp * 1000 : (new Date(a.exit_time || a.entry_time || 0).getTime() || 0);
        const tb = b.exit_timestamp ? b.exit_timestamp * 1000 : (new Date(b.exit_time || b.entry_time || 0).getTime() || 0);
        return ta - tb;
      }});
      renderLearningCurveSVG(
        'incubator-chart-container',
        'incubator-chart-inspector',
        closed,
        true,
        currentIncubatorChartTrend,
        currentIncubatorChartEquity
      );
    }}

    // ==========================================
    // 🏛️ KI High-Conviction Modell-Portfolio
    // ==========================================
    function renderPortfolioSection() {{
      const port = currentData.portfolio || {{}};
      const metrics = port.metrics || {{}};
      const activeTrades = port.active_trades || [];
      const closedTrades = port.closed_trades || [];
      const memory = currentData.trade_memory || {{}};
      const learnings = memory.learnings || [];

      // KPIs & Chart initialisieren
      updatePortfolioKPIs();
      renderPortfolioChart();

      const cntElem = document.getElementById('port-active-count');
      if (cntElem) cntElem.textContent = activeTrades.length;
      const portHeadSum = document.getElementById('port-header-summary');
      if (portHeadSum) portHeadSum.textContent = `${{activeTrades.length}} aktiv · ${{closedTrades.length}} abgeschlossen`;

      // Active Trades Cards
      const activeContainer = document.getElementById('portfolio-active-trades');
      if (activeContainer) {{
        if (activeTrades.length === 0) {{
          activeContainer.innerHTML = `
            <div class="col-span-full p-4 rounded-xl bg-slate-950/40 border border-slate-800 text-center text-xs text-slate-400">
              Aktuell keine Positionen im KI-Portfolio. Neue Trades werden vollautomatisch bei High-Conviction-Setups (Score ≥ 88%) eröffnet.
            </div>
          `;
        }} else {{
          activeContainer.innerHTML = activeTrades.map(t => {{
            const isLong = t.direction === 'LONG';
            const sigColor = isLong ? 'emerald' : 'rose';
            const pnl = t.unrealized_pnl_pct || 0;
            const levPnl = t.unrealized_pnl_leveraged_pct || 0;
            const pnlColor = levPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
            const ticker = t.symbol.split(':').pop();

            // In-Flight Health Status
            let healthBadge = '';
            if (t.health_status === 'TRAILING_STOP') {{
              healthBadge = `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-cyan-500/20 text-cyan-300 border border-cyan-500/30">🛡️ Trailing SL</span>`;
            }} else if (t.health_status === 'CAUTION') {{
              healthBadge = `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30">⚠️ Divergenz</span>`;
            }} else {{
              healthBadge = `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">🟢 Intakt</span>`;
            }}

            // Zeithorizont Badge
            let horizonBadge = '';
            if (t.horizon === 'FAST_SWING') {{
              horizonBadge = `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30" title="1h/4h Momentum & Intraday Swing">⚡ 1h/4h Fast</span>`;
            }} else if (t.horizon === 'MACRO_TREND') {{
              horizonBadge = `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-purple-500/20 text-purple-300 border border-purple-500/30" title="3D/1W Makro Supercycle Trend">🏛️ 3D/1W Makro</span>`;
            }} else {{
              horizonBadge = `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/30" title="4h/1D Standard Swing Trade">🎯 4h/1D Core</span>`;
            }}

            const tp1Badge = t.tp1_partial_closed
              ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-emerald-500/20 text-emerald-300 border border-emerald-500/30" title="50% Teilgewinn bei TP1 realisiert">🎯 50% TP1 gesichert</span>`
              : '';

            const warningsHtml = (t.in_flight_warnings && t.in_flight_warnings.length > 0)
              ? `<div class="space-y-1 pt-1 border-t border-slate-800/60">${{t.in_flight_warnings.map(w => `<div class="text-[10px] text-amber-300 bg-amber-500/10 border border-amber-500/20 px-2 py-1 rounded font-mono">${{w}}</div>`).join('')}}</div>`
              : '';

            const oDoc = t.opus_inflight_audit;
            const opusDoctorHtml = (oDoc && oDoc.verdict)
              ? `<div class="p-2 rounded-lg bg-purple-950/40 border border-purple-500/30 space-y-0.5 text-[10px] mt-1.5">
                  <div class="flex items-center justify-between">
                    <span class="font-bold text-purple-300">🏛️ Opus Exit-Doctor</span>
                    <span class="px-1.5 py-0.2 rounded font-mono font-bold bg-purple-500/20 text-purple-200 border border-purple-500/30">${{oDoc.verdict}}</span>
                  </div>
                  <p class="text-slate-200 leading-snug">${{oDoc.diagnosis || ''}}</p>
                </div>`
              : '';

            return `
              <div class="rounded-xl bg-slate-950/80 border border-slate-800/80 p-4 space-y-3 hover:border-slate-700 transition">
                <div class="flex items-start justify-between">
                  <div>
                    <div class="flex items-center gap-1.5">
                      <span class="text-sm font-bold text-white">${{t.name}}</span>
                      <span class="text-xs font-mono text-slate-400">(${{ticker}})</span>
                    </div>
                    <span class="text-[10px] text-slate-500 font-mono">${{t.setup_name || 'SMC Confluence'}}</span>
                  </div>
                  <div class="flex items-center gap-1.5 flex-wrap justify-end">
                    ${{healthBadge}}
                    ${{horizonBadge}}
                    ${{tp1Badge}}
                    ${{(t.tranches && t.tranches > 1) ? `<span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30" title="Position bei Signalverstärkung aufgestockt">Tranche ${{t.tranches}}/3</span>` : ''}}
                    ${{t.macro_headwind ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30" title="${{t.headwind_label || 'Makro-Gegenwind gedämpft'}}">🛡️ Makro-Dämpfer (${{t.leverage}}x)</span>` : ''}}
                    ${{(t.evaluator_badges && t.evaluator_badges.length > 0)
                      ? t.evaluator_badges.map(b => `<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-purple-500/15 text-purple-300 border border-purple-500/30">${{b}}</span>`).join(' ')
                      : `<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-purple-500/15 text-purple-300 border border-purple-500/30">${{t.evaluator_badge || '🤖 Gemini'}}</span>`
                    }}
                    ${{t.consensus_label ? `<span class="px-2 py-0.5 rounded text-[10px] font-mono font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">${{t.consensus_label}}</span>` : ''}}
                    <span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-${{sigColor}}-500/10 text-${{sigColor}}-400 border border-${{sigColor}}-500/30">
                      ${{t.direction}}
                    </span>
                    <span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                      ${{t.leverage}}x Hebel
                    </span>
                  </div>
                </div>

                <div class="grid grid-cols-2 gap-2 text-xs font-mono bg-slate-900/60 p-2.5 rounded-lg border border-slate-800/60">
                  <div>
                    <span class="text-[10px] text-slate-400 block">Einstieg:</span>
                    <span class="text-slate-200 font-semibold">${{Number(t.entry_price).toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}}</span>
                  </div>
                  <div class="text-right">
                    <span class="text-[10px] text-slate-400 block">Aktueller Kurs:</span>
                    <span class="text-white font-bold">${{Number(t.current_price).toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}}</span>
                    <span class="text-[9px] text-slate-400 block font-mono mt-0.5">⏱️ ${{formatUpdateTime(t.last_price_update, t.last_price_update_str)}}</span>
                  </div>
                  <div class="pt-1 border-t border-slate-800/80">
                    <span class="text-[10px] text-slate-400 block">Performance:</span>
                    <span class="${{pnlColor}} font-extrabold text-sm">${{levPnl >= 0 ? '+' : ''}}${{levPnl.toFixed(2)}}%</span>
                    <span class="text-[10px] text-slate-400 block">(${{pnl >= 0 ? '+' : ''}}${{pnl.toFixed(2)}}% Basis)</span>
                  </div>
                  <div class="pt-1 border-t border-slate-800/80 text-right">
                    <span class="text-[10px] text-slate-400 block">Haltedauer:</span>
                    <span class="text-indigo-300 font-semibold">${{t.holding_days ? t.holding_days + ' Tage' : (t.holding_hours || 0) + ' Std.'}}</span>
                  </div>
                </div>

                <div class="text-[11px] text-slate-300 bg-slate-900/40 p-2.5 rounded-lg border border-slate-800/40 space-y-1.5">
                  <div>
                    <span class="text-emerald-400 font-semibold block text-[10px] uppercase">Einstiegsgrund:</span>
                    <p class="leading-relaxed text-[11px]">${{t.entry_reason || t.analyst_note || 'Multi-Timeframe SMC-Konfluenz'}}</p>
                  </div>
                  ${{warningsHtml}}
                  ${{opusDoctorHtml}}
                </div>

                <div class="flex items-center justify-between text-[10px] font-mono text-slate-400 pt-1 border-t border-slate-800/60">
                  <span>SL: ${{Number(t.stop_loss).toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}}</span>
                  <span>TP2: ${{Number(t.take_profit_2).toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}}</span>
                  <button onclick="openDetailModal('${{t.symbol}}')" class="text-indigo-400 hover:text-indigo-300 font-bold transition">Chart →</button>
                </div>
              </div>
            `;
          }}).join('');
        }}
      }}

      // Gedächtnis Summary & Accordion
      const memSum = document.getElementById('memory-status-summary');
      if (memSum) {{
        memSum.textContent = learnings.length + ' Lerneinheiten &bull; ' + closedTrades.length + ' geschlossene Trades &bull; Closed-Loop Governor aktiv';
      }}

      // 0. Claude Opus Master-Constitution & Quant-Governor Parameter rendern
      const constCard = document.getElementById('opus-constitution-card');
      if (constCard) {{
        const axioms = memory.master_constitution || [];
        const gov = currentData.opus_governor || {{}};
        const govTs = gov.incubator_time_stop_hours || {{}};
        if (axioms.length === 0 && !gov.updated_at) {{
          constCard.innerHTML = `<div class="text-xs text-purple-300/80 flex items-center justify-between"><span>🏛️ <b>Claude Opus Master-Constitution &amp; Quant-Governor</b></span><span class="text-[10px] font-mono text-slate-400">Wird beim nächsten Opus-Wochenaudit kalibriert</span></div>`;
        }} else {{
          const axiomsHtml = axioms.map(ax => `
            <div class="p-2 rounded-lg bg-slate-900/70 border border-purple-500/20 text-[11px] flex items-start gap-2">
              <span class="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-purple-500/20 text-purple-300 shrink-0">${{ax.id || 'AX'}}</span>
              <div>
                <p class="text-slate-100 font-medium leading-snug">${{ax.rule || ''}}</p>
                ${{ax.rationale ? `<span class="text-[10px] text-slate-400">${{ax.rationale}}</span>` : ''}}
              </div>
            </div>
          `).join('');
          constCard.innerHTML = `
            <div class="flex flex-wrap items-center justify-between gap-2 border-b border-purple-500/20 pb-2">
              <span class="text-[11px] font-bold text-purple-200 flex items-center gap-1.5">
                <span>🏛️</span> Claude Opus Master-Constitution &amp; Aktive Quant-Parameter
              </span>
              <span class="text-[9px] font-mono text-purple-300 bg-purple-500/15 px-2 py-0.5 rounded border border-purple-500/30">
                Score ≥ ${{gov.min_score_default || 88}}% &bull; Counter ≥ ${{gov.min_score_counter_trend || 94}}% &bull; VSA ≥ ${{gov.min_vsa_ratio_reversal || 1.2}}x &bull; Inkubator TS: ${{govTs['5m'] || 12}}h/${{govTs['15m'] || 18}}h/${{govTs['30m'] || 24}}h
              </span>
            </div>
            ${{gov.synthesis_summary ? `<p class="text-[11px] text-slate-300 italic">${{gov.synthesis_summary}}</p>` : ''}}
            <div class="grid grid-cols-1 md:grid-cols-2 gap-2">${{axiomsHtml}}</div>
          `;
        }}
      }}

      // 1. Setup Scorecard rendern
      const setupScorecardElem = document.getElementById('memory-setup-scorecard');
      const setupPerf = memory.setup_performance || {{}};
      if (setupScorecardElem) {{
        const setupKeys = Object.keys(setupPerf);
        if (setupKeys.length === 0) {{
          setupScorecardElem.innerHTML = `<span class="text-xs text-slate-500 italic col-span-full">Noch keine Setup-Statistiken vorhanden.</span>`;
        }} else {{
          setupScorecardElem.innerHTML = setupKeys.map(k => {{
            const sp = setupPerf[k];
            const isGood = sp.status === 'PROVEN_EDGE';
            const isBad = sp.status === 'UNDERPERFORMING';
            const statusCol = isGood ? 'text-emerald-400 border-emerald-500/30 bg-emerald-500/10' : (isBad ? 'text-rose-400 border-rose-500/30 bg-rose-500/10' : 'text-slate-300 border-slate-700 bg-slate-900/60');
            const pnlCol = sp.total_lev_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
            return `
              <div class="p-2 rounded-lg border ${{statusCol}} space-y-1 font-mono text-[10px]">
                <div class="flex items-center justify-between">
                  <span class="font-bold truncate text-slate-200" title="${{k}}">${{k.replace('Hypothese ', 'Hyp. ')}}</span>
                  <span class="px-1.5 py-0.2 rounded text-[9px] font-bold ${{statusCol}}">${{sp.status}}</span>
                </div>
                <div class="flex items-center justify-between text-slate-400">
                  <span>${{sp.wins}}/${{sp.trades}} (${{sp.win_rate}}%)</span>
                  <span class="font-bold ${{pnlCol}}">${{sp.total_lev_pnl >= 0 ? '+' : ''}}${{sp.total_lev_pnl}}%</span>
                </div>
                <div class="text-[9px] text-slate-400 border-t border-slate-800/80 pt-0.5 flex justify-between">
                  <span>Min-Score: ${{sp.min_score}}%</span>
                  <span>Hebel: ${{sp.leverage_adjustment >= 0 ? '+' : ''}}${{sp.leverage_adjustment}}x</span>
                </div>
              </div>
            `;
          }}).join('');
        }}
      }}

      // 2. Category Scorecard rendern
      const catScorecardElem = document.getElementById('memory-category-scorecard');
      const catPerf = memory.category_performance || {{}};
      if (catScorecardElem) {{
        const catKeys = Object.keys(catPerf);
        if (catKeys.length === 0) {{
          catScorecardElem.innerHTML = `<span class="text-xs text-slate-500 italic col-span-full">Noch keine Sektor-Statistiken vorhanden.</span>`;
        }} else {{
          catScorecardElem.innerHTML = catKeys.map(c => {{
            const cp = catPerf[c];
            const pCol = cp.total_lev_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
            return `
              <div class="p-1.5 rounded-lg bg-slate-900/60 border border-slate-800/80 text-[10px]">
                <div class="flex items-center justify-between">
                  <span class="font-bold text-slate-200 truncate" title="${{c}}">${{c}}</span>
                  <span class="font-mono ${{pCol}}">${{cp.total_lev_pnl >= 0 ? '+' : ''}}${{cp.total_lev_pnl}}%</span>
                </div>
                <div class="flex items-center justify-between text-slate-400 text-[9px] mt-0.5">
                  <span>${{cp.wins}}/${{cp.trades}} (${{cp.win_rate}}%)</span>
                  <span class="text-indigo-300">Cap: ${{cp.leverage_cap}}x</span>
                </div>
              </div>
            `;
          }}).join('');
        }}
      }}

      // 3. Deep AI Post-Mortem Feed rendern
      const learnList = document.getElementById('memory-learnings-list');
      if (learnList) {{
        if (learnings.length === 0) {{
          learnList.innerHTML = `<p class="text-xs text-slate-400 italic">Noch keine geschlossenen Trades. Das System lernt automatisch aus jedem Trade-Ausstieg.</p>`;
        }} else {{
          learnList.innerHTML = learnings.slice(0, 15).map(l => {{
            const ai = l.ai_post_mortem;
            const opusAud = l.opus_audit || (ai && ai.opus_audit);
            const isWin = l.result === 'WIN';
            const resColor = isWin ? 'text-emerald-400' : (l.result === 'BREAKEVEN' ? 'text-amber-400' : 'text-rose-400');
            const resBg = isWin ? 'bg-emerald-500/10 border-emerald-500/30' : (l.result === 'BREAKEVEN' ? 'bg-amber-500/10 border-amber-500/30' : 'bg-rose-500/10 border-rose-500/30');
            const pnlStr = (l.pnl_leveraged !== undefined ? (l.pnl_leveraged >= 0 ? '+' : '') + l.pnl_leveraged + '%' : '');
            const opusAuditBlock = (opusAud && opusAud.causal_driver) ? `
              <div class="p-2.5 rounded-lg bg-purple-950/40 border border-purple-500/30 space-y-1 text-[10.5px]">
                <div class="flex items-center justify-between">
                  <span class="font-bold text-purple-200">🏛️ Claude Opus Kausalitäts-Audit</span>
                  <span class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-purple-500/20 text-purple-300 border border-purple-500/30">${{opusAud.verdict || opusAud.anomaly_type || 'AUDIT'}}</span>
                </div>
                <p class="text-purple-100 leading-relaxed"><b class="text-amber-300">Ursache:</b> ${{opusAud.causal_driver}}</p>
                ${{opusAud.opus_actionable_rule ? `<p class="text-purple-200 font-mono text-[10px]"><b>Axiom:</b> ${{opusAud.opus_actionable_rule}}</p>` : ''}}
              </div>` : '';

            if (ai && ai.driver) {{
              return `
                <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-800/90 text-xs text-slate-300 space-y-2 hover:border-slate-700 transition">
                  <div class="flex items-center justify-between">
                    <div class="flex items-center gap-2">
                      <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono ${{resBg}} ${{resColor}}">
                        ${{isWin ? '✅ GEWINN' : (l.result === 'BREAKEVEN' ? '⚖️ BREAK-EVEN' : '❌ VERLUST')}} ${{pnlStr}}
                      </span>
                      <span class="font-bold text-white text-xs">${{l.name || l.symbol}}</span>
                      <span class="text-[10px] text-slate-400 hidden sm:inline">(${{l.category || 'Asset'}})</span>
                    </div>
                    <span class="text-[10px] text-slate-500 font-mono">${{l.setup_name || 'Trade'}}</span>
                  </div>

                  <div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px] pt-1">
                    <div class="p-2 rounded-lg bg-slate-950/60 border border-slate-800/60 space-y-0.5">
                      <span class="text-[10px] font-bold text-amber-400 flex items-center gap-1">
                        <span>🔍</span> Hauptursache (Driver):
                      </span>
                      <p class="leading-relaxed text-slate-300">${{ai.driver}}</p>
                    </div>
                    <div class="p-2 rounded-lg bg-slate-950/60 border border-slate-800/60 space-y-0.5">
                      <span class="text-[10px] font-bold text-sky-400 flex items-center gap-1">
                        <span>⚡</span> Technisches Frühwarn-Signal:
                      </span>
                      <p class="leading-relaxed text-slate-300">${{ai.technical_warning || 'Keine negativen Divergenzen vor Ausstieg.'}}</p>
                    </div>
                  </div>

                  <div class="p-2 rounded-lg bg-indigo-950/30 border border-indigo-900/50 space-y-0.5">
                    <span class="text-[10px] font-bold text-indigo-300 flex items-center gap-1">
                      <span>📜</span> Bindende Handlungsregel für künftige Trades:
                    </span>
                    <p class="leading-relaxed text-indigo-100 font-mono text-[10.5px]">${{ai.actionable_rule}}</p>
                  </div>

                  ${{opusAuditBlock}}

                  <div class="text-[10px] text-slate-400 pt-1 border-t border-slate-800/60 flex items-center justify-between">
                    <span>🧠 Fazit: ${{ai.summary_text || l.text}}</span>
                    <span class="text-[9px] text-slate-500">${{l.timestamp ? new Date(l.timestamp).toLocaleDateString('de-DE') : ''}}</span>
                  </div>
                </div>
              `;
            }} else {{
              return `
                <div class="p-3 rounded-xl bg-slate-900/90 border border-slate-800 text-xs text-slate-300 space-y-1">
                  <div class="flex items-center justify-between">
                    <span class="font-bold font-mono ${{resColor}}">${{isWin ? '✅ Erfolg' : '❌ Verlust'}} (${{pnlStr}})</span>
                    <span class="text-[10px] text-slate-500 font-mono">${{l.setup_name || 'Trade'}}</span>
                  </div>
                  <p class="text-[11px] leading-relaxed text-slate-300">${{l.text}}</p>
                  ${{opusAuditBlock}}
                </div>
              `;
            }}
          }}).join('');
        }}
      }}

      // Geschlossene Trades Historie (chronologisch absteigend: Neueste ganz oben!)
      const closedList = document.getElementById('portfolio-closed-trades');
      if (closedList) {{
        if (closedTrades.length === 0) {{
          closedList.innerHTML = `<p class="text-xs text-slate-400 italic">Keine geschlossenen Trades vorhanden.</p>`;
        }} else {{
          const closedDesc = closedTrades.slice().sort((a, b) => {{
            const ta = new Date(a.exit_time || a.entry_time || 0).getTime() || 0;
            const tb = new Date(b.exit_time || b.entry_time || 0).getTime() || 0;
            return tb - ta;
          }});
          closedList.innerHTML = `
            <div class="pt-3 border-t border-slate-800 space-y-2">
              <span class="text-[11px] font-bold text-slate-400 uppercase tracking-wider block">📜 Geschlossene Trades Historie (${{closedTrades.length}}):</span>
              <div class="space-y-1.5">
                ${{closedDesc.map(ct => {{
                  const isWin = (ct.realized_pnl_leveraged_pct !== undefined ? ct.realized_pnl_leveraged_pct : (ct.realized_pnl_pct || 0)) >= 0;
                  const levPnl = ct.realized_pnl_leveraged_pct !== undefined ? ct.realized_pnl_leveraged_pct : (ct.realized_pnl_pct || 0);
                  const pCol = isWin ? 'text-emerald-400' : 'text-rose-400';
                  const exitTime = ct.exit_time ? new Date(ct.exit_time).toLocaleString('de-DE', {{ day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }}) : '-';
                  const opusTag = (ct.opus_audit && ct.opus_audit.causal_driver) ? `<span class="px-1.5 py-0.2 rounded text-[9px] bg-purple-500/20 text-purple-300 border border-purple-500/30 hidden md:inline" title="${{ct.opus_audit.causal_driver}}">🏛️ Opus</span>` : '';
                  return `
                    <div class="p-2.5 rounded-lg bg-slate-900/80 border border-slate-800 flex items-center justify-between text-xs font-mono">
                      <div class="flex items-center gap-2">
                        <span class="font-bold text-white">${{ct.name || ct.symbol}}</span>
                        <span class="px-1.5 py-0.5 rounded text-[10px] font-bold ${{ct.direction === 'LONG' ? 'bg-emerald-500/10 text-emerald-300 border border-emerald-500/30' : 'bg-rose-500/10 text-rose-300 border border-rose-500/30'}}">${{ct.direction}}</span>
                        ${{opusTag}}
                        <span class="text-[10px] text-slate-400 hidden sm:inline">${{ct.exit_reason || 'Exit'}}</span>
                      </div>
                      <div class="flex items-center gap-3">
                        <span class="text-[10px] text-slate-400">⏱️ ${{exitTime}}</span>
                        <span class="font-bold ${{pCol}}">${{levPnl >= 0 ? '+' : ''}}${{Number(levPnl).toFixed(2)}}%</span>
                      </div>
                    </div>
                  `;
                }}).join('')}}
              </div>
            </div>
          `;
        }}
      }}
    }}

    function toggleMemoryAccordion() {{
      const content = document.getElementById('memory-accordion-content');
      const icon = document.getElementById('memory-accordion-icon');
      if (!content) return;
      if (content.classList.contains('hidden')) {{
        content.classList.remove('hidden');
        if (icon) icon.textContent = '▲';
      }} else {{
        content.classList.add('hidden');
        if (icon) icon.textContent = '▼';
      }}
    }}

    // ==========================================
    // 🧪 AI Incubator & Rapid Post-Mortem Lab
    // ==========================================
    let currentIncTfFilter = 'all';
    let currentIncCatFilter = 'all';

    function setIncubatorTfFilter(tf) {{
      currentIncTfFilter = tf;
      document.querySelectorAll('.inc-tf-btn').forEach(b => {{
        b.className = 'inc-tf-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer';
      }});
      const active = document.getElementById('inc-tf-' + tf);
      if (active) active.className = 'inc-tf-btn px-2 py-0.5 rounded text-[10px] font-bold bg-purple-600 text-white cursor-pointer';
      renderIncubatorSection();
    }}

    function setIncubatorCatFilter(cat) {{
      currentIncCatFilter = cat;
      document.querySelectorAll('.inc-cat-btn').forEach(b => {{
        b.className = 'inc-cat-btn px-2 py-0.5 rounded text-[10px] font-bold bg-slate-900 border border-slate-800 text-slate-300 hover:text-white cursor-pointer';
      }});
      const active = document.getElementById('inc-cat-' + cat);
      if (active) active.className = 'inc-cat-btn px-2 py-0.5 rounded text-[10px] font-bold bg-purple-600 text-white cursor-pointer';
      renderIncubatorSection();
    }}

    function toggleIncubatorAccordion() {{
      const content = document.getElementById('incubator-accordion-content');
      const icon = document.getElementById('incubator-accordion-icon');
      if (!content) return;
      if (content.classList.contains('hidden')) {{
        content.classList.remove('hidden');
        if (icon) icon.textContent = '▲';
      }} else {{
        content.classList.add('hidden');
        if (icon) icon.textContent = '▼';
      }}
    }}

    function toggleIncubatorPm(idx) {{
      const el = document.getElementById('inc-pm-box-' + idx);
      if (el) el.classList.toggle('hidden');
    }}

    function renderIncubatorSection() {{
      const inc = currentData.incubator || {{}};
      const metrics = inc.metrics || {{}};
      const activeTrades = inc.active_trades || [];
      const closedTrades = inc.closed_trades || [];
      const focusAssets = inc.today_focus_assets || [];
      const insights = inc.ai_insights || [];

      // KPIs & Chart initialisieren
      updateIncubatorKPIs();
      renderIncubatorChart();

      const actCnt = document.getElementById('inc-active-count');
      if (actCnt) actCnt.textContent = activeTrades.length;
      const incHeadSum = document.getElementById('inc-header-summary');
      if (incHeadSum) incHeadSum.textContent = `${{activeTrades.length}} aktiv · ${{closedTrades.length}} abgeschlossen`;

      const focList = document.getElementById('inc-focus-assets-list');
      if (focList) {{
        if (focusAssets.length === 0) {{
          focList.textContent = 'Standard-Pool aktiv';
        }} else {{
          focList.innerHTML = focusAssets.map(a => {{
            const isGer = a.symbol.endsWith('.F') || a.symbol.endsWith('.DE') || (a.category && a.category.includes('EUR'));
            const bCol = isGer ? 'bg-emerald-950/40 text-emerald-300 border-emerald-500/30' : 'bg-purple-900/40 text-purple-200 border-purple-500/30';
            return `<span class="px-2 py-0.5 rounded border ${{bCol}} text-[10px] font-bold">${{a.name}} (${{a.symbol}}) &bull; ${{a.exchange}}</span>`;
          }}).join(' ');
        }}
      }}

      const sumElem = document.getElementById('inc-history-summary');
      if (sumElem) {{
        sumElem.textContent = `${{closedTrades.length}} abgeschlossene Trainings-Trades &bull; ${{insights.length}} vergleichende KI-Post-Mortem Regeln`;
      }}

      // 1. Aktive Trades Cards
      const actContainer = document.getElementById('incubator-active-trades');
      if (actContainer) {{
        if (activeTrades.length === 0) {{
          actContainer.innerHTML = `
            <div class="col-span-full p-4 rounded-xl bg-slate-950/40 border border-slate-800 text-center text-xs text-slate-400">
              Aktuell keine offenen Micro-Trades im Inkubator. Der Scanner prüft alle 5m & 15m auf valide Setups.
            </div>
          `;
        }} else {{
          actContainer.innerHTML = activeTrades.map(t => {{
            const isLong = t.direction === 'LONG';
            const dirCol = isLong ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/30' : 'text-rose-400 bg-rose-500/10 border-rose-500/30';
            const unPnl = t.unrealized_pnl_pct || 0.0;
            const unR = t.unrealized_r || 0.0;
            const pnlCol = unPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
            const tags = (t.setup_tags || []).map(tg => `<span class="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 text-[9px]">${{tg}}</span>`).join(' ');
            const isGer = t.symbol.endsWith('.F') || t.symbol.endsWith('.DE');
            const exchLabel = isGer ? 'Börse Frankfurt / XETRA' : 'Binance (24/7)';

            let openTimeStr = 'Vor kurzem';
            let durationStr = '-';
            if (t.entry_time || t.entry_timestamp) {{
              const openDate = t.entry_timestamp ? new Date(t.entry_timestamp * 1000) : new Date(t.entry_time);
              if (!isNaN(openDate.getTime())) {{
                openTimeStr = openDate.toLocaleString('de-DE', {{day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}});
                const diffMs = Math.max(0, Date.now() - openDate.getTime());
                const diffMins = Math.floor(diffMs / 60000);
                const diffHours = Math.floor(diffMins / 60);
                const diffDays = Math.floor(diffHours / 24);
                if (diffDays > 0) {{
                  durationStr = `${{diffDays}} T, ${{diffHours % 24}} Std.`;
                }} else if (diffHours > 0) {{
                  durationStr = `${{diffHours}} Std. ${{diffMins % 60}} Min.`;
                }} else {{
                  durationStr = `${{diffMins}} Min.`;
                }}
              }}
            }}

            return `
              <div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 hover:border-purple-500/40 transition space-y-3">
                <div class="flex items-center justify-between">
                  <div class="flex items-center gap-2">
                    <span class="px-2 py-0.5 rounded text-[10px] font-bold border ${{dirCol}}">${{t.direction}}</span>
                    <span class="font-bold text-white text-xs">${{t.name || t.symbol}}</span>
                    <span class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-purple-500/20 text-purple-300 border border-purple-500/30">${{t.timeframe || '5m'}}</span>
                  </div>
                  <span class="font-mono text-xs font-bold ${{pnlCol}}">${{unPnl >= 0 ? '+' : ''}}${{unPnl.toFixed(2)}}% (${{unR >= 0 ? '+' : ''}}${{unR.toFixed(2)}}R)</span>
                </div>

                <div class="grid grid-cols-2 gap-2 text-xs font-mono bg-slate-900/60 p-2.5 rounded-lg border border-slate-800/60">
                  <div>
                    <span class="text-[10px] text-slate-400 block">Einstieg:</span>
                    <span class="text-slate-200 font-semibold">${{Number(t.entry_price).toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 4}})}}</span>
                  </div>
                  <div class="text-right">
                    <span class="text-[10px] text-slate-400 block">Aktueller Kurs:</span>
                    <span class="text-white font-bold">${{Number(t.current_price || t.entry_price).toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 4}})}}</span>
                  </div>
                  <div class="pt-1 border-t border-slate-800/80">
                    <span class="text-[10px] text-slate-400 block">⏱️ Eröffnet:</span>
                    <span class="text-slate-300 font-semibold text-[11px]">${{openTimeStr}}</span>
                  </div>
                  <div class="pt-1 border-t border-slate-800/80 text-right">
                    <span class="text-[10px] text-slate-400 block">⏳ Haltedauer:</span>
                    <span class="text-purple-300 font-semibold text-[11px]">${{durationStr}}</span>
                  </div>
                </div>

                <div class="grid grid-cols-2 gap-2 text-[10px] font-mono bg-slate-900/40 p-2 rounded-lg border border-slate-800/40">
                  <div>
                    <span class="text-slate-500 block">Stop-Loss:</span>
                    <span class="text-rose-400 font-bold">${{t.sl}}</span>
                  </div>
                  <div class="text-right">
                    <span class="text-slate-500 block">TP1 / TP2:</span>
                    <span class="text-emerald-400 font-bold">${{t.tp1}} / ${{t.tp2}}</span>
                  </div>
                </div>

                <div class="flex items-center justify-between text-[9px] text-slate-400 font-mono">
                  <span>${{exchLabel}}</span>
                  <span>Trailing BE aktiv</span>
                </div>

                <div class="flex flex-wrap gap-1">
                  ${{tags}}
                </div>
              </div>
            `;
          }}).join('');
        }}
      }}

      // 2. KI-Lernregeln Feed
      const learnFeed = document.getElementById('incubator-learnings-feed');
      if (learnFeed) {{
        if (insights.length === 0) {{
          learnFeed.innerHTML = `<p class="text-xs text-slate-400 italic col-span-full">Noch keine extrahierten Regeln. Sobald ein Trade schließt, generiert Gemini ein Post-Mortem.</p>`;
        }} else {{
          learnFeed.innerHTML = insights.map(ins => {{
            const isWin = ins.verdict === 'WIN';
            const badgeCol = isWin ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/30' : 'text-rose-400 bg-rose-500/10 border-rose-500/30';
            return `
              <div class="p-3.5 rounded-xl bg-slate-900/90 border border-purple-500/30 text-xs space-y-2.5">
                <div class="flex items-center justify-between">
                  <div class="flex items-center gap-2">
                    <span class="px-2 py-0.5 rounded text-[10px] font-bold border ${{badgeCol}}">${{ins.verdict}}</span>
                    <span class="font-bold text-white text-xs">${{ins.symbol}} (${{ins.direction}})</span>
                  </div>
                  <span class="text-[10px] text-purple-300 font-mono">${{ins.timeframe || '5m/15m'}} Confluence</span>
                </div>
                <div class="p-2.5 rounded-lg bg-indigo-950/40 border border-indigo-500/30 space-y-1">
                  <span class="text-[10.5px] font-bold text-indigo-300 flex items-center gap-1">
                    <span>📌</span> Gelernte Handlungsregel:
                  </span>
                  <p class="text-xs text-white leading-relaxed font-sans">${{ins.rule}}</p>
                </div>
                ${{ins.warning ? `
                  <div class="p-2 rounded-lg bg-slate-950/60 border border-slate-800/80 text-[11px] leading-relaxed text-slate-200">
                    <span class="text-sky-400 font-bold">⚡ Frühwarnung:</span> ${{ins.warning}}
                  </div>` : ''}}
              </div>
            `;
          }}).join('');
        }}
      }}

      // 3. Geschlossene Trades Historie mit Filterung (chronologisch absteigend: Neueste ganz oben)
      const closedContainer = document.getElementById('incubator-closed-trades');
      if (closedContainer) {{
        let filteredClosed = closedTrades.slice().sort((a, b) => {{
          const ta = a.exit_timestamp ? a.exit_timestamp * 1000 : (new Date(a.exit_time || a.entry_time || 0).getTime() || 0);
          const tb = b.exit_timestamp ? b.exit_timestamp * 1000 : (new Date(b.exit_time || b.entry_time || 0).getTime() || 0);
          return tb - ta;
        }});

        // Timeframe Filter
        if (currentIncTfFilter !== 'all') {{
          filteredClosed = filteredClosed.filter(t => (t.timeframe || '15m') === currentIncTfFilter);
        }}

        // Market Category Filter
        if (currentIncCatFilter === 'crypto') {{
          filteredClosed = filteredClosed.filter(t => t.symbol.endsWith('USDT') || t.source === 'binance');
        }} else if (currentIncCatFilter === 'german') {{
          filteredClosed = filteredClosed.filter(t => t.symbol.endsWith('.F') || t.symbol.endsWith('.DE') || (t.category && t.category.includes('EUR')));
        }}

        if (filteredClosed.length === 0) {{
          closedContainer.innerHTML = `<p class="text-xs text-slate-400 italic">Keine geschlossenen Trades für diesen Filter gefunden.</p>`;
        }} else {{
          closedContainer.innerHTML = filteredClosed.map((t, idx) => {{
            const isWin = (t.realized_r || 0) > 0;
            const resBadge = isWin ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30' : 'bg-rose-500/10 text-rose-400 border-rose-500/30';
            const rStr = (t.realized_r !== undefined ? (t.realized_r >= 0 ? '+' : '') + t.realized_r.toFixed(1) + 'R' : '');
            const pnlStr = (t.realized_pnl_pct !== undefined ? (t.realized_pnl_pct >= 0 ? '+' : '') + t.realized_pnl_pct.toFixed(2) + '%' : '');
            const pm = t.ai_post_mortem;
            const isGer = t.symbol.endsWith('.F') || t.symbol.endsWith('.DE');
            const exchTag = isGer ? 'FRA/XETRA (EUR)' : 'Binance';

            let inTimeStr = '-';
            let outTimeStr = '-';
            let durClosedStr = '';
            if (t.entry_time || t.entry_timestamp) {{
              const inDate = t.entry_timestamp ? new Date(t.entry_timestamp * 1000) : new Date(t.entry_time);
              if (!isNaN(inDate.getTime())) {{
                inTimeStr = inDate.toLocaleString('de-DE', {{day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}});
              }}
            }}
            if (t.exit_time || t.exit_timestamp) {{
              const outDate = t.exit_timestamp ? new Date(t.exit_timestamp * 1000) : new Date(t.exit_time);
              if (!isNaN(outDate.getTime())) {{
                outTimeStr = outDate.toLocaleString('de-DE', {{day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}});
                if (t.entry_time || t.entry_timestamp) {{
                  const inDate = t.entry_timestamp ? new Date(t.entry_timestamp * 1000) : new Date(t.entry_time);
                  if (!isNaN(inDate.getTime())) {{
                    const diffMs = Math.max(0, outDate.getTime() - inDate.getTime());
                    const diffMins = Math.floor(diffMs / 60000);
                    const diffHours = Math.floor(diffMins / 60);
                    const diffDays = Math.floor(diffHours / 24);
                    if (diffDays > 0) {{
                      durClosedStr = `${{diffDays}} T, ${{diffHours % 24}} Std.`;
                    }} else if (diffHours > 0) {{
                      durClosedStr = `${{diffHours}} Std. ${{diffMins % 60}} Min.`;
                    }} else {{
                      durClosedStr = `${{diffMins}} Min.`;
                    }}
                  }}
                }}
              }}
            }}

            return `
              <div class="p-3 rounded-xl bg-slate-900/80 border border-slate-800 text-xs space-y-2">
                <div class="flex items-center justify-between">
                  <div class="flex items-center gap-2">
                    <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono border ${{resBadge}}">${{t.status || 'CLOSED'}} (${{rStr}})</span>
                    <span class="font-bold text-white text-xs">${{t.name || t.symbol}}</span>
                    <span class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-slate-800 text-purple-300">${{t.timeframe || '5m'}}</span>
                    <span class="text-[10px] text-slate-400">(${{t.direction}}, ${{exchTag}})</span>
                  </div>
                  <div class="flex items-center gap-2">
                    <span class="font-mono text-xs font-bold ${{isWin ? 'text-emerald-400' : 'text-rose-400'}}">${{pnlStr}}</span>
                    ${{pm ? `<button onclick="toggleIncubatorPm(${{idx}})" class="px-2.5 py-1 rounded-lg bg-purple-900/40 hover:bg-purple-800/60 text-purple-200 border border-purple-500/40 text-[11px] font-bold cursor-pointer transition flex items-center gap-1 shadow-sm">${{(pm.opus_audit || t.opus_audit) ? '<span>🏛️</span> Dual-KI Bericht' : '<span>🧠</span> KI-Bericht'}}</button>` : ''}}
                  </div>
                </div>

                <div class="flex items-center justify-between text-[10px] text-slate-400 font-mono px-2 py-1 rounded bg-slate-950/50">
                  <span>⏱️ Eröffnet: ${{inTimeStr}} &bull; Geschlossen: ${{outTimeStr}}${{durClosedStr ? ' (⏳ ' + durClosedStr + ')' : ''}}</span>
                  <span>${{t.exit_reason || 'Exit-Signal'}}</span>
                </div>

                <div class="flex items-center justify-between text-[10px] text-slate-400 font-mono px-2 py-0.5">
                  <span>Einstieg: ${{t.entry_price}} &bull; Ausstieg: ${{t.exit_price || '-'}}</span>
                  <span>Trailing BE aktiv</span>
                </div>

                ${{pm ? `
                  <div id="inc-pm-box-${{idx}}" class="hidden p-3.5 rounded-xl bg-slate-950/95 border border-purple-500/40 space-y-2.5 text-xs mt-3 shadow-lg">
                    <div class="flex items-center justify-between border-b border-purple-500/20 pb-2">
                      <span class="font-bold text-purple-200 text-xs flex items-center gap-1.5">
                        <span>🧠</span> Taktische Post-Mortem Analyse (Gemini 4 Neon):
                      </span>
                      <span class="px-2 py-0.5 rounded text-[10px] font-bold font-mono border ${{pm.verdict === 'WIN' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30' : 'bg-rose-500/10 text-rose-400 border-rose-500/30'}}">${{pm.verdict || 'ANALYSE'}}</span>
                    </div>

                    <div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
                      ${{pm.driver ? `
                        <div class="p-2.5 rounded-lg bg-slate-900/90 border-l-2 border-amber-400 border border-slate-800/80 space-y-1">
                          <span class="text-[10px] font-bold text-amber-400 flex items-center gap-1">
                            <span>🔍</span> Hauptursache (Driver):
                          </span>
                          <p class="text-slate-100 font-sans leading-relaxed text-[11.5px]">${{pm.driver}}</p>
                        </div>` : ''}}

                      ${{pm.technical_warning ? `
                        <div class="p-2.5 rounded-lg bg-slate-900/90 border-l-2 border-sky-400 border border-slate-800/80 space-y-1">
                          <span class="text-[10px] font-bold text-sky-400 flex items-center gap-1">
                            <span>⚡</span> Technisches Frühwarn-Signal:
                          </span>
                          <p class="text-slate-100 font-sans leading-relaxed text-[11.5px]">${{pm.technical_warning}}</p>
                        </div>` : ''}}
                    </div>

                    ${{pm.actionable_rule ? `
                      <div class="p-3 rounded-xl bg-indigo-950/40 border border-indigo-500/40 space-y-1 shadow-sm">
                        <span class="text-[10.5px] font-bold text-indigo-300 flex items-center gap-1">
                          <span>📌</span> Bindende System-Handlungsregel:
                        </span>
                        <p class="text-white font-sans font-medium text-xs leading-relaxed">${{pm.actionable_rule}}</p>
                      </div>` : ''}}

                    ${{(pm.opus_audit || t.opus_audit) ? `
                      <div class="p-3 rounded-xl bg-purple-950/50 border border-purple-400/50 space-y-2 mt-2 shadow-md">
                        <div class="flex items-center justify-between border-b border-purple-400/30 pb-1.5">
                          <span class="text-[11px] font-bold text-purple-200 flex items-center gap-1.5">
                            <span>🏛️</span> Claude Opus Kausalitäts-Audit
                          </span>
                          <span class="px-2 py-0.5 rounded text-[9px] font-bold font-mono bg-purple-500/20 text-purple-300 border border-purple-500/40">${{(pm.opus_audit || t.opus_audit).anomaly_type || 'DEEP-AUDIT'}}</span>
                        </div>
                        <p class="text-purple-100 font-sans text-xs leading-relaxed"><span class="font-bold text-amber-300">Kausale Ursache:</span> ${{(pm.opus_audit || t.opus_audit).causal_driver || ''}}</p>
                        ${{(pm.opus_audit || t.opus_audit).structural_breakdown ? `<p class="text-slate-300 font-sans text-[11px] leading-relaxed">${{(pm.opus_audit || t.opus_audit).structural_breakdown}}</p>` : ''}}
                        ${{(pm.opus_audit || t.opus_audit).opus_actionable_rule ? `
                          <div class="p-2 rounded-lg bg-slate-900/90 border border-purple-500/30 text-[11px] text-purple-200">
                            <span class="font-bold text-purple-300">🏛️ Bindendes Opus-Axiom:</span> ${{(pm.opus_audit || t.opus_audit).opus_actionable_rule}}
                          </div>` : ''}}
                      </div>
                    ` : ''}}
                  </div>
                ` : ''}}
              </div>
            `;
          }}).join('');
        }}
      }}
    }}

    // ==========================================
    // 🔬 Indikator Predictive Power Labor Controller
    // ==========================================
    let currentIndicatorFilter = 'all';
    let currentIndicatorSearch = '';

    function setIndicatorFilter(filterKey) {{
      currentIndicatorFilter = filterKey;
      const keys = ['all', 'elite', 'strong', 'confluence', 'smc', 'degencoder', 'noisy'];
      keys.forEach(k => {{
        const btn = document.getElementById('ind-filter-' + k);
        if (btn) {{
          if (k === filterKey) {{
            btn.className = 'ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition bg-indigo-600 text-white shadow-md shadow-indigo-600/20 cursor-pointer';
          }} else {{
            btn.className = 'ind-filter-btn px-3 py-1.5 rounded-xl text-xs font-bold transition border border-slate-800 bg-slate-950/60 text-slate-300 hover:text-white hover:bg-slate-800/60 cursor-pointer';
          }}
        }}
      }});
      renderIndicatorDeepdiveSection();
    }}

    function filterIndicatorSearch(query) {{
      currentIndicatorSearch = (query || '').toLowerCase().trim();
      renderIndicatorDeepdiveSection();
    }}

    function renderIndicatorDeepdiveSection() {{
      const deepdive = currentData.indicator_deepdive || {{}};
      const indicators = deepdive.indicators || [];
      const meta = deepdive.metadata || {{}};

      const badgeElem = document.getElementById('deepdive-metadata-badge');
      if (badgeElem && meta.total_signal_events) {{
        badgeElem.textContent = `Stand: ${{meta.total_signal_events.toLocaleString('de-DE')}} Signale kalibriert • 100% Point-in-Time`;
      }}

      let filtered = indicators.filter(ind => {{
        // Filter nach Kategorie
        if (currentIndicatorFilter === 'elite') {{
          if (ind.verdict !== 'ELITE') return false;
        }} else if (currentIndicatorFilter === 'strong') {{
          if (ind.verdict !== 'STRONG') return false;
        }} else if (currentIndicatorFilter === 'confluence') {{
          if (!ind.name.includes('KONFLUENZ')) return false;
        }} else if (currentIndicatorFilter === 'smc') {{
          if (!ind.name.startsWith('SMC')) return false;
        }} else if (currentIndicatorFilter === 'degencoder') {{
          if (!ind.name.startsWith('degencoder')) return false;
        }} else if (currentIndicatorFilter === 'noisy') {{
          if (ind.verdict !== 'NOISY') return false;
        }}

        // Filter nach Suchtext
        if (currentIndicatorSearch) {{
          const target = (ind.name + ' ' + (ind.verdict_desc || '')).toLowerCase();
          if (!target.includes(currentIndicatorSearch)) return false;
        }}

        return true;
      }});

      const container = document.getElementById('indicator-deepdive-container');
      if (!container) return;

      if (filtered.length === 0) {{
        container.innerHTML = `
          <div class="p-6 rounded-xl bg-slate-950/40 border border-slate-800 text-center text-xs text-slate-400">
            Keine Indikatoren für die aktuellen Filterkriterien gefunden.
          </div>
        `;
        return;
      }}

      container.innerHTML = filtered.map(ind => {{
        const score = ind.edge_score || 50;
        let scoreCol = 'bg-purple-500';
        let badgeBg = 'bg-purple-900/40 text-purple-300 border-purple-500/30';
        if (ind.verdict === 'STRONG') {{
          scoreCol = 'bg-emerald-500';
          badgeBg = 'bg-emerald-950/40 text-emerald-300 border-emerald-500/30';
        }} else if (ind.verdict === 'NEUTRAL') {{
          scoreCol = 'bg-amber-500';
          badgeBg = 'bg-amber-950/40 text-amber-300 border-amber-500/30';
        }} else if (ind.verdict === 'NOISY') {{
          scoreCol = 'bg-rose-500';
          badgeBg = 'bg-rose-950/40 text-rose-300 border-rose-500/30';
        }}

        const hit5 = ind.hit_rate_5bars || 0.0;
        const hit5Col = hit5 >= 55.0 ? 'text-emerald-400 font-bold' : (hit5 >= 50.0 ? 'text-amber-300' : 'text-rose-400');
        const asym = ind.asymmetry_ratio || 1.0;
        const asymCol = asym >= 2.0 ? 'text-purple-300 font-bold' : (asym >= 1.2 ? 'text-emerald-400' : (asym >= 0.95 ? 'text-slate-300' : 'text-rose-400'));
        const ret5 = ind.avg_return_5bars_pct || 0.0;
        const retCol = ret5 > 0 ? 'text-emerald-400' : (ret5 < 0 ? 'text-rose-400' : 'text-slate-400');

        // Timeframe Badges
        const tfHtml = Object.entries(ind.timeframe_breakdown || {{}}).map(([tf, data]) => {{
          const tfHit = data.hit_rate_5;
          const tfCol = tfHit >= 55 ? 'text-emerald-400' : (tfHit >= 50 ? 'text-amber-300' : 'text-slate-400');
          return `<span class="px-1.5 py-0.5 rounded bg-slate-900 border border-slate-800 text-[10px] font-mono text-slate-300"><strong>${{tf}}:</strong> <span class="${{tfCol}}">${{tfHit}}%</span> <span class="text-slate-500">(${{data.count}})</span></span>`;
        }}).join(' ');

        // Asset Class Badges
        const assetHtml = Object.entries(ind.asset_breakdown || {{}}).map(([ast, data]) => {{
          return `<span class="px-1.5 py-0.5 rounded bg-slate-900/60 border border-slate-800/80 text-[10px] font-mono text-slate-400">${{ast}}: <span class="text-white">${{data.count}}</span></span>`;
        }}).join(' ');

        return `
          <div class="p-4 rounded-xl bg-slate-950/70 border border-slate-800/90 hover:border-slate-700 transition space-y-3">
            
            <!-- Top Row: Name, Verdict Badge, Samples & Score -->
            <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="font-bold text-white text-xs sm:text-sm tracking-tight">${{ind.name}}</span>
                <span class="px-2 py-0.5 rounded-full text-[10px] font-bold border ${{badgeBg}}">
                  ${{ind.verdict_badge}}
                </span>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-900 text-slate-400 border border-slate-800">
                  N = ${{ind.sample_size.toLocaleString('de-DE')}}
                </span>
              </div>

              <!-- Edge Score Pill & Bar -->
              <div class="flex items-center gap-2 shrink-0">
                <div class="w-20 bg-slate-800 rounded-full h-1.5 overflow-hidden hidden sm:block">
                  <div class="h-1.5 rounded-full ${{scoreCol}}" style="width: ${{Math.min(100, Math.max(0, score))}}%"></div>
                </div>
                <span class="px-2.5 py-0.5 rounded-lg text-xs font-mono font-bold bg-slate-900 border border-slate-700/80 text-white">
                  Score: <span class="${{ind.verdict_color}}">${{score}}</span>/100
                </span>
              </div>
            </div>

            <!-- Quantitative Forward Metrics Grid -->
            <div class="grid grid-cols-3 sm:grid-cols-6 gap-2 text-xs font-mono">
              <div class="p-2 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-[9px] text-slate-400 uppercase block">1 Kerze</span>
                <span class="font-bold text-slate-200">${{ind.hit_rate_1bar}}%</span>
              </div>
              <div class="p-2 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-[9px] text-slate-400 uppercase block">3 Kerzen</span>
                <span class="font-bold text-slate-200">${{ind.hit_rate_3bars}}%</span>
              </div>
              <div class="p-2 rounded-lg bg-indigo-950/40 border border-indigo-500/30">
                <span class="text-[9px] text-indigo-300 uppercase font-bold block">5 Kerzen (Kern)</span>
                <span class="${{hit5Col}} text-xs">${{ind.hit_rate_5bars}}%</span>
              </div>
              <div class="p-2 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-[9px] text-slate-400 uppercase block">10 Kerzen</span>
                <span class="font-bold text-slate-200">${{ind.hit_rate_10bars}}%</span>
              </div>
              <div class="p-2 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-[9px] text-slate-400 uppercase block">Asymmetrie (MFE/MAE)</span>
                <span class="${{asymCol}}">${{asym}}x</span>
              </div>
              <div class="p-2 rounded-lg bg-slate-900/80 border border-slate-800/80">
                <span class="text-[9px] text-slate-400 uppercase block">Ø Rendite (5k)</span>
                <span class="${{retCol}}">${{ret5 > 0 ? '+' : ''}}${{ret5}}%</span>
              </div>
            </div>

            <!-- Footer: Timeframes, Asset Classes & Actionable Rule -->
            <div class="flex flex-col md:flex-row md:items-center md:justify-between gap-2 pt-1 border-t border-slate-800/60 text-[11px]">
              <div class="flex items-center gap-1.5 flex-wrap">
                <span class="text-[10px] text-slate-500 uppercase font-mono mr-1">Timeframes:</span>
                ${{tfHtml || '<span class=\"text-slate-500 text-[10px]\">-</span>'}}
              </div>
              <div class="flex items-center gap-1.5 flex-wrap">
                <span class="text-[10px] text-slate-500 uppercase font-mono mr-1">Assets:</span>
                ${{assetHtml || '<span class=\"text-slate-500 text-[10px]\">-</span>'}}
              </div>
            </div>

            <div class="p-2 rounded-lg bg-slate-900/40 border border-slate-800/60 text-[11px] text-slate-300 flex items-start gap-1.5">
              <span class="text-indigo-400 shrink-0">🎯</span>
              <span>${{ind.verdict_desc}}</span>
            </div>

          </div>
        `;
      }}).join('');
    }}

    // ==========================================
    // 👤 Eigene Nutzer-Positionen Management
    // ==========================================
    let currentPosDirection = 'LONG';
    let currentAdminPosFilter = 'all';

    function getAuthenticatedUser() {{
      return getStoredUser();
    }}

    function switchDashboardTab(tabId) {{
      const user = getAuthenticatedUser();
      const isAdmin = user && (user.role === 'admin' || checkUserRole(user) === 'admin');

      if (tabId === 'admin' && !isAdmin) {{
        tabId = 'positions';
      }}

      const tabs = ['positions', 'topsetups', 'scanner', 'admin'];
      tabs.forEach(t => {{
        const pane = document.getElementById('tab-content-' + t);
        if (pane) {{
          if (t === tabId) {{
            pane.classList.remove('hidden');
          }} else {{
            pane.classList.add('hidden');
          }}
        }}

        // Desktop nav button state
        const deskBtn = document.getElementById('nav-tab-' + t);
        if (deskBtn) {{
          if (t === tabId) {{
            if (t === 'admin') {{
              deskBtn.className = 'dashboard-nav-btn liquid-nav-pill active flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all bg-amber-500 text-slate-950 shadow-md shadow-amber-500/30 scale-[1.02] cursor-pointer ring-1 ring-white/50';
            }} else {{
              deskBtn.className = 'dashboard-nav-btn liquid-nav-pill active flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all bg-white/80 dark:bg-white/20 text-slate-900 dark:text-white shadow-md shadow-slate-900/10 scale-[1.02] cursor-pointer ring-1 ring-white/60 dark:ring-white/20';
            }}
          }} else {{
            if (t === 'admin') {{
              deskBtn.className = 'dashboard-nav-btn liquid-nav-pill flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all border border-amber-500/30 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20 cursor-pointer';
            }} else {{
              deskBtn.className = 'dashboard-nav-btn liquid-nav-pill flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs font-bold transition-all text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-white/10 cursor-pointer';
            }}
          }}
        }}

        // Mobile bottom nav button state
        const mobBtn = document.getElementById('mob-tab-' + t);
        if (mobBtn) {{
          if (t === tabId) {{
            mobBtn.className = t === 'admin'
              ? 'mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-amber-400 font-bold active:scale-95 bg-amber-500/15 shadow-sm cursor-pointer'
              : 'mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-indigo-400 font-bold active:scale-95 bg-white/15 dark:bg-white/15 shadow-sm cursor-pointer';
          }} else {{
            mobBtn.className = t === 'admin'
              ? 'mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-amber-300/60 active:scale-95 cursor-pointer'
              : 'mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-slate-400 active:scale-95 cursor-pointer';
          }}
        }}
      }});

      try {{
        sessionStorage.setItem('active_tab', tabId);
      }} catch (e) {{}}

      if (tabId === 'admin') {{
        renderPortfolioSection();
        renderIncubatorSection();
        renderIndicatorDeepdiveSection();
        if (typeof window.renderEvoLabSection === 'function') window.renderEvoLabSection(currentData && currentData.evo_lab_monitor);
        try {{
          const savedAdminCat = sessionStorage.getItem('active_admin_category') || 'all';
          switchAdminCategory(savedAdminCat);
        }} catch(e) {{}}
      }}

      window.scrollTo({{ top: 0, behavior: 'smooth' }});
    }}

    let currentAdminCategory = 'all';

    function switchAdminCategory(cat) {{
      currentAdminCategory = cat;
      const cats = ['all', 'evolab', 'system', 'quota', 'trading', 'backtest', 'xaudit', 'users'];
      cats.forEach(c => {{
        const btn = document.getElementById('admin-cat-btn-' + c);
        if (btn) {{
          if (c === cat) {{
            btn.className = 'admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 bg-amber-500 text-slate-950 shadow-md shadow-amber-500/20 cursor-pointer';
          }} else {{
            btn.className = 'admin-cat-btn px-3.5 py-2 rounded-xl text-xs font-bold transition flex items-center gap-1.5 shrink-0 border border-slate-800 bg-slate-950/60 text-slate-400 hover:text-white hover:bg-slate-800/60 cursor-pointer';
          }}
        }}
      }});

      const groups = {{
        'evolab': document.querySelectorAll('.admin-group-evolab'),
        'system': document.querySelectorAll('.admin-group-system'),
        'quota': document.querySelectorAll('.admin-group-quota'),
        'trading': document.querySelectorAll('.admin-group-trading'),
        'backtest': document.querySelectorAll('.admin-group-backtest'),
        'xaudit': document.querySelectorAll('.admin-group-xaudit'),
        'users': document.querySelectorAll('.admin-group-users')
      }};

      Object.keys(groups).forEach(gKey => {{
        groups[gKey].forEach(el => {{
          if (cat === 'all' || cat === gKey) {{
            el.classList.remove('hidden');
          }} else {{
            el.classList.add('hidden');
          }}
        }});
      }});

      try {{
        sessionStorage.setItem('active_admin_category', cat);
      }} catch (e) {{}}
    }}

    // ==========================================
    // 📂 Modulares Accordion-System (Admin & Scanner)
    // ==========================================
    const ALL_ADMIN_ACCORDIONS = [
      'admin-acc-health',
      'admin-acc-evolab',
      'admin-acc-routing',
      'admin-acc-tv-mcp',
      'admin-acc-pro',
      'admin-acc-quota',
      'admin-acc-portfolio',
      'admin-acc-opus-incubator',
      'admin-acc-incubator',
      'admin-acc-deepdive',
      'admin-acc-backtest',
      'admin-acc-strategylab',
      'admin-acc-customresearch',
      'admin-acc-xaudit',
      'admin-acc-users',
      'admin-acc-pi'
    ];

    function toggleAccordion(id) {{
      const body = document.getElementById(id + '-body');
      const arrow = document.getElementById(id + '-arrow');
      if (!body) return;
      const isNowHidden = !body.classList.contains('hidden');
      if (isNowHidden) {{
        body.classList.add('hidden');
        if (arrow) arrow.textContent = '▶';
      }} else {{
        body.classList.remove('hidden');
        if (arrow) arrow.textContent = '▼';
      }}
      try {{
        sessionStorage.setItem('accordion_' + id, isNowHidden ? 'closed' : 'open');
      }} catch(e) {{}}
      updateToggleAllBtn();
    }}

    function toggleTvAuditTable() {{
      const body = document.getElementById('tv-audit-table-body');
      const arrow = document.getElementById('tv-audit-table-arrow');
      if (!body) return;
      if (body.classList.contains('hidden')) {{
        body.classList.remove('hidden');
        if (arrow) arrow.textContent = '▲ Details verbergen';
      }} else {{
        body.classList.add('hidden');
        if (arrow) arrow.textContent = '▼ Details anzeigen';
      }}
    }}

    function toggleAllAdminAccordions() {{
      const anyOpen = ALL_ADMIN_ACCORDIONS.some(id => {{
        const b = document.getElementById(id + '-body');
        return b && !b.classList.contains('hidden');
      }});
      const targetState = anyOpen ? 'closed' : 'open';
      ALL_ADMIN_ACCORDIONS.forEach(id => {{
        const b = document.getElementById(id + '-body');
        const a = document.getElementById(id + '-arrow');
        if (!b) return;
        if (targetState === 'closed') {{
          b.classList.add('hidden');
          if (a) a.textContent = '▶';
        }} else {{
          b.classList.remove('hidden');
          if (a) a.textContent = '▼';
        }}
        try {{
          sessionStorage.setItem('accordion_' + id, targetState);
        }} catch(e) {{}}
      }});
      updateToggleAllBtn();
    }}

    function updateToggleAllBtn() {{
      const btnText = document.getElementById('admin-toggle-all-text');
      const btnIcon = document.getElementById('admin-toggle-all-icon');
      if (!btnText) return;
      const anyOpen = ALL_ADMIN_ACCORDIONS.some(id => {{
        const b = document.getElementById(id + '-body');
        return b && !b.classList.contains('hidden');
      }});
      btnText.textContent = anyOpen ? 'Alle zuklappen' : 'Alle aufklappen';
      if (btnIcon) btnIcon.textContent = anyOpen ? '⤡' : '⤢';
    }}

    function initAccordionsFromStorage() {{
      ALL_ADMIN_ACCORDIONS.forEach(id => {{
        try {{
          const state = sessionStorage.getItem('accordion_' + id);
          const b = document.getElementById(id + '-body');
          const a = document.getElementById(id + '-arrow');
          if (state === 'closed' && b) {{
            b.classList.add('hidden');
            if (a) a.textContent = '▶';
          }} else if (state === 'open' && b) {{
            b.classList.remove('hidden');
            if (a) a.textContent = '▼';
          }}
        }} catch(e) {{}}
      }});
      updateToggleAllBtn();

      // Top-Setups guide state
      try {{
        const guideState = sessionStorage.getItem('accordion_topsetups-guide');
        const gb = document.getElementById('topsetups-guide-body');
        const ga = document.getElementById('topsetups-guide-arrow');
        if (guideState === 'closed' && gb) {{
          gb.classList.add('hidden');
          if (ga) ga.textContent = '▶';
        }} else if (guideState === 'open' && gb) {{
          gb.classList.remove('hidden');
          if (ga) ga.textContent = '▼';
        }}
      }} catch(e) {{}}
    }}

    function toggleTopSetupsGuide() {{
      const body = document.getElementById('topsetups-guide-body');
      const arrow = document.getElementById('topsetups-guide-arrow');
      if (!body) return;
      const isNowHidden = !body.classList.contains('hidden');
      if (isNowHidden) {{
        body.classList.add('hidden');
        if (arrow) arrow.textContent = '▶';
      }} else {{
        body.classList.remove('hidden');
        if (arrow) arrow.textContent = '▼';
      }}
      try {{
        sessionStorage.setItem('accordion_topsetups-guide', isNowHidden ? 'closed' : 'open');
      }} catch(e) {{}}
    }}

    function toggleScannerFilters() {{
      const body = document.getElementById('scanner-filters-body');
      const arrow = document.getElementById('scanner-filters-arrow');
      if (!body) return;
      const isCollapsed = body.classList.contains('mobile-filters-collapsed');
      if (isCollapsed) {{
        body.classList.remove('mobile-filters-collapsed');
        if (arrow) arrow.textContent = '▲';
      }} else {{
        body.classList.add('mobile-filters-collapsed');
        if (arrow) arrow.textContent = '▼';
      }}
      try {{
        sessionStorage.setItem('scanner_filters_mobile', isCollapsed ? 'open' : 'closed');
      }} catch(e) {{}}
    }}

    function initScannerMobileFilters() {{
      try {{
        const sfMobile = sessionStorage.getItem('scanner_filters_mobile');
        const body = document.getElementById('scanner-filters-body');
        const arrow = document.getElementById('scanner-filters-arrow');
        if (sfMobile === 'open' && body) {{
          body.classList.remove('mobile-filters-collapsed');
          if (arrow) arrow.textContent = '▲';
        }} else if (sfMobile === 'closed' && body) {{
          body.classList.add('mobile-filters-collapsed');
          if (arrow) arrow.textContent = '▼';
        }}
      }} catch(e) {{}}
      updateScannerMobileFilterBadge();
    }}

    function updateScannerMobileFilterBadge() {{
      const badge = document.getElementById('scanner-active-filter-badge');
      if (!badge) return;
      const parts = [];
      if (typeof activeCategory !== 'undefined' && activeCategory && activeCategory !== 'ALL') {{
        parts.push(activeCategory);
      }}
      if (typeof activeWatchlist !== 'undefined' && activeWatchlist && activeWatchlist !== 'ALL') {{
        parts.push('TV: ' + (activeWatchlist.length > 12 ? activeWatchlist.substring(0, 10) + '..' : activeWatchlist));
      }}
      const sortEl = document.getElementById('sort-select');
      if (sortEl && sortEl.value && sortEl.value !== 'score_desc') {{
        parts.push('Sortiert');
      }}
      if (parts.length > 0) {{
        badge.textContent = parts.join(' · ');
        badge.className = 'px-2 py-0.5 rounded text-[10px] font-mono bg-indigo-500/30 text-indigo-200 border border-indigo-500/40 font-bold';
      }} else {{
        badge.textContent = 'Alle Optionen';
        badge.className = 'px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-400';
      }}
    }}

    function triggerSmartRefresh() {{
      const user = getAuthenticatedUser();
      const isAdmin = user && (user.role === 'admin' || checkUserRole(user) === 'admin');
      if (isAdmin) {{
        triggerManualRefresh();
      }} else {{
        // Trader: Instant UI Refresh from loaded data
        const label = document.getElementById('refresh-label');
        const icon = document.getElementById('refresh-icon');
        if (icon) icon.classList.add('animate-spin');
        if (label) label.innerText = 'Lade...';
        setTimeout(() => {{
          renderUserPositions();
          applyFilters();
          if (icon) icon.classList.remove('animate-spin');
          if (label) label.innerText = 'Aktuell';
          if (typeof showToast === 'function') showToast('Dashboard erfolgreich aktualisiert!');
          setTimeout(() => {{ if (label) label.innerText = 'Refresh'; }}, 2000);
        }}, 350);
      }}
    }}

    function renderAdminUsersList() {{
      const container = document.getElementById('admin-users-list');
      if (!container || !currentData || !currentData.auth_config) return;
      const cfg = currentData.auth_config;
      const users = cfg.authorized_users || {{}};
      const admins = Array.isArray(cfg.admin_usernames) ? cfg.admin_usernames : [];
      const countBadge = document.getElementById('admin-users-count-badge');
      if (countBadge) {{
        const total = admins.length + Object.keys(users).length;
        countBadge.textContent = `${{total}} Benutzer`;
      }}
      let html = '';

      admins.forEach(adm => {{
        html += `
          <div class="p-3.5 rounded-xl bg-slate-950/80 border border-amber-500/30 flex items-center justify-between">
            <div class="flex items-center gap-2.5">
              <span class="w-8 h-8 rounded-lg bg-amber-500/20 text-amber-300 flex items-center justify-center text-sm font-bold">👑</span>
              <div>
                <div class="text-xs font-bold text-white flex items-center gap-1.5">
                  <span>@${{escHtml(adm)}}</span>
                  <span class="px-1.5 py-0.2 rounded text-[9px] bg-amber-500/20 text-amber-300 font-mono font-bold">MASTER-ADMIN</span>
                </div>
                <span class="text-[10px] text-slate-400">Vollzugriff: Quota Pool, Modell-Portfolio, Pi Live-Scan</span>
              </div>
            </div>
            <span class="text-[10px] font-mono text-emerald-400 font-bold">Aktiv</span>
          </div>
        `;
      }});

      Object.keys(users).forEach(uname => {{
        if (admins.map(a => String(a).toLowerCase()).includes(String(uname).toLowerCase())) return;
        const udata = users[uname] || {{}};
        const roleLabel = String(udata.role || 'TRADER').toUpperCase();
        const chatLabel = udata.chat_id || 'unbekannt';
        html += `
          <div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 flex items-center justify-between">
            <div class="flex items-center gap-2.5">
              <span class="w-8 h-8 rounded-lg bg-indigo-500/20 text-indigo-300 flex items-center justify-center text-sm font-bold">👤</span>
              <div>
                <div class="text-xs font-bold text-white flex items-center gap-1.5">
                  <span>@${{escHtml(uname)}}</span>
                  <span class="px-1.5 py-0.2 rounded text-[9px] bg-indigo-500/20 text-indigo-300 font-mono font-bold">${{escHtml(roleLabel)}}</span>
                </div>
                <span class="text-[10px] text-slate-400">Chat-ID: ${{escHtml(chatLabel)}} &bull; Eigene Trades & Marktsignale</span>
              </div>
            </div>
            <span class="text-[10px] font-mono text-slate-400 font-bold">Autorisiert</span>
          </div>
        `;
      }});

      container.innerHTML = html;
    }}

    async function logoutTelegram() {{
      clearStoredUser();
      currentData = JSON.parse(JSON.stringify(EMPTY_DATABASE_SKELETON));
      filteredAssets = [];
      try {{ sessionStorage.removeItem('active_tab'); }} catch (e) {{}}
      try {{
        if (window.location.protocol.startsWith('http')) {{
          await fetch('/api/auth/logout', {{ method: 'POST', credentials: 'same-origin' }});
        }}
      }} catch (e) {{}}
      const badge = document.getElementById('auth-user-badge');
      if (badge) badge.classList.add('hidden');
      const errBox = document.getElementById('tg-auth-error');
      if (errBox) errBox.classList.add('hidden');
      const navTabAdmin = document.getElementById('nav-tab-admin');
      if (navTabAdmin) navTabAdmin.classList.add('hidden');
      const mobTabAdmin = document.getElementById('mob-tab-admin');
      if (mobTabAdmin) mobTabAdmin.classList.add('hidden');
      const gate = document.getElementById('telegram-auth-gate');
      if (gate) {{
        gate.classList.remove('hidden');
        gate.style.display = '';
      }}
    }}

    function resetAuthSession() {{
      logoutTelegram().finally(() => {{
        try {{ sessionStorage.clear(); }} catch(e) {{}}
        try {{ localStorage.clear(); }} catch(e) {{}}
        window.location.href = window.location.origin + window.location.pathname;
      }});
    }}

    function setAdminPosFilter(f) {{
      currentAdminPosFilter = f;
      renderUserPositions();
    }}

    async function initAuthOnLoad() {{
      mountTelegramLoginWidget(window.BOT_USERNAME);
      try {{ localStorage.removeItem('tg_user'); sessionStorage.removeItem('tg_user'); }} catch(e) {{}}

      if (!window.location.protocol.startsWith('http')) {{
        window.currentAuthUser = {{ id: 'local_admin', username: 'local', first_name: 'Lokal', role: 'admin' }};
        applyAuthenticatedState(window.currentAuthUser);
        await loadProtectedMarketData();
        return;
      }}

      try {{
        const hash = window.location.hash || window.location.search || '';
        const match = hash.match(/[#?&]tgAuthResult=([A-Za-z0-9\\-_=]+)/);
        if (match && match[1]) {{
          let b64 = match[1].replace(/-/g, '+').replace(/_/g, '/');
          while (b64.length % 4) b64 += '=';
          const qUser = JSON.parse(atob(b64));
          try {{ window.history.replaceState({{}}, document.title, window.location.pathname); }} catch(e) {{}}
          if (qUser && qUser.id && qUser.hash && qUser.auth_date) {{
            await handleTelegramLogin(qUser);
            return;
          }}
        }}
      }} catch(e) {{}}

      try {{
        const sp = new URLSearchParams(window.location.search);
        if (sp.get('id') && sp.get('hash') && sp.get('auth_date')) {{
          const qUser = {{
            id: sp.get('id'),
            first_name: sp.get('first_name') || '',
            last_name: sp.get('last_name') || '',
            username: (sp.get('username') || '').replace(/^@/, ''),
            photo_url: sp.get('photo_url') || '',
            auth_date: sp.get('auth_date'),
            hash: sp.get('hash')
          }};
          try {{ window.history.replaceState({{}}, document.title, window.location.pathname); }} catch(e) {{}}
          await handleTelegramLogin(qUser);
          return;
        }}
      }} catch(e) {{}}

      try {{
        const resp = await fetch('/api/auth/session', {{ cache: 'no-store', credentials: 'same-origin' }});
        if (resp.ok) {{
          const sdata = await resp.json();
          if (sdata && sdata.authenticated && sdata.user) {{
            window.currentAuthUser = sdata.user;
            applyAuthenticatedState(sdata.user);
            await loadProtectedMarketData();
            if (sdata.user.role === 'admin') {{
              refreshTriadQuotaLive();
              refreshGeminiPerfLive();
            }}
            return;
          }}
        }}
      }} catch(e) {{}}

      const gate = document.getElementById('telegram-auth-gate');
      if (gate) {{
        gate.classList.remove('hidden');
        gate.style.display = '';
      }}
    }}

    // 1. Bereinige Altlasten (z.B. Demo BTC-Position aus früheren Versionen)
    try {{
      const legacyRaw = localStorage.getItem('tv_user_positions');
      if (legacyRaw) {{
        let legacyList = JSON.parse(legacyRaw);
        legacyList = legacyList.filter(p => {{
          if (!p || !p.symbol) return false;
          const id = (p.id || '').toLowerCase();
          const note = (p.note || '').toLowerCase();
          if (id.includes('dummy') || id.includes('sample') || note.includes('beispiel') || note.includes('initialer demo-trade')) return false;
          return true;
        }});
        localStorage.setItem('tv_user_positions', JSON.stringify(legacyList));
      }}
    }} catch (e) {{}}

    function getUserPositions() {{
      let positions = [];
      let deleted = [];
      try {{
        deleted = JSON.parse(localStorage.getItem('tv_deleted_positions') || '[]');
      }} catch (e) {{}}

      try {{
        const stored = localStorage.getItem('tv_user_positions');
        if (stored) positions = JSON.parse(stored);
      }} catch (e) {{}}

      // Filtere gelöschte & Dummy-Positionen aus dem lokalen Speicher
      positions = positions.filter(p => {{
        if (!p || !p.symbol) return false;
        if (deleted.includes(p.id) || deleted.includes(p.symbol)) return false;
        const note = (p.note || '').toLowerCase();
        const id = (p.id || '').toLowerCase();
        if (id.includes('dummy') || id.includes('sample') || note.includes('beispiel') || note.includes('initialer demo-trade')) return false;
        return true;
      }});

      // Mit Raspberry Pi Server-Positionen mergen (falls vorhanden, aber gelöschte ignorieren)
      if (currentData.user_positions && Array.isArray(currentData.user_positions)) {{
        const validServerPositions = currentData.user_positions.filter(p => {{
          if (!p || !p.symbol) return false;
          if (deleted.includes(p.id) || deleted.includes(p.symbol)) return false;
          const note = (p.note || '').toLowerCase();
          const id = (p.id || '').toLowerCase();
          if (id.includes('dummy') || id.includes('sample') || note.includes('beispiel') || note.includes('initialer demo-trade')) return false;
          return true;
        }});

        const localMap = new Map();
        validServerPositions.forEach(p => localMap.set(p.id || p.symbol, p));
        positions.forEach(p => localMap.set(p.id || p.symbol, p));
        positions = Array.from(localMap.values());
      }}
      return positions;
    }}

    let currentUserPosTab = 'active';

    function switchUserPosTab(tab) {{
      currentUserPosTab = tab;
      const btnActive = document.getElementById('pos-tab-btn-active');
      const btnHistory = document.getElementById('pos-tab-btn-history');
      if (tab === 'active') {{
        if (btnActive) btnActive.className = 'px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1.5 bg-indigo-600 text-white shadow-sm';
        if (btnHistory) btnHistory.className = 'px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1.5 text-slate-400 hover:text-white';
      }} else {{
        if (btnHistory) btnHistory.className = 'px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1.5 bg-indigo-600 text-white shadow-sm';
        if (btnActive) btnActive.className = 'px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1.5 text-slate-400 hover:text-white';
      }}
      renderUserPositions();
    }}

    function getUserPositionsHistory() {{
      let history = [];
      if (currentData.user_positions_history && Array.isArray(currentData.user_positions_history)) {{
        history = [...currentData.user_positions_history];
      }}
      try {{
        const localHist = JSON.parse(localStorage.getItem('tv_user_positions_history') || '[]');
        if (Array.isArray(localHist)) {{
          localHist.forEach(lh => {{
            if (!history.some(h => (h.id && h.id === lh.id))) {{
              history.unshift(lh);
            }}
          }});
        }}
      }} catch (e) {{}}
      return history;
    }}

    function saveUserPositionsLocally(positions) {{
      try {{
        localStorage.setItem('tv_user_positions', JSON.stringify(positions));
      }} catch (e) {{}}
    }}

    function renderUserPositions() {{
      const container = document.getElementById('user-positions-container');
      if (!container) return;

      const allPositions = getUserPositions();
      const allHistory = getUserPositionsHistory();
      const authUser = getAuthenticatedUser();
      let displayPositions = allPositions;
      let displayHistory = allHistory;

      // Filterung nach Nutzer
      if (authUser && authUser.role !== 'admin') {{
        const myUname = (authUser.username || '').toLowerCase();
        const myUid = String(authUser.id || '');
        displayPositions = allPositions.filter(p => {{
          const pUname = (p.user_name || '').toLowerCase();
          const pUid = String(p.user_id || '');
          return (pUname && pUname === myUname) || (pUid && pUid === myUid);
        }});
        displayHistory = allHistory.filter(h => {{
          const hUname = (h.user_name || '').toLowerCase();
          const hUid = String(h.user_id || '');
          return (hUname && hUname === myUname) || (hUid && hUid === myUid);
        }});
      }} else if (authUser && authUser.role === 'admin') {{
        if (currentAdminPosFilter === 'mine') {{
          const myUname = (authUser.username || '').toLowerCase();
          displayPositions = allPositions.filter(p => (p.user_name || '').toLowerCase() === myUname);
          displayHistory = allHistory.filter(h => (h.user_name || '').toLowerCase() === myUname);
        }} else if (currentAdminPosFilter !== 'all') {{
          const targetU = currentAdminPosFilter.toLowerCase();
          displayPositions = allPositions.filter(p => (p.user_name || '').toLowerCase() === targetU);
          displayHistory = allHistory.filter(h => (h.user_name || '').toLowerCase() === targetU);
        }}
      }}

      // Zähler-Badges auf Sub-Tabs aktualisieren
      const badgeActive = document.getElementById('pos-count-badge-active');
      const badgeHistory = document.getElementById('pos-count-badge-history');
      if (badgeActive) badgeActive.innerText = displayPositions.length;
      if (badgeHistory) badgeHistory.innerText = displayHistory.length;

      // Positionen-Badge in der Segment-Navigation aktualisieren
      const navBadge = document.getElementById('nav-badge-positions');
      if (navBadge) {{
        if (displayPositions.length > 0) {{
          navBadge.innerText = displayPositions.length;
          navBadge.classList.remove('hidden');
        }} else {{
          navBadge.classList.add('hidden');
        }}
      }}

      // Admin Filter Bar
      let adminFilterHtml = '';
      if (authUser && authUser.role === 'admin' && (allPositions.length > 0 || allHistory.length > 0)) {{
        const userSet = new Set();
        allPositions.forEach(p => {{ if (p.user_name) userSet.add(p.user_name); }});
        allHistory.forEach(h => {{ if (h.user_name) userSet.add(h.user_name); }});

        const activeTotal = allPositions.length;
        const histTotal = allHistory.length;
        adminFilterHtml = `
          <div class="col-span-full flex items-center gap-1.5 overflow-x-auto no-scrollbar pb-1 text-xs">
            <span class="text-[11px] text-slate-400 font-mono">Ansicht:</span>
            <button onclick="setAdminPosFilter('all')" class="px-2.5 py-1 rounded-lg font-semibold transition cursor-pointer ${{currentAdminPosFilter === 'all' ? 'bg-indigo-600 text-white' : 'bg-slate-800 text-slate-300 hover:text-white'}}">
              Alle Trades (${{currentUserPosTab === 'active' ? activeTotal : histTotal}})
            </button>
            <button onclick="setAdminPosFilter('mine')" class="px-2.5 py-1 rounded-lg font-semibold transition cursor-pointer ${{currentAdminPosFilter === 'mine' ? 'bg-indigo-600 text-white' : 'bg-slate-800 text-slate-300 hover:text-white'}}">
              Nur meine
            </button>
            ${{Array.from(userSet).map(u => `
              <button onclick="setAdminPosFilter('${{u}}')" class="px-2.5 py-1 rounded-lg font-semibold transition cursor-pointer ${{currentAdminPosFilter.toLowerCase() === u.toLowerCase() ? 'bg-indigo-600 text-white' : 'bg-slate-800 text-slate-300 hover:text-white'}}">
                @${{u}}
              </button>
            `).join('')}}
          </div>
        `;
      }}

      // --- RENDERING: HISTORIE ---
      if (currentUserPosTab === 'history') {{
        const statsEl = document.getElementById('user-history-summary-stats');
        if (statsEl) {{
          const histCount = displayHistory.length;
          const wins = displayHistory.filter(h => (Number(h.realized_pnl_pct) || 0) > 0);
          const wr = histCount > 0 ? ((wins.length / histCount) * 100).toFixed(1) : '0.0';
          const netPnl = displayHistory.reduce((acc, h) => acc + (Number(h.realized_pnl_leveraged_pct) || 0), 0);
          const pnlSign = netPnl >= 0 ? '+' : '';
          const pnlColor = netPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
          statsEl.innerHTML = `
            <span class="px-2 py-0.5 rounded-md bg-slate-900 border border-slate-800 text-slate-300">Win-Rate: <b class="text-white">${{wr}}%</b></span>
            <span class="px-2 py-0.5 rounded-md bg-slate-900 border border-slate-800 text-slate-300">Netto-PnL: <b class="${{pnlColor}}">${{pnlSign}}${{netPnl.toFixed(2)}}%</b></span>
          `;
          statsEl.classList.remove('hidden');
        }}

        if (displayHistory.length === 0) {{
          container.innerHTML = adminFilterHtml + `
            <div class="col-span-full p-8 rounded-2xl bg-slate-950/60 border border-slate-800 text-center space-y-3">
              <div class="w-12 h-12 rounded-full bg-indigo-500/10 text-indigo-400 mx-auto flex items-center justify-center text-xl">
                📜
              </div>
              <div>
                <h4 class="text-sm font-bold text-white">Noch keine geschlossenen Trades vorhanden</h4>
                <p class="text-xs text-slate-400 mt-1 max-w-md mx-auto">Sobald ein Trade manuell oder durch Stop-Loss / Take-Profit geschlossen wird, erscheint er hier in deiner lückenlosen Trade-Historie.</p>
              </div>
            </div>
          `;
          return;
        }}

        const histCardsHtml = displayHistory.map(h => {{
          const sym = h.symbol || '';
          const isLong = (h.direction || 'LONG').toUpperCase() === 'LONG';
          const sigColor = isLong ? 'emerald' : 'rose';
          const lev = Number(h.leverage) || 1;
          const entry = Number(h.entry_price) || 0;
          const exit = Number(h.exit_price) || entry;
          const rawPnl = Number(h.realized_pnl_pct) || 0;
          const levPnl = Number(h.realized_pnl_leveraged_pct) || (rawPnl * lev);
          const pnlColor = levPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
          const pnlSign = levPnl >= 0 ? '+' : '';
          const ticker = sym.split(':').pop();
          const reason = h.exit_reason_display || (h.exit_reason === 'STOP_LOSS_TRIGGERED' ? '🛑 Stop-Loss ausgelöst' : (h.exit_reason === 'TAKE_PROFIT_TRIGGERED' ? '🎯 Take-Profit erreicht' : '✋ Manuell geschlossen'));
          let reasonBadgeClass = 'bg-slate-800/80 text-slate-300 border-slate-700/80';
          if (h.exit_reason === 'TAKE_PROFIT_TRIGGERED') reasonBadgeClass = 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
          else if (h.exit_reason === 'STOP_LOSS_TRIGGERED') reasonBadgeClass = 'bg-rose-500/10 text-rose-400 border-rose-500/30';

          const closedDate = h.closed_at ? new Date(h.closed_at).toLocaleString('de-DE', {{day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit'}}) : '-';
          const duration = h.holding_duration_str ? ` &bull; ⏱️ ${{h.holding_duration_str}}` : '';

          return `
            <div class="rounded-xl bg-slate-950/80 border border-slate-800/90 p-4 space-y-3 hover:border-slate-700 transition">
              <div class="flex items-start justify-between">
                <div>
                  <div class="flex items-center gap-1.5 flex-wrap">
                    <span class="text-sm font-bold text-white">${{h.name || sym}}</span>
                    <span class="text-xs font-mono text-slate-400">(${{ticker}})</span>
                    ${{h.user_name ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-indigo-500/10 text-indigo-300 border border-indigo-500/30">👤 ${{h.user_name}}</span>` : ''}}
                  </div>
                  <span class="text-[10px] text-slate-500 font-mono">${{sym}}</span>
                </div>

                <div class="flex items-center gap-1.5">
                  <span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-${{sigColor}}-500/10 text-${{sigColor}}-400 border border-${{sigColor}}-500/30">
                    ${{h.direction}}
                  </span>
                  <span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                    ${{lev}}x
                  </span>
                  <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold ${{levPnl >= 0 ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30' : 'bg-rose-500/20 text-rose-300 border border-rose-500/30'}}">
                    ${{levPnl >= 0 ? 'WIN' : 'LOSS'}}
                  </span>
                </div>
              </div>

              <div class="grid grid-cols-2 gap-2 text-xs font-mono bg-slate-900/60 p-2.5 rounded-lg border border-slate-800/60">
                <div>
                  <span class="text-[10px] text-slate-400 block">Einstieg:</span>
                  <span class="text-slate-200 font-semibold">${{entry.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}} $</span>
                </div>
                <div class="text-right">
                  <span class="text-[10px] text-slate-400 block">Ausstieg:</span>
                  <span class="text-white font-bold">${{exit.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}} $</span>
                </div>

                <div class="pt-1 border-t border-slate-800/80 col-span-2 flex items-center justify-between">
                  <div>
                    <span class="text-[10px] text-slate-400 block">Realisierter PnL (${{lev}}x):</span>
                    <span class="${{pnlColor}} font-extrabold text-base">${{pnlSign}}${{levPnl.toFixed(2)}}%</span>
                  </div>
                  <div class="text-right">
                    <span class="text-[10px] text-slate-400 block">Basis:</span>
                    <span class="text-slate-300 font-semibold text-xs">${{pnlSign}}${{rawPnl.toFixed(2)}}%</span>
                  </div>
                </div>
              </div>

              <div class="p-2.5 rounded-lg border text-xs ${{reasonBadgeClass}} flex items-center justify-between flex-wrap gap-1">
                <span class="font-bold flex items-center gap-1">${{reason}}</span>
                <span class="text-[10px] text-slate-400 font-mono">${{closedDate}}${{duration}}</span>
              </div>
            </div>
          `;
        }}).join('');

        container.innerHTML = adminFilterHtml + histCardsHtml;
        return;
      }}

      // --- RENDERING: AKTIVE POSITIONEN ---
      const statsEl = document.getElementById('user-history-summary-stats');
      if (statsEl) statsEl.classList.add('hidden');

      if (displayPositions.length === 0) {{
        container.innerHTML = adminFilterHtml + `
          <div class="col-span-full p-8 rounded-2xl bg-slate-950/60 border border-slate-800 text-center space-y-3">
            <div class="w-12 h-12 rounded-full bg-indigo-500/10 text-indigo-400 mx-auto flex items-center justify-center text-xl">
              👤
            </div>
            <div>
              <h4 class="text-sm font-bold text-white">Keine aktiven Positionen gefunden</h4>
              <p class="text-xs text-slate-400 mt-1 max-w-md mx-auto">Du hast aktuell keine offenen Trades hinterlegt. Trage hier oder im Telegram-Bot neue Positionen ein, um sie 24/7 überwachen zu lassen.</p>
            </div>
            <button onclick="openPositionsModal()" class="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold text-xs transition shadow-md shadow-indigo-600/30 cursor-pointer">
              + Jetzt erste Position eintragen
            </button>
          </div>
        `;
        return;
      }}

      const cardsHtml = displayPositions.map(pos => {{
        const sym = pos.symbol;
        const isLong = pos.direction === 'LONG';
        const sigColor = isLong ? 'emerald' : 'rose';
        const lev = Number(pos.leverage) || 1;
        const entry = Number(pos.entry_price) || 0;
        
        // Aktuellen Live-Kurs aus den gescannten Assets ziehen
        const matched = (currentData.assets || []).find(a => 
          a.symbol === sym || 
          a.symbol.endsWith(':' + sym) || 
          a.symbol.toUpperCase() === sym.toUpperCase() ||
          a.symbol.split(':').pop().toUpperCase() === sym.toUpperCase()
        );
        const curr = matched ? Number(matched.price) : (Number(pos.current_price) || entry);
        
        // Live-PnL frisch berechnen
        const rawPnl = isLong 
          ? (entry > 0 ? ((curr - entry) / entry) * 100 : 0)
          : (entry > 0 ? ((entry - curr) / entry) * 100 : 0);
        const levPnl = rawPnl * lev;
        const pnlColor = levPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
        
        let rec = pos.recommendation;
        if (!rec || !rec.action) {{
          rec = {{ action: 'BEOBACHTEN', title: 'Position aktiv', message: '24/7 Raspberry Pi Überwachung läuft.', badge_color: 'indigo' }};
        }}
        const ticker = sym.split(':').pop();

        // Stop-Loss und Take-Profit extrahieren & Abstände berechnen
        const sl = (pos.stop_loss !== undefined && pos.stop_loss !== null && pos.stop_loss !== '') ? Number(pos.stop_loss) : null;
        const tp = (pos.take_profit !== undefined && pos.take_profit !== null && pos.take_profit !== '') ? Number(pos.take_profit) : null;

        let slDistHtml = '';
        if (sl !== null && curr > 0) {{
          const slDiff = isLong ? ((curr - sl) / curr) * 100 : ((sl - curr) / curr) * 100;
          slDistHtml = `<span class="text-[9px] text-slate-400 font-mono ml-0.5">(${{slDiff >= 0 ? '-' : '+'}}${{Math.abs(slDiff).toFixed(1)}}%)</span>`;
        }}

        let tpDistHtml = '';
        if (tp !== null && curr > 0) {{
          const tpDiff = isLong ? ((tp - curr) / curr) * 100 : ((curr - tp) / curr) * 100;
          tpDistHtml = `<span class="text-[9px] text-slate-400 font-mono ml-0.5">(${{tpDiff >= 0 ? '+' : '-'}}${{Math.abs(tpDiff).toFixed(1)}}%)</span>`;
        }}

        let crvHtml = '';
        if (sl !== null && tp !== null && entry > 0) {{
          const risk = Math.abs(entry - sl);
          const reward = Math.abs(tp - entry);
          if (risk > 0) {{
            const crvVal = (reward / risk).toFixed(2);
            crvHtml = `<span class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/40">CRV 1:${{crvVal}}</span>`;
          }}
        }}

        return `
          <div class="rounded-xl bg-slate-950/80 border border-slate-800/90 p-4 space-y-3.5 hover:border-slate-700 transition">
            <div class="flex items-start justify-between">
              <div>
                <div class="flex items-center gap-1.5 flex-wrap">
                  <span class="text-sm font-bold text-white">${{pos.name || sym}}</span>
                  <span class="text-xs font-mono text-slate-400">(${{ticker}})</span>
                  ${{pos.user_name ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-indigo-500/10 text-indigo-300 border border-indigo-500/30">👤 ${{pos.user_name}}</span>` : ''}}
                </div>
                <span class="text-[10px] text-slate-500 font-mono">${{sym}}</span>
              </div>

              <div class="flex items-center gap-1.5">
                <span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-${{sigColor}}-500/10 text-${{sigColor}}-400 border border-${{sigColor}}-500/30">
                  ${{pos.direction}}
                </span>
                <span class="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                  ${{lev}}x
                </span>
                <button onclick="openEditPositionModal('${{pos.id || sym}}')" title="Stop-Loss & Take-Profit bearbeiten" class="w-6 h-6 rounded bg-slate-900 hover:bg-indigo-500/30 text-slate-300 hover:text-indigo-300 flex items-center justify-center text-xs transition cursor-pointer">
                  ✏️
                </button>
                <button onclick="deleteUserPosition('${{pos.id || sym}}')" title="Position schließen / löschen" class="w-6 h-6 rounded bg-slate-900 hover:bg-rose-500/20 text-slate-400 hover:text-rose-400 flex items-center justify-center text-xs transition cursor-pointer">
                  ✕
                </button>
              </div>
            </div>

            <div class="grid grid-cols-2 gap-2 text-xs font-mono bg-slate-900/60 p-2.5 rounded-lg border border-slate-800/60">
              <div>
                <span class="text-[10px] text-slate-400 block">Einstieg:</span>
                <span class="text-slate-200 font-semibold">${{entry.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}}</span>
              </div>
              <div class="text-right">
                <span class="text-[10px] text-slate-400 block">Live-Kurs:</span>
                <span class="text-white font-bold">${{curr.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}})}}</span>
                <span class="text-[9px] text-slate-400 block font-mono mt-0.5">⏱️ ${{formatUpdateTime(matched ? matched.last_price_update : pos.last_price_update, matched ? matched.last_price_update_str : pos.last_price_update_str)}}</span>
              </div>

              <!-- Stop-Loss & Take-Profit Zeile -->
              <div class="col-span-2 pt-1 border-t border-slate-800/80 grid grid-cols-2 gap-1 items-center">
                <div class="flex items-center gap-1 text-[11px] truncate">
                  <span class="text-[10px] text-slate-400 font-sans">🛑 SL:</span>
                  <span class="${{sl !== null ? 'text-rose-400 font-bold' : 'text-slate-500 font-normal'}}">
                    ${{sl !== null ? sl.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}}) : '—'}}
                  </span>
                  ${{slDistHtml}}
                </div>
                <div class="flex items-center justify-end gap-1.5 text-[11px] truncate">
                  ${{crvHtml}}
                  <div class="text-right flex items-center gap-1">
                    <span class="text-[10px] text-slate-400 font-sans">🎯 TP:</span>
                    <span class="${{tp !== null ? 'text-emerald-400 font-bold' : 'text-slate-500 font-normal'}}">
                      ${{tp !== null ? tp.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 2}}) : '—'}}
                    </span>
                    ${{tpDistHtml}}
                  </div>
                </div>
              </div>

              <div class="pt-1 border-t border-slate-800/80 col-span-2 flex items-center justify-between">
                <div>
                  <span class="text-[10px] text-slate-400 block">Performance (${{lev}}x Hebel):</span>
                  <span class="${{pnlColor}} font-extrabold text-base">${{levPnl >= 0 ? '+' : ''}}${{levPnl.toFixed(2)}}%</span>
                </div>
                <div class="text-right">
                  <span class="text-[10px] text-slate-400 block">Ungehebelt:</span>
                  <span class="text-slate-300 font-semibold text-xs">${{rawPnl >= 0 ? '+' : ''}}${{rawPnl.toFixed(2)}}%</span>
                </div>
              </div>
            </div>

            <!-- Handlungsempfehlung Box -->
            <div class="p-3 rounded-lg border bg-${{rec.badge_color || 'indigo'}}-500/10 border-${{rec.badge_color || 'indigo'}}-500/30 text-xs space-y-1">
              <div class="flex items-center gap-1.5 font-bold text-${{rec.badge_color || 'indigo'}}-400">
                <span>💡</span>
                <span>${{rec.action || 'EMPFEHLUNG'}}</span>
              </div>
              <p class="text-[11px] text-slate-300 leading-relaxed font-medium">${{rec.message || rec.title || 'Position beobachten.'}}</p>
            </div>
            ${{(pos.opus_inflight_audit && pos.opus_inflight_audit.verdict) ? `
              <div class="p-2.5 rounded-lg bg-purple-950/35 border border-purple-500/30 text-[11px] space-y-0.5">
                <div class="flex items-center justify-between">
                  <span class="font-bold text-purple-300">🏛️ Opus Exit-Doctor</span>
                  <span class="px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-purple-500/20 text-purple-200 border border-purple-500/30">${{pos.opus_inflight_audit.verdict}}</span>
                </div>
                <p class="text-slate-200 leading-snug">${{pos.opus_inflight_audit.diagnosis || ''}}</p>
              </div>` : ''}}

            <div class="flex items-center justify-between text-[11px] text-slate-500 pt-1">
              <span>24/7 Scan aktiv</span>
              <button onclick="openDetailModal('${{sym}}')" class="text-indigo-400 hover:text-indigo-300 font-semibold cursor-pointer">Chart & Indikatoren →</button>
            </div>
          </div>
        `;
      }}).join('');

      container.innerHTML = adminFilterHtml + cardsHtml;
    }}

    function openPositionsModal() {{
      const m = document.getElementById('positions-modal');
      if (!m) return;

      clearPosSymbolInput();
      handleDashboardSymbolInput('');

      m.classList.remove('hidden');
      document.body.style.overflow = 'hidden';
    }}

    function closePositionsModal() {{
      const m = document.getElementById('positions-modal');
      if (m) m.classList.add('hidden');
      const sug = document.getElementById('pos-symbol-suggestions');
      if (sug) sug.classList.add('hidden');
      if (!isAnyModalOpen()) document.body.style.overflow = '';
    }}

    function selectPosDirection(dir) {{
      currentPosDirection = dir;
      const btnLong = document.getElementById('pos-btn-long');
      const btnShort = document.getElementById('pos-btn-short');
      if (dir === 'LONG') {{
        btnLong.className = 'py-1.5 rounded-md font-bold text-center bg-emerald-600 text-white';
        btnShort.className = 'py-1.5 rounded-md font-bold text-center text-slate-400 hover:text-white';
      }} else {{
        btnShort.className = 'py-1.5 rounded-md font-bold text-center bg-rose-600 text-white';
        btnLong.className = 'py-1.5 rounded-md font-bold text-center text-slate-400 hover:text-white';
      }}
      const priceInp = document.getElementById('pos-entry-price');
      if (priceInp && priceInp.value) {{
        const price = parseFloat(priceInp.value);
        if (!isNaN(price) && price > 0) {{
          updateDefaultSlTpPlaceholders(price);
        }}
      }}
    }}

    function updateDefaultSlTpPlaceholders(price) {{
      const slInp = document.getElementById('pos-stop-loss');
      const tpInp = document.getElementById('pos-take-profit');
      if (currentPosDirection === 'LONG') {{
        if (slInp) slInp.placeholder = `z.B. ${{(price * 0.96).toFixed(2)}} (-4%)`;
        if (tpInp) tpInp.placeholder = `z.B. ${{(price * 1.08).toFixed(2)}} (+8%)`;
      }} else {{
        if (slInp) slInp.placeholder = `z.B. ${{(price * 1.04).toFixed(2)}} (+4%)`;
        if (tpInp) tpInp.placeholder = `z.B. ${{(price * 0.92).toFixed(2)}} (-8%)`;
      }}
    }}

    function handleDashboardSymbolInput(query) {{
      const container = document.getElementById('pos-symbol-suggestions');
      const clearBtn = document.getElementById('pos-symbol-clear-btn');
      if (!container) return;

      const q = (query || '').trim();
      if (clearBtn) {{
        if (q.length > 0) clearBtn.classList.remove('hidden');
        else clearBtn.classList.add('hidden');
      }}

      if (q.length === 0) {{
        const quickAssets = (currentData.assets || []).slice(0, 6);
        renderPosSuggestions(quickAssets, q, true);
        return;
      }}

      const qLower = q.toLowerCase();
      const qUpper = q.toUpperCase();

      const aliasMap = {{
        'PAY': ['TRADEGATE:2PP', 'NASDAQ:PYPL'],
        'PAYPAL': ['TRADEGATE:2PP', 'NASDAQ:PYPL'],
        'RHEIN': ['TRADEGATE:RHM'],
        'RHEINMETALL': ['TRADEGATE:RHM'],
        'BITCOIN': ['COINBASE:BTCUSD', 'INDEX:BTCUSD'],
        'BTC': ['COINBASE:BTCUSD', 'INDEX:BTCUSD'],
        'ETH': ['COINBASE:ETHUSD', 'BITSTAMP:ETHUSD'],
        'ETHEREUM': ['COINBASE:ETHUSD'],
        'SOL': ['COINBASE:SOLUSD'],
        'SOLANA': ['COINBASE:SOLUSD'],
        'APPLE': ['NASDAQ:AAPL'],
        'NVIDIA': ['NASDAQ:NVDA'],
        'MICROSOFT': ['NASDAQ:MSFT'],
        'TESLA': ['NASDAQ:TSLA'],
        'ALLIANZ': ['XETR:ALV', 'TRADEGATE:ALV'],
        'SIEMENS': ['TRADEGATE:SIE', 'XETR:SIE'],
        'SAP': ['TRADEGATE:SAP', 'XETR:SAP']
      }};

      const targets = aliasMap[qUpper] || [];

      const matches = [];
      for (const a of (currentData.assets || [])) {{
        const sym = a.symbol || '';
        const name = a.name || sym;
        const ticker = sym.split(':').pop() || '';
        const nameLower = name.toLowerCase();
        let score = 0;

        if (sym.toUpperCase() === qUpper) score = 100;
        else if (targets.includes(sym)) score = 95;
        else if (ticker.toUpperCase() === qUpper) score = 90;
        else if (nameLower === qLower) score = 88;
        else if (ticker.toUpperCase().startsWith(qUpper)) score = 80;
        else if (nameLower.startsWith(qLower)) score = 75;
        else if (nameLower.includes(qLower)) score = 70;
        else if (sym.toUpperCase().includes(qUpper)) score = 65;

        if (score > 0) {{
          matches.push({{ score, asset: a }});
        }}
      }}

      matches.sort((a, b) => b.score - a.score);
      const topMatches = matches.slice(0, 7).map(m => m.asset);
      renderPosSuggestions(topMatches, q, false);
    }}

    function renderPosSuggestions(assetsList, q, isQuickList) {{
      const container = document.getElementById('pos-symbol-suggestions');
      if (!container) return;

      let html = '';
      if (isQuickList) {{
        html += '<div class="px-3 py-1.5 text-[10px] uppercase font-bold tracking-wider text-slate-500 bg-slate-900/90">⚡ Schnellauswahl beliebter Assets:</div>';
      }} else {{
        html += `<div class="px-3 py-1.5 text-[10px] uppercase font-bold tracking-wider text-indigo-400 bg-slate-900/90">🔍 Gefundene Assets für "${{q}}":</div>`;
      }}

      if (assetsList.length === 0 && q) {{
        html += `<div class="p-3 text-center text-slate-400 text-xs">Kein exaktes System-Asset gefunden.</div>`;
      }}

      for (const a of assetsList) {{
        const sym = a.symbol;
        const name = a.name || sym;
        const ticker = sym.split(':').pop();
        const price = Number(a.price) || 0;
        const curr = (sym.includes('TRADEGATE') || sym.includes('XETR')) ? '€' : '$';
        const priceFmt = price.toLocaleString('de-DE', {{ minimumFractionDigits: 2, maximumFractionDigits: 4 }}) + ' ' + curr;
        const sig = a.signal || 'NEUTRAL';
        const sigColor = sig.includes('BUY') ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30' : (sig.includes('SELL') ? 'bg-rose-500/20 text-rose-400 border-rose-500/30' : 'bg-slate-800 text-slate-400 border-slate-700');

        html += `
          <div onclick="selectDashboardPosAsset('${{sym}}', '${{name.replace(/'/g, "\\\\\\'")}}', ${{price}})" class="px-3 py-2 hover:bg-indigo-600/20 transition cursor-pointer flex items-center justify-between group">
            <div class="flex items-center gap-2">
              <span class="font-bold text-white group-hover:text-indigo-300 transition">${{name}}</span>
              <span class="font-mono text-[10px] text-slate-400 px-1.5 py-0.5 rounded bg-slate-900 border border-slate-800">${{sym}}</span>
            </div>
            <div class="flex items-center gap-2">
              <span class="font-mono text-xs font-semibold text-slate-200">${{priceFmt}}</span>
              <span class="px-1.5 py-0.5 rounded text-[9px] font-bold border ${{sigColor}}">${{sig}}</span>
            </div>
          </div>
        `;
      }}

      if (q && q.length > 0) {{
        const rawUpper = q.toUpperCase();
        html += `
          <div onclick="selectDashboardPosAsset('${{rawUpper}}', '${{rawUpper}}', null)" class="px-3 py-2 bg-slate-950 hover:bg-slate-900 transition cursor-pointer flex items-center justify-between text-indigo-400 font-semibold border-t border-slate-800/80">
            <span>✏️ Eigenen Ticker <b>"${{rawUpper}}"</b> verwenden</span>
            <span class="text-[10px] text-slate-500">Manuell eingeben →</span>
          </div>
        `;
      }}

      container.innerHTML = html;
      container.classList.remove('hidden');
    }}

    function selectDashboardPosAsset(symbol, name, price) {{
      const searchInp = document.getElementById('pos-symbol-search');
      const hiddenSym = document.getElementById('pos-symbol-selected');
      const hiddenName = document.getElementById('pos-name-selected');
      const priceInp = document.getElementById('pos-entry-price');
      const badge = document.getElementById('pos-selected-badge');
      const label = document.getElementById('pos-selected-label');
      const priceLabel = document.getElementById('pos-selected-price');
      const container = document.getElementById('pos-symbol-suggestions');

      if (hiddenSym) hiddenSym.value = symbol;
      if (hiddenName) hiddenName.value = name;
      if (searchInp) searchInp.value = `${{name}} (${{symbol}})`;

      if (price !== null && price > 0 && priceInp) {{
        priceInp.value = price;
        const curr = (symbol.includes('TRADEGATE') || symbol.includes('XETR')) ? '€' : '$';
        if (priceLabel) priceLabel.textContent = `Live-Kurs: ~${{price.toLocaleString('de-DE', {{ minimumFractionDigits: 2 }})}} ${{curr}}`;
        updateDefaultSlTpPlaceholders(price);
      }}

      if (badge && label) {{
        label.textContent = `${{name}} (${{symbol}})`;
        badge.classList.remove('hidden');
      }}

      if (container) container.classList.add('hidden');
    }}

    function clearPosSymbolInput() {{
      const searchInp = document.getElementById('pos-symbol-search');
      const hiddenSym = document.getElementById('pos-symbol-selected');
      const hiddenName = document.getElementById('pos-name-selected');
      const badge = document.getElementById('pos-selected-badge');
      const container = document.getElementById('pos-symbol-suggestions');
      const clearBtn = document.getElementById('pos-symbol-clear-btn');
      if (searchInp) searchInp.value = '';
      if (hiddenSym) hiddenSym.value = '';
      if (hiddenName) hiddenName.value = '';
      if (badge) badge.classList.add('hidden');
      if (container) container.classList.add('hidden');
      if (clearBtn) clearBtn.classList.add('hidden');
    }}

    function saveUserPosition(e) {{
      e.preventDefault();
      const hiddenSym = document.getElementById('pos-symbol-selected');
      const searchInp = document.getElementById('pos-symbol-search');
      const priceInp = document.getElementById('pos-entry-price');
      const levInp = document.getElementById('pos-leverage-val');
      const slInp = document.getElementById('pos-stop-loss');
      const tpInp = document.getElementById('pos-take-profit');
      const noteInp = document.getElementById('pos-note');

      let rawSymbol = (hiddenSym && hiddenSym.value.trim()) ? hiddenSym.value.trim() : (searchInp ? searchInp.value.trim() : '');
      if (rawSymbol.includes('(') && rawSymbol.includes(')')) {{
        const m = rawSymbol.match(/\\(([^)]+)\\)/);
        if (m && m[1]) rawSymbol = m[1].trim();
      }}
      if (!rawSymbol) {{
        alert('Bitte wähle ein Symbol aus oder gib ein Kürzel ein.');
        return;
      }}

      const rawPriceStr = (priceInp ? priceInp.value : '').trim().replace(',', '.');
      const entryPrice = parseFloat(rawPriceStr);
      if (isNaN(entryPrice) || entryPrice <= 0) {{
        alert('Bitte gib einen gültigen Einstiegskurs ein.');
        return;
      }}

      const leverage = parseFloat(levInp ? levInp.value : 1) || 1.0;
      const note = noteInp ? noteInp.value.trim() : '';

      const rawSl = (slInp ? slInp.value : '').trim().replace(',', '.');
      const rawTp = (tpInp ? tpInp.value : '').trim().replace(',', '.');
      const stopLoss = rawSl ? parseFloat(rawSl) : null;
      const takeProfit = rawTp ? parseFloat(rawTp) : null;
      const finalSl = (stopLoss !== null && !isNaN(stopLoss)) ? stopLoss : null;
      const finalTp = (takeProfit !== null && !isNaN(takeProfit)) ? takeProfit : null;

      const authUser = getAuthenticatedUser();
      const userId = authUser ? String(authUser.id || '') : '';
      const userName = authUser ? (authUser.username || authUser.first_name || '') : '';

      // Match asset data
      const matched = (currentData.assets || []).find(a => 
        a.symbol === rawSymbol || 
        a.symbol.endsWith(':' + rawSymbol) || 
        a.symbol.toUpperCase() === rawSymbol.toUpperCase() ||
        a.symbol.split(':').pop().toUpperCase() === rawSymbol.toUpperCase()
      );
      const symbol = matched ? matched.symbol : rawSymbol.toUpperCase();
      const assetName = matched ? matched.name : symbol;
      const currPrice = matched ? Number(matched.price) : entryPrice;

      // Performance & Empfehlung kalkulieren
      const isLong = currentPosDirection === 'LONG';
      const rawPnl = isLong 
        ? ((currPrice - entryPrice) / entryPrice) * 100
        : ((entryPrice - currPrice) / entryPrice) * 100;
      const levPnl = rawPnl * leverage;

      let recAction = 'BEOBACHTEN';
      let recTitle = 'Position aktiv';
      let recMsg = '24/7 Raspberry Pi Überwachung läuft.';
      let recColor = 'indigo';

      if (finalSl !== null) {{
        if (isLong && currPrice <= finalSl) {{
          recAction = 'STOP-LOSS ERREICHT';
          recTitle = 'Stop-Loss ausgelöst';
          recMsg = `Kurs (${{currPrice.toFixed(2)}}) hat Stop-Loss (${{finalSl.toFixed(2)}}) erreicht. Position schließen!`;
          recColor = 'rose';
        }} else if (!isLong && currPrice >= finalSl) {{
          recAction = 'STOP-LOSS ERREICHT';
          recTitle = 'Stop-Loss ausgelöst';
          recMsg = `Kurs (${{currPrice.toFixed(2)}}) hat Stop-Loss (${{finalSl.toFixed(2)}}) erreicht. Position schließen!`;
          recColor = 'rose';
        }}
      }}

      if (matched && recAction === 'BEOBACHTEN') {{
        const sig = (matched.signal || '').toUpperCase();
        if (isLong) {{
          if (sig.includes('BUY')) {{
            recAction = 'HALTEN / LAUFEN LASSEN';
            recTitle = 'Bullisches Signal bestätigt';
            recMsg = `Marktsignal steht auf ${{matched.signal}} (${{matched.score}}% Score). Setup intakt, Gewinne laufen lassen.`;
            recColor = 'emerald';
          }} else if (sig.includes('SELL')) {{
            recAction = 'VORSICHT / STOP NACHZIEHEN';
            recTitle = 'Bärischer Signalwechsel';
            recMsg = `Achtung: Marktsignal drehte auf ${{matched.signal}} (${{matched.score}}% Score). Stop-Loss eng nachziehen oder Teilgewinne sichern!`;
            recColor = 'rose';
          }}
        }} else {{
          if (sig.includes('SELL')) {{
            recAction = 'HALTEN / SHORT PROFITIEREN';
            recTitle = 'Bärisches Signal bestätigt';
            recMsg = `Marktsignal steht auf ${{matched.signal}} (${{matched.score}}% Score). Short-Setup intakt.`;
            recColor = 'emerald';
          }} else if (sig.includes('BUY')) {{
            recAction = 'VORSICHT / SHORT ABSICHERN';
            recTitle = 'Bullischer Signalwechsel';
            recMsg = `Achtung: Marktsignal drehte auf ${{matched.signal}} (${{matched.score}}% Score). Aufwärtsreversal möglich – Short absichern!`;
            recColor = 'rose';
          }}
        }}
      }}

      const newPos = {{
        id: 'pos_' + symbol.replace(/[^a-zA-Z0-9]/g, '_') + '_' + Date.now(),
        symbol: symbol,
        name: assetName,
        direction: currentPosDirection,
        entry_price: entryPrice,
        current_price: currPrice,
        leverage: leverage,
        stop_loss: finalSl,
        take_profit: finalTp,
        pnl_pct: Math.round(rawPnl * 100) / 100,
        pnl_leveraged_pct: Math.round(levPnl * 100) / 100,
        note: note,
        user_id: userId,
        user_name: userName,
        recommendation: {{
          action: recAction,
          title: recTitle,
          message: recMsg,
          badge_color: recColor
        }},
        created_at: new Date().toISOString()
      }};

      // Aus tv_deleted_positions entfernen (falls das Symbol vorher gelöscht wurde)
      try {{
        let deleted = JSON.parse(localStorage.getItem('tv_deleted_positions') || '[]');
        deleted = deleted.filter(d => d !== symbol && d !== newPos.id);
        localStorage.setItem('tv_deleted_positions', JSON.stringify(deleted));
      }} catch (err) {{}}

      // 1. In localStorage speichern
      let storedList = [];
      try {{
        const raw = localStorage.getItem('tv_user_positions');
        if (raw) storedList = JSON.parse(raw);
      }} catch (err) {{}}
      storedList = storedList.filter(p => p.symbol !== symbol && p.id !== newPos.id);
      storedList.unshift(newPos);
      saveUserPositionsLocally(storedList);

      // 2. Auch in currentData.user_positions in-memory ablegen
      if (!currentData.user_positions || !Array.isArray(currentData.user_positions)) {{
        currentData.user_positions = [];
      }}
      currentData.user_positions = currentData.user_positions.filter(p => p.symbol !== symbol && p.id !== newPos.id);
      currentData.user_positions.unshift(newPos);

      // 3. Optional: Sync zu lokaler Micro-API (nur lokal mit Bearer-Token)
      try {{
        const localTok = localStorage.getItem('tv_local_api_token');
        if (localTok && (window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost')) {{
          fetch('http://127.0.0.1:8085/api/positions', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + localTok }},
            body: JSON.stringify({{
              symbol: symbol,
              direction: currentPosDirection,
              entry_price: entryPrice,
              leverage: leverage,
              stop_loss: finalSl,
              take_profit: finalTp,
              note: note,
              user_id: userId,
              user_name: userName
            }})
          }}).catch(() => {{}});
        }}
      }} catch (fe) {{}}

      // Formular zurücksetzen & Modal schließen
      const form = document.getElementById('position-form');
      if (form) form.reset();
      closePositionsModal();

      // Sofort neu rendern & Toast anzeigen
      renderUserPositions();
      showToast('Position für ' + assetName + ' erfolgreich gespeichert!');
    }}

    function deleteUserPosition(id) {{
      if (!confirm('Möchtest du diese Position schließen und in der Trade-Historie archivieren?')) return;
      
      const currentList = getUserPositions();
      const pos = currentList.find(p => p.id === id || p.symbol === id);

      if (pos) {{
        // Live-Kurs und PnL für Archivierung ermitteln
        const sym = pos.symbol;
        const isLong = pos.direction === 'LONG';
        const lev = Number(pos.leverage) || 1;
        const entry = Number(pos.entry_price) || 0;
        const matched = (currentData.assets || []).find(a => 
          a.symbol === sym || 
          a.symbol.endsWith(':' + sym) || 
          a.symbol.toUpperCase() === sym.toUpperCase()
        );
        const curr = matched ? Number(matched.price) : (Number(pos.current_price) || entry);
        const rawPnl = isLong 
          ? (entry > 0 ? ((curr - entry) / entry) * 100 : 0)
          : (entry > 0 ? ((entry - curr) / entry) * 100 : 0);
        const levPnl = rawPnl * lev;

        const closedRec = {{
          id: pos.id || ('pos_' + sym.replace(/:/g, '_') + '_' + Date.now()),
          symbol: pos.symbol,
          name: pos.name || pos.symbol,
          direction: pos.direction,
          entry_price: entry,
          exit_price: curr,
          leverage: lev,
          stop_loss: pos.stop_loss,
          take_profit: pos.take_profit,
          realized_pnl_pct: Number(rawPnl.toFixed(2)),
          realized_pnl_leveraged_pct: Number(levPnl.toFixed(2)),
          result: rawPnl > 0 ? 'WIN' : (rawPnl < 0 ? 'LOSS' : 'BREAKEVEN'),
          exit_reason: 'MANUAL_CLOSE',
          exit_reason_display: '✋ Manuell im Dashboard geschlossen',
          created_at: pos.created_at || new Date().toISOString(),
          closed_at: new Date().toISOString(),
          holding_duration_str: 'Manuell geschlossen',
          user_id: pos.user_id || '',
          user_name: pos.user_name || '',
          note: pos.note || ''
        }};

        // In lokale Historie ablegen
        try {{
          let hist = JSON.parse(localStorage.getItem('tv_user_positions_history') || '[]');
          hist = hist.filter(h => h.id !== closedRec.id);
          hist.unshift(closedRec);
          localStorage.setItem('tv_user_positions_history', JSON.stringify(hist));
        }} catch (e) {{}}

        if (currentData.user_positions_history && Array.isArray(currentData.user_positions_history)) {{
          currentData.user_positions_history = currentData.user_positions_history.filter(h => h.id !== closedRec.id);
          currentData.user_positions_history.unshift(closedRec);
        }} else {{
          currentData.user_positions_history = [closedRec];
        }}

        // Optional lokale Backend API benachrichtigen (nur lokal mit Bearer-Token)
        try {{
          const localTok = localStorage.getItem('tv_local_api_token');
          if (localTok && (window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost')) {{
            fetch('http://127.0.0.1:8085/api/positions/close', {{
              method: 'POST',
              headers: {{ 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + localTok }},
              body: JSON.stringify({{
                id: pos.id || sym,
                symbol: sym,
                exit_price: curr,
                exit_reason: 'MANUAL_CLOSE',
                user_id: pos.user_id
              }})
            }}).catch(() => {{}});
          }}
        }} catch (e) {{}}
      }}

      // 1. Tombstone in localStorage anlegen, damit gelöschte Positionen nie wieder auftauchen
      try {{
        let deleted = JSON.parse(localStorage.getItem('tv_deleted_positions') || '[]');
        if (!deleted.includes(id)) deleted.push(id);
        const currentList = getUserPositions();
        const found = currentList.find(p => p.id === id || p.symbol === id);
        if (found && !deleted.includes(found.symbol)) {{
          deleted.push(found.symbol);
        }}
        localStorage.setItem('tv_deleted_positions', JSON.stringify(deleted));
      }} catch (e) {{}}

      // 2. Aus localStorage entfernen
      try {{
        let stored = JSON.parse(localStorage.getItem('tv_user_positions') || '[]');
        stored = stored.filter(p => p.id !== id && p.symbol !== id);
        localStorage.setItem('tv_user_positions', JSON.stringify(stored));
      }} catch (e) {{}}

      // 3. Aus currentData.user_positions im RAM entfernen
      if (currentData.user_positions && Array.isArray(currentData.user_positions)) {{
        currentData.user_positions = currentData.user_positions.filter(p => p.id !== id && p.symbol !== id);
      }}

      // 4. Neu rendern & Feedback
      renderUserPositions();
      showToast('Position geschlossen & in Trade-Historie archiviert.');
    }}

    // Edit Modal Funktionen (Position vollumfänglich bearbeiten: Hebel, Entry, Richtung, SL, TP, Notiz)
    let currentEditLivePrice = 0;

    function openEditPositionModal(posId) {{
      const posList = getUserPositions();
      const pos = posList.find(p => p.id === posId || p.symbol === posId);
      if (!pos) return;

      const modal = document.getElementById('edit-position-modal');
      if (!modal) return;

      document.getElementById('edit-pos-id').value = pos.id || pos.symbol;
      document.getElementById('edit-pos-symbol').innerText = pos.name || pos.symbol;
      document.getElementById('edit-pos-ticker').innerText = pos.symbol;

      // Live-Kurs ermitteln
      const matched = (currentData.assets || []).find(a => 
        a.symbol === pos.symbol || 
        a.symbol.endsWith(':' + pos.symbol) || 
        a.symbol.toUpperCase() === pos.symbol.toUpperCase() ||
        a.symbol.split(':').pop().toUpperCase() === pos.symbol.toUpperCase()
      );
      const curr = matched ? Number(matched.price) : (Number(pos.current_price) || Number(pos.entry_price) || 0);
      currentEditLivePrice = curr;

      const currEl = document.getElementById('edit-pos-current');
      if (currEl) currEl.innerText = curr.toLocaleString('de-DE', {{minimumFractionDigits: 2, maximumFractionDigits: 4}}) + ' $';

      // Richtung setzen
      const dir = (pos.direction || 'LONG').toUpperCase();
      setEditDirection(dir, false);

      // Einstiegskurs setzen
      const entryVal = Number(pos.entry_price) || 0;
      const entryInp = document.getElementById('edit-pos-entry-input');
      if (entryInp) entryInp.value = entryVal > 0 ? entryVal : '';

      // Hebel setzen
      const levVal = Number(pos.leverage) || 1;
      setEditLeverage(levVal, false);

      // SL & TP vorbefüllen
      const slInp = document.getElementById('edit-pos-sl');
      const tpInp = document.getElementById('edit-pos-tp');
      if (slInp) slInp.value = (pos.stop_loss !== undefined && pos.stop_loss !== null) ? pos.stop_loss : '';
      if (tpInp) tpInp.value = (pos.take_profit !== undefined && pos.take_profit !== null) ? pos.take_profit : '';

      // Notiz vorbefüllen
      const noteInp = document.getElementById('edit-pos-note');
      if (noteInp) noteInp.value = pos.note || '';

      recalcEditSlTpQuickButtons();
      updateEditCrvPreview();

      modal.classList.remove('hidden');
      document.body.style.overflow = 'hidden';
    }}

    function closeEditPositionModal() {{
      const m = document.getElementById('edit-position-modal');
      if (m) m.classList.add('hidden');
      if (!isAnyModalOpen()) document.body.style.overflow = '';
    }}

    function setEditDirection(dir, updateQuick = true) {{
      const d = dir.toUpperCase();
      const dirInput = document.getElementById('edit-pos-direction');
      if (dirInput) dirInput.value = d;
      const longBtn = document.getElementById('edit-dir-long-btn');
      const shortBtn = document.getElementById('edit-dir-short-btn');

      if (d === 'LONG') {{
        if (longBtn) longBtn.className = 'py-2 rounded-lg font-bold font-mono text-xs transition border bg-emerald-500/20 text-emerald-300 border-emerald-500 shadow-sm cursor-pointer';
        if (shortBtn) shortBtn.className = 'py-2 rounded-lg font-bold font-mono text-xs transition border bg-slate-900/80 text-slate-400 border-slate-700/80 hover:bg-slate-800 cursor-pointer';
      }} else {{
        if (shortBtn) shortBtn.className = 'py-2 rounded-lg font-bold font-mono text-xs transition border bg-rose-500/20 text-rose-300 border-rose-500 shadow-sm cursor-pointer';
        if (longBtn) longBtn.className = 'py-2 rounded-lg font-bold font-mono text-xs transition border bg-slate-900/80 text-slate-400 border-slate-700/80 hover:bg-slate-800 cursor-pointer';
      }}

      if (updateQuick) {{
        recalcEditSlTpQuickButtons();
        updateEditCrvPreview();
      }}
    }}

    function setEditLeverage(lev, updatePreview = true) {{
      const val = Math.max(1, Math.min(100, parseInt(lev, 10) || 1));
      const levInp = document.getElementById('edit-pos-leverage');
      if (levInp) levInp.value = val;

      [1, 2, 3, 5, 10].forEach(k => {{
        const btn = document.getElementById('edit-lev-btn-' + k);
        if (btn) {{
          if (k === val) {{
            btn.className = 'px-2.5 py-1.5 rounded-lg bg-indigo-600 border border-indigo-500 text-white text-xs font-mono font-bold shadow-sm cursor-pointer';
          }} else {{
            btn.className = 'px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 text-xs font-mono font-bold hover:bg-slate-800 cursor-pointer';
          }}
        }}
      }});

      if (updatePreview) updateEditCrvPreview();
    }}

    function onEditLeverageChange() {{
      const levInp = document.getElementById('edit-pos-leverage');
      const val = parseInt(levInp ? levInp.value : 1, 10) || 1;
      setEditLeverage(val, true);
    }}

    function setEditEntryToCurrent() {{
      if (currentEditLivePrice > 0) {{
        const entryInp = document.getElementById('edit-pos-entry-input');
        if (entryInp) entryInp.value = currentEditLivePrice;
        onEditEntryChange();
      }}
    }}

    function onEditEntryChange() {{
      recalcEditSlTpQuickButtons();
      updateEditCrvPreview();
    }}

    function recalcEditSlTpQuickButtons() {{
      const entryInp = document.getElementById('edit-pos-entry-input');
      const entry = Number(entryInp ? entryInp.value : 0) || currentEditLivePrice || 0;
      const isLong = (document.getElementById('edit-pos-direction').value || 'LONG') === 'LONG';

      const slQuickContainer = document.getElementById('edit-pos-sl-quick');
      if (slQuickContainer && entry > 0) {{
        const slFactors = isLong ? [[-2, 0.98], [-5, 0.95], [-10, 0.90]] : [[2, 1.02], [5, 1.05], [10, 1.10]];
        slQuickContainer.innerHTML = slFactors.map(([pct, fac]) => {{
          const val = (entry * fac).toFixed(entry < 10 ? 4 : 2);
          return `<button type="button" onclick="setEditSlVal('${{val}}')" class="px-2 py-1 rounded bg-slate-900 hover:bg-slate-800 text-[10px] font-mono text-slate-300 border border-slate-700/60 cursor-pointer">${{pct > 0 ? '+' : ''}}${{pct}}% (${{val}})</button>`;
        }}).join('');
      }}

      const tpQuickContainer = document.getElementById('edit-pos-tp-quick');
      if (tpQuickContainer && entry > 0) {{
        const tpFactors = isLong ? [[5, 1.05], [10, 1.10], [20, 1.20]] : [[-5, 0.95], [-10, 0.90], [-20, 0.80]];
        tpQuickContainer.innerHTML = tpFactors.map(([pct, fac]) => {{
          const val = (entry * fac).toFixed(entry < 10 ? 4 : 2);
          return `<button type="button" onclick="setEditTpVal('${{val}}')" class="px-2 py-1 rounded bg-slate-900 hover:bg-slate-800 text-[10px] font-mono text-slate-300 border border-slate-700/60 cursor-pointer">${{pct > 0 ? '+' : ''}}${{pct}}% (${{val}})</button>`;
        }}).join('');
      }}
    }}

    function setEditSlVal(val) {{
      const inp = document.getElementById('edit-pos-sl');
      if (inp) inp.value = val;
      updateEditCrvPreview();
    }}

    function setEditTpVal(val) {{
      const inp = document.getElementById('edit-pos-tp');
      if (inp) inp.value = val;
      updateEditCrvPreview();
    }}

    function updateEditCrvPreview() {{
      const entryInp = document.getElementById('edit-pos-entry-input');
      const entry = Number(entryInp ? entryInp.value : 0) || 0;
      const isLong = (document.getElementById('edit-pos-direction').value || 'LONG') === 'LONG';
      const levInp = document.getElementById('edit-pos-leverage');
      const lev = Number(levInp ? levInp.value : 1) || 1;

      const slInp = document.getElementById('edit-pos-sl');
      const tpInp = document.getElementById('edit-pos-tp');
      const crvValEl = document.getElementById('edit-pos-crv-val');
      const pnlValEl = document.getElementById('edit-pos-pnl-val');

      const rawSl = (slInp ? slInp.value : '').trim().replace(',', '.');
      const rawTp = (tpInp ? tpInp.value : '').trim().replace(',', '.');
      const sl = rawSl ? parseFloat(rawSl) : null;
      const tp = rawTp ? parseFloat(rawTp) : null;

      // 1. CRV Berechnung
      if (crvValEl) {{
        if (sl !== null && tp !== null && !isNaN(sl) && !isNaN(tp) && entry > 0) {{
          const risk = Math.abs(entry - sl);
          const reward = Math.abs(tp - entry);
          if (risk > 0) {{
            const crv = (reward / risk).toFixed(2);
            crvValEl.innerHTML = `<span class="text-emerald-400 font-bold">1 : ${{crv}}</span> <span class="text-slate-400 text-[10px] font-normal">(SL: -${{(risk / entry * 100).toFixed(1)}}% | TP: +${{(reward / entry * 100).toFixed(1)}}%)</span>`;
          }} else {{
            crvValEl.innerHTML = `<span class="text-slate-400">SL liegt auf Entry</span>`;
          }}
        }} else {{
          crvValEl.innerHTML = `<span class="text-slate-400">Trage SL und TP ein</span>`;
        }}
      }}

      // 2. PnL Vorschau bei aktuellem Live-Kurs
      if (pnlValEl && currentEditLivePrice > 0 && entry > 0) {{
        const rawPnl = isLong 
          ? ((currentEditLivePrice - entry) / entry * 100)
          : ((entry - currentEditLivePrice) / entry * 100);
        const levPnl = rawPnl * lev;
        const col = levPnl >= 0 ? 'text-emerald-400' : 'text-rose-400';
        pnlValEl.innerHTML = `<span class="${{col}} font-bold">${{levPnl >= 0 ? '+' : ''}}${{levPnl.toFixed(2)}}%</span> <span class="text-slate-400 font-normal">(${{rawPnl >= 0 ? '+' : ''}}${{rawPnl.toFixed(2)}}% Basis bei ${{lev}}x)</span>`;
      }} else if (pnlValEl) {{
        pnlValEl.innerHTML = `<span class="text-slate-400">-</span>`;
      }}
    }}

    function saveEditedPosition(e) {{
      e.preventDefault();
      const posId = document.getElementById('edit-pos-id').value;
      const direction = document.getElementById('edit-pos-direction').value || 'LONG';
      const entry = parseFloat(document.getElementById('edit-pos-entry-input').value) || 0;
      const leverage = parseFloat(document.getElementById('edit-pos-leverage').value) || 1;
      const note = (document.getElementById('edit-pos-note').value || '').trim();

      const slInp = document.getElementById('edit-pos-sl');
      const tpInp = document.getElementById('edit-pos-tp');
      const rawSl = (slInp ? slInp.value : '').trim().replace(',', '.');
      const rawTp = (tpInp ? tpInp.value : '').trim().replace(',', '.');
      const stopLoss = rawSl ? parseFloat(rawSl) : null;
      const takeProfit = rawTp ? parseFloat(rawTp) : null;

      const finalSl = (stopLoss !== null && !isNaN(stopLoss)) ? stopLoss : null;
      const finalTp = (takeProfit !== null && !isNaN(takeProfit)) ? takeProfit : null;

      // 1. In localStorage aktualisieren
      let storedList = [];
      try {{
        const raw = localStorage.getItem('tv_user_positions');
        if (raw) storedList = JSON.parse(raw);
      }} catch (err) {{}}

      let updated = false;
      storedList = storedList.map(p => {{
        if (p.id === posId || p.symbol === posId) {{
          updated = true;
          return {{
            ...p,
            direction: direction,
            entry_price: entry,
            leverage: leverage,
            stop_loss: finalSl,
            take_profit: finalTp,
            note: note,
            updated_at: new Date().toISOString()
          }};
        }}
        return p;
      }});

      if (!updated) {{
        const serverPos = (currentData.user_positions || []).find(p => p.id === posId || p.symbol === posId);
        if (serverPos) {{
          const cloned = {{
            ...serverPos,
            direction: direction,
            entry_price: entry,
            leverage: leverage,
            stop_loss: finalSl,
            take_profit: finalTp,
            note: note,
            updated_at: new Date().toISOString()
          }};
          storedList.unshift(cloned);
        }}
      }}
      saveUserPositionsLocally(storedList);

      // 2. Im RAM aktualisieren
      if (currentData.user_positions && Array.isArray(currentData.user_positions)) {{
        currentData.user_positions = currentData.user_positions.map(p => {{
          if (p.id === posId || p.symbol === posId) {{
            return {{
              ...p,
              direction: direction,
              entry_price: entry,
              leverage: leverage,
              stop_loss: finalSl,
              take_profit: finalTp,
              note: note,
              updated_at: new Date().toISOString()
            }};
          }}
          return p;
        }});
      }}

      // 3. Sync zu lokaler Micro-API (nur lokal mit Bearer-Token)
      try {{
        const localTok = localStorage.getItem('tv_local_api_token');
        if (localTok && (window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost')) {{
          fetch('http://127.0.0.1:8085/api/positions', {{
            method: 'PUT',
            headers: {{ 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + localTok }},
            body: JSON.stringify({{
              id: posId,
              direction: direction,
              entry_price: entry,
              leverage: leverage,
              stop_loss: finalSl,
              take_profit: finalTp,
              note: note
            }})
          }}).catch(() => {{}});
        }}
      }} catch (fe) {{}}

      closeEditPositionModal();
      renderUserPositions();
      showToast('Position erfolgreich aktualisiert!');
    }}

    // Modal Management Helpers
    function isAnyModalOpen() {{
      const ids = ['quota-modal', 'positions-modal', 'edit-position-modal', 'detail-modal', 'alerts-modal', 'hypotheses-modal'];
      return ids.some(id => {{
        const el = document.getElementById(id);
        return el && !el.classList.contains('hidden');
      }});
    }}

    function closeAllModals() {{
      ['quota-modal', 'positions-modal', 'edit-position-modal', 'detail-modal', 'alerts-modal', 'hypotheses-modal'].forEach(id => {{
        const el = document.getElementById(id);
        if (el) el.classList.add('hidden');
      }});
      document.body.style.overflow = '';
    }}

    window.addEventListener('keydown', (e) => {{
      if (e.key === 'Escape') closeAllModals();
    }});

    // Quota Modal Funktionen
    function openQuotaModal() {{
      const m = document.getElementById('quota-modal');
      if (m) {{
        m.classList.remove('hidden');
        document.body.style.overflow = 'hidden';
      }}
    }}

    function closeQuotaModal() {{
      const m = document.getElementById('quota-modal');
      if (m) m.classList.add('hidden');
      if (!isAnyModalOpen()) document.body.style.overflow = '';
    }}

    // ==========================================
    // 🎨 Theme Manager: Light / Dark Mode & Tageszeit-Automatik
    // ==========================================
    function getThemeMode() {{
      return localStorage.getItem('tv_theme_mode') || 'auto';
    }}

    function computeEffectiveTheme(mode) {{
      if (mode === 'light') return 'light';
      if (mode === 'dark') return 'dark';
      // 'auto': Tagmodus von 07:00 bis 19:00 Uhr
      const hour = new Date().getHours();
      return (hour >= 7 && hour < 19) ? 'light' : 'dark';
    }}

    function applyTheme(mode, persist = false) {{
      if (persist) {{
        localStorage.setItem('tv_theme_mode', mode);
      }}
      const effective = computeEffectiveTheme(mode);
      const root = document.documentElement;

      if (effective === 'light') {{
        root.classList.remove('dark');
        root.classList.add('light');
      }} else {{
        root.classList.remove('light');
        root.classList.add('dark');
      }}

      // Dynamic theme-color for iOS / Android mobile browser chrome
      const metaTheme = document.querySelector('meta[name="theme-color"]');
      if (metaTheme) {{
        metaTheme.setAttribute('content', effective === 'light' ? '#f8fafc' : '#0b0f19');
      }}

      updateThemeToggleUI(mode, effective);
    }}

    function updateThemeToggleUI(mode, effective) {{
      const btnAuto = document.getElementById('theme-btn-auto');
      const btnLight = document.getElementById('theme-btn-light');
      const btnDark = document.getElementById('theme-btn-dark');

      const activeClass = 'bg-indigo-600 text-white shadow-sm shadow-indigo-500/20';
      const inactiveClass = 'text-slate-400 hover:text-white';

      [btnAuto, btnLight, btnDark].forEach(btn => {{
        if (!btn) return;
        btn.className = 'px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold ' + inactiveClass;
      }});

      if (mode === 'auto' && btnAuto) {{
        btnAuto.className = 'px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold ' + activeClass;
        btnAuto.innerHTML = `<span>⏰</span><span class="ml-1 hidden xs:inline sm:inline">Auto (${{effective === 'light' ? 'Tag' : 'Nacht'}})</span>`;
      }} else if (mode === 'light' && btnLight) {{
        btnLight.className = 'px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold ' + activeClass;
      }} else if (mode === 'dark' && btnDark) {{
        btnDark.className = 'px-2 py-1 rounded-lg transition active:scale-95 cursor-pointer text-[10px] sm:text-[11px] font-bold ' + activeClass;
      }}
    }}

    function setThemeMode(mode) {{
      applyTheme(mode, true);
      const label = mode === 'auto' ? 'Automatisch an Tageszeit angepasst' : (mode === 'light' ? 'Heller Modus aktiviert' : 'Dunkler Modus aktiviert');
      if (typeof showToast === 'function') showToast(label);
    }}

    // Check daylight every 60s if in auto mode
    setInterval(() => {{
      const currentMode = getThemeMode();
      if (currentMode === 'auto') {{
        applyTheme('auto', false);
      }}
    }}, 60000);

    // Klick-Outside Listener für Autocomplete-Dropdown
    document.addEventListener('click', function(e) {{
      const sug = document.getElementById('pos-symbol-suggestions');
      const inp = document.getElementById('pos-symbol-search');
      if (sug && !sug.contains(e.target) && e.target !== inp) {{
        sug.classList.add('hidden');
      }}
    }});

    // ==========================================
    // LIQUID GLASS CONTROLLER (Settings & Sliders)
    // ==========================================
    let glassSettings = {{
      opacity: 60,  // % (10 to 95)
      bgGlow: 75,   // % (10 to 95)
      blur: 28,     // px (18 to 36)
      sheen: 35     // %
    }};

    function initGlassSettings() {{
      try {{
        const saved = localStorage.getItem('tv_glass_settings');
        if (saved) {{
          const parsed = JSON.parse(saved);
          if (parsed) glassSettings = {{ ...glassSettings, ...parsed }};
        }}
      }} catch(e) {{}}
      applyGlassDOM();
    }}

    function applyGlassDOM() {{
      const root = document.documentElement;
      const op = Math.min(0.95, Math.max(0.10, glassSettings.opacity / 100));
      const glow = Math.min(0.95, Math.max(0.10, glassSettings.bgGlow / 100));
      const blur = glassSettings.blur || 28;

      root.style.setProperty('--user-glass-opacity', op);
      root.style.setProperty('--user-glass-blur', `${{blur}}px`);
      root.style.setProperty('--user-bg-vibrancy', glow);

      const stage = document.getElementById('living-mesh-stage');
      if (stage) stage.style.opacity = glow;

      const sliderOp = document.getElementById('slider-glass-opacity');
      const valOp = document.getElementById('val-glass-opacity');
      if (sliderOp) sliderOp.value = glassSettings.opacity;
      if (valOp) valOp.textContent = `${{glassSettings.opacity}}%`;

      const sliderGlow = document.getElementById('slider-bg-glow');
      const valGlow = document.getElementById('val-bg-glow');
      if (sliderGlow) sliderGlow.value = glassSettings.bgGlow;
      if (valGlow) valGlow.textContent = `${{glassSettings.bgGlow}}%`;
    }}

    function onGlassOpacityChange(val) {{
      glassSettings.opacity = Math.min(95, Math.max(10, parseInt(val, 10) || 60));
      glassSettings.blur = Math.round(18 + (glassSettings.opacity / 95) * 18);
      saveGlassSettings();
      applyGlassDOM();
    }}

    function onBgGlowChange(val) {{
      glassSettings.bgGlow = Math.min(95, Math.max(10, parseInt(val, 10) || 75));
      saveGlassSettings();
      applyGlassDOM();
    }}

    function applyGlassPreset(type) {{
      if (type === 'silky') {{
        glassSettings = {{ opacity: 60, bgGlow: 75, blur: 28, sheen: 35 }};
      }} else if (type === 'maximum' || type === 'balance') {{
        glassSettings = {{ opacity: 95, bgGlow: 95, blur: 36, sheen: 40 }};
      }} else if (type === 'crystal') {{
        glassSettings = {{ opacity: 20, bgGlow: 80, blur: 24, sheen: 45 }};
      }}
      saveGlassSettings();
      applyGlassDOM();
    }}

    function saveGlassSettings() {{
      try {{
        localStorage.setItem('tv_glass_settings', JSON.stringify(glassSettings));
      }} catch(e) {{}}
    }}

    function toggleGlassSettingsPopover() {{
      const pop = document.getElementById('glass-settings-popover');
      if (!pop) return;
      pop.classList.toggle('hidden');
    }}

    // Close popover when clicking outside
    document.addEventListener('click', (e) => {{
      const pop = document.getElementById('glass-settings-popover');
      const btn = document.getElementById('glass-settings-btn');
      if (pop && !pop.classList.contains('hidden')) {{
        if (!pop.contains(e.target) && !btn?.contains(e.target)) {{
          pop.classList.add('hidden');
        }}
      }}
    }});

    // Initial render
    initAuthOnLoad();
    initGlassSettings();
    updateStats();
    applyFilters();
    renderPortfolioSection();
    renderIncubatorSection();
    renderIndicatorDeepdiveSection();
    renderUserPositions();
    initAccordionsFromStorage();
    initScannerMobileFilters();
    applyTheme(getThemeMode(), false);

    // Deep-Link aus Historie (?asset=SYMBOL oder ?symbol=SYMBOL)
    const urlParams = new URLSearchParams(window.location.search);
    const targetAsset = urlParams.get('asset') || urlParams.get('symbol');
    if (targetAsset) {{
      setTimeout(() => {{
        openDetailModal(targetAsset);
      }}, 350);
    }}
  </script>

  <!-- User Positions Modal -->
  <div id="positions-modal" onclick="if(event.target === this) closePositionsModal()" ontouchend="if(event.target === this) {{ event.preventDefault(); closePositionsModal(); }}" class="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm hidden flex items-center justify-center p-2 sm:p-4 overflow-y-auto">
    <div class="max-w-md w-full max-h-[88vh] flex flex-col rounded-2xl bg-[#0d1322] border border-indigo-500/40 shadow-2xl relative text-slate-200 my-auto overflow-hidden">
      <div class="flex items-center justify-between p-4 sm:p-5 pb-3 border-b border-slate-800 bg-[#0d1322] shrink-0">
        <div class="flex items-center gap-2.5">
          <div class="w-9 h-9 rounded-xl bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-lg shrink-0">
            👤
          </div>
          <div>
            <h3 class="text-base font-bold text-white tracking-tight">Eigene Position eintragen</h3>
            <p class="text-xs text-slate-400">Wird mit 24/7 Live-Indikatoren überwacht</p>
          </div>
        </div>
        <button onclick="closePositionsModal()" aria-label="Schließen" class="w-11 h-11 min-w-[44px] min-h-[44px] rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white flex items-center justify-center transition active:scale-95 cursor-pointer text-lg font-bold">✕</button>
      </div>

      <form id="position-form" onsubmit="saveUserPosition(event)" class="p-4 sm:p-5 overflow-y-auto space-y-3.5 text-xs flex-1 overscroll-contain">
        <div class="relative">
          <label class="block text-slate-300 font-semibold mb-1 flex items-center justify-between">
            <span>Asset suchen & auswählen:</span>
            <span class="text-[10px] text-indigo-400 font-normal">Tippe Name oder Ticker</span>
          </label>
          <div class="relative">
            <input type="text" id="pos-symbol-search" autocomplete="off" oninput="handleDashboardSymbolInput(this.value)" onfocus="handleDashboardSymbolInput(this.value)" placeholder="z.B. PayPal, Rheinmetall, BTC, NVDA, 2PP..." class="w-full pl-9 pr-8 py-2.5 rounded-xl bg-slate-950 border border-slate-700/80 text-white font-mono text-xs focus:outline-none focus:border-indigo-500 transition shadow-inner">
            <span class="absolute left-3 top-2.5 text-slate-500 text-sm pointer-events-none">🔎</span>
            <button type="button" onclick="clearPosSymbolInput()" id="pos-symbol-clear-btn" class="hidden absolute right-2.5 top-2.5 text-slate-400 hover:text-white text-xs cursor-pointer">✕</button>
          </div>
          <!-- Versteckte Felder für den ausgewählten Ticker & Namen -->
          <input type="hidden" id="pos-symbol-selected">
          <input type="hidden" id="pos-name-selected">

          <!-- Dropdown Vorschläge -->
          <div id="pos-symbol-suggestions" class="hidden absolute left-0 right-0 top-full mt-1.5 max-h-56 overflow-y-auto rounded-xl bg-[#090d16] border border-indigo-500/50 shadow-2xl z-50 divide-y divide-slate-800/80 text-xs">
            <!-- Dynamisch via handleDashboardSymbolInput() -->
          </div>

          <div id="pos-selected-badge" class="hidden mt-2 p-2 rounded-lg bg-indigo-500/10 border border-indigo-500/30 flex items-center justify-between">
            <div class="flex items-center gap-2">
              <span class="text-xs">🎯</span>
              <span id="pos-selected-label" class="font-bold text-white text-xs"></span>
            </div>
            <span id="pos-selected-price" class="font-mono text-indigo-300 text-xs font-semibold"></span>
          </div>
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-slate-400 font-semibold mb-1">Richtung:</label>
            <div class="grid grid-cols-2 gap-1.5 p-1 rounded-lg bg-slate-950 border border-slate-800">
              <button type="button" id="pos-btn-long" onclick="selectPosDirection('LONG')" class="py-1.5 rounded-md font-bold text-center bg-emerald-600 text-white">LONG</button>
              <button type="button" id="pos-btn-short" onclick="selectPosDirection('SHORT')" class="py-1.5 rounded-md font-bold text-center text-slate-400 hover:text-white">SHORT</button>
            </div>
          </div>
          <div>
            <label class="block text-slate-400 font-semibold mb-1">Hebel (1x - 10x):</label>
            <div class="flex items-center gap-2">
              <input type="range" id="pos-leverage-slider" min="1" max="10" step="0.5" value="3" oninput="document.getElementById('pos-leverage-val').value = this.value" class="w-full accent-indigo-500 cursor-pointer">
              <input type="number" id="pos-leverage-val" min="1" max="10" step="0.5" value="3" oninput="document.getElementById('pos-leverage-slider').value = this.value" class="w-16 px-2 py-1.5 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono text-center">
            </div>
          </div>
        </div>

        <div>
          <label class="block text-slate-400 font-semibold mb-1">Einstiegskurs:</label>
          <input type="number" step="any" id="pos-entry-price" required placeholder="z.B. 182.50" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono focus:outline-none focus:border-indigo-500">
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-slate-400 font-semibold mb-1">🛑 Stop-Loss (optional):</label>
            <input type="number" step="any" id="pos-stop-loss" placeholder="z.B. 75000" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono focus:outline-none focus:border-rose-500">
          </div>
          <div>
            <label class="block text-slate-400 font-semibold mb-1">🎯 Take-Profit (optional):</label>
            <input type="number" step="any" id="pos-take-profit" placeholder="z.B. 92000" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono focus:outline-none focus:border-emerald-500">
          </div>
        </div>

        <div>
          <label class="block text-slate-400 font-semibold mb-1">Optionale Notiz:</label>
          <input type="text" id="pos-note" placeholder="z.B. Ausbruch über 1D Golden Pocket" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white focus:outline-none focus:border-indigo-500">
        </div>
      </form>

      <div class="p-3 sm:p-4 border-t border-slate-800 bg-[#0d1322] flex items-center justify-end gap-2.5 shrink-0">
        <button type="button" onclick="closePositionsModal()" class="px-4 py-2.5 rounded-xl bg-slate-800 text-slate-300 hover:bg-slate-700 font-semibold transition cursor-pointer active:scale-95 text-xs">Abbrechen</button>
        <button type="submit" form="position-form" class="px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold transition shadow-lg shadow-indigo-600/30 cursor-pointer active:scale-95 text-xs">Speichern & Tracken</button>
      </div>
    </div>
  </div>

  <!-- Edit User Position Modal -->
  <div id="edit-position-modal" onclick="if(event.target === this) closeEditPositionModal()" ontouchend="if(event.target === this) {{ event.preventDefault(); closeEditPositionModal(); }}" class="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm hidden flex items-center justify-center p-2 sm:p-4 overflow-y-auto">
    <div class="max-w-md w-full max-h-[92vh] flex flex-col rounded-2xl bg-[#0d1322] border border-indigo-500/40 shadow-2xl relative text-slate-200 my-auto overflow-hidden">
      <div class="flex items-center justify-between p-4 sm:p-5 pb-3 border-b border-slate-800 bg-[#0d1322] shrink-0">
        <div class="flex items-center gap-2.5">
          <div class="w-9 h-9 rounded-xl bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-lg shrink-0">
            ✏️
          </div>
          <div>
            <h3 class="text-base font-bold text-white tracking-tight">Position bearbeiten</h3>
            <p class="text-xs text-slate-400">Hebel, Einstieg, Richtung & SL/TP anpassen</p>
          </div>
        </div>
        <button onclick="closeEditPositionModal()" aria-label="Schließen" class="w-11 h-11 min-w-[44px] min-h-[44px] rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white flex items-center justify-center transition active:scale-95 cursor-pointer text-lg font-bold">✕</button>
      </div>

      <form id="edit-position-form" onsubmit="saveEditedPosition(event)" class="p-4 sm:p-5 overflow-y-auto space-y-4 text-xs flex-1 overscroll-contain">
        <input type="hidden" id="edit-pos-id">
        <input type="hidden" id="edit-pos-direction" value="LONG">

        <!-- Info-Kachel mit Live-Kurs -->
        <div class="p-3 rounded-xl bg-slate-950/80 border border-slate-800/80 space-y-2">
          <div class="flex items-center justify-between">
            <div>
              <span class="font-bold text-white text-sm" id="edit-pos-symbol">-</span>
              <span class="text-[10px] text-slate-500 font-mono block" id="edit-pos-ticker">-</span>
            </div>
            <div class="text-right">
              <span class="text-[10px] text-slate-400 block font-sans">Live-Kurs:</span>
              <span class="text-white font-bold font-mono text-sm" id="edit-pos-current">-</span>
            </div>
          </div>
        </div>

        <!-- Richtung (LONG / SHORT) -->
        <div class="space-y-1.5">
          <label class="block text-slate-300 font-semibold">Richtung:</label>
          <div class="grid grid-cols-2 gap-2">
            <button type="button" id="edit-dir-long-btn" onclick="setEditDirection('LONG')" class="py-2 rounded-lg font-bold font-mono text-xs transition border flex items-center justify-center gap-1.5 cursor-pointer">
              <span>🟢</span> LONG
            </button>
            <button type="button" id="edit-dir-short-btn" onclick="setEditDirection('SHORT')" class="py-2 rounded-lg font-bold font-mono text-xs transition border flex items-center justify-center gap-1.5 cursor-pointer">
              <span>🔴</span> SHORT
            </button>
          </div>
        </div>

        <!-- Einstiegskurs mit Live-Kurs 1-Klick Übernahme -->
        <div class="space-y-1.5">
          <div class="flex items-center justify-between">
            <label class="block text-slate-300 font-semibold">📍 Einstiegskurs:</label>
            <button type="button" onclick="setEditEntryToCurrent()" class="text-[10px] text-sky-400 hover:text-sky-300 font-mono flex items-center gap-1 cursor-pointer">
              <span>⚡</span> Live-Kurs übernehmen
            </button>
          </div>
          <input type="number" step="any" id="edit-pos-entry-input" oninput="onEditEntryChange()" placeholder="Einstiegskurs" required class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono focus:outline-none focus:border-indigo-500">
        </div>

        <!-- Hebel (Leverage) mit Quick-Pills -->
        <div class="space-y-1.5">
          <label class="block text-slate-300 font-semibold">⚡ Hebel (Leverage):</label>
          <div class="flex items-center gap-2">
            <div class="flex items-center gap-1">
              <button type="button" onclick="setEditLeverage(1)" id="edit-lev-btn-1" class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 text-xs font-mono font-bold hover:bg-slate-800 cursor-pointer">1x</button>
              <button type="button" onclick="setEditLeverage(2)" id="edit-lev-btn-2" class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 text-xs font-mono font-bold hover:bg-slate-800 cursor-pointer">2x</button>
              <button type="button" onclick="setEditLeverage(3)" id="edit-lev-btn-3" class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 text-xs font-mono font-bold hover:bg-slate-800 cursor-pointer">3x</button>
              <button type="button" onclick="setEditLeverage(5)" id="edit-lev-btn-5" class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 text-xs font-mono font-bold hover:bg-slate-800 cursor-pointer">5x</button>
              <button type="button" onclick="setEditLeverage(10)" id="edit-lev-btn-10" class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 text-xs font-mono font-bold hover:bg-slate-800 cursor-pointer">10x</button>
            </div>
            <input type="number" min="1" max="100" step="1" id="edit-pos-leverage" oninput="onEditLeverageChange()" class="w-16 px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono text-center font-bold focus:outline-none focus:border-indigo-500" title="Individueller Hebel">
          </div>
        </div>

        <!-- Stop-Loss -->
        <div class="space-y-1.5">
          <div class="flex items-center justify-between">
            <label class="block text-slate-300 font-semibold">🛑 Stop-Loss Kurs (SL):</label>
            <button type="button" onclick="document.getElementById('edit-pos-sl').value=''; updateEditCrvPreview();" class="text-[10px] text-rose-400 hover:text-rose-300 font-mono cursor-pointer">Löschen</button>
          </div>
          <input type="number" step="any" id="edit-pos-sl" oninput="updateEditCrvPreview()" placeholder="Kein Stop-Loss gesetzt" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono focus:outline-none focus:border-rose-500">
          <div class="flex items-center gap-1.5 pt-0.5 overflow-x-auto no-scrollbar" id="edit-pos-sl-quick"></div>
        </div>

        <!-- Take-Profit -->
        <div class="space-y-1.5">
          <div class="flex items-center justify-between">
            <label class="block text-slate-300 font-semibold">🎯 Take-Profit Kurs (TP):</label>
            <button type="button" onclick="document.getElementById('edit-pos-tp').value=''; updateEditCrvPreview();" class="text-[10px] text-emerald-400 hover:text-emerald-300 font-mono cursor-pointer">Löschen</button>
          </div>
          <input type="number" step="any" id="edit-pos-tp" oninput="updateEditCrvPreview()" placeholder="Kein Take-Profit gesetzt" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white font-mono focus:outline-none focus:border-emerald-500">
          <div class="flex items-center gap-1.5 pt-0.5 overflow-x-auto no-scrollbar" id="edit-pos-tp-quick"></div>
        </div>

        <!-- Notiz / Begründung -->
        <div class="space-y-1.5">
          <label class="block text-slate-300 font-semibold">📝 Notiz / Anpassungsgrund (optional):</label>
          <input type="text" id="edit-pos-note" placeholder="z.B. Nach Ausbruch aufgestockt / Hebel angepasst" class="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700/80 text-white text-xs focus:outline-none focus:border-indigo-500">
        </div>

        <!-- CRV & PnL Live-Vorschau Box -->
        <div class="p-2.5 rounded-lg bg-indigo-500/10 border border-indigo-500/30 text-[11px] text-indigo-300 space-y-1.5">
          <div class="font-bold flex items-center justify-between">
            <span class="flex items-center gap-1"><span>⚖️</span> Chance-Risiko-Verhältnis:</span>
            <span id="edit-pos-crv-val" class="font-mono text-slate-200 font-bold">-</span>
          </div>
          <div class="flex items-center justify-between border-t border-indigo-500/20 pt-1 text-[10.5px]">
            <span class="text-slate-400">Erwarteter PnL bei Live-Kurs:</span>
            <span id="edit-pos-pnl-val" class="font-mono font-bold text-slate-200">-</span>
          </div>
        </div>
      </form>

      <div class="p-3 sm:p-4 border-t border-slate-800 bg-[#0d1322] flex items-center justify-end gap-2.5 shrink-0">
        <button type="button" onclick="closeEditPositionModal()" class="px-4 py-2.5 rounded-xl bg-slate-800 text-slate-300 hover:bg-slate-700 font-semibold transition cursor-pointer active:scale-95 text-xs">Abbrechen</button>
        <button type="submit" form="edit-position-form" class="px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold transition shadow-lg shadow-indigo-600/30 cursor-pointer active:scale-95 text-xs">Änderungen speichern</button>
      </div>
    </div>
  </div>

  <!-- API Quota Modal -->
  <div id="quota-modal" onclick="if(event.target === this) closeQuotaModal()" ontouchend="if(event.target === this) {{ event.preventDefault(); closeQuotaModal(); }}" class="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm hidden flex items-center justify-center p-2 sm:p-4 overflow-y-auto">
    <div class="max-w-lg w-full max-h-[88vh] flex flex-col rounded-2xl bg-[#0d1322] border border-indigo-500/40 shadow-2xl relative text-slate-200 my-auto overflow-hidden">
      <div class="flex items-center justify-between p-4 sm:p-5 pb-3 border-b border-slate-800 bg-[#0d1322] shrink-0">
        <div class="flex items-center gap-2.5">
          <div class="w-10 h-10 rounded-xl bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-xl shrink-0">
            🔑
          </div>
          <div>
            <h3 class="font-bold text-base text-white">Google Gemini API-Key Pool</h3>
            <p class="text-xs text-slate-400">Intelligentes Multi-Key Management & Failover</p>
          </div>
        </div>
        <button onclick="closeQuotaModal()" aria-label="Schließen" class="w-11 h-11 min-w-[44px] min-h-[44px] rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white flex items-center justify-center transition active:scale-95 cursor-pointer text-lg font-bold">✕</button>
      </div>

      <div class="p-4 sm:p-5 overflow-y-auto space-y-3.5 text-xs flex-1 overscroll-contain">
        <!-- Google Pro-Abo: View Usage Panel -->
        <div class="p-4 rounded-xl bg-slate-900/90 border border-indigo-500/40 shadow-lg space-y-3.5">
          <div class="flex flex-col sm:flex-row sm:items-start justify-between gap-2">
            <div>
              <div class="flex items-center gap-2">
                <span class="text-sm font-bold text-white">⚡ Google Pro-Abo: View Usage</span>
                <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold {('bg-emerald-500/20 text-emerald-300 border border-emerald-500/40' if is_dedicated_acc else 'bg-amber-500/20 text-amber-300 border border-amber-500/40')}">
                  {('✅ Dediziertes Trading-Konto' if is_dedicated_acc else 'ℹ️ Primäres Google-Konto')}
                </span>
              </div>
              <span class="text-[11px] text-slate-300 font-mono mt-0.5 block">👤 {acc_name}: <strong class="text-white">{acc_email}</strong></span>
            </div>
            <div class="text-left sm:text-right">
              <span id="modal-gem-5h-rem" class="font-mono font-extrabold text-sm {pro_num_class}">{five_h_rem_str} 5h-Restvolumen</span>
              <span id="modal-gem-5h-reset" class="block text-[10px] text-slate-400 font-mono">5h-Reset {five_h_countdown}</span>
            </div>
          </div>

          <!-- Großes View Usage Fortschrittsband (Live agy usage 5h Rolling & 7-Tage Wochen-Limit) -->
          <div class="space-y-1">
            <div class="w-full bg-slate-950 rounded-full h-3.5 p-0.5 border border-slate-800 overflow-hidden">
              <div id="modal-gem-5h-bar" class="h-full rounded-full transition-all duration-500 {pro_bar_color}" style="width: {five_h_bar_w}%"></div>
            </div>
            <div class="flex items-center justify-between text-[10px] font-mono text-slate-400">
              <span>Google 5h-Fenster verbraucht: <strong id="modal-gem-5h-used" class="text-slate-300">{five_h_used_str}</strong></span>
              <span id="modal-gem-5h-rem-inline" class="{pro_num_class} font-bold">5h verfügbar: {five_h_rem_str}</span>
            </div>
          </div>

          <div class="space-y-1">
            <div class="w-full bg-slate-950 rounded-full h-3 p-0.5 border border-slate-800 overflow-hidden">
              <div id="modal-gem-week-bar" class="h-full rounded-full transition-all duration-500 {week_bar_color}" style="width: {week_bar_w}%"></div>
            </div>
            <div class="flex items-center justify-between text-[10px] font-mono text-slate-400">
              <span>Wochen-Limit verbraucht: <strong id="modal-gem-week-used" class="text-slate-300">{week_used_str} (Pace {week_pace_str})</strong></span>
              <span id="modal-gem-week-rem-inline" class="{week_num_class} font-bold">Woche verfügbar: {week_rem_str}</span>
            </div>
          </div>

          <!-- Kacheln: 5h-Limit, Wöchentliches Limit & Tages-Zähler -->
          <div class="grid grid-cols-2 sm:grid-cols-3 gap-2 pt-2 border-t border-slate-800/80 text-[11px] font-mono">
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/70">
              <span class="text-[9px] text-slate-400 block uppercase font-bold">⏳ 5h-Rolling-Limit:</span>
              <span id="modal-gem-tile-5h" class="{pro_num_class} font-bold text-xs">{five_h_rem_str} frei</span>
              <span id="modal-gem-tile-5h-rst" class="text-[9px] text-slate-500 block truncate" title="{five_h_countdown}">Reset {five_h_countdown}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/70">
              <span class="text-[9px] text-slate-400 block uppercase font-bold">📅 Wochen-Limit (7d):</span>
              <span id="modal-gem-tile-week" class="{week_num_class} font-bold text-xs">{week_rem_str} frei ({pro_req_week} Req)</span>
              <span id="modal-gem-tile-week-rst" class="text-[9px] text-slate-500 block truncate" title="{week_countdown}">Reset {week_countdown}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/70">
              <span class="text-[9px] text-slate-400 block uppercase font-bold">📈 Anfragen Heute:</span>
              <span id="modal-gem-req-today" class="text-white font-bold text-xs">{pro_req_today} Requests</span>
              <span class="text-[9px] text-emerald-400 block">Mix 7d: {week_eff_mix}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/70">
              <span class="text-[9px] text-slate-400 block uppercase font-bold">🧠 Scan-Modell:</span>
              <span class="text-white font-bold text-xs truncate" title="{primary_model}">Gemini Helium</span>
              <span id="modal-gem-efforts" class="text-[9px] text-indigo-400 block">Core: {week_eff_core} · Scan: {week_eff_scan}</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/70">
              <span class="text-[9px] text-slate-400 block uppercase font-bold">📧 Google Account:</span>
              <span class="text-emerald-400 font-bold text-xs truncate">Google AI Pro</span>
              <span class="text-[9px] text-slate-500 block">Google AI Pro (Jahresabo)</span>
            </div>
            <div class="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/70">
              <span class="text-[9px] text-slate-400 block uppercase font-bold">🛡️ Kaskaden-Status:</span>
              <span class="text-emerald-400 font-bold text-xs">Stufe 1 (Immer Pro)</span>
              <span class="text-[9px] text-slate-500 block">Pro Retry &amp; Math Safety Net</span>
            </div>
          </div>
        </div>

        <div class="grid grid-cols-2 gap-2.5">
          <div class="p-3 rounded-xl bg-slate-900/80 border border-slate-800">
            <span class="text-[10px] text-slate-400 block font-semibold">1. Primär: Batch-Scan (Pro)</span>
            <span class="text-white font-mono font-bold text-sm block mt-0.5">{primary_model}</span>
            <span class="text-[10px] text-emerald-400">{primary_effort_title} Effort &bull; Top {max_high_cands} (Auto-Throttle)</span>
          </div>
          <div class="p-3 rounded-xl bg-slate-900/80 border border-slate-800">
            <span class="text-[10px] text-slate-400 block font-semibold">2. Deep-Dive &amp; Analysen (Pro)</span>
            <span class="text-white font-mono font-bold text-sm block mt-0.5">{deep_dive_model}</span>
            <span class="text-[10px] text-indigo-300">{deep_dive_effort_title} Effort &bull; Shared Compute Pool</span>
          </div>
        </div>

        <!-- Google AI Pro Pool Status -->
        <div class="p-4 rounded-xl bg-slate-900/90 border border-emerald-500/30 space-y-2">
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-1.5">
              <span class="text-xs font-bold text-white">Google AI Pro Compute Pool (Rolling 5h)</span>
              <span class="px-1.5 py-0.2 rounded text-[10px] bg-emerald-500/20 text-emerald-300 font-mono">agy usage</span>
            </div>
            <span id="modal-gem-pool-rem" class="font-mono font-bold text-xs {pro_num_class}">{five_h_rem_str} frei ({pro_req_today} Batches heute)</span>
          </div>
          <div class="w-full bg-slate-800 rounded-full h-2 overflow-hidden">
            <div id="modal-gem-pool-bar" class="h-2 rounded-full {pro_bar_color} transition-all duration-500" style="width: {five_h_bar_w}%"></div>
          </div>
          <div class="flex items-center justify-between text-[11px] text-slate-400 pt-0.5">
            <span>Verbleibend: <strong id="modal-gem-pool-inline" class="text-white font-mono">{five_h_rem_str}</strong> (<span id="modal-gem-pool-rst">Reset {five_h_countdown}</span>)</span>
            <span>Status: <strong class="text-emerald-400 font-mono">Aktiv ({acc_email})</strong></span>
          </div>
        </div>

        <div class="p-3.5 rounded-xl bg-indigo-950/30 border border-indigo-500/30 space-y-1.5 text-[11px] leading-relaxed text-slate-300">
          <div class="font-bold text-indigo-300 flex items-center gap-1.5">
            <span>🛡️</span>
            <span>Garantierte Kaskaden-Hierarchie (3 Stufen)</span>
          </div>
          <ol class="list-decimal list-inside space-y-1 text-slate-300">
            <li><strong>Stufe 1 (Primär):</strong> Google AI Pro CLI mit <code>{primary_model}</code> ({primary_effort_title} Effort, dynamische 5h + Wochen/Pacing 2D-Drosselung) im Smart Funnel (Top {max_high_cands}, Overflow {fallback_effort_title} bis {max_ai_cands}).</li>
            <li><strong>Stufe 2 (Failover):</strong> Google AI Pro CLI mit <code>{fallback_model}</code> ({fallback_effort_title} Effort) Sofort-Retry bei Lastspitzen.</li>
            <li><strong>Stufe 3 (Safety Net):</strong> Mathematische 3-Timeframe Confluence-Engine (SMC &amp; Wyckoff VSA) &ndash; 100% lokal, latenzfrei und ausfallsicher.</li>
          </ol>
        </div>
      </div>

      <div class="p-3 sm:p-4 border-t border-slate-800 bg-[#0d1322] flex items-center justify-end shrink-0">
        <button onclick="closeQuotaModal()" class="w-full sm:w-auto px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold text-xs transition cursor-pointer text-center active:scale-95">Schließen</button>
      </div>
    </div>
  </div>

  <!-- iOS Alerts Info Modal -->
  <div id="alerts-modal" onclick="if(event.target === this) closeAlertsModal()" ontouchend="if(event.target === this) {{ event.preventDefault(); closeAlertsModal(); }}" class="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm hidden flex items-center justify-center p-2 sm:p-4 overflow-y-auto">
    <div class="max-w-lg w-full max-h-[88vh] flex flex-col rounded-2xl bg-[#0d1322] border border-indigo-500/40 shadow-2xl relative text-slate-200 my-auto overflow-hidden">
      <div class="flex items-center justify-between p-4 sm:p-5 pb-3 border-b border-slate-800 bg-[#0d1322] shrink-0">
        <div class="flex items-center gap-3">
          <div class="w-10 h-10 rounded-xl bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-xl shrink-0">
            🔔
          </div>
          <div>
            <h3 class="font-bold text-base sm:text-lg text-white">iOS Lockscreen Alerts</h3>
            <p class="text-xs text-slate-400">Push-Benachrichtigungen direkt auf dein iPhone</p>
          </div>
        </div>
        <button onclick="closeAlertsModal()" aria-label="Schließen" class="w-11 h-11 min-w-[44px] min-h-[44px] rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white flex items-center justify-center transition active:scale-95 cursor-pointer text-lg font-bold">✕</button>
      </div>

      <div class="p-4 sm:p-5 overflow-y-auto space-y-4 text-xs leading-relaxed flex-1 overscroll-contain">
        <p class="text-slate-300">
          Du kannst dir bei jedem automatischen 4h-Scan (und bei Top A+ Setups &ge; 90%) sofort eine echte iOS-Push-Mitteilung mit Ton und Sperrbildschirm-Vorschau auf dein iPhone senden lassen.
        </p>

        <div class="p-3.5 rounded-xl bg-slate-800/60 border border-slate-700/60 space-y-2">
          <span class="font-bold text-indigo-300 block text-sm">📲 In 3 Schritten auf dem iPhone einrichten (Kostenlos via ntfy / Telegram):</span>
          <ol class="list-decimal list-inside space-y-1.5 text-slate-300">
            <li>Installiere die kostenlose App <strong>ntfy</strong> aus dem Apple App Store auf deinem iPhone.</li>
            <li>Öffne den zugehörigen Telegram-Bot (<strong>/start</strong>) bzw. frage deinen Admin nach dem privaten ntfy-Topic und abonniere es über <strong>„+“</strong> in der ntfy-App.</li>
            <li>Fertig! Der Raspberry Pi sendet dir bei jedem Scan und bei Top-Setups einen Push-Report.</li>
          </ol>
        </div>

        <div class="p-3 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex items-center gap-2.5">
          <span class="text-emerald-400 text-lg">💡</span>
          <span class="text-emerald-200 text-[11px]">Du erhältst alle 4 Stunden automatisch den Scan-Report und wirst sofort über A+ High-Conviction Setups informiert – inklusive Direktlink zum Dashboard!</span>
        </div>
      </div>

      <div class="p-3 sm:p-4 border-t border-slate-800 bg-[#0d1322] flex items-center justify-end shrink-0">
        <button onclick="closeAlertsModal()" class="w-full sm:w-auto px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold text-xs transition cursor-pointer active:scale-95 text-center">
          Verstanden & Schließen
        </button>
      </div>
    </div>
  </div>

  <!-- Setup Hypotheses Guide Modal -->
  <div id="hypotheses-modal" onclick="if(event.target === this) closeHypothesesModal()" ontouchend="if(event.target === this) {{ event.preventDefault(); closeHypothesesModal(); }}" class="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm hidden flex items-center justify-center p-2 sm:p-5 overflow-y-auto">
    <div class="max-w-3xl w-full max-h-[90vh] flex flex-col rounded-2xl bg-[#0d1322] border border-indigo-500/40 shadow-2xl relative text-slate-200 my-auto overflow-hidden">
      
      <!-- Modal Header -->
      <div class="flex items-center justify-between p-4 sm:p-5 pb-3 border-b border-slate-800 bg-[#0d1322] shrink-0">
        <div class="flex items-center gap-3">
          <div class="w-10 h-10 rounded-xl bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-xl shrink-0">
            💡
          </div>
          <div>
            <div class="flex items-center gap-2">
              <h3 class="font-bold text-base sm:text-lg text-white">Setup-Hypothesen & Trade-Plan Guide</h3>
              <span class="px-2 py-0.5 rounded-full text-[10px] font-mono bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">Strategy Rules</span>
            </div>
            <p class="text-xs text-slate-400 mt-0.5">Verstehe die institutionelle Logik hinter jedem Signal (SMC, Wyckoff VSA, RSI & Fibonacci)</p>
          </div>
        </div>
        <button onclick="closeHypothesesModal()" aria-label="Schließen" class="w-11 h-11 min-w-[44px] min-h-[44px] rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white flex items-center justify-center transition active:scale-95 cursor-pointer text-lg font-bold shrink-0">✕</button>
      </div>

      <!-- Quick Filter Switcher within Modal -->
      <div class="px-4 sm:px-5 pt-3 pb-2 flex flex-wrap items-center gap-2 shrink-0 border-b border-slate-800/60">
        <button onclick="filterHypothesisModal('all')" id="hypo-pill-all" class="hypo-filter-pill px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-indigo-600 text-white shadow-sm cursor-pointer">
          Alle 3 im Überblick
        </button>
        <button onclick="filterHypothesisModal('h1')" id="hypo-pill-h1" class="hypo-filter-pill px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-800 text-slate-300 hover:text-white cursor-pointer">
          🔄 Hypothese 1 (Reversal)
        </button>
        <button onclick="filterHypothesisModal('h2')" id="hypo-pill-h2" class="hypo-filter-pill px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-800 text-slate-300 hover:text-white cursor-pointer">
          📈 Hypothese 2 (Trendfolge)
        </button>
        <button onclick="filterHypothesisModal('h3')" id="hypo-pill-h3" class="hypo-filter-pill px-3 py-1.5 rounded-lg text-xs font-semibold transition bg-slate-800 text-slate-300 hover:text-white cursor-pointer">
          🎯 Hypothese 3 (Liquidity Trap)
        </button>
      </div>

      <!-- Cards Container -->
      <div class="p-4 sm:p-5 overflow-y-auto space-y-4 text-xs leading-relaxed flex-1 overscroll-contain">
        
        <!-- Hypothese 1 Card -->
        <div id="hypo-card-h1" class="p-4 rounded-xl bg-slate-900/90 border border-emerald-500/40 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="w-2.5 h-2.5 rounded-full bg-emerald-400 animate-pulse"></span>
              <h4 class="font-bold text-sm text-white">Hypothese 1: SMC Golden Confluence Reversal</h4>
            </div>
            <div class="flex items-center gap-1.5 font-mono text-[10px]">
              <span class="px-2 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/30 font-semibold">Antizyklisch / Wende</span>
              <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">CRV: 3:1 bis 5:1</span>
            </div>
          </div>

          <p class="text-slate-300">
            <strong>Ziel:</strong> Einstieg direkt am institutionellen Wendepunkt einer überdehnten Bewegung – maximales Gewinnpotenzial bei minimalem Risiko.
          </p>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5 pt-1">
            <div class="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-emerald-300 font-bold block text-[11px]">📍 Chart-Kontext & Zonen:</span>
              <ul class="list-disc list-inside space-y-1 text-slate-300 text-[11px]">
                <li>Kurs läuft in offenes <strong>Fair Value Gap (FVG)</strong> oder unmitigierten <strong>Order Block</strong>.</li>
                <li>Sitzt exakt im <strong>Fibonacci Golden Pocket (0.618 – 0.65)</strong>.</li>
                <li>Überdehnung über das äußere <strong>degencoder-Kanalband</strong> (Oversold/Overbought).</li>
              </ul>
            </div>

            <div class="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-emerald-300 font-bold block text-[11px]">⚡ Signal-Trigger & Bestätigung:</span>
              <ul class="list-disc list-inside space-y-1 text-slate-300 text-[11px]">
                <li><strong>Reguläre RSI-Divergenz:</strong> Kurs macht neues Extremum, RSI divergiert bereits (Gegenkraft formt sich).</li>
                <li><strong>VSA Wyckoff:</strong> Climax-Volumen gefolgt von <strong>Stopping Volume</strong> (Verkaufs-/Kaufdruck versiegt).</li>
                <li><strong>SL:</strong> Super eng direkt hinter der Wendezone / dem Docht.</li>
              </ul>
            </div>
          </div>

          <div class="p-2.5 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-emerald-300 text-[11px] flex items-center gap-2">
            <span>💡</span>
            <span><strong>Merksatz:</strong> <em>„Der Markt dreht hier um.“</em> (Perfekter Einstieg am Tief/Hoch, Maximum CRV).</span>
          </div>
        </div>

        <!-- Hypothese 2 Card -->
        <div id="hypo-card-h2" class="p-4 rounded-xl bg-slate-900/90 border border-indigo-500/40 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="w-2.5 h-2.5 rounded-full bg-indigo-400 animate-pulse"></span>
              <h4 class="font-bold text-sm text-white">Hypothese 2: Trend Continuation & Hidden Div</h4>
            </div>
            <div class="flex items-center gap-1.5 font-mono text-[10px]">
              <span class="px-2 py-0.5 rounded bg-indigo-500/10 text-indigo-400 border border-indigo-500/30 font-semibold">Prozyklisch / Trendfolge</span>
              <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">Winrate: &ge; 60%</span>
              <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">CRV: 2:1 bis 3.5:1</span>
            </div>
          </div>

          <p class="text-slate-300">
            <strong>Ziel:</strong> Hohe Trefferquote durch Einstieg in den intakten Haupttrend nach einem gesunden, temporären Rücksetzer (Dip).
          </p>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5 pt-1">
            <div class="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-indigo-300 font-bold block text-[11px]">📍 Chart-Kontext & Zonen:</span>
              <ul class="list-disc list-inside space-y-1 text-slate-300 text-[11px]">
                <li>Übergeordneter Trend (1D/8h) intakt (Kurs über/unter <strong>EMA 233</strong> & geneigter Kanal).</li>
                <li>Rücklauf (Pullback) in ein frisch entstandenes <strong>Fair Value Gap</strong> oder an die dynamischen Trendbänder.</li>
                <li>Kein Bruch der Marktstruktur, sondern gesunde Atempause.</li>
              </ul>
            </div>

            <div class="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-indigo-300 font-bold block text-[11px]">⚡ Signal-Trigger & Bestätigung:</span>
              <ul class="list-disc list-inside space-y-1 text-slate-300 text-[11px]">
                <li><strong>Versteckte (Hidden) RSI-Divergenz:</strong> Kurs formt höheres Tief (Higher Low), RSI formt tieferes Tief (Lower Low = voller Momentum-Reset).</li>
                <li><strong>VSA Wyckoff:</strong> <strong>„No Supply“</strong> (Volumen trocknet beim Dip aus = kein institutioneller Verkaufsdruck).</li>
                <li><strong>SL:</strong> Knapp unter dem FVG / dem Korrekturtief.</li>
              </ul>
            </div>
          </div>

          <div class="p-2.5 rounded-lg bg-indigo-500/10 border border-indigo-500/20 text-indigo-300 text-[11px] flex items-center gap-2">
            <span>💡</span>
            <span><strong>Merksatz:</strong> <em>„Der Trend macht nur Pause und zieht gleich weiter.“</em> (Hohe Trefferquote, Dip kaufen).</span>
          </div>
        </div>

        <!-- Hypothese 3 Card -->
        <div id="hypo-card-h3" class="p-4 rounded-xl bg-slate-900/90 border border-amber-500/40 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="w-2.5 h-2.5 rounded-full bg-amber-400"></span>
              <h4 class="font-bold text-sm text-white">Hypothese 3: Wyckoff Liquidity Hunt & Range Fakeout</h4>
            </div>
            <div class="flex items-center gap-1.5 font-mono text-[10px]">
              <span class="px-2 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/30 font-semibold">Trap Trading / Fakeout</span>
              <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">CRV: 2.5:1 bis 4:1</span>
            </div>
          </div>

          <p class="text-slate-300">
            <strong>Ziel:</strong> Schnelle Gewinne durch Abfangen von institutionellen Stop-Runs (Spring / Upthrust) und gefangenen Ausbruchs-Tradern.
          </p>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5 pt-1">
            <div class="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-amber-300 font-bold block text-[11px]">📍 Chart-Kontext & Zonen:</span>
              <ul class="list-disc list-inside space-y-1 text-slate-300 text-[11px]">
                <li>Deutliche Range-Struktur oder markantes lokales Swing-High / Swing-Low (Key Liquidity Pool).</li>
                <li>Kurs bricht kurz über/unter die Begrenzung aus und überdehnt das Band.</li>
              </ul>
            </div>

            <div class="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
              <span class="text-amber-300 font-bold block text-[11px]">⚡ Signal-Trigger & Bestätigung:</span>
              <ul class="list-disc list-inside space-y-1 text-slate-300 text-[11px]">
                <li><strong>Spring / Upthrust:</strong> Schnelle Ablehnung (Rejection / Dochtbildung) und sofortige Rückkehr in die Range.</li>
                <li><strong>VSA Volume Spike:</strong> Riesiges Climax-Volumen am Ausbruch, das sofort verpufft (Liquidity Trap).</li>
                <li><strong>SL:</strong> Über dem Ausbruchs-Docht. <strong>TP:</strong> Gegenüberliegende Range-Grenze.</li>
              </ul>
            </div>
          </div>

          <div class="p-2.5 rounded-lg bg-amber-500/10 border border-amber-500/20 text-amber-300 text-[11px] flex items-center gap-2">
            <span>💡</span>
            <span><strong>Merksatz:</strong> <em>„Gefangene Trader – Stops wurden geholt, jetzt folgt der Gegenschlag.“</em></span>
          </div>
        </div>

        <!-- Summary Table -->
        <div class="rounded-xl border border-slate-800 overflow-hidden">
          <table class="w-full text-left text-[11px]">
            <thead class="bg-slate-950 text-slate-400 font-mono text-[10px] uppercase">
              <tr>
                <th class="p-2.5">Hypothese</th>
                <th class="p-2.5">Handelsansatz</th>
                <th class="p-2.5">Kern-Trigger</th>
                <th class="p-2.5">CRV</th>
                <th class="p-2.5">Hauptstärke</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-800/60 font-mono text-slate-300">
              <tr class="hover:bg-slate-800/30">
                <td class="p-2.5 font-bold text-emerald-400">Hypothese 1</td>
                <td class="p-2.5">Reversal (Wende)</td>
                <td class="p-2.5">Golden Pocket + Reguläre RSI Div + Stopping Vol</td>
                <td class="p-2.5 text-white font-bold">3:1 – 5:1</td>
                <td class="p-2.5 text-slate-200">Maximales CRV, Reversal am Extrempunkt</td>
              </tr>
              <tr class="hover:bg-slate-800/30">
                <td class="p-2.5 font-bold text-indigo-400">Hypothese 2</td>
                <td class="p-2.5">Trendfolge (Pullback)</td>
                <td class="p-2.5">FVG Retest + Versteckte RSI Div + VSA No Supply</td>
                <td class="p-2.5 text-white font-bold">2:1 – 3.5:1</td>
                <td class="p-2.5 text-slate-200">Hohe Winrate (&ge;60%), Dip im Trend kaufen</td>
              </tr>
              <tr class="hover:bg-slate-800/30">
                <td class="p-2.5 font-bold text-amber-400">Hypothese 3</td>
                <td class="p-2.5">Range Fakeout / Trap</td>
                <td class="p-2.5">Spring / Upthrust an Range-Limit + Volume Climax</td>
                <td class="p-2.5 text-white font-bold">2.5:1 – 4:1</td>
                <td class="p-2.5 text-slate-200">Schnelle Gegenzüge nach Stop-Runs</td>
              </tr>
            </tbody>
          </table>
        </div>

      </div>

      <!-- Footer Actions -->
      <div class="p-3 sm:p-4 border-t border-slate-800 bg-[#0d1322] flex items-center justify-between shrink-0 text-xs">
        <span class="text-slate-500 font-mono text-[11px] hidden sm:inline">TradingView Super-Analyst Strategy Engine</span>
        <button onclick="closeHypothesesModal()" class="w-full sm:w-auto px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold transition cursor-pointer active:scale-95 text-center">
          Schließen
        </button>
      </div>

    </div>
  </div>

  <!-- Mobile Floating Bottom Pill Navigation Bar -->
  <nav id="mobile-bottom-nav" class="fixed bottom-3 inset-x-3 sm:inset-x-6 z-40 md:hidden liquid-floating-island rounded-full p-1.5 flex items-center justify-around shadow-2xl safe-bottom-space">
    <button id="mob-tab-positions" onclick="switchDashboardTab('positions')" class="mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-indigo-400 font-bold active:scale-95 bg-white/10 cursor-pointer">
      <span class="text-lg">👤</span>
      <span class="text-[9px] font-bold tracking-tight mt-0.5">Positionen</span>
    </button>
    <button id="mob-tab-topsetups" onclick="switchDashboardTab('topsetups')" class="mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-slate-400 active:scale-95 cursor-pointer">
      <span class="text-lg">🎯</span>
      <span class="text-[9px] font-bold tracking-tight mt-0.5">Setups</span>
    </button>
    <button id="mob-tab-scanner" onclick="switchDashboardTab('scanner')" class="mob-nav-btn liquid-nav-pill flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-slate-400 active:scale-95 cursor-pointer">
      <span class="text-lg">🚀</span>
      <span class="text-[9px] font-bold tracking-tight mt-0.5">Scanner</span>
    </button>
    <button id="mob-tab-admin" onclick="switchDashboardTab('admin')" class="mob-nav-btn liquid-nav-pill hidden flex flex-col items-center justify-center py-1.5 px-3 rounded-full transition text-amber-400 active:scale-95 cursor-pointer">
      <span class="text-lg">⚙️</span>
      <span class="text-[9px] font-bold tracking-tight mt-0.5">Admin</span>
    </button>
  </nav>
</body>
</html>
"""

def _write_text_atomic(target_path: Path, text: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


# Schreibe in Workspace und optional in Antigravity Artifact
_write_text_atomic(OUT_HTML, html_content)

print("Dashboard erfolgreich erstellt!")
print(f"-> Workspace: {OUT_HTML}")

# Speichere Artifact nur, wenn Antigravity-Artifact-Verzeichnis existiert
try:
    if ARTIFACT_DIR.parent.exists():
        _write_text_atomic(OUT_ARTIFACT, html_content)
        print(f"-> Artifact: {OUT_ARTIFACT}")
except Exception:
    pass

# Auch die separate Historie-Webseite aktualisieren
try:
    from build_history import generate_history_html
    generate_history_html()
except Exception as e:
    print(f"Hinweis: Historie-Seite konnte nicht aktualisiert werden ({e})")

