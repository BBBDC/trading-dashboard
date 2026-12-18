#!/usr/bin/env python3
"""
x_signal_classifier.py
======================
Gebatchte Signal- & Thesen-Klassifikation über lokale Grok CLI (--reasoning-effort medium)
mit strikter Python-Nachvalidierung und sauberer Trennung von CHART_ONLY / UNFALSIFIABLE / NOISE.
"""

import concurrent.futures
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from x_grok_collector import ARCHIVE_ROOT, GROK_BIN, _atomic_write_json, _run_grok_prompt_file, extract_json_payload

VALID_CATEGORIES = {
    "TRADE_CALL",
    "DIRECTIONAL_THESIS",
    "RISK_WARNING",
    "UNFALSIFIABLE",
    "CHART_ONLY",
    "NOISE",
}
VALID_DIRECTIONS = {"LONG", "SHORT", "NEUTRAL"}
VALID_HORIZONS = {"SHORT_TERM", "SWING", "MACRO"}
VALID_REASONING = {
    "FUNDAMENTAL_MACRO",
    "TECHNICAL_HTF",
    "TECHNICAL_LTF",
    "SENTIMENT_ONCHAIN",
    "RISK_MANAGEMENT",
    "HYPE_OPINION",
    "NONE",
}

ASSET_ALIASES = {
    "BITCOIN": "BTC",
    "$BTC": "BTC",
    "BTCUSD": "BTC",
    "BTCUSDT": "BTC",
    "ETHEREUM": "ETH",
    "$ETH": "ETH",
    "ETHUSD": "ETH",
    "ETHUSDT": "ETH",
    "SOLANA": "SOL",
    "$SOL": "SOL",
    "SOLUSD": "SOL",
    "SOLUSDT": "SOL",
    "ALTS": "ALTCOINS",
    "ALTCOIN": "ALTCOINS",
    "TOTAL2": "ALTCOINS",
    "TOTAL3": "ALTCOINS",
    "CRYPTO": "TOTAL",
    "MARKET": "TOTAL",
    "S&P500": "SPX",
    "S&P 500": "SPX",
    "SP500": "SPX",
    "$SPX": "SPX",
    "$SPY": "SPY",
    "$QQQ": "QQQ",
    "NASDAQ": "NDX",
    "XAU": "GOLD",
    "XAUUSD": "GOLD",
    "XAG": "SILVER",
    "XAGUSD": "SILVER",
    "US DOLLAR": "DXY",
    "$DXY": "DXY",
}


def normalize_asset(raw_asset: Any) -> str:
    s = str(raw_asset or "").strip().upper()
    if not s or s in {"NULL", "NONE", "N/A", "-"}:
        return "NONE"
    s_clean = s.lstrip("$")
    if s in ASSET_ALIASES:
        return ASSET_ALIASES[s]
    if s_clean in ASSET_ALIASES:
        return ASSET_ALIASES[s_clean]
    s_clean = re.sub(r"[^A-Z0-9._-]", "", s_clean)
    return s_clean or "NONE"


def _to_float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        if isinstance(val, str):
            v = val.strip().replace(",", "").replace("$", "").upper()
            mult = 1.0
            if v.endswith("K"):
                mult = 1000.0
                v = v[:-1]
            f = float(v) * mult
        else:
            f = float(val)
        return f if (f > 0 and f < 1e9) else None
    except Exception:
        return None


def _build_batch_prompt(handle: str, batch: List[Dict[str, Any]]) -> str:
    compact_items = []
    for t in batch:
        compact_items.append({
            "tweet_id": t["tweet_id"],
            "created_at_utc": t["created_at_utc"],
            "has_media": bool(t.get("has_media", False)),
            "text": t.get("text", ""),
            "thread_context": t.get("thread_context", ""),
        })

    items_json = json.dumps(compact_items, ensure_ascii=False, indent=2)
    return f"""Du bist ein streng objektiver Finanz- & Sprachanalyst. Klassifiziere die folgenden X-Posts von @{handle} ausschließlich anhand des gegebenen Textes und Thread-Kontextes.
WICHTIG: Suche NICHT im Web oder auf X. Nutze KEIN Zukunftswissen über spätere Kursverläufe.

Kategorien (strikt einhalten):
- `TRADE_CALL`: Konkrete Trade-Idee mit eindeutiger Richtung (`LONG` oder `SHORT`) UND mindestens einem explizit im Text genannten numerischen Preis-Level (`entry_price`, `invalidation_sl` oder `target_price`).
- `DIRECTIONAL_THESIS`: Klare, falsifizierbare Marktrichtungs-These (z.B. „Zyklus-Top ist nahe“, „60k hält, nächste Welle hoch“, „Bärenmarkt geht weiter“) ohne vollständige Order-Levels.
- `RISK_WARNING`: Konkrete Warnung vor Korrektur/Crash/Top, Aufforderung zu Profit-Taking, De-Risking oder Cash-Quote (Richtung = `SHORT` als bärische/defensive Erwartung).
- `UNFALSIFIABLE`: Zweiseitiges Hedging („Wenn X hält hoch, sonst runter“), vage Phrasen ohne Richtung oder ohne überprüfbare Aussage.
- `CHART_ONLY`: Die eigentliche Aussage/Levels stehen erkennbar nur in einem angehängten Chart-Bild (`has_media: true`), während der Text nur etwas wie „Look at this chart“ / „Updates on $BTC“ sagt. NIEMALS raten!
- `NOISE`: Humor, Sport, Lifestyle, Werbung, Zugang/Discord-Infos, allgemeine Trading-Psychologie ohne Markt-Call.

Regeln:
- `asset`: Konkretes Symbol (z.B. `BTC`, `ETH`, `SOL`, `ALTCOINS`, `TOTAL`, `SPX`, `DXY`, `GOLD`, oder `NONE`).
- `direction`: `LONG`, `SHORT` oder `NEUTRAL`. Bei `CHART_ONLY`, `UNFALSIFIABLE`, `NOISE` immer `NEUTRAL`.
- `horizon`: `SHORT_TERM` (1–7 Tage), `SWING` (7–30 Tage), `MACRO` (30–90+ Tage).
- `reasoning_type`: `FUNDAMENTAL_MACRO` (Makro, Zinsen, Liquidität, ETFs, On-Chain-Fundamentals), `TECHNICAL_HTF` (1D/1W/1M Chartstruktur, Divergenzen, S/R), `TECHNICAL_LTF` (Intraday), `SENTIMENT_ONCHAIN`, `RISK_MANAGEMENT`, `HYPE_OPINION`, `NONE`.
- `grok_fundamental_score` (0–100): Wie tief und überprüfbar ist die Begründung? (80–100 = echte makro-/fundamental-kausale Argumentation; 45–75 = saubere HTF-TA/Risiko-Argumentation mit Begründung; 0–40 = reine Meinung, Schlagworte, Hype).
- `summary_de`: 1 präziser deutscher Satz zur Kernaussage.
- `evidence_quote`: kurzes wörtliches Zitat (max. 140 Zeichen).

Antworte AUSSCHLIESSLICH mit einem validen JSON-Objekt:
{{
  "classifications": [
    {{
      "tweet_id": "...",
      "category": "DIRECTIONAL_THESIS",
      "asset": "BTC",
      "direction": "LONG",
      "horizon": "MACRO",
      "entry_price": null,
      "invalidation_sl": null,
      "target_price": null,
      "reasoning_type": "TECHNICAL_HTF",
      "grok_fundamental_score": 55,
      "summary_de": "...",
      "evidence_quote": "..."
    }}
  ]
}}

Tweets:
{items_json}
"""


def validate_classification(raw: Dict[str, Any], orig_tweet: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministische Nachvalidierung eines LLM-Klassifikationsobjekts."""
    cat = str(raw.get("category") or "NOISE").strip().upper()
    if cat not in VALID_CATEGORIES:
        cat = "UNFALSIFIABLE"

    asset = normalize_asset(raw.get("asset"))
    direction = str(raw.get("direction") or "NEUTRAL").strip().upper()
    if direction not in VALID_DIRECTIONS:
        direction = "NEUTRAL"

    horizon = str(raw.get("horizon") or "SWING").strip().upper()
    if horizon not in VALID_HORIZONS:
        horizon = "SWING"

    reasoning_type = str(raw.get("reasoning_type") or "NONE").strip().upper()
    if reasoning_type not in VALID_REASONING:
        reasoning_type = "NONE"

    entry_price = _to_float_or_none(raw.get("entry_price"))
    invalidation_sl = _to_float_or_none(raw.get("invalidation_sl"))
    target_price = _to_float_or_none(raw.get("target_price"))

    try:
        fund_score = max(0, min(100, int(round(float(raw.get("grok_fundamental_score") or 0)))))
    except Exception:
        fund_score = 0

    # Strikte Konsistenzregeln
    if cat in {"CHART_ONLY", "UNFALSIFIABLE", "NOISE"}:
        direction = "NEUTRAL"
        entry_price = None
        invalidation_sl = None
        target_price = None
        if cat == "NOISE":
            asset = "NONE"
            fund_score = min(fund_score, 20)

    if cat in {"TRADE_CALL", "DIRECTIONAL_THESIS", "RISK_WARNING"}:
        if direction not in {"LONG", "SHORT"} or asset == "NONE":
            cat = "UNFALSIFIABLE"
            direction = "NEUTRAL"
            entry_price = None
            invalidation_sl = None
            target_price = None

    if cat == "TRADE_CALL" and entry_price is None and invalidation_sl is None and target_price is None:
        cat = "DIRECTIONAL_THESIS"

    summary_de = str(raw.get("summary_de") or "").strip()[:300]
    evidence_quote = str(raw.get("evidence_quote") or orig_tweet.get("text", ""))[:160].strip()

    merged = dict(orig_tweet)
    merged.update({
        "category": cat,
        "grok_category": cat,
        "asset": asset,
        "direction": direction,
        "horizon": horizon,
        "entry_price": entry_price,
        "invalidation_sl": invalidation_sl,
        "target_price": target_price,
        "reasoning_type": reasoning_type,
        "grok_fundamental_score": fund_score,
        "summary_de": summary_de or orig_tweet.get("text", "")[:140],
        "evidence_quote": evidence_quote,
    })
    return merged


def _classify_batch_worker(
    clean_handle: str,
    batch_idx: int,
    total_batches: int,
    batch: List[Dict[str, Any]],
    effort: str,
    model: Optional[str],
    timeout: int,
) -> Tuple[int, Dict[str, Dict[str, Any]]]:
    prompt = _build_batch_prompt(clean_handle, batch)
    batch_by_id = {str(t["tweet_id"]): t for t in batch}
    parsed_items: Dict[str, Dict[str, Any]] = {}

    for attempt in range(1, 3):
        try:
            rc, out, err = _run_grok_prompt_file(
                prompt,
                effort=effort,
                timeout=timeout,
                disable_web_search=True,
                model=model,
                max_turns=1,
            )
            payload = extract_json_payload(out)
            if payload and isinstance(payload.get("classifications"), list):
                for item in payload["classifications"]:
                    if isinstance(item, dict) and item.get("tweet_id"):
                        tid = str(item["tweet_id"])
                        if tid in batch_by_id:
                            parsed_items[tid] = validate_classification(item, batch_by_id[tid])
                if parsed_items:
                    break
            print(f"   ⚠️ Batch {batch_idx+1}/{total_batches} Versuch {attempt} fehlgeschlagen (rc={rc}): {err[:120]}", flush=True)
        except Exception as exc:
            print(f"   ⚠️ Batch {batch_idx+1}/{total_batches} Versuch {attempt} Exception: {exc}", flush=True)
        time.sleep(2.5)

    return batch_idx, parsed_items


def classify_user_tweets(
    handle: str,
    batch_size: int = 15,
    effort: str = "low",
    model: Optional[str] = None,
    timeout: int = 240,
    max_workers: int = 3,
    force_classify: bool = False,
) -> Dict[str, Any]:
    """Klassifiziert alle gesammelten Tweets für `handle` via Grok CLI (parallel & checkpointed)."""
    clean_handle = handle.lstrip("@").strip()
    archive_file = ARCHIVE_ROOT / f"{clean_handle}.json"
    out_file = ARCHIVE_ROOT / f"{clean_handle}_classified.json"

    if not archive_file.exists():
        raise FileNotFoundError(f"Roh-Archiv fehlt: {archive_file}")
    if not os.path.exists(GROK_BIN):
        raise FileNotFoundError(f"Grok CLI nicht gefunden unter {GROK_BIN}")

    with open(archive_file, "r", encoding="utf-8") as f:
        archive = json.load(f)
    tweets: List[Dict[str, Any]] = archive.get("tweets", [])

    existing_map: Dict[str, Dict[str, Any]] = {}
    if not force_classify and out_file.exists():
        try:
            with open(out_file, "r", encoding="utf-8") as f:
                prev = json.load(f)
            for item in prev.get("tweets", []):
                if (
                    isinstance(item, dict)
                    and item.get("tweet_id")
                    and item.get("grok_category")
                    and not str(item.get("summary_de", "")).startswith("Klassifikations-Fallback")
                ):
                    existing_map[str(item["tweet_id"])] = item
        except Exception:
            existing_map = {}

    todo = [t for t in tweets if str(t["tweet_id"]) not in existing_map]
    print(
        f"🧠 [Signal Classifier] @{clean_handle}: {len(tweets)} Tweets gesamt | "
        f"{len(existing_map)} gecacht | {len(todo)} zu klassifizieren "
        f"(model={model or 'grok-4.7'}, effort={effort}, batch={batch_size}, workers={max_workers})",
        flush=True,
    )

    results_map: Dict[str, Dict[str, Any]] = dict(existing_map)
    for t in tweets:
        tid = str(t["tweet_id"])
        if tid in results_map:
            merged = dict(results_map[tid])
            for k in ("url", "created_at_ts", "created_at_utc", "text", "thread_context", "has_media", "is_reply", "likes", "views"):
                merged[k] = t.get(k)
            results_map[tid] = merged

    save_lock = threading.Lock()

    def _checkpoint_save() -> None:
        partial_ordered = [results_map[str(t["tweet_id"])] for t in tweets if str(t["tweet_id"]) in results_map]
        partial_ordered.sort(key=lambda x: x["created_at_ts"])
        _atomic_write_json(out_file, {
            "schema_version": 1,
            "handle": clean_handle,
            "classified_at": datetime.now(timezone.utc).isoformat(),
            "period": archive.get("period", {}),
            "collection_stats": archive.get("collection_stats", {}),
            "tweets": partial_ordered,
        })

    if todo:
        batches = [todo[i : i + batch_size] for i in range(0, len(todo), batch_size)]
        total_batches = len(batches)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            futs = [
                pool.submit(_classify_batch_worker, clean_handle, b_idx, total_batches, b, effort, model, timeout)
                for b_idx, b in enumerate(batches)
            ]
            for fut in concurrent.futures.as_completed(futs):
                b_idx, parsed_items = fut.result()
                batch_len = len(batches[b_idx])
                with save_lock:
                    results_map.update(parsed_items)
                    _checkpoint_save()
                print(
                    f"   [Batch {b_idx+1:02d}/{total_batches:02d}] {len(parsed_items)}/{batch_len} Tweets klassifiziert (gesamt={len(results_map)}/{len(tweets)})",
                    flush=True,
                )

    # Gezielter Retry-Durchlauf für ggf. fehlende Einzel-Tweets (falls <= 45 fehlen)
    missing = [t for t in tweets if str(t["tweet_id"]) not in results_map]
    if missing and len(missing) <= 45:
        print(f"🔁 [Signal Classifier] Starte Retry für {len(missing)} fehlende Tweets...", flush=True)
        retry_batches = [missing[i : i + 10] for i in range(0, len(missing), 10)]
        for r_idx, rb in enumerate(retry_batches):
            _, parsed_retry = _classify_batch_worker(clean_handle, r_idx, len(retry_batches), rb, effort, model, timeout)
            if parsed_retry:
                with save_lock:
                    results_map.update(parsed_retry)
                    _checkpoint_save()

    still_missing = [t for t in tweets if str(t["tweet_id"]) not in results_map]
    missing_pct = (len(still_missing) / len(tweets)) if tweets else 0.0
    if missing_pct > 0.10:
        raise RuntimeError(
            f"Zu viele unklassifizierte Tweets nach Retry: {len(still_missing)}/{len(tweets)} ({missing_pct*100:.1f}% > 10%)"
        )
    if still_missing:
        print(f"⚠️ [Signal Classifier] {len(still_missing)}/{len(tweets)} Tweets blieben nach Retry unklassifiziert und wurden ausgelassen.", flush=True)

    ordered = [results_map[str(t["tweet_id"])] for t in tweets if str(t["tweet_id"]) in results_map]
    ordered.sort(key=lambda x: x["created_at_ts"])

    cat_counts: Dict[str, int] = {k: 0 for k in VALID_CATEGORIES}
    for x in ordered:
        c = x.get("category", "NOISE")
        cat_counts[c] = cat_counts.get(c, 0) + 1

    out_payload = {
        "schema_version": 1,
        "handle": clean_handle,
        "classified_at": datetime.now(timezone.utc).isoformat(),
        "period": archive.get("period", {}),
        "collection_stats": archive.get("collection_stats", {}),
        "category_counts": cat_counts,
        "unclassified_skipped": len(still_missing),
        "tweets": ordered,
    }
    _atomic_write_json(out_file, out_payload)
    print(f"✅ [Signal Classifier] Gespeichert: {out_file} | {len(ordered)}/{len(tweets)} klassifiziert | Verteilung: {cat_counts}", flush=True)
    return out_payload


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Klassifiziert gesammelte Tweets via Grok CLI")
    p.add_argument("--handle", default="Roman_Trading")
    p.add_argument("--batch-size", type=int, default=15)
    p.add_argument("--effort", default="low", choices=["low", "medium", "high"])
    p.add_argument("--model", default=None)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    classify_user_tweets(
        args.handle,
        batch_size=args.batch_size,
        effort=args.effort,
        model=args.model,
        max_workers=args.workers,
        force_classify=args.force,
    )
