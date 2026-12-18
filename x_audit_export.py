#!/usr/bin/env python3
"""
x_audit_export.py
=================
Fehlertoleranter Exporter von knowledge_base/x_audit_results.json -> dashboard/x_audit_results.json.
Analog zu backtest_export.py: darf den Dashboard-Build niemals abbrechen.
"""

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent
KB_FILE = BASE_DIR / "knowledge_base" / "x_audit_results.json"
OUT_FILE = BASE_DIR / "dashboard" / "x_audit_results.json"


def _sanitize_json(obj: Any) -> Any:
    """Ersetzt NaN / Infinity rekursiv durch None für strikt valides Browser-JSON."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    return obj


def export_x_audit_results() -> Optional[Path]:
    """Kopiert und validiert knowledge_base/x_audit_results.json atomar nach dashboard/x_audit_results.json."""
    try:
        OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).isoformat()

        if KB_FILE.exists():
            with open(KB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
                raise ValueError("Ungültiges Format in knowledge_base/x_audit_results.json")
            payload = _sanitize_json(data)
            payload.setdefault("schema_version", 1)
            payload["exported_at"] = now_iso
        else:
            payload = {
                "schema_version": 1,
                "generated_at": now_iso,
                "exported_at": now_iso,
                "accounts": [],
            }

        tmp = OUT_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, OUT_FILE)
        return OUT_FILE
    except Exception as exc:
        print(f"⚠️ X-Audit-Export Warnung: {exc}")
        return None


if __name__ == "__main__":
    p = export_x_audit_results()
    print(f"Exported X-Audit results -> {p}")
