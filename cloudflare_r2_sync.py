#!/usr/bin/env python3
"""
cloudflare_r2_sync.py
=====================
Sicherer Uploader fuer TradingView Super-Analyst Daten & Charts nach Cloudflare Pages / R2 (TR-09).
- Laedt ausschliesslich ueber HTTPS PUT + Bearer WRITE_TOKEN nach /api/ingest/<key>.
- Trennt auth_policy (_auth_policy.json ohne bot_token!) strikt vom Marktdaten-Dump.
- Synct SVG-Charts inkrementell ueber SHA-256-Manifest.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from db_store import atomic_write_json, file_lock, load_json_strict

BASE_DIR = Path(__file__).resolve().parent
DASHBOARD_DIR = BASE_DIR / "dashboard"
KB_DIR = BASE_DIR / "knowledge_base"
CLOUD_CFG_FILE = BASE_DIR / "cloudflare_config.json"
TELEGRAM_CFG_FILE = BASE_DIR / "telegram_config.json"
MANIFEST_FILE = KB_DIR / ".r2_sync_manifest.json"

SYNC_JSON_FILES = (
    "market_analysis_db.json",
    "ai_quota_state.json",
    "gemini_execution_log.json",
    "history.json",
    "backtest_results.json",
    "strategy_lab_results.json",
    "custom_strategies_report.json",
    "x_audit_results.json",
    "evo_lab_status.json",
    "degencoder_single_study.json",
    "rsi_divergences.json",
)


def load_cloud_config(cfg_path: Path = CLOUD_CFG_FILE) -> Dict[str, Any]:
    if not cfg_path.exists():
        return {"enabled": False, "pages_url": "", "write_token": ""}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"enabled": False, "pages_url": "", "write_token": ""}


def build_auth_policy_payload(tg_cfg_path: Path = TELEGRAM_CFG_FILE) -> Dict[str, Any]:
    """Extrahiert nur Autorisierungs-Metadaten aus telegram_config.json (niemals bot_token!)."""
    policy: Dict[str, Any] = {
        "admin_usernames": [],
        "admin_chat_ids": [],
        "authorized_users": {},
    }
    if not tg_cfg_path.exists():
        return policy
    try:
        raw = json.loads(tg_cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if isinstance(raw.get("admin_usernames"), list):
                policy["admin_usernames"] = raw["admin_usernames"]
            if isinstance(raw.get("admin_chat_ids"), list):
                policy["admin_chat_ids"] = [str(x) for x in raw["admin_chat_ids"]]
            users_out: Dict[str, Any] = {}
            for uname, udata in (raw.get("authorized_users") or {}).items():
                if isinstance(udata, dict):
                    users_out[str(uname)] = {
                        "role": udata.get("role", "trader"),
                        "chat_id": str(udata.get("chat_id", "")),
                        "name": str(udata.get("name", uname)),
                    }
            policy["authorized_users"] = users_out
    except Exception:
        pass
    return policy


def _put_bytes(target_url: str, payload: bytes, write_token: str, content_type: str, timeout: float = 90.0) -> bool:
    req = urllib.request.Request(
        target_url,
        data=payload,
        method="PUT",
        headers={
            "Authorization": f"Bearer {write_token}",
            "Content-Type": content_type,
            "User-Agent": "TradingSuperAnalyst-R2Sync/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status in (200, 201, 204)
    except urllib.error.HTTPError as he:
        err_body = he.read().decode("utf-8", errors="ignore")[:200]
        print(f"⚠️ R2 Upload HTTP {he.code} für {target_url}: {err_body}")
        return False
    except Exception as exc:
        print(f"⚠️ R2 Upload Fehler für {target_url}: {exc}")
        return False


def sync_trading_to_r2(
    cfg_path: Path = CLOUD_CFG_FILE,
    dashboard_dir: Path = DASHBOARD_DIR,
    telegram_cfg_path: Path = TELEGRAM_CFG_FILE,
    manifest_path: Path = MANIFEST_FILE,
) -> Dict[str, Any]:
    """Laedt JSON-Daten, private auth_policy und geaenderte SVG-Charts nach R2 hoch."""
    cfg = load_cloud_config(cfg_path)
    base_url = str(cfg.get("pages_url") or cfg.get("worker_url") or "").strip().rstrip("/")
    token = str(cfg.get("write_token") or "").strip()
    if not cfg.get("enabled") or not base_url or not token:
        return {"enabled": False, "uploaded": 0, "skipped": 0, "errors": 0}

    ingest_base = base_url if base_url.endswith("/api/ingest") else (
        f"{base_url}/ingest" if base_url.endswith("/api") else f"{base_url}/api/ingest"
    )

    with file_lock(manifest_path):
        manifest = load_json_strict(manifest_path, dict, expected_type=dict) if manifest_path.exists() else {}

    uploaded = 0
    skipped = 0
    errors = 0

    def _upload_if_changed(key: str, data_bytes: bytes, content_type: str) -> None:
        nonlocal uploaded, skipped, errors
        digest = hashlib.sha256(data_bytes).hexdigest()
        if manifest.get(key) == digest:
            skipped += 1
            return
        ok = _put_bytes(f"{ingest_base}/{key}", data_bytes, token, content_type)
        if ok:
            manifest[key] = digest
            uploaded += 1
        else:
            errors += 1

    # 1. Private Auth-Policy hochladen (ohne bot_token)
    policy_bytes = json.dumps(build_auth_policy_payload(telegram_cfg_path), ensure_ascii=False).encode("utf-8")
    _upload_if_changed("_auth_policy.json", policy_bytes, "application/json; charset=utf-8")

    # 2. JSON-Datenbestaende hochladen (auth_config strikt entfernt)
    for fname in SYNC_JSON_FILES:
        fpath = dashboard_dir / fname
        if not fpath.exists():
            continue
        try:
            if fname == "market_analysis_db.json":
                with file_lock(fpath):
                    db_obj = load_json_strict(fpath, dict, expected_type=dict)
                db_obj.pop("auth_config", None)
                raw_bytes = json.dumps(db_obj, ensure_ascii=False).encode("utf-8")
            else:
                raw_bytes = fpath.read_bytes()
            _upload_if_changed(fname, raw_bytes, "application/json; charset=utf-8")
        except Exception as exc:
            print(f"⚠️ R2 Vorbereitung fehlgeschlagen für {fname}: {exc}")
            errors += 1

    # 3. Geaenderte Charts hochladen
    charts_dir = dashboard_dir / "charts"
    if charts_dir.exists():
        for svg_path in sorted(charts_dir.glob("*.svg")):
            try:
                svg_bytes = svg_path.read_bytes()
                _upload_if_changed(f"charts/{svg_path.name}", svg_bytes, "image/svg+xml; charset=utf-8")
            except Exception:
                errors += 1

    with file_lock(manifest_path):
        atomic_write_json(manifest_path, manifest, indent=2)

    return {"enabled": True, "uploaded": uploaded, "skipped": skipped, "errors": errors}
