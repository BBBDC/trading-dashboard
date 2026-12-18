#!/usr/bin/env python3
"""
strategy_lab_export.py
======================
Exportiert alle konsolidierten Ergebnisse des Opus-Strategy-Labs (Batches 1-5,
74 Strategien), Korrelationsmatrix der 10 Holdout-Gewinner sowie die finale
Opus KI-Portfolio-Empfehlung nach dashboard/strategy_lab_results.json.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "knowledge_base" / "audit_cache"
OUT_FILE = BASE_DIR / "dashboard" / "strategy_lab_results.json"


def _load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            return json.loads(raw[start : end + 1])
        return {}


def export_strategy_lab_results() -> Path:
    prescreen = _load_json(CACHE_DIR / "opus_strategy_prescreen.json")
    lab = _load_json(CACHE_DIR / "opus_strategy_lab_results.json")
    post_audit = _load_json(CACHE_DIR / "opus_post_audit.json")
    holdout = _load_json(CACHE_DIR / "opus_holdout_and_iteration.json")
    final_verdict = _load_json(CACHE_DIR / "opus_final_verdict.json")
    corr_10 = _load_json(CACHE_DIR / "portfolio_10_correlation.json")
    portfolio_rec = _load_json(CACHE_DIR / "opus_portfolio_recommendation.json")
    eq_res = _load_json(CACHE_DIR / "cross_asset_equities_results.json")
    eq_audit = _load_json(CACHE_DIR / "opus_cross_asset_audit.json")
    inc_port = _load_json(BASE_DIR / "knowledge_base" / "opus_portfolio_incubator.json")

    core_ids = {x["id"]: x for x in portfolio_rec.get("recommended_core", [])}
    reserve_ids = {x["id"]: x for x in portfolio_rec.get("reserve_or_redundant", [])}
    avg_corr = corr_10.get("avg_abs_corr", {})
    eq_by_id = {r["id"]: r for r in eq_res.get("results", [])}
    ca_winners = set(eq_audit.get("cross_asset_winners", []))
    eq_near = set(eq_audit.get("equity_near_misses", []))
    eq_per_strat = eq_audit.get("per_strategy", {})

    reviews_by_key: Dict[str, Dict[str, Any]] = {}
    for rev in post_audit.get("strategy_reviews", []):
        reviews_by_key[rev.get("id", "")] = rev

    runs_by_id: Dict[str, List[Dict[str, Any]]] = {}
    for r in lab.get("results", []):
        sid = r.get("id", "")
        key = f"{sid}_{r.get('universe', '')}"
        rev = reviews_by_key.get(key) or reviews_by_key.get(sid) or {}
        enriched = dict(r)
        if rev:
            enriched["opus_verdict"] = rev.get("verdict")
            enriched["opus_why"] = rev.get("why")
            enriched["opus_next_step"] = rev.get("next_step")
        runs_by_id.setdefault(sid, []).append(enriched)

    strategies: List[Dict[str, Any]] = []

    # Batch 1 (STRAT_01..STRAT_08)
    for cand in prescreen.get("candidates", []):
        sid = cand["id"]
        runs = runs_by_id.get(sid, [])
        best_status = "EXCLUDED_PRE_BACKTEST"
        if cand.get("pre_screen_decision") != "EXCLUDE":
            if any(x.get("gate_pass") for x in runs):
                best_status = "IS_VAL_PASS"
            elif any(x.get("opus_verdict") == "NEAR_MISS" for x in runs):
                best_status = "NEAR_MISS"
            elif sid == "STRAT_06":
                best_status = "NEGATIVE_CONTROL_FAIL"
            else:
                best_status = "FAILED"

        ho_entry = holdout.get("holdout_audit", {}).get("strategies", {}).get(sid)
        if ho_entry:
            best_status = "HOLDOUT_PASS" if ho_entry.get("holdout_pass") else "HOLDOUT_FAIL"

        strategies.append({
            "id": sid,
            "batch": 1,
            "name": cand.get("name"),
            "category": cand.get("category"),
            "universes": cand.get("universes", []),
            "hypothesis": cand.get("hypothesis"),
            "entry_rule": cand.get("entry_rule"),
            "exit_rule": cand.get("exit_rule"),
            "pre_screen_decision": cand.get("pre_screen_decision"),
            "pre_screen_reason": cand.get("pre_screen_reason"),
            "final_status": best_status,
            "opus_core_pick": core_ids.get(sid),
            "opus_reserve_note": reserve_ids.get(sid),
            "avg_abs_corr": avg_corr.get(sid),
            "equity_cross_test": eq_by_id.get(sid),
            "cross_asset_status": ("CROSS_ASSET" if sid in ca_winners else ("EQUITY_NEAR_MISS" if sid in eq_near else ("CRYPTO_ONLY" if sid in eq_by_id else None))),
            "opus_equity_note": eq_per_strat.get(sid),
            "runs": runs,
            "holdout": ho_entry,
        })

    # Batches 2-5 (STRAT_09..STRAT_74)
    batch_files = [
        (2, "opus_batch2_prescreen.json", "opus_batch2_results.json"),
        (3, "opus_batch3_prescreen.json", "opus_batch3_results.json"),
        (4, "opus_batch4_prescreen.json", "opus_batch4_results.json"),
        (5, "opus_batch5_prescreen.json", "opus_batch5_results.json"),
    ]
    for b_num, pre_name, res_name in batch_files:
        b_pre = _load_json(CACHE_DIR / pre_name)
        b_res = _load_json(CACHE_DIR / res_name)
        res_map = {r["id"]: r for r in b_res.get("results", [])}
        for cand in b_pre.get("candidates", []):
            sid = cand["id"]
            r = res_map.get(sid, {})
            ho = r.get("holdout")
            if ho:
                st = "HOLDOUT_PASS" if ho.get("holdout_pass") else "HOLDOUT_FAIL"
            elif r.get("gate_pass"):
                st = "IS_VAL_PASS"
            else:
                st = "FAILED"
            strategies.append({
                "id": sid,
                "batch": b_num,
                "name": cand.get("name"),
                "category": cand.get("family", cand.get("category", "Trend")),
                "universes": [cand.get("universe")] if cand.get("universe") else [],
                "hypothesis": cand.get("hypothesis"),
                "entry_rule": cand.get("entry_rule"),
                "exit_rule": cand.get("exit_rule"),
                "pre_screen_decision": "BACKTEST",
                "pre_screen_reason": f"Batch {b_num} ({cand.get('universe')}, {cand.get('direction', 'LONG')})",
                "final_status": st,
                "opus_core_pick": core_ids.get(sid),
                "opus_reserve_note": reserve_ids.get(sid),
                "avg_abs_corr": avg_corr.get(sid),
                "equity_cross_test": eq_by_id.get(sid),
                "cross_asset_status": ("CROSS_ASSET" if sid in ca_winners else ("EQUITY_NEAR_MISS" if sid in eq_near else ("CRYPTO_ONLY" if sid in eq_by_id else None))),
                "opus_equity_note": eq_per_strat.get(sid),
                "runs": [r] if r else [],
                "holdout": ho,
            })

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "acceptance_criteria": prescreen.get("acceptance_criteria", {}),
        "exclusion_criteria": prescreen.get("exclusion_criteria", []),
        "holdout_preconditions": post_audit.get("holdout_preconditions", []),
        "overall_assessment": post_audit.get("overall_assessment", ""),
        "final_verdict": final_verdict,
        "portfolio_recommendation": portfolio_rec,
        "portfolio_10_correlation": corr_10,
        "cross_asset_equities": {
            "equity_1d_count": eq_res.get("equity_1d_count", 0),
            "equity_4h_count": eq_res.get("equity_4h_count", 0),
            "audit": eq_audit,
        },
        "opus_incubator": inc_port,
        "is_forensics": holdout.get("is_forensics", {}),
        "holdout_audit": holdout.get("holdout_audit", {}),
        "strat03_monthly_portfolio": holdout.get("strat03_monthly_portfolio", {}),
        "strategies": strategies,
    }

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return OUT_FILE


if __name__ == "__main__":
    out = export_strategy_lab_results()
    print(f"Exportiert: {out}")
