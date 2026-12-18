#!/usr/bin/env python3
"""
db_store.py
===========
Zentrales, deadlock-freies JSON-Persistenz- & File-Lock-Modul (TR-08).
- Eigene kurzlebige Lockdatei je Ziel-JSON (.<name>.lock) – niemals Pipeline-Lock.
- Atomares Schreiben ueber PID+TID-eindeutige Temp-Dateien + fsync + os.replace.
- Fail-Fast mit .corrupt-Backup bei defekten State-Dateien statt stillem {}-Reset.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional


class CorruptStateError(RuntimeError):
    """Wird geworfen, wenn eine bestehende JSON-State-Datei nicht lesbar/korrupt ist."""


@contextlib.contextmanager
def file_lock(target: Path) -> Iterator[None]:
    """Exklusiver fcntl-Lock auf eine dedizierte Lockdatei je Ziel-JSON."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(f".{target.name}.lock")
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def try_file_lock(lock_path: Path) -> Iterator[bool]:
    """Nicht-blockierender fcntl-Lock (z. B. fuer optionalen Git-Sync gegen .update_dashboard.lock)."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lf:
        acquired = False
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        try:
            yield acquired
        finally:
            if acquired:
                with contextlib.suppress(Exception):
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def atomic_write_json(
    target: Path,
    data: Any,
    indent: int = 2,
    ensure_ascii: bool = False,
) -> None:
    """Schreibt JSON atomar ueber PID+TID-Temp-Datei + fsync + os.replace."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=ensure_ascii)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        with contextlib.suppress(OSError):
            dir_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def load_json_strict(
    target: Path,
    default_factory: Callable[[], Any],
    expected_type: Optional[type] = dict,
) -> Any:
    """
    Laedt JSON strikt:
    - Existiert die Datei nicht, wird default_factory() geliefert.
    - Existiert sie, ist aber korrupt/unlesbar, wird eine .corrupt.<ts>-Sicherung erstellt
      und CorruptStateError geworfen (verhindert stilles Ueberschreiben mit {}).
    """
    target = Path(target)
    if not target.exists():
        return default_factory()
    try:
        raw_text = target.read_text(encoding="utf-8")
        if not raw_text.strip():
            raise ValueError("Datei ist leer (0 Bytes)")
        parsed = json.loads(raw_text)
        if expected_type is not None and not isinstance(parsed, expected_type):
            raise TypeError(f"Erwartet {expected_type.__name__}, erhalten {type(parsed).__name__}")
        return parsed
    except Exception as exc:
        existing_backups = sorted(
            target.parent.glob(f"{target.name}.corrupt.*"),
            key=lambda p: p.stat().st_mtime,
        )
        backup = target.with_name(f"{target.name}.corrupt.{int(time.time())}")
        with contextlib.suppress(Exception):
            cur_bytes = target.read_bytes()
            already_backed_up = bool(existing_backups and existing_backups[-1].read_bytes() == cur_bytes)
            if not already_backed_up:
                shutil.copy2(target, backup)
                existing_backups.append(backup)
            else:
                backup = existing_backups[-1]
            for old_bk in existing_backups[:-3]:
                with contextlib.suppress(OSError):
                    old_bk.unlink()
        raise CorruptStateError(
            f"Korrupte State-Datei {target} (Backup: {backup.name}): {exc}"
        ) from exc


def update_json(
    target: Path,
    mutate_fn: Callable[[Any], Any],
    default_factory: Callable[[], Any] = dict,
    expected_type: Optional[type] = dict,
    indent: int = 2,
    ensure_ascii: bool = False,
) -> Any:
    """Fuehrt ein gelocktes, atomares Read-Modify-Write auf einer JSON-Datei aus."""
    target = Path(target)
    with file_lock(target):
        data = load_json_strict(target, default_factory=default_factory, expected_type=expected_type)
        result = mutate_fn(data)
        final_data = result if result is not None else data
        atomic_write_json(target, final_data, indent=indent, ensure_ascii=ensure_ascii)
        return final_data


_USER_MANAGED_POSITION_FIELDS = (
    "direction",
    "entry_price",
    "leverage",
    "stop_loss",
    "take_profit",
    "take_profit_1",
    "take_profit_2",
    "remaining_size_pct",
    "partial_closes",
    "note",
    "updated_at",
    "user_id",
    "user_name",
    "created_at",
)


def position_key(pos: Dict[str, Any]) -> str:
    """Stabiler Schluessel fuer aktive Positionen (bevorzugt pos['id'])."""
    pid = pos.get("id")
    if pid is not None and str(pid).strip():
        return str(pid).strip()
    return f"{pos.get('symbol', '')}::{pos.get('user_id', '')}"


def merge_evaluated_positions(
    fresh_positions: List[Dict[str, Any]],
    evaluated_positions: List[Dict[str, Any]],
    initial_updated_map: Dict[str, Any],
    closed_keys: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Merged neu berechnete Positionsdaten gegen die frisch geladene Positionsliste:
    - Geschlossene Positionen (closed_keys) werden entfernt.
    - Waehrenddessen geloeschte Positionen werden nicht wiederbelebt.
    - Waehrenddessen per Telegram angelegte Positionen bleiben erhalten.
    - Bei zwischenzeitlich geaenderten Positionen (updated_at geaendert) bleiben
      Nutzer-/Teilverkaufsfelder aus der frischen Version erhalten.
    """
    closed_set = set(closed_keys or ())
    eval_map = {position_key(p): p for p in evaluated_positions}
    merged: List[Dict[str, Any]] = []

    for fresh_p in fresh_positions:
        key = position_key(fresh_p)
        updated_unchanged = (fresh_p.get("updated_at") == initial_updated_map.get(key))
        if key in closed_set and updated_unchanged:
            continue
        if key in eval_map:
            merged_p = dict(eval_map[key])
            if not updated_unchanged:
                for field in _USER_MANAGED_POSITION_FIELDS:
                    if field in fresh_p:
                        merged_p[field] = fresh_p[field]
                merged_p["tp1_hit"] = bool(fresh_p.get("tp1_hit") or merged_p.get("tp1_hit"))
            merged.append(merged_p)
        else:
            merged.append(dict(fresh_p))

    return merged
