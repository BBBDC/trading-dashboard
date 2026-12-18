#!/usr/bin/env python3
"""
x_grok_collector.py
===================
Monatsweise, checkpoint-gesicherte Sammlung historischer X-Posts über die lokale
Grok Build 4.7 CLI (OAuth 2.0, 0 € xAI-API-Kosten) inkl. mathematischer
Twitter-Snowflake-Timestamp-Verifikation.
"""

import calendar
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
ARCHIVE_ROOT = BASE_DIR / "knowledge_base" / "x_tweets_archive"
GROK_BIN = "/home/admin/.local/bin/grok"
TWITTER_EPOCH_MS = 1288834974657


def snowflake_to_utc_ts(tweet_id: str) -> Optional[float]:
    """Konvertiert eine Twitter-Snowflake-ID exakt in einen UTC-Unix-Timestamp (Sekunden)."""
    tid = str(tweet_id or "").strip()
    if not re.fullmatch(r"\d{15,20}", tid):
        return None
    try:
        ms = (int(tid) >> 22) + TWITTER_EPOCH_MS
        ts = ms / 1000.0
        # Plausibilitätsbereich: 2015-01-01 bis 2035-01-01
        if ts < 1420070400 or ts > 2051222400:
            return None
        return ts
    except Exception:
        return None


def _subtract_months(dt: datetime, months: int) -> datetime:
    """Subtrahiert exakt `months` Kalendermonate unter Beibehaltung des Tages (geclampt)."""
    y = dt.year
    m = dt.month - months
    while m <= 0:
        m += 12
        y -= 1
    last_day = calendar.monthrange(y, m)[1]
    d = min(dt.day, last_day)
    return dt.replace(year=y, month=m, day=d, hour=0, minute=0, second=0, microsecond=0)


def build_month_windows(months: int = 24, end_dt: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """
    Erzeugt chronologische Monats-Zeitscheiben über exakt `months` Monate bis `end_dt`.
    Wenn das Start-Restfenster <= 10 Tage ist, wird es in das erste Vollmonats-Fenster integriert,
    sodass genau `months` saubere Chunks entstehen.
    """
    if end_dt is None:
        end_dt = datetime.now(timezone.utc)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)

    start_dt = _subtract_months(end_dt, months)
    end_date = end_dt.date()
    cur_start = start_dt.date()

    raw_windows: List[Dict[str, Any]] = []
    while cur_start <= end_date:
        last_day = calendar.monthrange(cur_start.year, cur_start.month)[1]
        month_end = cur_start.replace(day=last_day)
        win_end = min(month_end, end_date)
        raw_windows.append({
            "label": cur_start.strftime("%Y-%m"),
            "start_date": cur_start.isoformat(),
            "end_date": win_end.isoformat(),
            "until_date": (win_end + timedelta(days=1)).isoformat(),
            "start_ts": datetime.combine(cur_start, datetime.min.time(), tzinfo=timezone.utc).timestamp(),
            "end_ts": datetime.combine(win_end, datetime.max.time(), tzinfo=timezone.utc).timestamp(),
        })
        cur_start = win_end + timedelta(days=1)

    if len(raw_windows) > months:
        first = raw_windows[0]
        second = raw_windows[1]
        first_days = (datetime.fromisoformat(first["end_date"]).date() - datetime.fromisoformat(first["start_date"]).date()).days + 1
        if first_days <= 12:
            merged_first = {
                "label": second["label"],
                "start_date": first["start_date"],
                "end_date": second["end_date"],
                "until_date": second["until_date"],
                "start_ts": first["start_ts"],
                "end_ts": second["end_ts"],
            }
            raw_windows = [merged_first] + raw_windows[2:]

    return raw_windows


def extract_json_payload(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extrahiert robust ein JSON-Objekt (oder eine Liste -> wrapped) aus der Grok-Ausgabe."""
    if not raw_text:
        return None
    txt = raw_text.strip()

    # 1. Direktversuch
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"tweets": parsed}
    except Exception:
        pass

    # 2. Markdown Code-Blöcke (von hinten nach vorne, da finale Antwort oft am Ende steht)
    blocks = re.findall(r"```(?:json)?\s*([\s\S]*?)```", txt, re.IGNORECASE)
    for blk in reversed(blocks):
        try:
            parsed = json.loads(blk.strip())
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return {"tweets": parsed}
        except Exception:
            continue

    # 3. Äußerste geschweifte oder eckige Klammern
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        i1 = txt.find(open_ch)
        i2 = txt.rfind(close_ch)
        if i1 != -1 and i2 > i1:
            candidate = txt[i1 : i2 + 1]
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
                if isinstance(parsed, list):
                    return {"tweets": parsed}
            except Exception:
                pass
    return None


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
    os.replace(tmp, path)


def validate_and_normalize_tweet(
    raw: Any,
    handle: str,
    win_start_ts: float,
    win_end_ts: float,
    period_start_ts: float,
    period_end_ts: float,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Prüft Snowflake-ID, Autor-URL, Zeitraum und Repost-Status."""
    if not isinstance(raw, dict):
        return None, "invalid_entry"

    url = str(raw.get("url") or "").strip()
    tid = str(raw.get("tweet_id") or raw.get("id") or "").strip()
    if not tid and url:
        m_id = re.search(r"/status/(\d{15,20})", url)
        if m_id:
            tid = m_id.group(1)

    sf_ts = snowflake_to_utc_ts(tid)
    if sf_ts is None:
        return None, "invalid_id"

    # Autor-Check über URL (verhindert fremde Zitat-/Reply-Tweets)
    if url:
        m_auth = re.search(r"https?://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]+)/status/(\d{15,20})", url, re.IGNORECASE)
        if m_auth:
            url_handle, url_tid = m_auth.group(1), m_auth.group(2)
            if url_handle.lower() != handle.lower():
                return None, "wrong_author"
            if url_tid != tid:
                return None, "id_url_mismatch"
    canonical_url = f"https://x.com/{handle}/status/{tid}"

    # Repost-Filter
    text = str(raw.get("text") or "").strip()
    if bool(raw.get("is_repost")) or text.startswith("RT @"):
        return None, "repost"
    if not text:
        return None, "empty_text"

    # Strikter Zeitraum-Check via Snowflake-Timestamp
    margin = 2 * 86400
    if sf_ts < period_start_ts - margin or sf_ts > period_end_ts + margin:
        return None, "out_of_period"
    if sf_ts < win_start_ts - margin or sf_ts > win_end_ts + margin:
        return None, "out_of_window"

    def _to_int(val: Any) -> int:
        try:
            return max(0, int(float(val)))
        except Exception:
            return 0

    created_utc = datetime.fromtimestamp(sf_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "tweet_id": tid,
        "url": canonical_url,
        "created_at_ts": round(sf_ts, 3),
        "created_at_utc": created_utc,
        "text": text,
        "thread_context": str(raw.get("thread_context") or "").strip(),
        "has_media": bool(raw.get("has_media", False)),
        "is_reply": bool(raw.get("is_reply", False)),
        "is_repost": False,
        "likes": _to_int(raw.get("likes")),
        "views": _to_int(raw.get("views")),
    }, "ok"


def _build_chunk_prompt(handle: str, win: Dict[str, Any], include_replies: bool = False) -> str:
    reply_clause = "" if include_replies else " -is:reply"
    return f"""Du bist ein präziser X/Twitter-Datenextraktor. Nutze deine X-Suchtools (`x_keyword_search` und bei Bedarf `x_thread_fetch`), um echte Original-Posts des Accounts @{handle} im Zeitraum {win['start_date']} bis {win['end_date']} zu sammeln.

Suchanweisungen:
1. Führe eine `x_keyword_search` (mode: Latest) aus mit:
   `from:{handle} -is:retweet{reply_clause} since:{win['start_date']} until:{win['until_date']}`
2. Führe zusätzlich eine zweite `x_keyword_search` (mode: Top oder Latest) aus für relevante Markt-/Trading-Posts in diesem Monat:
   `from:{handle} -is:retweet (BTC OR Bitcoin OR ETH OR SOL OR market OR long OR short OR bull OR bear OR top OR bottom OR support OR resistance OR macro OR cycle OR chart OR cash OR sell OR buy) since:{win['start_date']} until:{win['until_date']}`
3. Nutze `x_thread_fetch` nur dort, wo ein Markt-Post erkennbar einen wichtigen eigenen Folge-Tweet/Thread hat, und fasse den eigenen Thread-Kontext kurz in `thread_context` zusammen.

Wichtige Regeln:
- Erfasse ALLE substanziellen Markt-, Chart-, Makro-, Krypto- und Trading-Posts dieses Monats (egal ob rückblickend richtig oder falsch, bis ca. 25–30 Posts; reine Off-Topic-Sport-/Begrüßungs-Tweets ohne Marktbezug können übersprungen werden, aber keine Marktmeinung auslassen).
- KEINE Retweets/Reposts fremder Accounts und KEINE erfundenen IDs, URLs oder Texte. Wenn in diesem Zeitraum weniger oder keine Posts existieren, liefere nur die tatsächlich gefundenen.
- `tweet_id` muss exakt die numerische Status-ID aus der X-URL sein.
- Antworte AUSSCHLIESSLICH mit einem validen JSON-Objekt (ohne Einleitung oder Erklärung):

{{
  "month": "{win['label']}",
  "tweets": [
    {{
      "tweet_id": "1874504168960106769",
      "url": "https://x.com/{handle}/status/1874504168960106769",
      "created_at_utc": "2025-01-01T17:13:15Z",
      "text": "Exakter Originaltext des Tweets",
      "thread_context": "Optionaler eigener Thread-Kontext, sonst leer",
      "has_media": true,
      "is_reply": false,
      "is_repost": false,
      "likes": 0,
      "views": 0
    }}
  ]
}}
"""


def _run_grok_prompt_file(
    prompt: str,
    effort: str = "low",
    timeout: int = 180,
    disable_web_search: bool = False,
    model: Optional[str] = None,
    max_turns: Optional[int] = None,
) -> Tuple[int, str, str]:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tf:
        tf.write(prompt)
        tmp_path = tf.name
    try:
        cmd = [
            GROK_BIN,
            "--prompt-file", tmp_path,
            "--reasoning-effort", effort,
            "--output-format", "plain",
        ]
        if model:
            cmd.extend(["-m", model])
        if max_turns is not None:
            cmd.extend(["--max-turns", str(max_turns)])
        if disable_web_search:
            cmd.append("--disable-web-search")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


def collect_user_tweets(
    handle: str,
    months: int = 24,
    force_collect: bool = False,
    effort: str = "low",
    end_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Sammelt historische Tweets für `handle` über `months` Monate mit Checkpoint-Caching
    und Snowflake-ID-Validierung.
    """
    clean_handle = handle.lstrip("@").strip()
    if not os.path.exists(GROK_BIN):
        raise FileNotFoundError(f"Grok CLI nicht gefunden unter {GROK_BIN}")

    if end_dt is None:
        end_dt = datetime.now(timezone.utc)

    windows = build_month_windows(months=months, end_dt=end_dt)
    period_start_ts = windows[0]["start_ts"]
    period_end_ts = windows[-1]["end_ts"]

    chunks_dir = ARCHIVE_ROOT / f"{clean_handle}_chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    archive_file = ARCHIVE_ROOT / f"{clean_handle}.json"

    rejection_counts: Dict[str, int] = {}
    chunks_summary: List[Dict[str, Any]] = []
    all_by_id: Dict[str, Dict[str, Any]] = {}

    print(f"📡 [Grok Collector] Starte Sammlung für @{clean_handle} ({len(windows)} Monats-Chunks: {windows[0]['start_date']} → {windows[-1]['end_date']})")

    for idx, win in enumerate(windows, start=1):
        chunk_path = chunks_dir / f"{win['label']}.json"
        loaded_from_cache = False
        chunk_data: Optional[Dict[str, Any]] = None

        if not force_collect and chunk_path.exists():
            try:
                with open(chunk_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if (
                    isinstance(cached, dict)
                    and cached.get("status") == "ok"
                    and cached.get("start_date") == win["start_date"]
                    and cached.get("end_date") == win["end_date"]
                    and isinstance(cached.get("tweets"), list)
                ):
                    chunk_data = cached
                    loaded_from_cache = True
            except Exception:
                chunk_data = None

        if chunk_data is None:
            valid_tweets: Dict[str, Dict[str, Any]] = {}
            chunk_rejects: Dict[str, int] = {}
            last_err = ""

            for attempt in range(1, 4):
                include_replies = (attempt == 3)
                prompt = _build_chunk_prompt(clean_handle, win, include_replies=include_replies)
                try:
                    rc, out, err = _run_grok_prompt_file(prompt, effort=effort, timeout=180)
                    if rc != 0 and not out.strip():
                        last_err = f"Grok exit {rc}: {err[:200]}"
                        time.sleep(3)
                        continue
                    payload = extract_json_payload(out)
                    if payload is None:
                        last_err = f"Kein valides JSON in Grok-Antwort (len={len(out)})"
                        time.sleep(2.5)
                        continue

                    raw_list = payload.get("tweets")
                    if not isinstance(raw_list, list):
                        last_err = "JSON enthält kein 'tweets'-Array"
                        time.sleep(2.5)
                        continue

                    for item in raw_list:
                        norm, reason = validate_and_normalize_tweet(
                            item,
                            clean_handle,
                            win["start_ts"],
                            win["end_ts"],
                            period_start_ts,
                            period_end_ts,
                        )
                        if norm is not None:
                            norm["source_chunk"] = win["label"]
                            valid_tweets[norm["tweet_id"]] = norm
                        else:
                            chunk_rejects[reason] = chunk_rejects.get(reason, 0) + 1

                    # Falls 0 gültige Tweets beim ersten Versuch, einmal mit Replies nachprüfen
                    if not valid_tweets and attempt < 3:
                        last_err = "0 gültige Tweets nach Validierung"
                        time.sleep(2)
                        continue

                    last_err = ""
                    break
                except subprocess.TimeoutExpired:
                    last_err = "Grok Timeout (>180s)"
                    time.sleep(3)
                except Exception as exc:
                    last_err = str(exc)
                    time.sleep(3)

            chunk_data = {
                "handle": clean_handle,
                "month": win["label"],
                "start_date": win["start_date"],
                "end_date": win["end_date"],
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "status": "ok" if not last_err or valid_tweets else "error",
                "error": last_err if not valid_tweets else None,
                "rejects": chunk_rejects,
                "tweets": sorted(valid_tweets.values(), key=lambda x: x["created_at_ts"]),
            }
            _atomic_write_json(chunk_path, chunk_data)
            if idx < len(windows):
                time.sleep(1.5)

        # Re-validiere auch Cache-Einträge konsistent und füge sie zum Gesamtbestand hinzu
        kept = 0
        for item in chunk_data.get("tweets", []):
            norm, reason = validate_and_normalize_tweet(
                item,
                clean_handle,
                win["start_ts"],
                win["end_ts"],
                period_start_ts,
                period_end_ts,
            )
            if norm is not None:
                norm["source_chunk"] = item.get("source_chunk") or win["label"]
                all_by_id[norm["tweet_id"]] = norm
                kept += 1
            else:
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1

        for rk, rv in (chunk_data.get("rejects") or {}).items():
            rejection_counts[rk] = rejection_counts.get(rk, 0) + int(rv or 0)

        src_tag = "CACHE" if loaded_from_cache else "GROK"
        print(f"   [{idx:02d}/{len(windows):02d}] {win['label']} ({win['start_date']}..{win['end_date']}) [{src_tag}]: {kept} Tweets | Status={chunk_data.get('status')}", flush=True)
        chunks_summary.append({
            "month": win["label"],
            "start_date": win["start_date"],
            "end_date": win["end_date"],
            "status": chunk_data.get("status"),
            "count": kept,
            "error": chunk_data.get("error"),
        })

    sorted_tweets = sorted(all_by_id.values(), key=lambda x: x["created_at_ts"])
    empty_months = sum(1 for c in chunks_summary if c["count"] == 0)
    error_months = sum(1 for c in chunks_summary if c["status"] != "ok")

    archive_payload = {
        "schema_version": 1,
        "handle": clean_handle,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "period": {
            "from": windows[0]["start_date"],
            "to": windows[-1]["end_date"],
            "months": months,
        },
        "collection_stats": {
            "total_chunks": len(windows),
            "ok_chunks": len(windows) - error_months,
            "empty_chunks": empty_months,
            "error_chunks": error_months,
            "unique_tweets": len(sorted_tweets),
            "rejected_counts": rejection_counts,
            "chunks": chunks_summary,
        },
        "tweets": sorted_tweets,
    }
    _atomic_write_json(archive_file, archive_payload)
    print(f"✅ [Grok Collector] Archiv gespeichert: {archive_file} ({len(sorted_tweets)} eindeutige Tweets, {empty_months} leere Monate)")
    return archive_payload


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Sammelt historische X-Tweets über lokale Grok CLI")
    p.add_argument("--handle", default="Roman_Trading")
    p.add_argument("--months", type=int, default=24)
    p.add_argument("--effort", default="low", choices=["low", "medium", "high"])
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    collect_user_tweets(args.handle, months=args.months, force_collect=args.force, effort=args.effort)
