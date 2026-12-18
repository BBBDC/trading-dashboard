#!/usr/bin/env python3
"""
x_opus_auditor.py
=================
Claude Opus 5.5 CLI-Anbindung (--model opus --effort <low|medium|high|off>) für:
  Stufe 4a: Blinde Fundamental- & Qualitäts-Kalibrierung (ohne Zukunftskurse)
  Stufe 4b: Forensisches 24-Monats-Audit auf Basis der echten Backtest-Zahlen
"""

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from x_grok_collector import _atomic_write_json, extract_json_payload
from x_signal_classifier import VALID_CATEGORIES, VALID_DIRECTIONS

CLAUDE_BIN = "/home/admin/.local/bin/claude"
VALID_EFFORTS = {"off", "low", "medium", "high"}
VALID_RED_FLAGS = {
    "HEDGED_BOTH_SIDES",
    "NO_INVALIDATION",
    "HINDSIGHT_SPIN",
    "ENGAGEMENT_BAIT",
    "MOVING_GOALPOSTS",
    "REPEATED_BROKEN_CLOCK",
}


def _check_claude_quota() -> Dict[str, Any]:
    try:
        from ai_quota_sentinel import get_claude_usage
        return get_claude_usage()
    except Exception as exc:
        return {"status": "UNKNOWN", "session_pct": 0, "week_pct": 0, "error": str(exc)}


def _run_claude_stdin(prompt: str, effort: str = "high", timeout: int = 360) -> Tuple[int, str, str]:
    """Ruft Claude Opus 5.5 CLI sauber über stdin (ohne ARG_MAX-Risiko) auf."""
    cmd = [
        CLAUDE_BIN,
        "-p",
        "--model", "opus",
        "--effort", effort,
        "--no-session-persistence",
        "--tools", "",
    ]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def _apply_opus_reviews(tweets: List[Dict[str, Any]], opus_map: Dict[str, Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int, int]:
    """Wendet Opus-Reviews auf Tweet-Liste an; bewahrt bestehende Opus-Felder, falls kein neues Review vorliegt."""
    overrides = 0
    checked = 0
    updated_tweets: List[Dict[str, Any]] = []
    for t in tweets:
        nt = dict(t)
        rev = opus_map.get(str(t["tweet_id"]))
        if rev:
            ov = rev.get("opus_category_override")
            ov_norm = str(ov).strip().upper() if ov else None
            orig_cat = nt.get("grok_category") or nt.get("category")
            if ov_norm in VALID_CATEGORIES and ov_norm != orig_cat:
                nt["opus_category_override"] = ov_norm
                nt["category"] = ov_norm
                if ov_norm in {"CHART_ONLY", "UNFALSIFIABLE", "NOISE"}:
                    nt["direction"] = "NEUTRAL"
                    nt["entry_price"] = None
                    nt["invalidation_sl"] = None
                    nt["target_price"] = None
                    if ov_norm == "NOISE":
                        nt["asset"] = "NONE"
                elif nt.get("direction") not in {"LONG", "SHORT"} or nt.get("asset") in {"NONE", "", None}:
                    nt["category"] = "UNFALSIFIABLE"
                    nt["direction"] = "NEUTRAL"
            else:
                nt["opus_category_override"] = None

            try:
                nt["opus_fundamental_score"] = max(0, min(100, int(round(float(rev.get("opus_fundamental_score") or 0)))))
            except Exception:
                nt["opus_fundamental_score"] = nt.get("grok_fundamental_score", 0)
            try:
                nt["opus_clarity_score"] = max(0, min(100, int(round(float(rev.get("opus_clarity_score") or 50)))))
            except Exception:
                nt["opus_clarity_score"] = 50
            flags = [str(f).strip().upper() for f in (rev.get("red_flags") or []) if str(f).strip().upper() in VALID_RED_FLAGS]
            nt["red_flags"] = sorted(set(flags))
        else:
            nt.setdefault("opus_category_override", None)
            nt.setdefault("opus_fundamental_score", nt.get("grok_fundamental_score"))
            nt.setdefault("opus_clarity_score", None)
            nt.setdefault("red_flags", [])

        if nt.get("opus_clarity_score") is not None:
            checked += 1
        if nt.get("opus_category_override"):
            overrides += 1
        updated_tweets.append(nt)
    return updated_tweets, checked, overrides


def calibrate_signals_with_opus(
    handle: str,
    tweets: List[Dict[str, Any]],
    effort: str = "high",
    batch_size: int = 80,
    checkpoint_path: Optional[Path] = None,
    archive_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Stufe 4a: Blinde Gegenprüfung aller potenziellen Signal-/Thesen-/Unfalsifiable-Tweets
    durch Claude Opus 5.5 (strikt OHNE Kenntnis künftiger Kursverläufe).
    """
    clean_effort = str(effort or "high").lower().strip()
    meta: Dict[str, Any] = {
        "status": "SKIPPED",
        "effort": clean_effort,
        "model": "Claude Opus 5.5 CLI",
        "checked_count": 0,
        "override_count": 0,
        "error": None,
    }

    if clean_effort == "off":
        meta["status"] = "DISABLED_BY_USER"
        return {"tweets": tweets, "meta": meta}

    if not os.path.exists(CLAUDE_BIN):
        meta["status"] = "CLI_NOT_INSTALLED"
        meta["error"] = f"{CLAUDE_BIN} nicht gefunden"
        return {"tweets": tweets, "meta": meta}

    q = _check_claude_quota()
    if q.get("status") == "EXHAUSTED" or (q.get("session_pct") or 0) >= 98:
        meta["status"] = "QUOTA_EXHAUSTED"
        meta["error"] = f"Claude Quota erschöpft ({q.get('session_pct')}% | {q.get('reset_str')})"
        return {"tweets": tweets, "meta": meta}
    if (q.get("session_pct") or 0) >= 85:
        print(f"   ⚠️ [Opus Calibrator] Hinweis: Claude Session-Quota bei {q.get('session_pct')}%", flush=True)

    candidates = [
        t for t in tweets
        if t.get("category") in {"TRADE_CALL", "DIRECTIONAL_THESIS", "RISK_WARNING", "UNFALSIFIABLE"}
        and t.get("opus_clarity_score") is None
    ]
    already_checked = sum(1 for t in tweets if t.get("opus_clarity_score") is not None)
    if not candidates:
        if already_checked > 0:
            meta.update({
                "status": "OK",
                "checked_count": already_checked,
                "override_count": sum(1 for t in tweets if t.get("opus_category_override")),
                "calibrated_at": datetime.now(timezone.utc).isoformat(),
            })
            print(f"⏭️ [Opus 5.5 Calibrator] Alle {already_checked} relevanten Posts bereits kalibriert.", flush=True)
        else:
            meta["status"] = "NO_CANDIDATES"
        return {"tweets": tweets, "meta": meta}

    print(f"🏛️ [Opus 5.5 Calibrator | effort={clean_effort}] Prüfe {len(candidates)} relevante Posts blind ({already_checked} bereits gecacht)...", flush=True)
    opus_map: Dict[str, Dict[str, Any]] = {}
    total_batches = (len(candidates) + batch_size - 1) // batch_size
    working_tweets = list(tweets)

    for b_idx in range(total_batches):
        batch = candidates[b_idx * batch_size : (b_idx + 1) * batch_size]
        blind_items = [
            {
                "tweet_id": t["tweet_id"],
                "created_at_utc": t["created_at_utc"],
                "has_media": bool(t.get("has_media", False)),
                "text": t.get("text", ""),
                "thread_context": t.get("thread_context", ""),
                "grok_category": t.get("grok_category") or t.get("category"),
                "asset": t.get("asset"),
                "direction": t.get("direction"),
                "horizon": t.get("horizon"),
                "entry_price": t.get("entry_price"),
                "invalidation_sl": t.get("invalidation_sl"),
                "target_price": t.get("target_price"),
                "reasoning_type": t.get("reasoning_type"),
                "grok_fundamental_score": t.get("grok_fundamental_score"),
            }
            for t in batch
        ]
        prompt = f"""Du bist Claude Opus 5.5, ein strenger, unbestechlicher quantitativer Auditor.
Prüfe die folgenden von Grok vorklassifizierten X-Posts von @{handle} BLIND (dir liegen bewusst keine künftigen Kurse vor!).

Dein Auftrag pro Tweet:
1. War Grok bei `grok_category` zu großzügig?
   - Wenn eine Aussage rhetorisch nach beiden Seiten abgesichert ist („wenn X hält hoch, sonst runter“), setze `opus_category_override`: `"UNFALSIFIABLE"`.
   - Wenn die eigentliche Aussage/Levels nur im angehängten Chart-Bild (`has_media: true`) stecken und nicht klar im Text stehen, setze `opus_category_override`: `"CHART_ONLY"`.
   - Wenn es reiner Kommentar/Meta/Marketing ohne Marktaussage ist, setze `opus_category_override`: `"NOISE"`.
   - Wenn Groks Kategorie im Grundsatz passt, setze `opus_category_override`: `null`.
2. Vergib `opus_fundamental_score` (0–100) nach strengem Maßstab:
   - 80–100: Konkrete, überprüfbare Makro-/Liquiditäts-/On-Chain-/Bewertungs-Fundamente mit sauberer Kausalität.
   - 45–75: Solide High-Timeframe-Marktstruktur/TA oder klares Risikomanagement mit nachvollziehbarer Herleitung.
   - 0–40: Reine Indikator-Schlagworte ohne Herleitung, Bauchgefühl, Hype oder Phrasen.
3. Vergib `opus_clarity_score` (0–100): Wie eindeutig, messbar und falsifizierbar ist der Call? (Invalidation/Zeitrahmen klar = hoch; schwammig = niedrig).
4. Markiere zutreffende `red_flags` aus exakt dieser Liste:
   ["HEDGED_BOTH_SIDES", "NO_INVALIDATION", "HINDSIGHT_SPIN", "ENGAGEMENT_BAIT", "MOVING_GOALPOSTS", "REPEATED_BROKEN_CLOCK"]

Antworte AUSSCHLIESSLICH mit einem validen JSON-Objekt (keine Einleitung):
{{
  "reviews": [
    {{
      "tweet_id": "...",
      "opus_category_override": null,
      "opus_fundamental_score": 45,
      "opus_clarity_score": 65,
      "red_flags": ["NO_INVALIDATION"]
    }}
  ]
}}

Posts:
{json.dumps(blind_items, ensure_ascii=False, indent=2)}
"""
        parsed_ok = False
        for attempt in range(1, 3):
            try:
                rc, out, err = _run_claude_stdin(prompt, effort=clean_effort, timeout=420)
                if "5-hour limit" in out or "5-hour limit" in err:
                    meta["status"] = "QUOTA_EXHAUSTED"
                    meta["error"] = "Claude 5-hour limit erreicht"
                    return {"tweets": working_tweets, "meta": meta}
                payload = extract_json_payload(out)
                if payload and isinstance(payload.get("reviews"), list):
                    for r in payload["reviews"]:
                        if isinstance(r, dict) and r.get("tweet_id"):
                            opus_map[str(r["tweet_id"])] = r
                    parsed_ok = True
                    break
                print(f"   ⚠️ Opus Batch {b_idx+1}/{total_batches} Versuch {attempt} ohne valides JSON (rc={rc}): {err[:140]}", flush=True)
            except subprocess.TimeoutExpired:
                print(f"   ⚠️ Opus Batch {b_idx+1}/{total_batches} Timeout (Versuch {attempt})", flush=True)
            except Exception as exc:
                print(f"   ⚠️ Opus Batch {b_idx+1}/{total_batches} Fehler: {exc}", flush=True)

        working_tweets, checked_now, overrides_now = _apply_opus_reviews(working_tweets, opus_map)
        if checkpoint_path and parsed_ok:
            snap = dict(archive_meta or {})
            snap["tweets"] = working_tweets
            _atomic_write_json(checkpoint_path, snap)
        print(f"   [Opus Kalibrierung {b_idx+1}/{total_batches}] {'OK' if parsed_ok else 'FALLBACK'} ({checked_now} geprüft, {overrides_now} Korrekturen)", flush=True)

    updated_tweets, checked, overrides = _apply_opus_reviews(working_tweets, opus_map)
    meta.update({
        "status": "OK" if checked > 0 else "FALLBACK",
        "checked_count": checked,
        "override_count": overrides,
        "calibrated_at": datetime.now(timezone.utc).isoformat(),
    })
    print(f"✅ [Opus 5.5 Calibrator] Fertig: {checked} geprüft, {overrides} Kategorie-Korrekturen", flush=True)
    return {"tweets": updated_tweets, "meta": meta}


def run_forensic_audit_with_opus(
    handle: str,
    metrics_payload: Dict[str, Any],
    calls: List[Dict[str, Any]],
    effort: str = "high",
) -> Dict[str, Any]:
    """
    Stufe 4b: Tiefes forensisches 24-Monats-Gutachten durch Claude Opus 5.5
    auf Basis der deterministischen Backtest-Zahlen und der chronologischen Call-Historie.
    """
    clean_effort = str(effort or "high").lower().strip()
    fallback = {
        "status": "SKIPPED",
        "model": "Claude Opus 5.5 CLI",
        "effort": clean_effort,
        "verdict_label": "NICHT GEPRÜFT",
        "verdict_tier": "MIXED",
        "opus_trust_score": None,
        "executive_summary_de": "Opus 5.5 Forensik-Audit wurde nicht ausgeführt.",
        "strengths": [],
        "weaknesses_and_biases": [],
        "behavioral_audit": {},
        "notable_calls": [],
        "actionable_recommendation_de": "",
    }

    if clean_effort == "off":
        fallback["status"] = "DISABLED_BY_USER"
        return fallback
    if not os.path.exists(CLAUDE_BIN):
        fallback["status"] = "CLI_NOT_INSTALLED"
        return fallback

    q = _check_claude_quota()
    if q.get("status") == "EXHAUSTED" or (q.get("session_pct") or 0) >= 98:
        fallback["status"] = "QUOTA_EXHAUSTED"
        fallback["executive_summary_de"] = f"Opus 5.5 Quota erschöpft ({q.get('session_pct')}%)."
        return fallback

    # Bis zu 350 Calls chronologisch übergeben (bei >350 bevorzugt Cluster-Heads + Level-Calls)
    if len(calls) > 350:
        selected_calls = [c for c in calls if c.get("is_cluster_head") or c.get("category") == "TRADE_CALL"][:350]
    else:
        selected_calls = calls

    compact_calls = []
    for c in selected_calls:
        compact_calls.append({
            "tweet_id": c["tweet_id"],
            "date": c["created_at_utc"][:10],
            "cat": c["category"],
            "asset": c["asset"],
            "dir": c["direction"],
            "horizon": c["horizon"],
            "cluster_head": c.get("is_cluster_head", False),
            "t0_price": c.get("t0_price"),
            "ret_7d": c.get("returns_pct", {}).get("7d"),
            "ret_30d": c.get("returns_pct", {}).get("30d"),
            "ret_90d": c.get("returns_pct", {}).get("90d"),
            "mfe_pct": c.get("mfe_pct"),
            "mae_pct": c.get("mae_pct"),
            "grok_fund": c.get("grok_fundamental_score"),
            "opus_fund": c.get("opus_fundamental_score"),
            "red_flags": c.get("red_flags", []),
            "summary": c.get("summary_de", "")[:110],
        })

    prompt = f"""Du bist Claude Opus 5.5, forensischer Trading- und Fundamental-Auditor.
Erstelle ein schonungslos ehrliches, datenbasiertes Gutachten über den X-Account @{handle} für die Kernfrage des Nutzers:
„Sind seine Trading-Ideen und Calls über die letzten 24 Monate wirklich vertrauenswürdig und fundamental fundiert?“

Hier sind die harten, deterministisch berechneten 24-Monats-Backtest-Daten (Zero-Lookahead, exklusive CHART_ONLY):
{json.dumps(metrics_payload, ensure_ascii=False, indent=2)}

Hier ist die chronologische Historie der ausgewerteten Calls ({len(compact_calls)} von {len(calls)}):
{json.dumps(compact_calls, ensure_ascii=False, indent=2)}

Analysiere zwingend:
1. **Vertrauenswürdigkeit & Alpha:** Schlägt @{handle} geclustert wirklich den Zufall (Binomial p-Wert) und eine einfache BTC Buy-&-Hold-Benchmark (Timing-Simulation Long/Cash vs. Buy & Hold)?
2. **Broken-Clock- & Regime-Check:** War jemand schlicht dauer-bärisch/dauer-bullisch in einem bestimmten Marktabschnitt, bis es irgendwann zufällig passte, oder trifft das Timing bei Trendwechseln?
3. **Flip-Flop- & Risiko-Ehrlichkeit:** Ändert der Account seine Meinung stillschweigend, oder steht er zu Invalidations? Passen seine Aussagen zum realen MAE (Drawdown gegen den Call)?
4. **Fundamental vs. Reine TA:** Betreibt @{handle} echte Fundamental-/Makro-Analyse (Liquidität, Zinsen, On-Chain, Bewertung) oder überwiegend HTF-Charttechnik + Sentiment?
5. **Deletion- / Survivorship-Bias:** Weise realistisch darauf hin, welche Grenzen eine rückwirkende X-Suche hat.

Antworte AUSSCHLIESSLICH mit einem validen JSON-Objekt auf Deutsch:
{{
  "verdict_label": "Kurzes Urteil in 2-5 Wörtern (z.B. 'SOLIDE HTF-TA, BEDINGT FUNDAMENTAL')",
  "verdict_tier": "TRUSTED | CONDITIONAL | MIXED | CAUTION | UNTRUSTED",
  "opus_trust_score": 68,
  "executive_summary_de": "3-5 präzise Sätze zur Kernfrage (vertrauenswürdig & fundamental?)",
  "strengths": ["Punkt 1 mit konkreten Zahlen", "Punkt 2", "Punkt 3"],
  "weaknesses_and_biases": ["Punkt 1 mit konkreten Zahlen", "Punkt 2", "Punkt 3"],
  "behavioral_audit": {{
    "flip_flop_analysis": "2-3 Sätze",
    "broken_clock_analysis": "2-3 Sätze",
    "regime_luck_vs_alpha": "2-3 Sätze",
    "fundamental_vs_ta_verdict": "2-3 Sätze",
    "risk_honesty": "2-3 Sätze"
  }},
  "notable_calls": [
    {{
      "tweet_id": "...",
      "date": "YYYY-MM-DD",
      "type": "BEST | WORST | REVEALING",
      "note_de": "Warum dieser Call besonders aufschlussreich ist"
    }}
  ],
  "actionable_recommendation_de": "2-3 Sätze konkrete Empfehlung, wie/ob man diesen Account im eigenen Prozess nutzen sollte"
}}
"""
    print(f"🏛️ [Opus 5.5 Forensik-Audit | effort={clean_effort}] Erstelle 24-Monats-Gutachten für @{handle}...")
    for attempt in range(1, 3):
        try:
            rc, out, err = _run_claude_stdin(prompt, effort=clean_effort, timeout=420)
            if "5-hour limit" in out or "5-hour limit" in err:
                fallback["status"] = "QUOTA_EXHAUSTED"
                fallback["executive_summary_de"] = "Claude 5-hour limit während des Forensik-Audits erreicht."
                return fallback
            payload = extract_json_payload(out)
            if payload and payload.get("executive_summary_de"):
                tier = str(payload.get("verdict_tier") or "MIXED").strip().upper()
                if tier not in {"TRUSTED", "CONDITIONAL", "MIXED", "CAUTION", "UNTRUSTED"}:
                    tier = "MIXED"
                try:
                    score = max(0, min(100, int(round(float(payload.get("opus_trust_score") or 50)))))
                except Exception:
                    score = 50
                res = {
                    "status": "OK",
                    "model": "Claude Opus 5.5 CLI",
                    "effort": clean_effort,
                    "audited_at": datetime.now(timezone.utc).isoformat(),
                    "verdict_label": str(payload.get("verdict_label") or tier).strip(),
                    "verdict_tier": tier,
                    "opus_trust_score": score,
                    "executive_summary_de": str(payload.get("executive_summary_de") or "").strip(),
                    "strengths": [str(x) for x in (payload.get("strengths") or [])][:6],
                    "weaknesses_and_biases": [str(x) for x in (payload.get("weaknesses_and_biases") or [])][:6],
                    "behavioral_audit": payload.get("behavioral_audit") if isinstance(payload.get("behavioral_audit"), dict) else {},
                    "notable_calls": payload.get("notable_calls") if isinstance(payload.get("notable_calls"), list) else [],
                    "actionable_recommendation_de": str(payload.get("actionable_recommendation_de") or "").strip(),
                }
                print(f"✅ [Opus 5.5 Forensik-Audit] Urteil: {res['verdict_label']} (Score {res['opus_trust_score']}/100)")
                return res
            print(f"   ⚠️ Opus Forensik Versuch {attempt} ohne valides JSON (rc={rc}): {err[:140]}")
        except subprocess.TimeoutExpired:
            print(f"   ⚠️ Opus Forensik Timeout (Versuch {attempt})")
        except Exception as exc:
            print(f"   ⚠️ Opus Forensik Fehler: {exc}")

    fallback["status"] = "ERROR"
    fallback["executive_summary_de"] = "Opus 5.5 konnte kein valides JSON-Gutachten erzeugen; deterministische Kennzahlen bleiben vollständig nutzbar."
    return fallback
