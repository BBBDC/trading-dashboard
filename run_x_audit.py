#!/usr/bin/env python3
"""
run_x_audit.py
==============
End-to-End Orchestrierung für X-User Backtest & Forensik-Audit:
  1. Historische Tweet-Sammlung über lokale Grok CLI (x_grok_collector.py)
  2. Strukturierte Signal-Klassifikation über lokale Grok CLI (x_signal_classifier.py)
  3. Blinde Fundamental-/Qualitäts-Kalibrierung über Claude Opus 5.5 CLI (x_opus_auditor.py)
  4. Deterministischer Zero-Lookahead-Backtest (x_backtest_engine.py)
  5. Forensisches 24-Monats-Gutachten durch Claude Opus 5.5 CLI (x_opus_auditor.py)
  6. Persistierung in knowledge_base/x_audit_results.json + Export -> dashboard/x_audit_results.json
  7. Optionaler Dashboard-Rebuild (build_dashboard.py)
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from x_audit_export import _sanitize_json, export_x_audit_results
from x_backtest_engine import run_backtest_for_account
from x_grok_collector import ARCHIVE_ROOT, _atomic_write_json, collect_user_tweets
from x_opus_auditor import calibrate_signals_with_opus, run_forensic_audit_with_opus
from x_signal_classifier import classify_user_tweets

BASE_DIR = Path(__file__).resolve().parent
AUDIT_RESULTS_FILE = BASE_DIR / "knowledge_base" / "x_audit_results.json"


def _save_account_result(account_result: Dict[str, Any]) -> None:
    existing: Dict[str, Any] = {"schema_version": 1, "accounts": []}
    if AUDIT_RESULTS_FILE.exists():
        try:
            with open(AUDIT_RESULTS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict) and isinstance(loaded.get("accounts"), list):
                existing = loaded
        except Exception:
            pass

    handle_low = account_result["handle"].lower()
    kept = [a for a in existing.get("accounts", []) if str(a.get("handle", "")).lower() != handle_low]
    kept.insert(0, account_result)

    payload = _sanitize_json({
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "accounts": kept,
    })
    _atomic_write_json(AUDIT_RESULTS_FILE, payload)


def run_pipeline(
    handle: str = "Roman_Trading",
    months: int = 24,
    opus_effort: str = "high",
    skip_collect: bool = False,
    skip_classify: bool = False,
    force_collect: bool = False,
    force_classify: bool = False,
    rebuild_dashboard: bool = False,
) -> Dict[str, Any]:
    clean_handle = handle.lstrip("@").strip()
    print("=" * 72)
    print(f"🐦 X-USER AUDIT PIPELINE: @{clean_handle} | {months} Monate | Opus Effort={opus_effort}")
    print("=" * 72)

    # 1. Tweet-Sammlung via Grok CLI
    archive_file = ARCHIVE_ROOT / f"{clean_handle}.json"
    if skip_collect and archive_file.exists():
        print(f"⏭️ Überspringe Sammlung, lade bestehendes Archiv: {archive_file}")
    else:
        collect_user_tweets(clean_handle, months=months, force_collect=force_collect, effort="low")

    # 2. Signal-Klassifikation via Grok CLI
    classified_file = ARCHIVE_ROOT / f"{clean_handle}_classified.json"
    if skip_classify and classified_file.exists():
        print(f"⏭️ Überspringe Klassifikation, lade bestehende Datei: {classified_file}")
        with open(classified_file, "r", encoding="utf-8") as f:
            classified_data = json.load(f)
    else:
        classified_data = classify_user_tweets(
            clean_handle,
            force_classify=force_classify or force_collect,
        )

    # 3. Blinde Qualitäts-/Fundamental-Kalibrierung via Claude Opus 5.5 CLI (ohne Zukunftskurse)
    cal = calibrate_signals_with_opus(
        clean_handle,
        classified_data.get("tweets", []),
        effort=opus_effort,
        checkpoint_path=classified_file,
        archive_meta=classified_data,
    )
    classified_data["tweets"] = cal["tweets"]
    # Aktualisierte Kategorie-Zähler auch in _classified.json persistieren
    new_counts: Dict[str, int] = {}
    for t in classified_data["tweets"]:
        c = t.get("category", "NOISE")
        new_counts[c] = new_counts.get(c, 0) + 1
    classified_data["category_counts"] = new_counts
    classified_data["opus_calibration_meta"] = cal["meta"]
    _atomic_write_json(classified_file, classified_data)

    # 4. Deterministischer Zero-Lookahead-Backtest
    print("📊 [Backtest Engine] Starte deterministischen Kurs-Backtest...")
    account_result = run_backtest_for_account(
        clean_handle,
        classified_data,
        opus_effort=opus_effort,
        calibration_meta=cal["meta"],
    )

    # 5. Forensisches 24-Monats-Gutachten via Claude Opus 5.5 CLI
    opus_input_summary = {
        "handle": account_result["display_name"],
        "period": account_result["period"],
        "collection_stats": {
            k: account_result["collection_stats"].get(k)
            for k in ("total_chunks", "ok_chunks", "empty_chunks", "unique_tweets", "rejected_counts")
        },
        "category_counts": account_result["category_counts"],
        "scores": account_result["scores"],
        "metrics": account_result["metrics"],
        "timing_simulation": {
            k: account_result["timing_simulation"].get(k)
            for k in ("available", "start_date", "end_date", "btc_calls_used", "regime_switches", "btc_24m_context", "btc_buy_hold", "long_cash", "long_short")
        },
    }
    account_result["opus_audit"] = run_forensic_audit_with_opus(
        clean_handle,
        opus_input_summary,
        account_result["calls"],
        effort=opus_effort,
    )

    # 6. Speichern & Export für Dashboard
    _save_account_result(account_result)
    exported = export_x_audit_results()

    print("-" * 72)
    sc = account_result["scores"]
    cl = account_result["metrics"]["clustered"]
    h30 = cl["horizons"]["30d"]
    hm = cl["horizon_matched"]
    print(f"🏆 Ergebnis @{clean_handle}: Trust-Score = {sc['trust_score']}/100 | Perf={sc['perf_score']} | R:R={sc['rr_score']} | Klarheit={sc['clarity_score']} | Fundamental={sc['fundamental_score']}")
    print(f"   Calls (geclustert/roh): {cl['count']} / {account_result['metrics']['raw']['count']} | CHART_ONLY (ausgeschlossen): {account_result['category_counts']['CHART_ONLY']} | UNFALSIFIABLE: {account_result['category_counts']['UNFALSIFIABLE']}")
    print(f"   +30d (geclustert): n={h30['n']}, Hit-Rate={h30['win_rate_pct']}%, Median={h30['median_pct']}%, p={h30['p_value']}")
    print(f"   Matched Horizon:   n={hm['n']}, Hit-Rate={hm['win_rate_pct']}%, Median={hm['median_pct']}%, MFE/MAE={cl['mfe_mae_ratio']}")
    print(f"   Opus 5.5 Verdict:  {account_result['opus_audit'].get('verdict_label')} (Opus Score: {account_result['opus_audit'].get('opus_trust_score')})")
    print(f"   Exportiert nach:   {exported}")

    # 7. Dashboard neu bauen, falls angefordert
    if rebuild_dashboard:
        print("🏗️ Baue Dashboard neu (build_dashboard.py)...")
        rc = subprocess.run([sys.executable, str(BASE_DIR / "build_dashboard.py")], check=False).returncode
        if rc != 0:
            raise RuntimeError(f"build_dashboard.py beendet mit Exit-Code {rc}")

    return account_result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="X-Account Backtest & Forensik-Audit (Grok CLI + Opus 5.5 CLI)")
    p.add_argument("--handle", default="Roman_Trading")
    p.add_argument("--months", type=int, default=24)
    p.add_argument("--opus-effort", default="high", choices=["off", "low", "medium", "high"])
    p.add_argument("--skip-collect", action="store_true")
    p.add_argument("--skip-classify", action="store_true")
    p.add_argument("--force-collect", action="store_true")
    p.add_argument("--force-classify", action="store_true")
    p.add_argument("--rebuild-dashboard", action="store_true")
    args = p.parse_args()
    run_pipeline(
        handle=args.handle,
        months=args.months,
        opus_effort=args.opus_effort,
        skip_collect=args.skip_collect,
        skip_classify=args.skip_classify,
        force_collect=args.force_collect,
        force_classify=args.force_classify,
        rebuild_dashboard=args.rebuild_dashboard,
    )
