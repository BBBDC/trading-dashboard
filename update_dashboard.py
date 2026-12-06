#!/usr/bin/env python3
"""
TradingView Super-Analyst – Master Update Engine.
Führt die gesamte Analyse-Pipeline in einem einzigen Befehl aus:
1. Synchronisation der Live-Watchlists (Erkennt neue Symbole, löscht entfernte)
2. Abruf & Caching der echten OHLCV-Marktdaten über TradingView MCP
3. Berechnung aller Indikatoren (degencoder, FVGs, OBs, Fib GP, VSA, RSI Divs)
4. Evaluierung der Setups, Confluence-Scoring & Trade-Planung
5. Generierung aller 174+ Vektor-Charts (SVG) mit echten Kerzen und dynamischen Kurven
6. Erstellung des interaktiven HTML-Dashboards (dashboard/index.html)
"""

import os
import sys
import time
import json
import fcntl
import argparse
from pathlib import Path
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent
ENABLE_LEGACY_AI_INCUBATOR = False  # Archiviert & deaktiviert gemaess Opus-5.5-Audit (Hard-Stop -16.05R)
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"
CHARTS_DIR = BASE_DIR / "dashboard" / "charts"
DASHBOARD_HTML = BASE_DIR / "dashboard" / "index.html"
LOCK_FILE = BASE_DIR / ".update_dashboard.lock"


def stage_banner(title):
    print("\n" + "=" * 65)
    print(f"  {title}")
    print("=" * 65)


def run_pipeline(force_download=False, skip_download=False, git_push=False, force_all=False, collect_only=False):
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = open(LOCK_FILE, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fd.close()
        print("⏸️ Pipeline-Lock aktiv: Ein anderer update_dashboard.py Lauf ist bereits aktiv. Überspringe überlappenden Start.")
        return

    try:
        lock_fd.write(f"pid={os.getpid()} started={datetime.now(timezone.utc).isoformat()}\n")
        lock_fd.flush()
        _run_pipeline_locked(
            force_download=force_download,
            skip_download=skip_download,
            git_push=git_push,
            force_all=force_all,
            collect_only=collect_only,
        )
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fd.close()


def _run_pipeline_locked(force_download=False, skip_download=False, git_push=False, force_all=False, collect_only=False):
    start_time = time.time()
    stage_banner("🚀 STARTE TRADINGVIEW SUPER-ANALYST MASTER PIPELINE")

    # STAGE 0.5: AI Quota & Triade-Council Limit-Sentinel
    stage_banner("STUFE 0.5: AI Quota Sentinel & Triade-Council Limit-Check")
    try:
        from ai_quota_sentinel import update_and_check_quotas
        print("🤖 [AI Quota Sentinel] Prüfe Claude Opus 5.5 & Grok Build 4.7 Limits...")
        ai_state = update_and_check_quotas()
        print(
            f"   🏛️ Claude Opus 5.5: 5h {ai_state['claude']['session_used_pct']}% | "
            f"Woche {ai_state['claude'].get('week_used_pct', 0)}% "
            f"(Status: {ai_state['claude']['status']}, Effort: {ai_state['claude']['active_effort']})"
        )
        g_st = ai_state.get("gemini", {})
        if g_st:
            print(
                f"   ⚡ Gemini 4 Pro: 5h {g_st.get('five_hour_remaining_pct', 100.0):.1f}% frei | "
                f"Woche {g_st.get('weekly_remaining_pct', 100.0):.1f}% frei (Pace {g_st.get('pace_ratio', 1.0):.2f}x | "
                f"Core={g_st.get('effective_effort_core', 'high')}, Scan={g_st.get('effective_effort_scan', 'high')})"
            )
        print(f"   ⚡ Grok Build 4.7: {ai_state['grok']['estimated_pct']}% Last (Status: {ai_state['grok']['status']}, Effort: {ai_state['grok']['active_effort']})")
    except Exception as e:
        print(f"⚠️ Warnung beim AI Quota Sentinel Check: {e}")

    # STAGE 1: Watchlist Synchronisation
    stage_banner("STUFE 1: Watchlists mit TradingView synchronisieren")
    from sync_watchlists import sync_watchlists
    sync_watchlists()

    # STAGE 1.2: TradingView Scanner Live-Kurse abrufen & Cache vorab synchronisieren
    stage_banner("STUFE 1.2: TradingView Scanner Live-Kurse abrufen & synchronisieren")
    try:
        from tv_live_quotes import sync_all_live_prices
        sync_all_live_prices()
    except Exception as e:
        print(f"Warnung beim TradingView Scanner Live-Sync: {e}")

    if collect_only:
        stage_banner("STUFE 2: Stündliche 1h & 4h Datensammlung über TV MCP")
        from fetch_real_ohlcv_cache import sync_all_real_data
        with open(DB_FILE, "r", encoding="utf-8") as f:
            all_assets = json.load(f).get("assets", [])
        open_symbols = [a["symbol"] for a in all_assets if a.get("market_state", {}).get("is_open", True)]
        sync_all_real_data(due_symbols=open_symbols, collect_only=True)
        print("✅ Stündlicher 1h/4h Cache erfolgreich aktualisiert. Pipeline beendet.")
        return

    # STAGE 1.5: Market Gatekeeper (Smarte Markt-Sessions)
    from market_schedule import filter_assets_for_run
    with open(DB_FILE, "r", encoding="utf-8") as f:
        db = json.load(f)
    all_assets = db.get("assets", [])

    due_assets, skipped_assets, stats = filter_assets_for_run(all_assets, force_all=force_all)
    due_symbols = [a["symbol"] for a in due_assets]

    print("\n" + "-" * 65)
    print("  🛡️ MARKET GATEKEEPER: Status der Markt-Sessions")
    print("-" * 65)
    for cat, c_data in stats["categories"].items():
        print(f"  • {cat:<20}: Offen={c_data['open']:>2} | Geschlossen={c_data['closed']:>2} | Fällig={c_data['due']:>2}")
    print("-" * 65)
    print(f"  Ergebnis: {len(due_symbols)}/{len(all_assets)} Assets fällig zur Aktualisierung.")
    print("-" * 65)

    if not due_symbols and not force_all:
        print("\nℹ️ Keine Märkte fällig für vollen Analyse-Durchlauf (Zyklus aktiv).")
        print("Starte stündliche 1h & 4h Datensammlung für offene Märkte (0 KI-Tokens verbraucht)...")
        from fetch_real_ohlcv_cache import sync_all_real_data
        open_symbols = [a["symbol"] for a in all_assets if a.get("market_state", {}).get("is_open", True)]
        sync_all_real_data(due_symbols=open_symbols, collect_only=True)
        print("Aktualisiere stündliche Live-Kurse, Portfolio & AI-Incubator...")
        from market_evaluator import analyze_all_markets
        analyze_all_markets(due_symbols=[])
        if ENABLE_LEGACY_AI_INCUBATOR:
            try:
                from ai_incubator import run_incubator_cycle
                run_incubator_cycle()
            except Exception as e:
                print(f"Warnung beim AI-Incubator (Zwischen-Scan): {e}")
        else:
            print("⏸️ AI Incubator (5m/15m) archiviert & deaktiviert gemäß Opus-Audit (Hard-Stop -16.05R).")
        try:
            from opus_portfolio_incubator import run_opus_portfolio_incubator
            run_opus_portfolio_incubator()
        except Exception as e:
            print(f"Warnung beim Opus-Portfolio-Inkubator (Zwischen-Scan): {e}")
        import subprocess
        subprocess.run([sys.executable, str(BASE_DIR / "build_dashboard.py")], check=True)
        if git_push:
            git_sync_dashboard()
        print("✅ Stündlicher Cache, Live-Kurse, Portfolio & Inkubator erfolgreich aktualisiert. Pipeline beendet.")
        return

    # STAGE 2: Echte Marktdaten herunterladen / cachen
    if not skip_download:
        stage_banner("STUFE 2: Echte OHLCV-Marktdaten über TV MCP laden")
        from fetch_real_ohlcv_cache import sync_all_real_data
        sync_all_real_data(due_symbols=None if force_all else due_symbols)
    else:
        print("Überspringe OHLCV-Download (Cache wird verwendet).")

    # STAGE 3: Multi-Timeframe-Marktanalyse & KI-Interpretation
    stage_banner("STUFE 3: Multi-Timeframe-Analyse & KI-Interpretation (Gemini / SMC)")
    from market_evaluator import analyze_all_markets
    analyze_all_markets(due_symbols=None if force_all else due_symbols, force_all=force_all)

    # STAGE 4: Charts generieren
    stage_banner("STUFE 4: Vektor-Charts mit echten Kerzen & Indikatoren rendern")
    import subprocess
    chart_cmd = [sys.executable, str(BASE_DIR / "generate_all_charts.py")]
    if not force_all and due_symbols:
        chart_cmd.extend(["--symbols", ",".join(due_symbols)])
    subprocess.run(chart_cmd, check=True)

    # STAGE 4.8: AI Paper-Trading Incubator & Opus Portfolio Incubator
    stage_banner("STUFE 4.8: AI Incubator Status & Opus Portfolio Incubator")
    if ENABLE_LEGACY_AI_INCUBATOR:
        try:
            from ai_incubator import run_incubator_cycle
            run_incubator_cycle()
        except Exception as e:
            print(f"Warnung beim AI-Incubator: {e}")
    else:
        print("⏸️ Legacy AI Incubator (5m/15m) archiviert & deaktiviert gemäß Opus-Audit (Hard-Stop -16.05R).")
    try:
        from opus_portfolio_incubator import run_opus_portfolio_incubator
        run_opus_portfolio_incubator()
    except Exception as e:
        print(f"Warnung beim Opus-Portfolio-Inkubator: {e}")

    # STAGE 5: Dashboard & Historie kompilieren
    stage_banner("STUFE 5: HTML-Dashboard & Live-Historie aktualisieren")
    subprocess.run([sys.executable, str(BASE_DIR / "build_dashboard.py")], check=True)

    # STAGE 6: Git-Hosting Synchronisation (optional / bei --git-push)
    if git_push:
        git_sync_dashboard()

    # STAGE 7: Executive Summary & Smart Alerts
    elapsed = round(time.time() - start_time, 1)
    stage_banner(f"✅ PIPELINE ERFOLGREICH ABGESCHLOSSEN ({elapsed}s)")

    if DB_FILE.exists():
        with open(DB_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)

        total = db.get("total_analyzed", 0)
        long_cnt = db.get("long_count", 0)
        short_cnt = db.get("short_count", 0)
        neutral_cnt = db.get("neutral_count", 0)

        print(f"Gescannte Assets : {total}")
        print(f"LONG-Setups      : {long_cnt}")
        print(f"SHORT-Setups     : {short_cnt}")
        print(f"NEUTRAL (Wait)   : {neutral_cnt}")
        br_sum = db.get("block_reasons_summary") or {}
        if br_sum:
            br_str = " · ".join(f"{k}: {v}" for k, v in list(br_sum.items())[:5])
            print(f"Fehlende Bed.    : {br_str}")
        sb_sum = db.get("single_blocker_summary") or {}
        if sb_sum:
            sb_str = " · ".join(f"{k}: {v}" for k, v in list(sb_sum.items())[:4])
            print(f"1-Blocker (Nah)  : {sb_str}")
        nm_sum = db.get("nearmiss_shadow_summary") or {}
        if nm_sum:
            print(f"Beinahe-Shadow   : {nm_sum.get('active_count', 0)} offen / {nm_sum.get('closed_count', 0)}/{nm_sum.get('evaluation_target', 50)} geschlossen (E[R]={nm_sum.get('expectancy_r', 0.0):+.3f})")
        print("-" * 65)
        print("TOP 5 HIGH-CONVICTION SETUPS:")
        top_assets = [a for a in db.get("assets", []) if a.get("signal") != "NEUTRAL"][:5]
        for idx, a in enumerate(top_assets, 1):
            sym = a["symbol"]
            sig = a["signal"]
            score = a["score"]
            crv = a["crv"]
            entry = a["entry_range"][0]
            sl = a["stop_loss"]
            tp2 = a["take_profit_2"]
            print(f"  {idx}. [{sig} | {score}%] {a['name']} ({sym})")
            print(f"     Setup: {a['setup_name']} | CRV: {crv}:1")
            print(f"     Entry: {entry:,.2f} | SL: {sl:,.2f} | TP2: {tp2:,.2f}")
        print("=" * 65)
        print(f"Dashboard verfügbar unter: file://{DASHBOARD_HTML.resolve()}\n")

        # iOS Alerts versenden
        try:
            from notifications import send_scan_summary_notification
            send_scan_summary_notification(db)
        except Exception as e:
            print(f"Benachrichtigungs-Fehler: {e}")


def git_sync_dashboard():
    stage_banner("STUFE 6: Git-Hosting Synchronisation")
    import subprocess
    try:
        res = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=str(BASE_DIR), capture_output=True, text=True)
        if res.returncode != 0:
            print("Kein Git-Repository gefunden.")
            return

        subprocess.run(["git", "add", "dashboard/", "knowledge_base/live_watchlists.json", "knowledge_base/autonomous_portfolio.json", "knowledge_base/trade_memory.json", "knowledge_base/user_positions.json"], cwd=str(BASE_DIR), check=True)

        diff_res = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(BASE_DIR))
        committed = False
        if diff_res.returncode == 0:
            print("Keine neuen Dashboard-Änderungen zum Committen.")
        else:
            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            commit_msg = f"chore(dashboard): auto-update scan results ({now_str})"
            subprocess.run(["git", "commit", "-m", commit_msg], cwd=str(BASE_DIR), check=True)
            print(f"✅ Dashboard erfolgreich committet: {commit_msg}")
            committed = True

        # Nur pushen, wenn tatsächlich ein neuer Commit vorliegt oder ungesendete Commits existieren
        if not committed:
            status_res = subprocess.run(["git", "status", "-sb"], cwd=str(BASE_DIR), capture_output=True, text=True)
            if "ahead" not in status_res.stdout:
                print("Dashboard ist bereits synchron mit Git-Hosting. Kein Push erforderlich.")
                return

        remote_res = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(BASE_DIR), capture_output=True, text=True)
        if remote_res.returncode == 0 and remote_res.stdout.strip():
            origin_url = remote_res.stdout.strip()
            print(f"Pushe Dashboard-Update zu Git-Hosting ({origin_url})...")
            push_res = subprocess.run(["git", "push", "origin", "main"], cwd=str(BASE_DIR), capture_output=True, text=True)
            if push_res.returncode == 0:
                print("✅ Git Push erfolgreich abgeschlossen! Dashboard-Hosting ist aktuell.")
            else:
                print(f"⚠️ Git Push Warnung: {push_res.stderr.strip()}")
        else:
            print("ℹ️ Lokales Dashboard committet. Kein Git-Remote 'origin' konfiguriert.")
            print("   Tipp: Sobald du 'git remote add origin <url>' ausführst, wird automatisch gepusht.")
    except Exception as e:
        print(f"Git-Sync Fehler: {e}")


def main():
    parser = argparse.ArgumentParser(description="TradingView Super-Analyst Master Update Pipeline")
    parser.add_argument("--skip-download", action="store_true", help="Überspringt den MCP-Download und nutzt vorhandene gecachte Bars")
    parser.add_argument("--force-download", action="store_true", help="Erzwingt vollständigen Neuabruf aller OHLCV-Bars")
    parser.add_argument("--git-push", action="store_true", help="Committet und pusht Dashboard-Änderungen automatisch in das Git-Hosting")
    parser.add_argument("--force", action="store_true", help="Erzwingt Voll-Scan aller 59 Assets unabhängig von Marktzeiten")
    parser.add_argument("--collect-only", action="store_true", help="Führt nur die stündliche 1h/4h-Datensammlung durch ohne KI-Analyse")
    args = parser.parse_args()

    run_pipeline(
        force_download=args.force_download,
        skip_download=args.skip_download,
        git_push=args.git_push,
        force_all=args.force,
        collect_only=args.collect_only
    )


if __name__ == "__main__":
    main()
