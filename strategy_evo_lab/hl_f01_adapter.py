#!/usr/bin/env python3
"""
hl_f01_adapter.py
=================
Isolated Hyperliquid Mainnet Read-Only Dry-Run & Testnet Order-Execution Adapter
for `FROZEN_F01_1D` (per `OPUS_AUDIT_HL_H1_FORENSIC.md` §2, `OPUS_AUDIT_HYPERLIQUID_ROADMAP.md` §5,
and all P0/P1 findings in `OPUS_AUDIT_HL_ADAPTER.md`).

HARD SECURITY BOUNDARIES (NON-NEGOTIABLE):
- Mainnet (`https://api.hyperliquid.xyz/info`) is STRICTLY READ-ONLY (`allow_redirects=False`, HTTP 200 only).
  Any attempt to call Mainnet `/exchange`, `hyperliquid.app`, HTTP (non-TLS), or unknown hosts raises `SecurityViolationError`.
- Inverted Env-Key Policy: ANY env var combining HL/HYPERLIQUID with KEY/SECRET/SEED/MNEMONIC/PK is forbidden,
  EXCEPT the single dedicated Testnet Agent-Wallet variable `HL_TESTNET_AGENT_PRIVATE_KEY`.
- Testnet orders ONLY ever target `https://api.hyperliquid-testnet.xyz/exchange` with hardcoded EIP-712
  Phantom Agent `source = "b"` and integer `v` (27/28), strictly separated into `testnet_state.json`.
- `FROZEN_F01_1D` is imported READ-ONLY from frozen core files (NEVER modified!).
- `WMA233_8h` is NOT wired to any orders or signals (observation only).
- Runtime state is strictly isolated in `strategy_evo_lab/hl_dryrun_runtime/`.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd
import requests

from .config import (
    CostModel,
    DEFAULT_MAX_NOTIONAL_FRAC,
    DEFAULT_MIN_SL_COST_MULT,
    DEFAULT_RISK_PER_TRADE,
    LAB_DIR,
    MAX_HOLD_BARS,
)
from .data_loader import AssetBars, _compute_calendar_fields
from .engine import EXIT_SIGNAL, EXIT_SL, EXIT_TIME, simulate_asset
from .indicators import atr_wilder_np
from .p1_crypto_breadth import FROZEN_F01_1D
from .strategies import FeatureCache, build_filtered_signals

# ---------------------------------------------------------------------------
# 1. Multi-Layer Security Firewall & Hard Whitelists
# ---------------------------------------------------------------------------

MAINNET_INFO_URL = "https://api.hyperliquid.xyz/info"
TESTNET_INFO_URL = "https://api.hyperliquid-testnet.xyz/info"
TESTNET_EXCHANGE_URL = "https://api.hyperliquid-testnet.xyz/exchange"

ALLOWED_INFO_URLS = frozenset({MAINNET_INFO_URL, TESTNET_INFO_URL})
ALLOWED_EXCHANGE_URLS = frozenset({TESTNET_EXCHANGE_URL})
ALLOWED_EXCHANGE_ACTIONS = frozenset({"order", "cancel", "updateLeverage"})

PHANTOM_AGENT_SOURCE_TESTNET = "b"

TESTNET_AGENT_KEY_ENV = "HL_TESTNET_AGENT_PRIVATE_KEY"
TESTNET_ACCOUNT_ADDR_ENV = "HL_TESTNET_ACCOUNT_ADDRESS"
_ALLOWED_HL_SECRET_ENV_VARS = frozenset({TESTNET_AGENT_KEY_ENV})

# Inverted policy: ANY env var pairing HL/HYPERLIQUID with a secret token is rejected
# unless it is explicitly HL_TESTNET_AGENT_PRIVATE_KEY.
_HL_TOKEN_RE = re.compile(r"(?:^|_)(?:HL|HYPERLIQUID)(?:_|$)", re.IGNORECASE)
_SECRET_TOKEN_RE = re.compile(r"(?:^|_)(?:KEY|KEYS|SECRET|SECRETS|SEED|MNEMONIC|PK|PRIV|PRIVATE)(?:_|$)", re.IGNORECASE)

# Strategy & risk constants (frozen F01_1D + Opus §5 hard gates + P0-3 pre-registered parity caps)
STRATEGY_ID = "HL_F01_1D_V1"
HL_MAJORS = ["BTC", "ETH", "BNB", "XRP", "SOL"]
COIN_TO_USDT = {c: f"{c}USDT" for c in HL_MAJORS}

DEFAULT_STATE_DIR = LAB_DIR / "hl_dryrun_runtime"
SHADOW_LIVE_CRYPTO_DIR = LAB_DIR / "data" / "shadow_live" / "crypto_1d"
SHADOW_PAPER_STATE_PATH = LAB_DIR / "shadow_paper_runtime" / "state.json"

DEFAULT_REF_EQUITY_USD = 10000.0
MAX_GROSS_EXPOSURE = 1.0
MAX_CONCURRENT_POS = 5
DAILY_LOSS_STOP_PCT = 0.02
KILL_SWITCH_DD_PCT = 0.10
GATE_TARGET_CLEAN_DAYS = 30
STALE_DATA_MAX_DAYS = 5.0
EXPECTED_HOURLY_FUNDING_RECORDS = 24
DEFAULT_ENTRY_IOC_SLIP_BPS = 25.0
DEFAULT_EXIT_IOC_SLIP_BPS = 50.0
DEFAULT_SL_LIMIT_BUFFER_FRAC = 0.10  # 10% aggressive limit beyond SL trigger for gap fills
MIN_ORDER_NOTIONAL_USD = Decimal("10.0")
HL_TAKER_FEE_BPS = 4.5
MAINNET_CAPITAL_STATUS = "LOCKED_REQUIRES_NEW_OPUS_RULING"

# P0-3: Pre-registered absolute caps for Binance-vs-HL signal parity boundary explanations
MAX_EXPLAINED_CLOSE_DIFF_BPS = 25.0
MAX_EXPLAINED_THRESH_DIFF_BPS = 50.0

HL_COST_MODEL = CostModel(
    name="hl_f01_live_model",
    fee_bps_per_side=HL_TAKER_FEE_BPS,
    base_slip_bps_per_side=3.0,
    atr_slip_coeff=0.01,
    stop_extra_bps=5.0,
    long_carry_bps_per_8h=1.0,
    short_carry_bps_per_8h=0.0,
    short_borrow_pa=0.0,
    cost_scale=1.0,
)

# Assert alignment with frozen config
assert MAX_HOLD_BARS["1d"]["SHORT_HOLD"] == 10, "MAX_HOLD_BARS mismatch with frozen config!"


class SecurityViolationError(RuntimeError):
    """Raised on any attempt to violate Mainnet read-only lock, domain whitelist, or key policy."""


class MissingTestnetDependenciesError(RuntimeError):
    """Raised when live Testnet EIP-712 signing is requested without optional crypto libraries."""


def assert_no_mainnet_keys_in_env(env: Optional[Mapping[str, str]] = None) -> None:
    """
    Inverted allowlist policy (Opus P1-7):
    Reject ANY non-empty env var mentioning HL/HYPERLIQUID alongside a secret token
    (KEY/SECRET/SEED/MNEMONIC/PK/PRIV/PRIVATE), EXCEPT `HL_TESTNET_AGENT_PRIVATE_KEY`.
    """
    source = os.environ if env is None else env
    for key, val in source.items():
        if val is None or str(val).strip() == "":
            continue
        if key in _ALLOWED_HL_SECRET_ENV_VARS:
            continue
        if _HL_TOKEN_RE.search(key) and _SECRET_TOKEN_RE.search(key):
            raise SecurityViolationError(
                f"Forbidden Hyperliquid secret env var detected: {key}. "
                f"Only dedicated Testnet `{TESTNET_AGENT_KEY_ENV}` is permitted; Mainnet keys are strictly forbidden!"
            )


def validate_endpoint(url: str, purpose: Literal["info", "exchange"]) -> str:
    """Strict exact-match URL allowlist blocking Mainnet `/exchange`, `hyperliquid.app`, and non-TLS."""
    if not isinstance(url, str):
        raise SecurityViolationError(f"Endpoint URL must be string, got {type(url).__name__}")
    if "hyperliquid.app" in url.lower():
        raise SecurityViolationError(f"Blocked unverified domain in endpoint: {url}")
    if purpose == "info":
        if url not in ALLOWED_INFO_URLS:
            raise SecurityViolationError(f"Endpoint not in ALLOWED_INFO_URLS: {url}")
        return url
    if purpose == "exchange":
        if url not in ALLOWED_EXCHANGE_URLS:
            raise SecurityViolationError(
                f"Endpoint not in ALLOWED_EXCHANGE_URLS (Mainnet /exchange strictly forbidden!): {url}"
            )
        return url
    raise SecurityViolationError(f"Unknown endpoint purpose: {purpose}")


# ---------------------------------------------------------------------------
# 2. Official Hyperliquid Rounding, Wire Formatting & Min-Notional Rules
# ---------------------------------------------------------------------------

def _to_finite_decimal(val: Decimal | float | int | str) -> Decimal:
    try:
        d = val if isinstance(val, Decimal) else Decimal(str(val))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value for Hyperliquid wire conversion: {val!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite numeric value rejected: {val!r}")
    return d


def hl_float_to_wire(val: Decimal | float | int) -> str:
    """Canonical decimal string: no scientific notation, no trailing fractional zeros, no '-0'."""
    d = _to_finite_decimal(val)
    if d == 0:
        return "0"
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s in ("", "-0"):
        return "0"
    return s


def round_hl_size(size: float | Decimal, sz_decimals: int) -> Decimal:
    """Round order size strictly DOWN to `sz_decimals` decimal places (never overshoot risk limits)."""
    if not (0 <= int(sz_decimals) <= 8):
        raise ValueError(f"sz_decimals out of valid range [0, 8]: {sz_decimals}")
    d = _to_finite_decimal(size)
    if d <= 0:
        raise ValueError(f"Order size must be strictly positive, got {size}")
    quant = Decimal(1).scaleb(-int(sz_decimals))
    rounded = d.quantize(quant, rounding=ROUND_DOWN)
    return Decimal("0") if rounded == 0 else rounded


def _effective_hl_price_decimals(d_val: Decimal, sz_decimals: int) -> int:
    """Official HL perp rule: <= 5 significant figures AND <= (6 - sz_decimals) decimals; integers always valid."""
    max_dec = max(0, 6 - int(sz_decimals))
    if d_val >= Decimal("100000"):
        return 0
    exp = d_val.adjusted()
    sig_dec = 5 - (exp + 1)
    return min(max_dec, max(0, sig_dec))


def round_hl_price(
    price: float | Decimal,
    sz_decimals: int,
    mode: Literal["nearest", "floor", "ceil"] = "nearest",
) -> Decimal:
    """Round perp price to official Hyperliquid rules (<= 5 sig figs AND <= 6 - szDecimals decimals)."""
    if not (0 <= int(sz_decimals) <= 6):
        raise ValueError(f"sz_decimals out of valid perp price range [0, 6]: {sz_decimals}")
    d = _to_finite_decimal(price)
    if d <= 0:
        raise ValueError(f"Order price must be strictly positive, got {price}")
    rmap = {
        "nearest": ROUND_HALF_UP,
        "floor": ROUND_FLOOR,
        "ceil": ROUND_CEILING,
    }
    if mode not in rmap:
        raise ValueError(f"Unknown rounding mode: {mode}")
    rm = rmap[mode]
    eff_dec = _effective_hl_price_decimals(d, sz_decimals)
    quant = Decimal(1).scaleb(-eff_dec)
    rounded = d.quantize(quant, rounding=rm)
    if rounded <= 0:
        raise ValueError(f"Rounded price became non-positive ({rounded}) for price={price}, sz_decimals={sz_decimals}")
    eff_dec_2 = _effective_hl_price_decimals(rounded, sz_decimals)
    if eff_dec_2 < eff_dec:
        quant2 = Decimal(1).scaleb(-eff_dec_2)
        rounded = rounded.quantize(quant2, rounding=rm)
    return rounded


def check_min_notional(size_dec: Decimal, price_dec: Decimal, reduce_only: bool = False) -> bool:
    """Hyperliquid enforces >= $10 minimum notional on opening orders; reduce-only exits may close dust."""
    if size_dec <= 0 or price_dec <= 0:
        return False
    if reduce_only:
        return True
    return (size_dec * price_dec) >= MIN_ORDER_NOTIONAL_USD


# ---------------------------------------------------------------------------
# 3. Filesystem Atomicity, Locking & Date Utilities
# ---------------------------------------------------------------------------

def _utc_now_ts() -> int:
    return int(time.time())


def _day_id_from_ts(ts: int) -> int:
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    return dt.year * 10000 + dt.month * 100 + dt.day


def _day_open_ts(day_id: int) -> int:
    dt = datetime.strptime(str(int(day_id)), "%Y%m%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _next_day_id(day_id: int) -> int:
    dt = datetime.strptime(str(int(day_id)), "%Y%m%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
    return dt.year * 10000 + dt.month * 100 + dt.day


@contextmanager
def _named_lock(state_dir: Path, lock_name: str):
    """Advisory exclusive file lock (separate locks prevent deadlocks across state/WAL/testnet)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_p = state_dir / lock_name
    with lock_p.open("w") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _fsync_dir(dir_path: Path) -> None:
    try:
        fd = os.open(str(dir_path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _atomic_write_json(path: Path, obj: Any) -> None:
    """Crash-safe atomic write with file + parent-directory fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    data = json.dumps(obj, indent=2, sort_keys=False)
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)
    _fsync_dir(path.parent)


def _iter_jsonl_safe(path: Path):
    """Yield valid JSON dicts from JSONL, tolerating a truncated trailing line after crash."""
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    yield obj
            except json.JSONDecodeError:
                continue


def _append_jsonl_dedup(path: Path, record: Dict[str, Any], dedup_key: str) -> bool:
    """Append JSONL record if `_id == dedup_key` is not already present. Returns True if written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        for obj in _iter_jsonl_safe(path):
            if obj.get("_id") == dedup_key:
                return False
    payload = {"_id": dedup_key, **record}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return True


def _append_jsonl_event(path: Path, record: Dict[str, Any]) -> None:
    """Append immutable audit event JSONL record with fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 4. Read-Only Info Client & L2 Orderbook-Walk Slippage Estimator
# ---------------------------------------------------------------------------

def _default_http_post(url: str, payload: Dict[str, Any], timeout: int = 20) -> Any:
    """HTTP transport with `allow_redirects=False` and strict HTTP 200 enforcement (Opus P1-7)."""
    r = requests.post(url, json=payload, timeout=timeout, allow_redirects=False)
    if r.status_code != 200:
        raise ConnectionError(f"Non-200 HTTP {r.status_code} from {url} (redirects forbidden)")
    return r.json()


class HyperliquidInfoClient:
    """Read-only client for Hyperliquid `/info` endpoints (Mainnet or Testnet)."""

    def __init__(
        self,
        info_url: str = MAINNET_INFO_URL,
        post_fn: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        retries: int = 4,
    ) -> None:
        assert_no_mainnet_keys_in_env()
        self.info_url = validate_endpoint(info_url, "info")
        self._post_fn = post_fn if post_fn is not None else _default_http_post
        self._retries = max(1, int(retries))

    def _call(self, payload: Dict[str, Any]) -> Any:
        assert_no_mainnet_keys_in_env()
        validate_endpoint(self.info_url, "info")
        last_exc: Optional[Exception] = None
        for attempt in range(self._retries):
            try:
                return self._post_fn(self.info_url, payload)
            except SecurityViolationError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < self._retries - 1:
                    time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"HL info call {payload.get('type')} failed on {self.info_url}: {last_exc}") from last_exc

    def fetch_meta_and_ctxs(self) -> Dict[str, Dict[str, Any]]:
        """Dynamically resolve coin -> asset_id, sz_decimals, max_leverage, mark/mid/funding (never hardcode IDs!)."""
        raw = self._call({"type": "metaAndAssetCtxs"})
        if not (isinstance(raw, list) and len(raw) == 2 and isinstance(raw[0], dict)):
            raise RuntimeError(f"Unexpected metaAndAssetCtxs schema from {self.info_url}")
        universe = raw[0].get("universe") or []
        ctxs = raw[1] or []
        out: Dict[str, Dict[str, Any]] = {}
        for idx, asset in enumerate(universe):
            name = str(asset.get("name", ""))
            if not name:
                continue
            ctx = ctxs[idx] if idx < len(ctxs) and isinstance(ctxs[idx], dict) else {}
            out[name] = {
                "coin": name,
                "asset_id": int(idx),
                "sz_decimals": int(asset.get("szDecimals", 0)),
                "max_leverage": _safe_float(asset.get("maxLeverage")),
                "only_isolated": bool(asset.get("onlyIsolated", False)),
                "is_delisted": bool(asset.get("isDelisted", False)),
                "mark_px": _safe_float(ctx.get("markPx")),
                "mid_px": _safe_float(ctx.get("midPx")),
                "funding": _safe_float(ctx.get("funding")),
            }
        return out

    def fetch_l2_book(self, coin: str) -> Dict[str, Any]:
        raw = self._call({"type": "l2Book", "coin": coin})
        if not isinstance(raw, dict) or "levels" not in raw or len(raw["levels"]) < 2:
            raise RuntimeError(f"Unexpected l2Book schema for {coin} from {self.info_url}")
        bids = [(float(lv["px"]), float(lv["sz"])) for lv in raw["levels"][0]]
        asks = [(float(lv["px"]), float(lv["sz"])) for lv in raw["levels"][1]]
        return {
            "coin": str(raw.get("coin", coin)),
            "time": int(raw.get("time", 0)),
            "bids": bids,
            "asks": asks,
        }

    def fetch_closed_1d_candles(
        self,
        coin: str,
        now_ts: int,
        lookback_days: int = 220,
        cache_dir: Optional[Path] = None,
    ) -> pd.DataFrame:
        """
        Fetch closed native Hyperliquid 1d candles (`t_close <= now_ts`).
        STRICT ANTI-LOOKAHEAD: strips unfinished candles BEFORE merging/writing cache!
        """
        start_ms = max(0, (int(now_ts) - int(lookback_days) * 86400)) * 1000
        end_ms = int(now_ts) * 1000
        raw = self._call({
            "type": "candleSnapshot",
            "req": {"coin": coin, "interval": "1d", "startTime": start_ms, "endTime": end_ms},
        })
        if not isinstance(raw, list):
            raise RuntimeError(f"Unexpected candleSnapshot schema for {coin}")
        rows = []
        for b in raw:
            t_open = int(b["t"]) // 1000
            t_close = t_open + 86400
            if t_close > int(now_ts):
                continue
            rows.append((t_open, t_close, float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"])))
        cols = ["t_open", "t_close", "o", "h", "l", "c", "v"]
        fresh = pd.DataFrame(rows, columns=cols)
        cache_p = (cache_dir / f"{coin}_1d.parquet") if cache_dir is not None else None
        if cache_p is not None and cache_p.exists():
            old = pd.read_parquet(cache_p)
            old = old.loc[old["t_close"] <= int(now_ts)]
            df = pd.concat([old, fresh], ignore_index=True) if not fresh.empty else old.copy()
        else:
            df = fresh
        if not df.empty:
            df = df.sort_values("t_open", kind="stable").drop_duplicates("t_open", keep="last").reset_index(drop=True)
            if cache_p is not None:
                cache_dir.mkdir(parents=True, exist_ok=True)
                df.to_parquet(cache_p, index=False, compression="zstd")
        return df

    def fetch_hourly_funding_24h(self, coin: str, day_open_ts: int) -> Tuple[Optional[float], int, str]:
        """
        Paginate HL `fundingHistory` strictly over `(day_open_ts, day_open_ts + 86400 + 60]`
        (excludes prior-day 00:00 boundary, includes 24:00 settlement with +60s jitter tolerance).
        Requires exact 24 hourly settlements for `"hl_hourly_api"` (logs partial gaps honestly!).
        """
        start_ms = (int(day_open_ts) + 60) * 1000
        end_ms = (int(day_open_ts) + 86400 + 60) * 1000
        by_ts: Dict[int, float] = {}
        cur = start_ms
        for _ in range(10):
            batch = self._call({"type": "fundingHistory", "coin": coin, "startTime": cur})
            if not isinstance(batch, list) or not batch:
                break
            for item in batch:
                ft_ms = int(item["time"])
                if start_ms <= ft_ms <= end_ms:
                    rate = _safe_float(item.get("fundingRate"))
                    if rate is not None:
                        by_ts[ft_ms] = rate
            last_ms = int(batch[-1]["time"])
            if last_ms <= cur or last_ms >= end_ms or len(batch) < 500:
                break
            cur = last_ms + 1
        n_hours = len(by_ts)
        if n_hours == EXPECTED_HOURLY_FUNDING_RECORDS:
            return float(sum(by_ts.values())), n_hours, "hl_hourly_api"
        if n_hours >= 20:
            return float(sum(by_ts.values())), n_hours, f"hl_hourly_partial({n_hours}/24)"
        return None, n_hours, "model_fallback"

    def fetch_clearinghouse_state(self, account_address: str) -> Dict[str, Any]:
        raw = self._call({"type": "clearinghouseState", "user": account_address})
        if not isinstance(raw, dict):
            raise RuntimeError("Invalid clearinghouseState response")
        return raw

    def fetch_open_orders(self, account_address: str) -> List[Dict[str, Any]]:
        raw = self._call({"type": "frontendOpenOrders", "user": account_address})
        if not isinstance(raw, list):
            raise RuntimeError("Invalid frontendOpenOrders response")
        return raw

    def fetch_order_status_by_cloid(self, account_address: str, cloid: str) -> Dict[str, Any]:
        raw = self._call({"type": "orderStatus", "user": account_address, "oid": cloid})
        if not isinstance(raw, dict):
            raise RuntimeError("Invalid orderStatus response")
        return raw

    def fetch_user_fills_by_time(self, account_address: str, start_ms: int) -> List[Dict[str, Any]]:
        raw = self._call({"type": "userFillsByTime", "user": account_address, "startTime": int(start_ms)})
        if not isinstance(raw, list):
            raise RuntimeError("Invalid userFillsByTime response")
        return raw


def estimate_l2_fill_slippage(
    book: Dict[str, Any],
    side: Literal["BUY", "SELL"],
    notional_usd: float,
) -> Dict[str, Any]:
    """Walk live Hyperliquid `l2Book` levels to compute exact VWAP fill price and slippage vs midPx (in bps)."""
    if side not in ("BUY", "SELL"):
        raise ValueError(f"side must be 'BUY' or 'SELL', got {side}")
    if notional_usd <= 0 or not math.isfinite(notional_usd):
        raise ValueError(f"notional_usd must be finite and > 0, got {notional_usd}")
    bids = [(float(px), float(sz)) for px, sz in (book.get("bids") or []) if float(px) > 0 and float(sz) > 0]
    asks = [(float(px), float(sz)) for px, sz in (book.get("asks") or []) if float(px) > 0 and float(sz) > 0]
    if not bids or not asks:
        raise ValueError("l2Book missing valid bids or asks")
    best_bid = max(px for px, _ in bids)
    best_ask = min(px for px, _ in asks)
    mid_px = 0.5 * (best_bid + best_ask)
    half_spread_bps = ((best_ask - best_bid) / (2.0 * mid_px)) * 10000.0

    levels = sorted(asks, key=lambda x: x[0]) if side == "BUY" else sorted(bids, key=lambda x: x[0], reverse=True)
    remaining_usd = float(notional_usd)
    filled_usd = 0.0
    filled_sz = 0.0
    levels_consumed = 0
    for px, sz in levels:
        if remaining_usd <= 1e-12:
            break
        lvl_usd = px * sz
        take_usd = min(remaining_usd, lvl_usd)
        filled_usd += take_usd
        filled_sz += take_usd / px
        remaining_usd -= take_usd
        levels_consumed += 1

    book_exhausted = remaining_usd > 1e-6
    vwap_px = filled_usd / filled_sz if filled_sz > 0.0 else mid_px
    slip_bps = ((vwap_px - mid_px) / mid_px) * 10000.0 if side == "BUY" else ((mid_px - vwap_px) / mid_px) * 10000.0

    return {
        "coin": book.get("coin", ""),
        "side": side,
        "notional_usd": round(float(notional_usd), 4),
        "best_bid": best_bid,
        "best_ask": best_ask,
        "mid_px": mid_px,
        "half_spread_bps": round(half_spread_bps, 6),
        "vwap_px": vwap_px,
        "slippage_vs_mid_bps": round(slip_bps, 6),
        "levels_consumed": levels_consumed,
        "filled_usd": round(filled_usd, 6),
        "unfilled_usd": round(max(0.0, remaining_usd), 6),
        "book_exhausted": book_exhausted,
    }


# ---------------------------------------------------------------------------
# 5. Deterministic Client Order IDs (`cloid`), Atomic WAL & Testnet Executor
# ---------------------------------------------------------------------------

def make_deterministic_cloid(
    strategy_id: str,
    day_id: int,
    coin: str,
    action: str,
    direction: int,
    seq: int = 0,
    env_epoch: str = "PROD0",
) -> str:
    """Deterministic 128-bit hex Hyperliquid client order ID (`0x` + 32 lowercase hex chars)."""
    raw = f"{strategy_id}|{env_epoch}|{int(day_id)}|{coin.upper()}|{action.upper()}|{int(direction)}|{int(seq)}"
    return "0x" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _map_exchange_order_status(raw_status: str) -> str:
    """Explicit HL order status mapping table (Opus P1-3 — unknown statuses NEVER become OPEN_RESTING!)."""
    s = str(raw_status).strip().lower()
    if s == "filled":
        return "FILLED"
    if s == "open":
        return "OPEN_RESTING"
    if s == "triggered":
        return "TRIGGERED"
    if s in (
        "canceled", "cancelled", "margincanceled", "vaultwithdrawalcanceled",
        "openinterestcapcanceled", "selftradecanceled", "reduceonlycanceled",
        "siblingfilledcanceled", "delistedcanceled", "liquidatedcanceled",
    ):
        return "CANCELLED"
    if "rejected" in s or s == "err":
        return "REJECTED"
    return "UNKNOWN_HALT"


class OrderIntentStore:
    """Crash-safe write-ahead log (WAL) with atomic `claim()` and separate lock (no deadlock!)."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "order_intents.json"
        self._lock_name = ".hl_order_intents.lock"

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: Dict[str, Dict[str, Any]]) -> None:
        _atomic_write_json(self.path, data)

    def get(self, cloid: str) -> Optional[Dict[str, Any]]:
        with _named_lock(self.state_dir, self._lock_name):
            return self._load().get(cloid)

    def claim(self, cloid: str, intent: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
        """Atomically reserve `cloid` as `PENDING_SEND`. Returns `(created, record)`."""
        with _named_lock(self.state_dir, self._lock_name):
            data = self._load()
            if cloid in data:
                return False, data[cloid]
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rec = {
                "cloid": cloid,
                "status": "PENDING_SEND",
                "created_at_utc": now_iso,
                "updated_at_utc": now_iso,
                "created_at_ms": int(time.time() * 1000),
                **intent,
            }
            data[cloid] = rec
            self._save(data)
            return True, rec

    def record_pending(self, cloid: str, intent: Dict[str, Any]) -> Dict[str, Any]:
        _, rec = self.claim(cloid, intent)
        return rec

    def update_status(self, cloid: str, status: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with _named_lock(self.state_dir, self._lock_name):
            data = self._load()
            rec = data.get(cloid, {"cloid": cloid})
            rec["status"] = status
            rec["updated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if extra:
                rec.update(extra)
            data[cloid] = rec
            self._save(data)
            return rec

    def has_active_or_pending(self) -> bool:
        with _named_lock(self.state_dir, self._lock_name):
            for rec in self._load().values():
                if rec.get("status") in ("PENDING_SEND", "SUBMITTED", "OPEN_RESTING", "TRIGGERED", "UNKNOWN_HALT"):
                    return True
            return False

    def list_all(self) -> Dict[str, Dict[str, Any]]:
        with _named_lock(self.state_dir, self._lock_name):
            return self._load()


class TestnetSigner:
    """Interface for signing Hyperliquid Testnet L1 actions."""

    agent_address: Optional[str] = None

    def sign_l1_action(
        self,
        action: Dict[str, Any],
        nonce: int,
        source: str = PHANTOM_AGENT_SOURCE_TESTNET,
    ) -> Dict[str, Any]:
        raise NotImplementedError


class EIP712TestnetSigner(TestnetSigner):
    """
    Hyperliquid Testnet-only L1 Phantom Agent EIP-712 signer.
    Hard-enforces `source == "b"` (Testnet), integer `v` (27/28, Opus P1-1), and lazy imports.
    """

    def __init__(self, agent_private_key: str) -> None:
        assert_no_mainnet_keys_in_env()
        if not agent_private_key or not str(agent_private_key).strip():
            raise ValueError("Testnet agent private key must be non-empty")
        self._private_key = str(agent_private_key).strip()
        self.agent_address = None
        try:
            from eth_account import Account  # type: ignore
            self.agent_address = Account.from_key(self._private_key).address
        except Exception:
            pass

    def sign_l1_action(
        self,
        action: Dict[str, Any],
        nonce: int,
        source: str = PHANTOM_AGENT_SOURCE_TESTNET,
    ) -> Dict[str, Any]:
        assert_no_mainnet_keys_in_env()
        if source != PHANTOM_AGENT_SOURCE_TESTNET:
            raise SecurityViolationError(
                f"EIP712TestnetSigner strictly forbids source={source!r}; only Testnet source='b' is permitted!"
            )
        try:
            import msgpack  # type: ignore
            from eth_account import Account  # type: ignore
            from eth_account.messages import encode_typed_data  # type: ignore
            from eth_utils import keccak  # type: ignore
        except ImportError as exc:
            raise MissingTestnetDependenciesError(
                "Live Testnet order signing requires optional packages `eth-account` and `msgpack` "
                "(e.g. `pip install eth-account msgpack` in an isolated Testnet environment). "
                "Read-only Mainnet Dry-Run and `--dry-run-orders` work with zero extra dependencies."
            ) from exc

        packed = msgpack.packb(action)
        data = packed + int(nonce).to_bytes(8, "big") + b"\x00"
        conn_id = keccak(data)
        typed_data = {
            "domain": {
                "chainId": 1337,
                "name": "Exchange",
                "verifyingContract": "0x0000000000000000000000000000000000000000",
                "version": "1",
            },
            "types": {
                "Agent": [
                    {"name": "source", "type": "string"},
                    {"name": "connectionId", "type": "bytes32"},
                ],
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                    {"name": "verifyingContract", "type": "address"},
                ],
            },
            "primaryType": "Agent",
            "message": {"source": PHANTOM_AGENT_SOURCE_TESTNET, "connectionId": conn_id},
        }
        signable = encode_typed_data(full_message=typed_data)
        signed = Account.sign_message(signable, private_key=self._private_key)
        # Opus P1-1: `v` MUST be integer 27/28 matching official Hyperliquid Python SDK!
        return {
            "r": hex(signed.r),
            "s": hex(signed.s),
            "v": int(signed.v),
        }


def _is_protective_order_to_preserve(order: Dict[str, Any]) -> bool:
    """For halt-cancels: preserve reduce-only orders and position TPSL stops (NOT non-reduce-only trigger entries!)."""
    if bool(order.get("reduceOnly", False)):
        return True
    if bool(order.get("isPositionTpsl", False)):
        return True
    return False


def _is_protective_stop_for_position(
    order: Dict[str, Any],
    coin: str,
    position_szi: float,
    tick_tol: float,
) -> bool:
    """Strict SL verification for open positions (Opus P1-4): reduceOnly + trigger + Stop + closing side + size."""
    if str(order.get("coin", "")) != coin:
        return False
    if not bool(order.get("reduceOnly", False)):
        return False
    if not bool(order.get("isTrigger", False)):
        return False
    otype = str(order.get("orderType", "")).lower()
    if "stop" not in otype:
        return False
    # Check closing side when provided ("B" = buy closes short; "A"/"S" = sell closes long)
    side = str(order.get("side", "")).upper()
    if side:
        if position_szi > 0 and side not in ("A", "S", "SELL"):
            return False
        if position_szi < 0 and side not in ("B", "BUY"):
            return False
    ord_sz = _safe_float(order.get("sz"))
    if ord_sz is not None and ord_sz + tick_tol < abs(position_szi):
        return False
    return True


class HyperliquidTestnetExecutor:
    """
    Strictly Testnet-only order executor with:
    - Exact URL allowlist (`https://api.hyperliquid-testnet.xyz/exchange` ONLY) + action allowlist
    - Atomic `claim()` WAL + deterministic `cloid` + tri-state (`FOUND`/`NOT_FOUND`/`UNKNOWN`) crash recovery
    - Fail-closed guards (required halt/block flags, verified Isolated 1x leverage, self-computed gross cap)
    - Mandatory `reduceOnly=True` on SL triggers & exits + 10% aggressive SL limit buffer
    - Integer `v` signing, monotonic nonce, and agent != account address check
    """

    def __init__(
        self,
        info_client: HyperliquidInfoClient,
        intent_store: OrderIntentStore,
        exchange_url: str = TESTNET_EXCHANGE_URL,
        signer: Optional[TestnetSigner] = None,
        transport: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        account_address: Optional[str] = None,
    ) -> None:
        assert_no_mainnet_keys_in_env()
        self.exchange_url = validate_endpoint(exchange_url, "exchange")
        validate_endpoint(info_client.info_url, "info")
        if info_client.info_url != TESTNET_INFO_URL:
            raise SecurityViolationError(
                f"Testnet executor requires TESTNET_INFO_URL ({TESTNET_INFO_URL}), got {info_client.info_url}"
            )
        if signer is not None and signer.agent_address and account_address:
            if signer.agent_address.lower() == account_address.lower():
                raise SecurityViolationError(
                    "Testnet agent wallet address equals account address! "
                    "Use a dedicated Agent-Wallet (never a Master Wallet private key)."
                )
        self.info_client = info_client
        self.intent_store = intent_store
        self.signer = signer
        self._transport = transport if transport is not None else _default_http_post
        self.account_address = account_address
        self._last_nonce = 0

    def _next_nonce(self) -> int:
        now_ms = int(time.time() * 1000)
        self._last_nonce = max(self._last_nonce + 1, now_ms)
        return self._last_nonce

    def _dispatch_action(self, action: Dict[str, Any]) -> Any:
        assert_no_mainnet_keys_in_env()
        validate_endpoint(self.exchange_url, "exchange")
        act_type = str(action.get("type", ""))
        if act_type not in ALLOWED_EXCHANGE_ACTIONS:
            raise SecurityViolationError(f"Exchange action not in ALLOWED_EXCHANGE_ACTIONS: {act_type}")
        if self.signer is None:
            raise RuntimeError("No TestnetSigner configured for live Testnet order dispatch")
        nonce = self._next_nonce()
        signature = self.signer.sign_l1_action(action, nonce=nonce, source=PHANTOM_AGENT_SOURCE_TESTNET)
        payload = {"action": action, "nonce": nonce, "signature": signature}
        return self._transport(self.exchange_url, payload)

    def _reconcile_cloid_on_exchange(
        self,
        cloid: str,
        intent_created_ms: int = 0,
    ) -> Tuple[Literal["FOUND", "NOT_FOUND", "UNKNOWN"], Optional[Dict[str, Any]]]:
        """Tri-state reconciliation (Opus P1-2): UNKNOWN NEVER permits blind order dispatch!"""
        if not self.account_address:
            return "UNKNOWN", {"error": "NO_ACCOUNT_ADDRESS"}
        any_error: Optional[str] = None
        try:
            st = self.info_client.fetch_order_status_by_cloid(self.account_address, cloid)
            if st.get("status") == "order" and isinstance(st.get("order"), dict):
                order_info = st["order"]
                mapped = _map_exchange_order_status(order_info.get("status", "unknown"))
                filled_sz = _safe_float((order_info.get("order") or {}).get("origSz")) if mapped == "FILLED" else None
                return "FOUND", {"status": mapped, "exchange_order": order_info, "filled_sz": filled_sz, "source": "orderStatus"}
        except Exception as exc:
            any_error = f"orderStatus:{exc}"
        try:
            for o in self.info_client.fetch_open_orders(self.account_address):
                if str(o.get("cloid", "")).lower() == cloid.lower():
                    return "FOUND", {"status": "OPEN_RESTING", "exchange_order": o, "source": "frontendOpenOrders"}
        except Exception as exc:
            any_error = f"{any_error or ''};openOrders:{exc}"
        try:
            since = max(0, intent_created_ms - 60_000) if intent_created_ms > 0 else max(0, int(time.time() * 1000) - 86_400_000)
            for fill in self.info_client.fetch_user_fills_by_time(self.account_address, since):
                if str(fill.get("cloid", "")).lower() == cloid.lower():
                    return "FOUND", {"status": "FILLED", "exchange_fill": fill, "filled_sz": _safe_float(fill.get("sz")), "source": "userFillsByTime"}
        except Exception as exc:
            any_error = f"{any_error or ''};userFills:{exc}"
        if any_error:
            return "UNKNOWN", {"error": any_error}
        return "NOT_FOUND", None

    def ensure_isolated_1x_leverage(self, asset_id: int) -> Any:
        """Enforce Isolated Margin with 1x leverage and FAIL CLOSED if exchange rejects (Opus P1-5!)."""
        action = {
            "type": "updateLeverage",
            "asset": int(asset_id),
            "isCross": False,
            "leverage": 1,
        }
        resp = self._dispatch_action(action)
        if not (isinstance(resp, dict) and resp.get("status") == "ok"):
            raise RuntimeError(f"Isolated 1x leverage update rejected for asset={asset_id}: {resp}")
        return resp

    def _submit_order_idempotent(
        self,
        cloid: str,
        order_wire: Dict[str, Any],
        intent_meta: Dict[str, Any],
    ) -> Dict[str, Any]:
        created, rec = self.intent_store.claim(cloid, {**intent_meta, "order_wire": order_wire})
        if not created:
            # Never re-dispatch on the same cloid (even if REJECTED/CANCELLED — caller must use seq+1!)
            if rec.get("status") == "PENDING_SEND":
                kind, payload = self._reconcile_cloid_on_exchange(cloid, int(rec.get("created_at_ms", 0)))
                if kind == "FOUND" and payload is not None:
                    upd = self.intent_store.update_status(cloid, payload["status"], {"recovered": True, **payload})
                    return {"reused": True, "dispatched": False, "intent": upd}
                return {"reused": True, "dispatched": False, "intent": rec, "needs_manual_check": True, "reconcile_state": kind}
            return {"reused": True, "dispatched": False, "intent": rec}

        # Newly claimed: confirm cloid does not already exist on exchange BEFORE first dispatch (fail-closed!)
        kind, payload = self._reconcile_cloid_on_exchange(cloid, int(rec.get("created_at_ms", 0)))
        if kind == "FOUND" and payload is not None:
            upd = self.intent_store.update_status(cloid, payload["status"], {"recovered": True, **payload})
            return {"reused": True, "dispatched": False, "intent": upd}
        if kind == "UNKNOWN":
            return {"reused": True, "dispatched": False, "intent": rec, "needs_manual_check": True, "reconcile_state": "UNKNOWN", "detail": payload}

        action = {"type": "order", "orders": [order_wire], "grouping": "na"}
        resp = self._dispatch_action(action)
        status = "UNKNOWN_HALT"
        filled_sz: Optional[float] = None
        if isinstance(resp, dict) and resp.get("status") == "ok":
            statuses = (resp.get("response") or {}).get("data", {}).get("statuses") or []
            if statuses and isinstance(statuses[0], dict):
                s0 = statuses[0]
                if "filled" in s0:
                    status = "FILLED"
                    filled_sz = _safe_float((s0.get("filled") or {}).get("totalSz"))
                elif "resting" in s0:
                    status = "OPEN_RESTING"
                elif "error" in s0:
                    status = "REJECTED"
        elif isinstance(resp, dict) and resp.get("status") == "err":
            status = "REJECTED"
        extra: Dict[str, Any] = {"exchange_response": resp}
        if filled_sz is not None:
            extra["filled_sz"] = filled_sz
        upd = self.intent_store.update_status(cloid, status, extra)
        return {"reused": False, "dispatched": True, "intent": upd}

    def submit_entry_order(
        self,
        *,
        coin: str,
        asset_id: int,
        sz_decimals: int,
        direction: int,
        size: float,
        ref_price: float,
        day_id: int,
        equity_usd: float,
        current_gross: float,
        halted: bool,
        reconcile_halted: bool,
        daily_loss_blocked: bool,
        slip_bps: float = DEFAULT_ENTRY_IOC_SLIP_BPS,
        strategy_id: str = STRATEGY_ID,
        seq: int = 0,
        env_epoch: str = "TESTNET0",
    ) -> Dict[str, Any]:
        assert_no_mainnet_keys_in_env()
        if halted or reconcile_halted or daily_loss_blocked:
            raise RuntimeError(
                f"Entry blocked by safety guard (halted={halted}, reconcile_halted={reconcile_halted}, "
                f"daily_loss_blocked={daily_loss_blocked})"
            )
        if direction not in (1, -1):
            raise ValueError(f"direction must be +1 or -1, got {direction}")
        for name, val in (("size", size), ("ref_price", ref_price), ("equity_usd", equity_usd), ("current_gross", current_gross)):
            if not math.isfinite(val):
                raise ValueError(f"Non-finite parameter rejected: {name}={val}")
        if equity_usd <= 0.0 or current_gross < 0.0:
            raise ValueError(f"Invalid equity/gross parameters: equity_usd={equity_usd}, current_gross={current_gross}")

        is_buy = (direction == 1)
        sz_dec = round_hl_size(size, sz_decimals)
        raw_px = ref_price * (1.0 + slip_bps * 1e-4) if is_buy else ref_price * (1.0 - slip_bps * 1e-4)
        px_dec = round_hl_price(raw_px, sz_decimals, mode="ceil" if is_buy else "floor")
        if not check_min_notional(sz_dec, px_dec, reduce_only=False):
            raise ValueError(f"Order below min notional ${MIN_ORDER_NOTIONAL_USD}: {sz_dec} * {px_dec}")

        # Self-computed gross exposure from actual rounded order notional (Opus P1-5!)
        order_weight = float(sz_dec * px_dec) / float(equity_usd)
        if current_gross + order_weight > MAX_GROSS_EXPOSURE + 1e-12:
            raise RuntimeError(
                f"Gross exposure limit exceeded: {current_gross:.4f} + {order_weight:.4f} > {MAX_GROSS_EXPOSURE:.4f}"
            )

        self.ensure_isolated_1x_leverage(asset_id)
        cloid = make_deterministic_cloid(strategy_id, day_id, coin, "ENTRY", direction, seq=seq, env_epoch=env_epoch)
        order_wire = {
            "a": int(asset_id),
            "b": bool(is_buy),
            "p": hl_float_to_wire(px_dec),
            "s": hl_float_to_wire(sz_dec),
            "r": False,
            "t": {"limit": {"tif": "Ioc"}},
            "c": cloid,
        }
        return self._submit_order_idempotent(
            cloid,
            order_wire,
            {
                "coin": coin, "action": "ENTRY", "day_id": int(day_id), "direction": int(direction),
                "reduce_only": False, "requested_sz": hl_float_to_wire(sz_dec),
            },
        )

    def submit_protective_sl_order(
        self,
        *,
        coin: str,
        asset_id: int,
        sz_decimals: int,
        position_direction: int,
        size: float,
        stop_price: float,
        day_id: int,
        strategy_id: str = STRATEGY_ID,
        seq: int = 0,
        env_epoch: str = "TESTNET0",
        limit_buffer_frac: float = DEFAULT_SL_LIMIT_BUFFER_FRAC,
    ) -> Dict[str, Any]:
        """Place Reduce-Only protective stop-loss with aggressive limit price beyond trigger (Opus P1-4)."""
        assert_no_mainnet_keys_in_env()
        if position_direction not in (1, -1):
            raise ValueError(f"position_direction must be +1 or -1, got {position_direction}")
        is_buy_close = (position_direction == -1)
        sz_dec = round_hl_size(size, sz_decimals)
        trig_dec = round_hl_price(stop_price, sz_decimals, mode="ceil" if not is_buy_close else "floor")
        raw_lim = stop_price * (1.0 + limit_buffer_frac) if is_buy_close else max(1e-8, stop_price * (1.0 - limit_buffer_frac))
        lim_dec = round_hl_price(raw_lim, sz_decimals, mode="ceil" if is_buy_close else "floor")
        if not check_min_notional(sz_dec, trig_dec, reduce_only=True):
            raise ValueError(f"Invalid protective SL size/price: {sz_dec} @ {trig_dec}")
        cloid = make_deterministic_cloid(strategy_id, day_id, coin, "PROTECTIVE_SL", position_direction, seq=seq, env_epoch=env_epoch)
        order_wire = {
            "a": int(asset_id),
            "b": bool(is_buy_close),
            "p": hl_float_to_wire(lim_dec),
            "s": hl_float_to_wire(sz_dec),
            "r": True,
            "t": {"trigger": {"isMarket": True, "triggerPx": hl_float_to_wire(trig_dec), "tpsl": "sl"}},
            "c": cloid,
        }
        return self._submit_order_idempotent(
            cloid,
            order_wire,
            {
                "coin": coin, "action": "PROTECTIVE_SL", "day_id": int(day_id),
                "direction": int(position_direction), "reduce_only": True,
                "trigger_px": hl_float_to_wire(trig_dec), "limit_px": hl_float_to_wire(lim_dec),
            },
        )

    def submit_reduce_only_exit_order(
        self,
        *,
        coin: str,
        asset_id: int,
        sz_decimals: int,
        position_direction: int,
        size: float,
        ref_price: float,
        day_id: int,
        reason: str = "SIGNAL_EXIT",
        slip_bps: float = DEFAULT_EXIT_IOC_SLIP_BPS,
        strategy_id: str = STRATEGY_ID,
        seq: int = 0,
        env_epoch: str = "TESTNET0",
    ) -> Dict[str, Any]:
        assert_no_mainnet_keys_in_env()
        if position_direction not in (1, -1):
            raise ValueError(f"position_direction must be +1 or -1, got {position_direction}")
        is_buy_close = (position_direction == -1)
        sz_dec = round_hl_size(size, sz_decimals)
        raw_px = ref_price * (1.0 + slip_bps * 1e-4) if is_buy_close else ref_price * (1.0 - slip_bps * 1e-4)
        px_dec = round_hl_price(raw_px, sz_decimals, mode="ceil" if is_buy_close else "floor")
        if not check_min_notional(sz_dec, px_dec, reduce_only=True):
            raise ValueError(f"Invalid reduce-only exit size/price: {sz_dec} @ {px_dec}")
        cloid = make_deterministic_cloid(strategy_id, day_id, coin, reason, position_direction, seq=seq, env_epoch=env_epoch)
        order_wire = {
            "a": int(asset_id),
            "b": bool(is_buy_close),
            "p": hl_float_to_wire(px_dec),
            "s": hl_float_to_wire(sz_dec),
            "r": True,
            "t": {"limit": {"tif": "Ioc"}},
            "c": cloid,
        }
        return self._submit_order_idempotent(
            cloid,
            order_wire,
            {"coin": coin, "action": reason, "day_id": int(day_id), "direction": int(position_direction), "reduce_only": True},
        )

    def cancel_non_protective_orders(
        self,
        account_address: str,
        meta_by_coin: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Cancel ONLY non-protective orders; preserve reduceOnly & position TPSL stops (Opus §5 & P2)."""
        open_orders = self.info_client.fetch_open_orders(account_address)
        cancels: List[Dict[str, int]] = []
        preserved: List[Any] = []
        skipped_unknown_coin: List[Any] = []
        cancelled_oids: List[Any] = []
        for o in open_orders:
            oid = o.get("oid")
            if _is_protective_order_to_preserve(o):
                preserved.append(oid)
                continue
            coin = str(o.get("coin", ""))
            if coin not in meta_by_coin or oid is None:
                skipped_unknown_coin.append(oid)
                continue
            cancels.append({"a": int(meta_by_coin[coin]["asset_id"]), "o": int(oid)})
            cancelled_oids.append(oid)
        resp = None
        if cancels:
            resp = self._dispatch_action({"type": "cancel", "cancels": cancels})
        return {
            "cancelled_count": len(cancels),
            "cancelled_oids": cancelled_oids,
            "preserved_protective_count": len(preserved),
            "preserved_protective_oids": preserved,
            "skipped_unknown_coin_oids": skipped_unknown_coin,
            "exchange_response": resp,
        }

    def reconcile_testnet_positions(
        self,
        expected_positions: Dict[str, Dict[str, Any]],
        account_address: str,
        meta_by_coin: Dict[str, Dict[str, Any]],
        universe: Sequence[str] = HL_MAJORS,
    ) -> Dict[str, Any]:
        """Compare expected Testnet positions vs `clearinghouseState` and verify strict SL stop coverage."""
        ch = self.info_client.fetch_clearinghouse_state(account_address)
        open_orders = self.info_client.fetch_open_orders(account_address)

        actual_szi: Dict[str, float] = {}
        for ap in ch.get("assetPositions") or []:
            pos = ap.get("position") or {}
            coin = str(pos.get("coin", ""))
            szi = _safe_float(pos.get("szi"))
            if coin and szi is not None and abs(szi) > 0.0:
                actual_szi[coin] = szi

        deviations: List[Dict[str, Any]] = []
        unlisted: List[str] = []
        checked: List[Dict[str, Any]] = []

        all_coins = sorted(set(universe) | set(expected_positions.keys()) | set(actual_szi.keys()))
        for coin in all_coins:
            if coin not in meta_by_coin:
                unlisted.append(coin)
                checked.append({"coin": coin, "status": "TESTNET_COIN_UNLISTED"})
                continue
            sz_dec = int(meta_by_coin[coin]["sz_decimals"])
            tick_tol = 10.0 ** (-sz_dec)
            exp = expected_positions.get(coin)
            exp_szi = float(exp["direction"]) * float(exp.get("hl_size", 0.0)) if exp else 0.0
            act_szi = float(actual_szi.get(coin, 0.0))
            diff = abs(act_szi - exp_szi)
            if diff > tick_tol + 1e-12:
                dev = {
                    "coin": coin,
                    "issue": "POSITION_SIZE_OR_DIRECTION_MISMATCH",
                    "expected_szi": exp_szi,
                    "actual_szi": act_szi,
                    "diff": round(diff, 8),
                    "tick_tol": tick_tol,
                }
                deviations.append(dev)
                checked.append({"coin": coin, "status": "MISMATCH", **dev})
            elif abs(act_szi) > tick_tol and not any(
                _is_protective_stop_for_position(o, coin, act_szi, tick_tol) for o in open_orders
            ):
                dev = {
                    "coin": coin,
                    "issue": "MISSING_PROTECTIVE_REDUCE_ONLY_STOP",
                    "actual_szi": act_szi,
                }
                deviations.append(dev)
                checked.append({"coin": coin, "status": "MISSING_SL", **dev})
            else:
                checked.append({"coin": coin, "status": "OK", "expected_szi": exp_szi, "actual_szi": act_szi})

        return {
            "ok": len(deviations) == 0,
            "checked": checked,
            "unlisted_on_testnet": unlisted,
            "deviations": deviations,
        }


# ---------------------------------------------------------------------------
# 6. Frozen F01_1D Helpers, Non-Tautological Binance Parity & L2 Audit
# ---------------------------------------------------------------------------

def _df_to_asset_bars(coin: str, df_1d: pd.DataFrame) -> AssetBars:
    t_open = df_1d["t_open"].to_numpy(dtype=np.int64)
    t_close = t_open + 86400
    o = df_1d["o"].to_numpy(dtype=np.float64)
    h = df_1d["h"].to_numpy(dtype=np.float64)
    l = df_1d["l"].to_numpy(dtype=np.float64)
    c = df_1d["c"].to_numpy(dtype=np.float64)
    v = df_1d["v"].to_numpy(dtype=np.float64)
    datr = atr_wilder_np(h, l, c, 20)
    day_id, mod = _compute_calendar_fields(t_open, "CRYPTO")
    return AssetBars(
        symbol=COIN_TO_USDT.get(coin, f"{coin}USDT"),
        asset_class="CRYPTO",
        tf="1d",
        t_open=t_open, t_close=t_close, o=o, h=h, l=l, c=c, v=v,
        n_min=np.full(len(c), 1440, dtype=np.int32),
        is_stub=np.zeros(len(c), dtype=bool),
        daily_atr20=datr, day_id=day_id, minute_of_day=mod,
    )


def _compute_f01_features_for_day(bars: AssetBars, target_day: int) -> Optional[Dict[str, Any]]:
    pos = np.nonzero(bars.day_id == int(target_day))[0]
    if len(pos) == 0:
        return None
    idx = int(pos[-1])
    if idx < 35:
        return None
    fc = FeatureCache(bars)
    e_sig, x_sig, _ = build_filtered_signals(
        fc, FROZEN_F01_1D.family, FROZEN_F01_1D.p1, FROZEN_F01_1D.p2, FROZEN_F01_1D.filters
    )
    n_lb = int(FROZEN_F01_1D.p1)
    buf = float(FROZEN_F01_1D.p2)
    ex_lb = max(5, n_lb // 2)
    ph = float(fc.prev_high(n_lb)[idx])
    pl = float(fc.prev_low(n_lb)[idx])
    ex_l = float(fc.prev_low(ex_lb)[idx])
    ex_h = float(fc.prev_high(ex_lb)[idx])
    atr14 = float(fc.atr(14)[idx])
    c_val = float(bars.c[idx])
    datr20 = float(bars.daily_atr20[idx])
    return {
        "day": int(target_day),
        "close": c_val,
        "entry_sig": int(e_sig[idx]),
        "exit_sig": int(x_sig[idx]),
        "atr14": atr14,
        "daily_atr20": datr20,
        "long_thresh": ph + buf * atr14,
        "short_thresh": pl - buf * atr14,
        "exit_long_thresh": ex_l,
        "exit_short_thresh": ex_h,
    }


def load_binance_shadow_bars(coin: str, binance_dir: Path = SHADOW_LIVE_CRYPTO_DIR) -> Optional[AssetBars]:
    p = binance_dir / f"{COIN_TO_USDT[coin]}.parquet"
    if not p.exists():
        return None
    df = pd.read_parquet(p)
    if df.empty or "t_open" not in df.columns:
        return None
    df = df.sort_values("t_open", kind="stable").drop_duplicates("t_open", keep="last").reset_index(drop=True)
    return _df_to_asset_bars(coin, df)


def check_binance_hl_signal_parity(
    hl_bars_by_coin: Dict[str, AssetBars],
    target_day: int,
    binance_dir: Path = SHADOW_LIVE_CRYPTO_DIR,
) -> List[Dict[str, Any]]:
    """
    Compare FROZEN_F01_1D signals on native Hyperliquid 1d bars vs Binance 1d bars (read-only).
    P0-3 Fix: Uses pre-registered ABSOLUTE caps (close <= 25 bps, threshold <= 50 bps) instead
    of a tautological inequality! Large close divergences are flagged even when signals match.
    """
    results: List[Dict[str, Any]] = []
    for coin in sorted(hl_bars_by_coin.keys()):
        hl_feat = _compute_f01_features_for_day(hl_bars_by_coin[coin], target_day)
        if hl_feat is None:
            continue
        bn_bars = load_binance_shadow_bars(coin, binance_dir=binance_dir)
        bn_feat = _compute_f01_features_for_day(bn_bars, target_day) if bn_bars is not None else None
        if bn_feat is None:
            results.append({
                "day": int(target_day),
                "coin": coin,
                "status": "BINANCE_CACHE_MISSING_OR_STALE",
                "reason": "missing_or_insufficient_binance_bar",
                "hl_entry_sig": hl_feat["entry_sig"],
                "hl_exit_sig": hl_feat["exit_sig"],
                "bn_entry_sig": None,
                "bn_exit_sig": None,
            })
            continue

        if (not math.isfinite(hl_feat["close"])) or (not math.isfinite(bn_feat["close"])) or bn_feat["close"] <= 0.0:
            results.append({
                "day": int(target_day),
                "coin": coin,
                "status": "UNEXPLAINED_SIGNAL_MISMATCH",
                "reason": "non_finite_or_non_positive_close",
                "hl_close": hl_feat["close"] if math.isfinite(hl_feat["close"]) else None,
                "bn_close": bn_feat["close"] if math.isfinite(bn_feat["close"]) else None,
                "close_diff_bps": None,
                "hl_entry_sig": hl_feat["entry_sig"],
                "bn_entry_sig": bn_feat["entry_sig"],
                "hl_exit_sig": hl_feat["exit_sig"],
                "bn_exit_sig": bn_feat["exit_sig"],
            })
            continue

        bn_close_safe = max(bn_feat["close"], 1e-12)
        close_diff_bps = abs(hl_feat["close"] - bn_feat["close"]) / bn_close_safe * 10000.0
        entry_match = (hl_feat["entry_sig"] == bn_feat["entry_sig"])
        exit_match = (hl_feat["exit_sig"] == bn_feat["exit_sig"])

        if not math.isfinite(close_diff_bps):
            status = "UNEXPLAINED_SIGNAL_MISMATCH"
            reason = "non_finite_close_diff_bps"
        elif entry_match and exit_match:
            if close_diff_bps > MAX_EXPLAINED_CLOSE_DIFF_BPS:
                status = "UNEXPLAINED_SIGNAL_MISMATCH"
                reason = f"large_close_divergence({close_diff_bps:.2f}bps>{MAX_EXPLAINED_CLOSE_DIFF_BPS}bps)"
            else:
                status = "MATCH"
                reason = ""
        elif close_diff_bps > MAX_EXPLAINED_CLOSE_DIFF_BPS:
            status = "UNEXPLAINED_SIGNAL_MISMATCH"
            reason = f"close_diff_exceeds_cap({close_diff_bps:.2f}bps>{MAX_EXPLAINED_CLOSE_DIFF_BPS}bps)"
        else:
            explained_parts: List[str] = []
            all_explained = True
            if not entry_match:
                checks = []
                for key in ("long_thresh", "short_thresh"):
                    ht, bt = hl_feat[key], bn_feat[key]
                    if not (math.isfinite(ht) and math.isfinite(bt)):
                        continue
                    thresh_diff_bps = abs(ht - bt) / bn_close_safe * 10000.0
                    hl_side = hl_feat["close"] > ht if key == "long_thresh" else hl_feat["close"] < ht
                    bn_side = bn_feat["close"] > bt if key == "long_thresh" else bn_feat["close"] < bt
                    if hl_side != bn_side and thresh_diff_bps <= MAX_EXPLAINED_THRESH_DIFF_BPS:
                        checks.append(f"entry_{key}(close_diff={close_diff_bps:.2f}bps,thresh_diff={thresh_diff_bps:.2f}bps)")
                if checks:
                    explained_parts.extend(checks)
                else:
                    all_explained = False
            if not exit_match:
                checks = []
                for key in ("exit_long_thresh", "exit_short_thresh"):
                    ht, bt = hl_feat[key], bn_feat[key]
                    if not (math.isfinite(ht) and math.isfinite(bt)):
                        continue
                    thresh_diff_bps = abs(ht - bt) / bn_close_safe * 10000.0
                    hl_side = hl_feat["close"] < ht if key == "exit_long_thresh" else hl_feat["close"] > ht
                    bn_side = bn_feat["close"] < bt if key == "exit_long_thresh" else bn_feat["close"] > bt
                    if hl_side != bn_side and thresh_diff_bps <= MAX_EXPLAINED_THRESH_DIFF_BPS:
                        checks.append(f"{key}(close_diff={close_diff_bps:.2f}bps,thresh_diff={thresh_diff_bps:.2f}bps)")
                if checks:
                    explained_parts.extend(checks)
                else:
                    all_explained = False
            if all_explained and explained_parts:
                status = "EXPLAINED_VENUE_PRICE_BOUNDARY"
                reason = "; ".join(explained_parts)
            else:
                status = "UNEXPLAINED_SIGNAL_MISMATCH"
                reason = f"hl=({hl_feat['entry_sig']},{hl_feat['exit_sig']}) vs bn=({bn_feat['entry_sig']},{bn_feat['exit_sig']})"

        results.append({
            "day": int(target_day),
            "coin": coin,
            "status": status,
            "reason": reason,
            "hl_close": round(hl_feat["close"], 6),
            "bn_close": round(bn_feat["close"], 6),
            "close_diff_bps": round(close_diff_bps, 4),
            "hl_atr20": round(hl_feat["daily_atr20"], 6) if math.isfinite(hl_feat["daily_atr20"]) else None,
            "bn_atr20": round(bn_feat["daily_atr20"], 6) if math.isfinite(bn_feat["daily_atr20"]) else None,
            "hl_entry_sig": hl_feat["entry_sig"],
            "bn_entry_sig": bn_feat["entry_sig"],
            "hl_exit_sig": hl_feat["exit_sig"],
            "bn_exit_sig": bn_feat["exit_sig"],
        })
    return results


def run_l2_slippage_audit(
    info_client: HyperliquidInfoClient,
    hl_bars_by_coin: Dict[str, AssetBars],
    ref_equity_usd: float,
    audit_date_id: int,
    trade_notionals_by_coin: Optional[Dict[str, Tuple[Literal["BUY", "SELL"], float]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Measure live Mainnet `l2Book` slippage per coin; isolate per-coin errors (Opus P2)."""
    std_notional = max(float(MIN_ORDER_NOTIONAL_USD), 0.10 * float(ref_equity_usd))
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for coin in HL_MAJORS:
        try:
            bars = hl_bars_by_coin.get(coin)
            datr_pct = 0.02
            if bars is not None and len(bars.c) > 0 and bars.c[-1] > 0 and math.isfinite(bars.daily_atr20[-1]):
                datr_pct = float(bars.daily_atr20[-1] / bars.c[-1])
            model_slip_bps = HL_COST_MODEL.entry_slip_frac(datr_pct) * 10000.0
            book = info_client.fetch_l2_book(coin)
            probes: List[Tuple[str, Literal["BUY", "SELL"], float]] = [
                ("REF_BUY", "BUY", std_notional),
                ("REF_SELL", "SELL", std_notional),
            ]
            if trade_notionals_by_coin and coin in trade_notionals_by_coin:
                t_side, t_not = trade_notionals_by_coin[coin]
                probes.append(("TRADE_PENDING_OR_RECENT", t_side, max(float(MIN_ORDER_NOTIONAL_USD), float(t_not))))
            for probe_tag, side, notional in probes:
                est = estimate_l2_fill_slippage(book, side, notional)
                rows.append({
                    "audit_day": int(audit_date_id),
                    "coin": coin,
                    "probe": probe_tag,
                    "side": side,
                    "notional_usd": est["notional_usd"],
                    "mid_px": est["mid_px"],
                    "half_spread_bps": est["half_spread_bps"],
                    "l2_slippage_bps": est["slippage_vs_mid_bps"],
                    "model_slippage_bps": round(model_slip_bps, 6),
                    "diff_bps": round(est["slippage_vs_mid_bps"] - model_slip_bps, 6),
                    "levels_consumed": est["levels_consumed"],
                    "book_exhausted": est["book_exhausted"],
                })
        except Exception as exc:
            errors.append(f"{coin}:{exc}")
    return rows, errors


# ---------------------------------------------------------------------------
# 7. Causal 3-Phase Dry-Run Engine, Reconciliation & State Management
# ---------------------------------------------------------------------------

def _step_hl_dryrun_one_day(
    state: Dict[str, Any],
    bars_by_coin: Dict[str, AssetBars],
    meta_by_coin: Dict[str, Dict[str, Any]],
    target_day: int,
    info_client: Optional[HyperliquidInfoClient],
    offline: bool = False,
) -> Dict[str, Any]:
    """
    Advance `FROZEN_F01_1D` Hyperliquid Dry-Run by EXACTLY ONE closed UTC day in 3 strict phases:
      Phase 1: Pending Signal/Time Exits at Open[idx] (0 funding, Reduce-Only!)
      Phase 2: New Entries at Open[idx] (tracks per-coin `parity_diverged_coins` if ANY signal is suppressed!)
      Phase 3: Intrabar SL (active on entry bar!), exact HL 1h funding, MTM, 2% Daily Stop, 10% DD Kill-Switch!
      Phase 4: Engine replay parity check via `engine.simulate_asset` (runs daily; skips diverged coins until both flat!).
    """
    cm = HL_COST_MODEL
    fee_f = cm.fee_frac()
    risk_pt = float(DEFAULT_RISK_PER_TRADE)
    max_not = float(DEFAULT_MAX_NOTIONAL_FRAC)
    max_conc = int(MAX_CONCURRENT_POS)
    max_hold = int(MAX_HOLD_BARS["1d"]["SHORT_HOLD"])
    sl_mult = float(FROZEN_F01_1D.sl_atr_mult)
    ref_eq = float(state["ref_equity_usd"])
    eq_prev = float(state["equity"])
    env_epoch = str(state.get("env_epoch", "PROD0"))

    open_pos: Dict[str, Dict[str, Any]] = state["open_positions"]
    diverged: Set[str] = set(state.get("parity_diverged_coins", []))
    halted: bool = bool(state["halted"])
    reconcile_halted: bool = bool(state["reconcile_halted"])
    daily_loss_blocked_day: Optional[int] = state.get("daily_loss_blocked_day")

    day_pnl = 0.0
    day_fees_slip = 0.0
    day_funding_real = 0.0
    day_funding_model = 0.0
    funding_sources: List[str] = []
    opened_today: List[Dict[str, Any]] = []
    closed_today: List[Dict[str, Any]] = []
    trade_notionals: Dict[str, Tuple[Literal["BUY", "SELL"], float]] = {}
    engine_mismatches = 0
    engine_checked_count = 0

    sym_ctx: Dict[str, Tuple[AssetBars, int, np.ndarray, np.ndarray]] = {}
    for coin in sorted(bars_by_coin.keys()):
        bars = bars_by_coin[coin]
        pos_arr = np.nonzero(bars.day_id == int(target_day))[0]
        if len(pos_arr) == 0:
            continue
        idx = int(pos_arr[-1])
        if idx < 35:
            continue
        fc = FeatureCache(bars)
        e_sig, x_sig, _ = build_filtered_signals(
            fc, FROZEN_F01_1D.family, FROZEN_F01_1D.p1, FROZEN_F01_1D.p2, FROZEN_F01_1D.filters
        )
        sym_ctx[coin] = (bars, idx, e_sig, x_sig)

    exited_at_open = set()

    # PHASE 1: Pending Signal/Time Exits at Open[idx] (0 funding, Reduce-Only — runs even when halted!)
    for coin, (bars, idx, _, _) in sym_ctx.items():
        if coin not in open_pos:
            continue
        pos = open_pos[coin]
        if int(pos["pending_exit"]) == 0:
            continue
        oi = float(bars.o[idx])
        dp = float(bars.daily_atr20[idx - 1])
        dp_pct = (dp / oi) if (np.isfinite(dp) and dp > 0.0 and oi > 0.0) else 0.01
        slip_open = cm.exit_slip_frac(dp_pct, is_stop=False)
        d = int(pos["direction"])
        w = float(pos["notional_weight"])
        epx = float(pos["entry_price"])
        prev_mark = float(pos["prev_mark"])
        xpx = oi * (1.0 - slip_open) if d == 1 else oi * (1.0 + slip_open)
        reason_code = int(pos["pending_exit"])
        reason_str = "SIGNAL_EXIT" if reason_code == EXIT_SIGNAL else "TIME_STOP"
        exit_cloid = make_deterministic_cloid(STRATEGY_ID, target_day, coin, reason_str, d, env_epoch=env_epoch)

        step_ret = d * (xpx - prev_mark) / epx
        day_pnl += w * (step_ret - fee_f)
        day_fees_slip += w * (fee_f + slip_open)
        gross_ret = d * (xpx - epx) / epx
        net_ret = gross_ret - 2.0 * fee_f - float(pos["cum_carry"])
        net_r = net_ret / float(pos["init_risk_frac"])
        trade_notionals[coin] = ("SELL" if d == 1 else "BUY", w * ref_eq * eq_prev)
        closed_today.append({
            "entry_day": pos["entry_day"], "exit_day": int(target_day),
            "coin": coin, "direction": d, "reduce_only": True,
            "cloid": exit_cloid,
            "entry_price": round(epx, 6), "exit_price": round(xpx, 6),
            "net_ret": round(net_ret, 6), "net_r": round(net_r, 4),
            "hold_bars": int(pos["hold_bars"]) + 1,
            "exit_reason": reason_str,
            "carry_cost": round(float(pos["cum_carry"]), 6),
        })
        del open_pos[coin]
        exited_at_open.add(coin)

    # PHASE 2: New Entries at Open[idx] (P0-1: track ANY coin whose valid signal is suppressed!)
    can_enter = (not halted) and (not reconcile_halted) and (daily_loss_blocked_day != int(target_day))
    for coin, (bars, idx, e_sig, _) in sym_ctx.items():
        sig = int(e_sig[idx - 1])
        if sig == 0 or coin in open_pos or coin in exited_at_open:
            continue
        oi = float(bars.o[idx])
        dp = float(bars.daily_atr20[idx - 1])
        if (not np.isfinite(dp)) or dp <= 0.0 or oi <= 0.0:
            continue
        dp_pct = dp / oi
        sl_dist = sl_mult * dp
        sl_frac = sl_dist / oi
        if sl_frac < DEFAULT_MIN_SL_COST_MULT * cm.roundtrip_min_frac(dp_pct) or sl_frac <= 1e-6:
            continue
        slip_e = cm.entry_slip_frac(dp_pct)
        epx = oi * (1.0 + slip_e) if sig == 1 else oi * (1.0 - slip_e)
        isl = epx - sl_dist if sig == 1 else epx + sl_dist
        if sig == 1 and isl <= 0.0:
            continue

        # Valid engine signal exists — check adapter guards/caps!
        if (not can_enter) or (len(open_pos) >= max_conc):
            diverged.add(coin)
            continue

        rf = abs(epx - isl) / epx
        w_f01 = min(risk_pt / rf, max_not)
        cur_gross = sum(float(p["notional_weight"]) for p in open_pos.values())
        avail_gross = max(0.0, MAX_GROSS_EXPOSURE - cur_gross)
        w_eff = min(w_f01, avail_gross)
        if w_eff <= 1e-8:
            diverged.add(coin)
            continue

        if coin not in meta_by_coin:
            if not offline:
                raise RuntimeError(f"Missing live Hyperliquid metadata for {coin}; refusing fallback sz_decimals!")
            sz_dec_meta = 5
        else:
            sz_dec_meta = int(meta_by_coin[coin]["sz_decimals"])

        notional_usd = w_eff * ref_eq * eq_prev
        hl_sz = round_hl_size(notional_usd / epx, sz_dec_meta)
        hl_sl = round_hl_price(isl, sz_dec_meta, mode="ceil" if sig == 1 else "floor")
        hl_px = round_hl_price(epx, sz_dec_meta, mode="nearest")
        if not check_min_notional(hl_sz, hl_px, reduce_only=False):
            diverged.add(coin)
            continue

        entry_cloid = make_deterministic_cloid(STRATEGY_ID, target_day, coin, "ENTRY", sig, env_epoch=env_epoch)
        sl_cloid = make_deterministic_cloid(STRATEGY_ID, target_day, coin, "PROTECTIVE_SL", sig, env_epoch=env_epoch)
        open_pos[coin] = {
            "coin": coin, "direction": sig,
            "entry_day": int(target_day), "entry_ts": int(bars.t_open[idx]),
            "entry_price": epx, "init_sl": isl, "init_risk_frac": rf,
            "notional_weight": w_eff, "hold_bars": 0, "pending_exit": 0,
            "prev_mark": epx, "cum_carry": 0.0,
            "hl_size": float(hl_sz), "hl_sl_price": float(hl_sl),
            "entry_cloid": entry_cloid, "sl_cloid": sl_cloid,
            "isolated_margin": True,
        }
        day_pnl -= w_eff * fee_f
        day_fees_slip += w_eff * (fee_f + slip_e)
        trade_notionals[coin] = ("BUY" if sig == 1 else "SELL", notional_usd)
        opened_today.append({
            "day": int(target_day), "coin": coin, "direction": sig,
            "entry_price": round(epx, 6), "init_sl": round(isl, 6),
            "hl_size": hl_float_to_wire(hl_sz), "hl_sl_price": hl_float_to_wire(hl_sl),
            "notional_weight": round(w_eff, 6), "entry_cloid": entry_cloid, "sl_cloid": sl_cloid,
        })

    # PHASE 3: Intrabar SL (active on entry bar!), Exact HL 1h Funding, MTM & Next Pending Exits
    for coin, (bars, idx, _, x_sig) in sym_ctx.items():
        if coin not in open_pos:
            continue
        pos = open_pos[coin]
        oi, hi, li, ci = float(bars.o[idx]), float(bars.h[idx]), float(bars.l[idx]), float(bars.c[idx])
        datr = float(bars.daily_atr20[idx])
        datr_pct = (datr / ci) if (np.isfinite(datr) and datr > 0.0 and ci > 0.0) else 0.01
        slip_stop = cm.exit_slip_frac(datr_pct, is_stop=True)

        d = int(pos["direction"])
        w = float(pos["notional_weight"])
        epx = float(pos["entry_price"])
        prev_mark = float(pos["prev_mark"])
        sl_px = float(pos["init_sl"])
        hit_sl = (li <= sl_px) if d == 1 else (hi >= sl_px)

        model_carry_1d = cm.carry_cost_frac(d, 86400.0)
        real_carry_1d = model_carry_1d
        f_src = "model_offline"
        if (not offline) and (info_client is not None):
            try:
                f_sum, _, f_src = info_client.fetch_hourly_funding_24h(coin, int(bars.t_open[idx]))
                if f_sum is not None:
                    real_carry_1d = float(d) * f_sum
            except Exception:
                f_src = "model_fallback"
        funding_sources.append(f_src)
        day_funding_model += w * model_carry_1d
        day_funding_real += w * real_carry_1d
        pos["cum_carry"] = float(pos["cum_carry"]) + real_carry_1d

        if hit_sl:
            raw_fill = min(oi, sl_px) if d == 1 else max(oi, sl_px)
            xpx = raw_fill * (1.0 - slip_stop) if d == 1 else raw_fill * (1.0 + slip_stop)
            day_fees_slip += w * (fee_f + slip_stop)
            step_ret = d * (xpx - prev_mark) / epx
            day_pnl += w * (step_ret - fee_f - real_carry_1d)
            gross_ret = d * (xpx - epx) / epx
            net_ret = gross_ret - 2.0 * fee_f - float(pos["cum_carry"])
            net_r = net_ret / float(pos["init_risk_frac"])
            sl_cloid = pos.get("sl_cloid") or make_deterministic_cloid(STRATEGY_ID, pos["entry_day"], coin, "PROTECTIVE_SL", d, env_epoch=env_epoch)
            closed_today.append({
                "entry_day": pos["entry_day"], "exit_day": int(target_day),
                "coin": coin, "direction": d, "reduce_only": True,
                "cloid": sl_cloid,
                "entry_price": round(epx, 6), "exit_price": round(xpx, 6),
                "net_ret": round(net_ret, 6), "net_r": round(net_r, 4),
                "hold_bars": int(pos["hold_bars"]) + 1,
                "exit_reason": "STOP_LOSS",
                "carry_cost": round(float(pos["cum_carry"]), 6),
            })
            del open_pos[coin]
        else:
            step_ret = d * (ci - prev_mark) / epx
            day_pnl += w * (step_ret - real_carry_1d)
            pos["prev_mark"] = ci
            pos["hold_bars"] = int(pos["hold_bars"]) + 1
            xs = int(x_sig[idx])
            if xs == 2 or (d == 1 and xs == 1) or (d == -1 and xs == -1):
                pos["pending_exit"] = EXIT_SIGNAL
            elif int(pos["hold_bars"]) >= max_hold:
                pos["pending_exit"] = EXIT_TIME

    # PHASE 4: Replay Parity Verification via frozen `engine.simulate_asset` (runs daily; skips diverged until both flat!)
    anchor_day = int(state["anchor_day"])
    for coin, (bars, idx, e_sig, x_sig) in sym_ctx.items():
        post_anchor = np.nonzero(bars.day_id > anchor_day)[0]
        if len(post_anchor) == 0:
            continue
        s_i = int(post_anchor[0])
        if s_i > idx:
            continue
        c_last = float(bars.c[idx])
        sl_end = idx + 1
        ext_bars = AssetBars(
            symbol=bars.symbol, asset_class=bars.asset_class, tf=bars.tf,
            t_open=np.append(bars.t_open[:sl_end], bars.t_open[idx] + 86400),
            t_close=np.append(bars.t_close[:sl_end], bars.t_close[idx] + 86400),
            o=np.append(bars.o[:sl_end], c_last),
            h=np.append(bars.h[:sl_end], c_last),
            l=np.append(bars.l[:sl_end], c_last),
            c=np.append(bars.c[:sl_end], c_last),
            v=np.append(bars.v[:sl_end], 0.0),
            n_min=np.append(bars.n_min[:sl_end], np.int32(1440)),
            is_stub=np.append(bars.is_stub[:sl_end], False),
            daily_atr20=np.append(bars.daily_atr20[:sl_end], bars.daily_atr20[idx]),
            day_id=np.append(bars.day_id[:sl_end], np.int32(int(target_day) + 1)),
            minute_of_day=np.append(bars.minute_of_day[:sl_end], np.int32(0)),
        )
        sim_ref = simulate_asset(
            bars=ext_bars,
            entry_sig=np.append(e_sig[:sl_end], np.int8(0)),
            exit_sig=np.append(x_sig[:sl_end], np.int8(0)),
            cost_model=cm,
            sl_atr_mult=sl_mult,
            exit_mode=int(FROZEN_F01_1D.exit_mode),
            exit_param=float(FROZEN_F01_1D.exit_param),
            max_hold=max_hold,
            eval_start_ts=int(ext_bars.t_open[s_i]),
            eval_end_ts=int(ext_bars.t_close[-1]),
            min_sl_cost_mult=DEFAULT_MIN_SL_COST_MULT,
            risk_per_trade=risk_pt,
            max_notional_frac=max_not,
        )
        ref_trade = sim_ref.trades[-1] if (sim_ref.trades and sim_ref.trades[-1].entry_day <= target_day and sim_ref.trades[-1].exit_day > target_day) else None
        ref_open_dir = int(ref_trade.direction) if ref_trade is not None else 0
        live_open_dir = int(open_pos[coin]["direction"]) if coin in open_pos else 0

        if coin in diverged:
            if ref_open_dir == 0 and live_open_dir == 0:
                diverged.discard(coin)
            continue

        engine_checked_count += 1
        if ref_open_dir != live_open_dir:
            engine_mismatches += 1
        elif ref_trade is not None and coin in open_pos:
            lp = open_pos[coin]
            if int(ref_trade.entry_day) != int(lp["entry_day"]):
                engine_mismatches += 1
            elif abs(float(ref_trade.entry_price) - float(lp["entry_price"])) / max(float(ref_trade.entry_price), 1e-12) > 1e-6:
                engine_mismatches += 1
            elif abs(float(ref_trade.init_sl) - float(lp["init_sl"])) / max(float(ref_trade.init_sl), 1e-12) > 1e-6:
                engine_mismatches += 1

    if engine_checked_count == len(sym_ctx) and len(sym_ctx) > 0 and len(diverged) == 0:
        parity_status = "CHECKED_ENGINE_REPLAY"
    elif engine_checked_count > 0:
        parity_status = "PARTIAL_DIVERGED"
    else:
        parity_status = "ALL_DIVERGED_UNCHECKED" if len(diverged) > 0 else "NO_BARS_CHECKED"

    triggered_events: List[Dict[str, Any]] = []
    if not math.isfinite(day_pnl):
        state["halted"] = True
        state["halt_reason"] = "NON_FINITE_PNL_KILL_SWITCH"
        state["requires_manual_unlock"] = True
        triggered_events.append({"event": "HALT", "reason": state["halt_reason"], "day": int(target_day)})
        day_pnl = 0.0

    eq_new = eq_prev * (1.0 + day_pnl)
    all_time_peak = max(float(state["all_time_peak_equity"]), eq_new)
    dd_watermark = max(float(state["dd_watermark_equity"]), eq_new)
    cur_dd = (dd_watermark - eq_new) / max(dd_watermark, 1e-12)
    true_dd = (all_time_peak - eq_new) / max(all_time_peak, 1e-12)
    max_dd = max(float(state["max_dd"]), true_dd)

    if day_pnl <= -DAILY_LOSS_STOP_PCT:
        next_day = _next_day_id(target_day)
        state["daily_loss_blocked_day"] = next_day
        triggered_events.append({
            "event": "DAILY_LOSS_STOP_2PCT",
            "day": int(target_day),
            "day_pnl_pct": round(day_pnl * 100.0, 4),
            "blocked_entry_day": next_day,
            "protective_stops_preserved": True,
        })

    if (not state["halted"]) and cur_dd >= KILL_SWITCH_DD_PCT:
        state["halted"] = True
        state["halt_reason"] = f"DD_KILL_SWITCH_10PCT({cur_dd * 100.0:.2f}%)"
        state["requires_manual_unlock"] = True
        triggered_events.append({
            "event": "DD_KILL_SWITCH_10PCT",
            "day": int(target_day),
            "current_dd_pct": round(cur_dd * 100.0, 4),
            "protective_stops_preserved": True,
        })

    if engine_mismatches > 0:
        state["reconcile_halted"] = True
        state["reconcile_halt_reason"] = f"ENGINE_PARITY_MISMATCH(count={engine_mismatches})"
        state["unexplained_position_deviations"] = int(state["unexplained_position_deviations"]) + engine_mismatches
        state["consecutive_clean_reconcile_days"] = 0
        triggered_events.append({
            "event": "RECONCILE_HALT",
            "day": int(target_day),
            "reason": state["reconcile_halt_reason"],
        })

    gross_exp = sum(float(p["notional_weight"]) for p in open_pos.values())
    state["equity"] = eq_new
    state["all_time_peak_equity"] = all_time_peak
    state["dd_watermark_equity"] = dd_watermark
    state["current_dd"] = cur_dd
    state["max_dd"] = max_dd
    state["gross_exposure"] = gross_exp
    state["last_processed_day"] = int(target_day)
    state["days_tracked"] = int(state["days_tracked"]) + 1
    state["total_trades_closed"] = int(state["total_trades_closed"]) + len(closed_today)
    state["cum_fees_slippage"] = float(state["cum_fees_slippage"]) + day_fees_slip
    state["cum_funding_real"] = float(state["cum_funding_real"]) + day_funding_real
    state["cum_funding_model"] = float(state["cum_funding_model"]) + day_funding_model
    state["parity_diverged_coins"] = sorted(diverged)

    return {
        "day": int(target_day),
        "day_net_ret": round(day_pnl, 6),
        "equity": round(eq_new, 6),
        "current_dd": round(cur_dd, 6),
        "gross_exposure": round(gross_exp, 6),
        "open_count": len(open_pos),
        "opened_today": len(opened_today),
        "closed_today": len(closed_today),
        "fees_slippage": round(day_fees_slip, 6),
        "funding_real": round(day_funding_real, 6),
        "funding_model": round(day_funding_model, 6),
        "funding_sources": sorted(set(funding_sources)),
        "engine_parity_status": parity_status,
        "engine_parity_checked_count": engine_checked_count,
        "engine_parity_diverged_coins": sorted(diverged),
        "engine_mismatches": engine_mismatches,
        "halted": state["halted"],
        "reconcile_halted": state["reconcile_halted"],
        "opened_trades": opened_today,
        "closed_trades": closed_today,
        "trade_notionals": trade_notionals,
        "triggered_events": triggered_events,
    }


def _derive_parity_stats(parity_log_p: Path) -> Dict[str, int]:
    """Derive parity counters directly from `signal_parity_log.jsonl` (crash-consistent!)."""
    seen_total = 0
    mismatches = 0
    unexplained = 0
    for rec in _iter_jsonl_safe(parity_log_p):
        st = rec.get("status", "")
        if st == "BINANCE_CACHE_MISSING_OR_STALE":
            continue
        seen_total += 1
        if st != "MATCH":
            mismatches += 1
        if st == "UNEXPLAINED_SIGNAL_MISMATCH":
            unexplained += 1
    return {
        "signal_parity_total": seen_total,
        "signal_parity_mismatches": mismatches,
        "unexplained_signal_mismatches": unexplained,
    }


def reconcile_with_shadow_paper(
    state: Dict[str, Any],
    parity_rows: List[Dict[str, Any]],
    shadow_state_path: Path = SHADOW_PAPER_STATE_PATH,
) -> Dict[str, Any]:
    """Read-only comparison of HL Dry-Run open positions vs Binance `shadow_paper_runtime/state.json`."""
    if not shadow_state_path.exists():
        return {"status": "SHADOW_STATE_NOT_FOUND", "diffs": []}
    sh = json.loads(shadow_state_path.read_text(encoding="utf-8"))
    sh_sleeve = sh.get("sleeves", {}).get("SLEEVE_A_CRYPTO_MAJORS", {})
    sh_last_day = sh_sleeve.get("last_processed_day")
    hl_last_day = state.get("last_processed_day")
    if sh_last_day != hl_last_day:
        return {
            "status": "DAY_MISALIGNED",
            "shadow_last_day": sh_last_day,
            "hl_last_day": hl_last_day,
            "diffs": [],
        }
    sh_pos = sh_sleeve.get("open_positions", {})
    parity_by_coin = {r["coin"]: r for r in parity_rows}
    hl_pos = state.get("open_positions", {})
    diffs: List[Dict[str, Any]] = []
    for coin in HL_MAJORS:
        sym = COIN_TO_USDT[coin]
        hl_dir = int(hl_pos[coin]["direction"]) if coin in hl_pos else 0
        sh_dir = int(sh_pos[sym]["direction"]) if sym in sh_pos else 0
        if hl_dir != sh_dir:
            p_info = parity_by_coin.get(coin, {})
            diffs.append({
                "coin": coin,
                "hl_direction": hl_dir,
                "binance_shadow_direction": sh_dir,
                "signal_parity_status": p_info.get("status", "UNKNOWN"),
                "signal_parity_reason": p_info.get("reason", ""),
            })
    return {
        "status": "MATCH" if not diffs else "DIFF_LOGGED",
        "shadow_last_day": sh_last_day,
        "hl_last_day": hl_last_day,
        "diffs": diffs,
    }


def init_adapter_state(
    state_dir: Path = DEFAULT_STATE_DIR,
    anchor_day: Optional[int] = None,
    ref_equity_usd: float = DEFAULT_REF_EQUITY_USD,
    overwrite: bool = False,
    confirm: bool = False,
    reason: str = "",
) -> Dict[str, Any]:
    assert_no_mainnet_keys_in_env()
    with _named_lock(state_dir, ".hl_f01_adapter.lock"):
        state_p = state_dir / "state.json"
        if state_p.exists() and not overwrite:
            raise FileExistsError(f"Adapter state already exists at {state_p}. Pass overwrite=True to reset.")
        if overwrite and state_p.exists():
            old_st = json.loads(state_p.read_text(encoding="utf-8"))
            wal = OrderIntentStore(state_dir)
            if old_st.get("halted") or old_st.get("reconcile_halted") or wal.has_active_or_pending():
                if (not confirm) or (not reason.strip()):
                    raise RuntimeError(
                        "Refusing `--overwrite` while a kill-switch halt or active/pending WAL intent exists! "
                        "Pass `--confirm --reason '...'` explicitly."
                    )
            arch_dir = state_dir / f"archive_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
            arch_dir.mkdir(parents=True, exist_ok=True)
            for fname in (
                "state.json", "daily_log.jsonl", "trades_log.jsonl",
                "signal_parity_log.jsonl", "l2_slippage_log.jsonl",
                "reconcile_log.jsonl", "audit_events.jsonl", "order_intents.json",
            ):
                fp = state_dir / fname
                if fp.exists():
                    shutil.move(str(fp), str(arch_dir / fname))
        now_ts = _utc_now_ts()
        today_utc = _day_id_from_ts(now_ts)
        start_day = int(anchor_day) if anchor_day is not None else today_utc
        mode = "REPLAY_BACKDATED" if start_day < today_utc else "PROSPECTIVE_DRY_RUN"
        env_epoch = hashlib.sha256(f"{now_ts}|{start_day}|{mode}".encode()).hexdigest()[:8].upper()
        state: Dict[str, Any] = {
            "schema_version": "hl_f01_adapter_v1.1",
            "strategy_id": STRATEGY_ID,
            "env_epoch": env_epoch,
            "mode": mode,
            "mainnet_endpoint": MAINNET_INFO_URL,
            "mainnet_mode": "READ_ONLY_HARD_LOCKED",
            "testnet_exchange_endpoint": TESTNET_EXCHANGE_URL,
            "mainnet_capital_status": MAINNET_CAPITAL_STATUS,
            "initialized_at_utc": datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "anchor_day": start_day,
            "ref_equity_usd": float(ref_equity_usd),
            "universe": list(HL_MAJORS),
            "equity": 1.0,
            "all_time_peak_equity": 1.0,
            "dd_watermark_equity": 1.0,
            "current_dd": 0.0,
            "max_dd": 0.0,
            "gross_exposure": 0.0,
            "last_processed_day": start_day,
            "days_tracked": 0,
            "total_trades_closed": 0,
            "open_positions": {},
            "parity_diverged_coins": [],
            "pending_parity_days": [],
            "cum_fees_slippage": 0.0,
            "cum_funding_real": 0.0,
            "cum_funding_model": 0.0,
            "daily_loss_blocked_day": None,
            "halted": False,
            "halt_reason": "",
            "requires_manual_unlock": False,
            "reconcile_halted": False,
            "reconcile_halt_reason": "",
            "consecutive_clean_reconcile_days": 0,
            "unexplained_position_deviations": 0,
        }
        _atomic_write_json(state_p, state)
        _append_jsonl_event(state_dir / "audit_events.jsonl", {
            "event": "INIT",
            "ts_utc": state["initialized_at_utc"],
            "env_epoch": env_epoch,
            "mode": mode,
            "anchor_day": start_day,
            "ref_equity_usd": float(ref_equity_usd),
            "overwrite_reason": reason.strip() if reason.strip() else None,
        })
        return state


def sync_dry_run(
    state_dir: Path = DEFAULT_STATE_DIR,
    offline: bool = False,
    now_ts: Optional[int] = None,
    max_days_per_run: int = 10,
    info_client: Optional[HyperliquidInfoClient] = None,
    binance_dir: Path = SHADOW_LIVE_CRYPTO_DIR,
    allow_custom_info_url: bool = False,
) -> Dict[str, Any]:
    """Run Mainnet READ-ONLY dry-run sync (strictly locked to `MAINNET_INFO_URL` unless unit-test override)."""
    assert_no_mainnet_keys_in_env()
    with _named_lock(state_dir, ".hl_f01_adapter.lock"):
        state_p = state_dir / "state.json"
        if not state_p.exists():
            raise FileNotFoundError(f"No HL adapter state at {state_p}. Run `init` first.")
        state = json.loads(state_p.read_text(encoding="utf-8"))
        eff_now = int(now_ts) if now_ts is not None else _utc_now_ts()
        cache_dir = state_dir / "candles_cache"
        client = info_client if info_client is not None else HyperliquidInfoClient(MAINNET_INFO_URL)
        validate_endpoint(client.info_url, "info")
        if (not allow_custom_info_url) and client.info_url != MAINNET_INFO_URL:
            raise SecurityViolationError(
                f"sync-dry-run is strictly locked to MAINNET_INFO_URL ({MAINNET_INFO_URL}), got {client.info_url}"
            )

        meta_by_coin: Dict[str, Dict[str, Any]] = {}
        bars_by_coin: Dict[str, AssetBars] = {}
        if not offline:
            meta_by_coin = client.fetch_meta_and_ctxs()
            for coin in HL_MAJORS:
                df = client.fetch_closed_1d_candles(coin, now_ts=eff_now, lookback_days=220, cache_dir=cache_dir)
                if not df.empty:
                    bars_by_coin[coin] = _df_to_asset_bars(coin, df)
        else:
            for coin in HL_MAJORS:
                p = cache_dir / f"{coin}_1d.parquet"
                if p.exists():
                    df = pd.read_parquet(p)
                    df = df.loc[df["t_close"] <= eff_now].sort_values("t_open", kind="stable").drop_duplicates("t_open", keep="last").reset_index(drop=True)
                    if not df.empty:
                        bars_by_coin[coin] = _df_to_asset_bars(coin, df)

        last_d = int(state["last_processed_day"])
        pending_days: List[int] = []
        if len(bars_by_coin) == len(HL_MAJORS):
            common_days = None
            for b in bars_by_coin.values():
                ds = set(b.day_id.tolist())
                common_days = ds if common_days is None else (common_days & ds)
            common_days = common_days or set()
            max_avail_d = max(common_days) if common_days else last_d
            cur_dt = datetime.strptime(str(last_d), "%Y%m%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
            while True:
                d_cand = cur_dt.year * 10000 + cur_dt.month * 100 + cur_dt.day
                if d_cand > max_avail_d:
                    break
                if d_cand in common_days:
                    pending_days.append(d_cand)
                    cur_dt += timedelta(days=1)
                else:
                    break

        new_days = pending_days[:max_days_per_run]
        daily_log_p = state_dir / "daily_log.jsonl"
        trades_log_p = state_dir / "trades_log.jsonl"
        parity_log_p = state_dir / "signal_parity_log.jsonl"
        l2_log_p = state_dir / "l2_slippage_log.jsonl"
        rec_log_p = state_dir / "reconcile_log.jsonl"
        audit_p = state_dir / "audit_events.jsonl"

        pending_parity_days: Set[int] = set(int(x) for x in state.get("pending_parity_days", []))

        def _record_parity_for_day(day_val: int) -> Tuple[List[Dict[str, Any]], bool, bool]:
            """Returns (rows, all_5_present_and_fresh, any_unexplained)."""
            p_rows = check_binance_hl_signal_parity(bars_by_coin, target_day=day_val, binance_dir=binance_dir)
            has_stale = (len(p_rows) < len(HL_MAJORS)) or any(r["status"] == "BINANCE_CACHE_MISSING_OR_STALE" for r in p_rows)
            any_unexp = any(r["status"] == "UNEXPLAINED_SIGNAL_MISMATCH" for r in p_rows)
            if has_stale:
                # Do NOT permanently dedup stale rows — retry on next sync once Binance cache updates!
                pending_parity_days.add(int(day_val))
            else:
                pending_parity_days.discard(int(day_val))
                for pr in p_rows:
                    _append_jsonl_dedup(parity_log_p, pr, f"PARITY:{pr['coin']}:{day_val}")
            if any_unexp:
                bad_coins = [r["coin"] for r in p_rows if r["status"] == "UNEXPLAINED_SIGNAL_MISMATCH"]
                state["reconcile_halted"] = True
                state["reconcile_halt_reason"] = f"UNEXPLAINED_SIGNAL_MISMATCH({day_val}:{','.join(bad_coins)})"
                state["consecutive_clean_reconcile_days"] = 0
                _append_jsonl_event(audit_p, {
                    "event": "RECONCILE_HALT",
                    "ts_utc": datetime.fromtimestamp(eff_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "day": int(day_val),
                    "reason": state["reconcile_halt_reason"],
                })
            return p_rows, (not has_stale), any_unexp

        # First retry any previously stale Binance parity days
        for retry_d in sorted(list(pending_parity_days)):
            if retry_d not in new_days:
                _record_parity_for_day(retry_d)

        last_trade_notionals: Dict[str, Tuple[Literal["BUY", "SELL"], float]] = {}
        last_parity_rows: List[Dict[str, Any]] = []
        for d in new_days:
            dl = _step_hl_dryrun_one_day(
                state, bars_by_coin, meta_by_coin, target_day=d, info_client=client, offline=offline
            )
            last_trade_notionals.update(dl.get("trade_notionals", {}))
            p_rows, parity_complete, parity_unexp = _record_parity_for_day(d)
            last_parity_rows = p_rows

            # P0-2 + Opus G-1/G-3: Strict clean-day gate (all 5 coins engine-checked, 0 diverged, timely <= 48h after close)
            funding_clean = all(
                src == "hl_hourly_api" for src in dl["funding_sources"]
            )
            is_timely = (eff_now - (_day_open_ts(d) + 86400)) <= (2 * 86400)
            is_clean_day = (
                state["mode"] == "PROSPECTIVE_DRY_RUN"
                and is_timely
                and (not state["halted"])
                and (not state["reconcile_halted"])
                and dl["engine_mismatches"] == 0
                and dl["engine_parity_checked_count"] == len(HL_MAJORS)
                and len(dl["engine_parity_diverged_coins"]) == 0
                and dl["engine_parity_status"] == "CHECKED_ENGINE_REPLAY"
                and parity_complete
                and (not parity_unexp)
                and funding_clean
            )
            if is_clean_day:
                state["consecutive_clean_reconcile_days"] = int(state["consecutive_clean_reconcile_days"]) + 1
            elif state["mode"] == "PROSPECTIVE_DRY_RUN":
                state["consecutive_clean_reconcile_days"] = 0

            state["pending_parity_days"] = sorted(pending_parity_days)
            for ev in dl.get("triggered_events", []):
                _append_jsonl_event(audit_p, {"ts_utc": datetime.fromtimestamp(eff_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **ev})
            _append_jsonl_dedup(
                daily_log_p,
                {
                    **{k: v for k, v in dl.items() if k not in ("opened_trades", "closed_trades", "trade_notionals", "triggered_events")},
                    "clean_gate_day": is_clean_day,
                    "parity_complete": parity_complete,
                    "funding_clean": funding_clean,
                },
                f"DAILY:{d}",
            )
            for ot in dl.get("opened_trades", []):
                _append_jsonl_dedup(trades_log_p, {"event": "OPEN", **ot}, f"OPEN:{d}:{ot['coin']}")
            for ct in dl.get("closed_trades", []):
                _append_jsonl_dedup(trades_log_p, {"event": "CLOSE", **ct}, f"CLOSE:{d}:{ct['coin']}")
            _atomic_write_json(state_p, state)

        # Latest-closed-bar parity snapshot on Day 0 (when no new days elapsed past anchor_day)
        latest_common_day: Optional[int] = None
        if len(bars_by_coin) == len(HL_MAJORS):
            common_all = None
            for b in bars_by_coin.values():
                ds = set(b.day_id.tolist())
                common_all = ds if common_all is None else (common_all & ds)
            if common_all:
                latest_common_day = max(common_all)
        if (not new_days) and (latest_common_day is not None):
            last_parity_rows, _, _ = _record_parity_for_day(latest_common_day)
            state["pending_parity_days"] = sorted(pending_parity_days)
            _atomic_write_json(state_p, state)

        # Live Mainnet l2Book slippage audit (isolated per coin so 1 error doesn't abort sync!)
        l2_rows: List[Dict[str, Any]] = []
        l2_errors: List[str] = []
        audit_day = _day_id_from_ts(eff_now)
        if not offline:
            l2_rows, l2_errors = run_l2_slippage_audit(
                client, bars_by_coin, ref_equity_usd=float(state["ref_equity_usd"]) * float(state["equity"]),
                audit_date_id=audit_day, trade_notionals_by_coin=last_trade_notionals,
            )
            for lr in l2_rows:
                _append_jsonl_dedup(l2_log_p, lr, f"L2:{lr['coin']}:{lr['probe']}:{audit_day}")

        sh_rec = reconcile_with_shadow_paper(state, last_parity_rows)
        _append_jsonl_dedup(rec_log_p, {"kind": "SHADOW_PAPER_COMPARE", "day": audit_day, **sh_rec}, f"SHREC:{audit_day}:{state['last_processed_day']}")

        if (not offline) and (not state["halted"]):
            last_ts = _day_open_ts(int(state["last_processed_day"]))
            stale_days = (eff_now - last_ts - 86400) / 86400.0
            if stale_days > STALE_DATA_MAX_DAYS:
                state["halted"] = True
                state["halt_reason"] = f"DATA_STALE_KILL_SWITCH(last_day={state['last_processed_day']},age={stale_days:.1f}d)"
                state["requires_manual_unlock"] = True
                _append_jsonl_event(audit_p, {"event": "HALT", "reason": state["halt_reason"], "day": audit_day})
                _atomic_write_json(state_p, state)

        majors_meta = {c: meta_by_coin[c] for c in HL_MAJORS if c in meta_by_coin}
        return {
            "synced_at_utc": datetime.fromtimestamp(eff_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endpoint": client.info_url,
            "days_processed_now": len(new_days),
            "backlog_days": max(0, len(pending_days) - len(new_days)),
            "latest_common_closed_day": latest_common_day,
            "majors_meta_resolved": {c: {"asset_id": m["asset_id"], "sz_decimals": m["sz_decimals"], "mark_px": m["mark_px"], "funding": m["funding"]} for c, m in majors_meta.items()},
            "signal_parity_snapshot": last_parity_rows,
            "pending_parity_days": state["pending_parity_days"],
            "l2_slippage_probes": len(l2_rows),
            "l2_errors": l2_errors,
            "shadow_reconcile": sh_rec,
            "status": get_adapter_status(state_dir),
        }


def sync_testnet(
    state_dir: Path = DEFAULT_STATE_DIR,
    execute_live_testnet: bool = False,
    testnet_info_client: Optional[HyperliquidInfoClient] = None,
) -> Dict[str, Any]:
    """
    Validate Testnet metadata, dynamic asset IDs, rounding, deterministic cloids, and optional
    read-only Testnet account reconciliation strictly isolated in `testnet_state.json` (Opus P1-6!).
    Never mutates Mainnet Dry-Run `state.json`!
    """
    assert_no_mainnet_keys_in_env()
    state_p = state_dir / "state.json"
    if not state_p.exists():
        raise FileNotFoundError(f"No HL adapter state at {state_p}. Run `init` first.")
    state = json.loads(state_p.read_text(encoding="utf-8"))
    client = testnet_info_client if testnet_info_client is not None else HyperliquidInfoClient(TESTNET_INFO_URL)
    validate_endpoint(client.info_url, "info")
    if client.info_url != TESTNET_INFO_URL:
        raise SecurityViolationError(f"sync-testnet requires {TESTNET_INFO_URL}")

    tn_meta = client.fetch_meta_and_ctxs()
    day_id = int(state["last_processed_day"])
    ref_eq = float(state["ref_equity_usd"]) * float(state["equity"])
    plan_report: List[Dict[str, Any]] = []
    unlisted: List[str] = []

    for coin in HL_MAJORS:
        if coin not in tn_meta:
            unlisted.append(coin)
            plan_report.append({"coin": coin, "status": "TESTNET_COIN_UNLISTED"})
            continue
        m = tn_meta[coin]
        mark_px = m.get("mark_px") or m.get("mid_px")
        sz_dec = int(m["sz_decimals"])
        sample_notional = max(float(MIN_ORDER_NOTIONAL_USD) * 2.0, 0.05 * ref_eq)
        sample_sz = round_hl_size(sample_notional / mark_px, sz_dec) if mark_px else Decimal("0")
        sample_px = round_hl_price(mark_px, sz_dec) if mark_px else Decimal("0")
        sample_cloid = make_deterministic_cloid(STRATEGY_ID, day_id, coin, "ENTRY", 1, env_epoch="TESTNET0")
        plan_report.append({
            "coin": coin,
            "status": "READY_ON_TESTNET",
            "testnet_asset_id": m["asset_id"],
            "sz_decimals": sz_dec,
            "max_leverage": m["max_leverage"],
            "mark_px": mark_px,
            "sample_rounded_sz": hl_float_to_wire(sample_sz),
            "sample_rounded_px": hl_float_to_wire(sample_px),
            "min_notional_ok": check_min_notional(sample_sz, sample_px, reduce_only=False),
            "sample_cloid": sample_cloid,
        })

    if not execute_live_testnet:
        return {
            "mode": "TESTNET_DRY_RUN_ORDERS",
            "testnet_info_url": TESTNET_INFO_URL,
            "testnet_exchange_url": TESTNET_EXCHANGE_URL,
            "unlisted_on_testnet": unlisted,
            "plan": plan_report,
            "note": "No orders dispatched (--dry-run-orders). Testnet auto-order orchestration requires a separate Opus sign-off after Testnet key/library setup.",
        }

    agent_key = os.environ.get(TESTNET_AGENT_KEY_ENV, "").strip()
    acct_addr = os.environ.get(TESTNET_ACCOUNT_ADDR_ENV, "").strip()
    if not agent_key or not acct_addr:
        return {
            "mode": "TESTNET_NOT_CONFIGURED",
            "error": f"Missing {TESTNET_AGENT_KEY_ENV} and/or {TESTNET_ACCOUNT_ADDR_ENV} in environment.",
            "unlisted_on_testnet": unlisted,
            "plan": plan_report,
            "note": "Create a dedicated Testnet Agent-Wallet on https://app.hyperliquid-testnet.xyz (never hyperliquid.app, never Mainnet!).",
        }

    # Strictly isolated `testnet_state.json` under its own `.hl_testnet.lock` (never touches Mainnet Dry-Run state!)
    with _named_lock(state_dir, ".hl_testnet.lock"):
        tn_state_p = state_dir / "testnet_state.json"
        tn_state = json.loads(tn_state_p.read_text(encoding="utf-8")) if tn_state_p.exists() else {
            "schema_version": "hl_testnet_state_v1.0",
            "open_positions": {},
            "reconcile_halted": False,
            "reconcile_halt_reason": "",
            "unexplained_position_deviations": 0,
        }
        signer = EIP712TestnetSigner(agent_key)
        executor = HyperliquidTestnetExecutor(
            info_client=client,
            intent_store=OrderIntentStore(state_dir),
            exchange_url=TESTNET_EXCHANGE_URL,
            signer=signer,
            account_address=acct_addr,
        )
        rec = executor.reconcile_testnet_positions(tn_state.get("open_positions", {}), acct_addr, tn_meta)
        if not rec["ok"]:
            tn_state["reconcile_halted"] = True
            tn_state["reconcile_halt_reason"] = f"TESTNET_RECONCILE_MISMATCH({len(rec['deviations'])})"
            tn_state["unexplained_position_deviations"] = int(tn_state["unexplained_position_deviations"]) + len(rec["deviations"])
            _append_jsonl_event(state_dir / "testnet_reconcile_log.jsonl", {"kind": "TESTNET_RECONCILE", **rec})
        tn_state["last_checked_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _atomic_write_json(tn_state_p, tn_state)
        return {
            "mode": "TESTNET_RECONCILE_ONLY_NO_AUTO_ORDERS",
            "testnet_exchange_url": TESTNET_EXCHANGE_URL,
            "reconcile": rec,
            "testnet_state": tn_state,
            "unlisted_on_testnet": unlisted,
            "plan": plan_report,
            "note": "Read-only reconciliation against isolated testnet_state.json only; automated Testnet order orchestration is gated on a separate Opus audit.",
        }


def _compute_l2_summary(state_dir: Path) -> Dict[str, Any]:
    p = state_dir / "l2_slippage_log.jsonl"
    if not p.exists():
        return {"n_probes": 0, "n_audit_days": 0, "book_exhausted_count": 0, "max_l2_slippage_bps": None, "avg_l2_slippage_bps": None, "avg_model_slippage_bps": None, "avg_diff_bps": None}
    l2_vals: List[float] = []
    mod_vals: List[float] = []
    diff_vals: List[float] = []
    audit_days = set()
    exhausted = 0
    for rec in _iter_jsonl_safe(p):
        if "l2_slippage_bps" in rec and "model_slippage_bps" in rec:
            l2_vals.append(float(rec["l2_slippage_bps"]))
            mod_vals.append(float(rec["model_slippage_bps"]))
            diff_vals.append(float(rec["l2_slippage_bps"]) - float(rec["model_slippage_bps"]))
            if rec.get("book_exhausted"):
                exhausted += 1
            if "audit_day" in rec:
                audit_days.add(int(rec["audit_day"]))
    if not l2_vals:
        return {"n_probes": 0, "n_audit_days": 0, "book_exhausted_count": 0, "max_l2_slippage_bps": None, "avg_l2_slippage_bps": None, "avg_model_slippage_bps": None, "avg_diff_bps": None}
    return {
        "n_probes": len(l2_vals),
        "n_audit_days": len(audit_days),
        "book_exhausted_count": exhausted,
        "max_l2_slippage_bps": round(float(np.max(l2_vals)), 4),
        "avg_l2_slippage_bps": round(float(np.mean(l2_vals)), 4),
        "avg_model_slippage_bps": round(float(np.mean(mod_vals)), 4),
        "avg_diff_bps": round(float(np.mean(diff_vals)), 4),
    }


def get_adapter_status(state_dir: Path = DEFAULT_STATE_DIR) -> Dict[str, Any]:
    assert_no_mainnet_keys_in_env()
    state_p = state_dir / "state.json"
    if not state_p.exists():
        return {"status": "NOT_INITIALIZED", "state_dir": str(state_dir)}
    state = json.loads(state_p.read_text(encoding="utf-8"))
    l2_sum = _compute_l2_summary(state_dir)
    p_stats = _derive_parity_stats(state_dir / "signal_parity_log.jsonl")
    consec = int(state["consecutive_clean_reconcile_days"])
    unexp_pos = int(state["unexplained_position_deviations"])
    unexp_sig = int(p_stats["unexplained_signal_mismatches"])
    halted = bool(state["halted"])
    rec_halted = bool(state["reconcile_halted"])
    gate_passed = (
        state["mode"] == "PROSPECTIVE_DRY_RUN"
        and (not halted)
        and (not rec_halted)
        and consec >= GATE_TARGET_CLEAN_DAYS
        and unexp_pos == 0
        and unexp_sig == 0
        and len(state.get("pending_parity_days", [])) == 0
        and l2_sum["n_audit_days"] >= GATE_TARGET_CLEAN_DAYS
        and l2_sum["book_exhausted_count"] == 0
    )
    return {
        "schema_version": state["schema_version"],
        "strategy_id": state["strategy_id"],
        "mode": state["mode"],
        "mainnet_mode": state["mainnet_mode"],
        "anchor_day": state["anchor_day"],
        "days_tracked": state["days_tracked"],
        "last_processed_day": state["last_processed_day"],
        "ref_equity_usd": state["ref_equity_usd"],
        "equity": round(float(state["equity"]), 6),
        "cum_return_pct": round((float(state["equity"]) - 1.0) * 100.0, 3),
        "current_dd_pct": round(float(state["current_dd"]) * 100.0, 3),
        "max_dd_pct": round(float(state["max_dd"]) * 100.0, 3),
        "gross_exposure": round(float(state["gross_exposure"]), 4),
        "open_positions": len(state.get("open_positions", {})),
        "total_trades_closed": int(state["total_trades_closed"]),
        "parity_diverged_coins": state.get("parity_diverged_coins", []),
        "pending_parity_days": state.get("pending_parity_days", []),
        "risk_limits": {
            "isolated_margin_only": True,
            "max_gross_exposure": MAX_GROSS_EXPOSURE,
            "daily_loss_stop_pct": DAILY_LOSS_STOP_PCT * 100.0,
            "kill_switch_dd_pct": KILL_SWITCH_DD_PCT * 100.0,
            "reduce_only_exits": True,
        },
        "halted": halted,
        "halt_reason": state["halt_reason"],
        "requires_manual_unlock": bool(state.get("requires_manual_unlock", False)),
        "reconcile_halted": rec_halted,
        "reconcile_halt_reason": state["reconcile_halt_reason"],
        "daily_loss_blocked_day": state.get("daily_loss_blocked_day"),
        "gate_30d": {
            "target_days": GATE_TARGET_CLEAN_DAYS,
            "consecutive_clean_reconcile_days": consec,
            "unexplained_position_deviations": unexp_pos,
            "signal_parity_total": p_stats["signal_parity_total"],
            "signal_parity_mismatches": p_stats["signal_parity_mismatches"],
            "unexplained_signal_mismatches": unexp_sig,
            "avg_l2_slippage_bps": l2_sum["avg_l2_slippage_bps"],
            "max_l2_slippage_bps": l2_sum["max_l2_slippage_bps"],
            "avg_model_slippage_bps": l2_sum["avg_model_slippage_bps"],
            "l2_vs_model_diff_bps": l2_sum["avg_diff_bps"],
            "l2_probes_recorded": l2_sum["n_probes"],
            "l2_audit_days": l2_sum["n_audit_days"],
            "book_exhausted_count": l2_sum["book_exhausted_count"],
            "gate_30d_passed": gate_passed,
            "mainnet_capital_status": MAINNET_CAPITAL_STATUS,
        },
    }


def unlock_kill_switch(
    state_dir: Path = DEFAULT_STATE_DIR,
    confirm: bool = False,
    reason: str = "",
) -> Dict[str, Any]:
    """Explicit manual unlock for 10% DD Kill-Switch or Reconciliation Halt (logs immutable audit entry)."""
    assert_no_mainnet_keys_in_env()
    if not confirm:
        raise RuntimeError("Manual unlock requires `--confirm`.")
    if not reason.strip():
        raise RuntimeError("Manual unlock requires a non-empty `--reason`.")
    with _named_lock(state_dir, ".hl_f01_adapter.lock"):
        state_p = state_dir / "state.json"
        if not state_p.exists():
            raise FileNotFoundError(f"No HL adapter state at {state_p}.")
        state = json.loads(state_p.read_text(encoding="utf-8"))
        prev = {
            "halted": state["halted"],
            "halt_reason": state["halt_reason"],
            "reconcile_halted": state["reconcile_halted"],
            "reconcile_halt_reason": state["reconcile_halt_reason"],
            "prev_dd_watermark_equity": state["dd_watermark_equity"],
        }
        state["halted"] = False
        state["halt_reason"] = ""
        state["requires_manual_unlock"] = False
        state["reconcile_halted"] = False
        state["reconcile_halt_reason"] = ""
        state["dd_watermark_equity"] = float(state["equity"])
        state["current_dd"] = 0.0
        _atomic_write_json(state_p, state)
        _append_jsonl_event(state_dir / "audit_events.jsonl", {
            "event": "MANUAL_UNLOCK",
            "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "reason": reason.strip(),
            "previous_state": prev,
            "new_watermark_equity": state["dd_watermark_equity"],
            "all_time_peak_equity_preserved": state["all_time_peak_equity"],
        })
        return get_adapter_status(state_dir)


# ---------------------------------------------------------------------------
# 8. CLI Entry Point
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    assert_no_mainnet_keys_in_env()
    parser = argparse.ArgumentParser(
        description="Hyperliquid FROZEN_F01_1D Adapter (Mainnet Read-Only Dry-Run + Testnet-Only Execution)"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize isolated HL dry-run state")
    p_init.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_init.add_argument("--anchor-day", type=int, default=None)
    p_init.add_argument("--ref-equity-usd", type=float, default=DEFAULT_REF_EQUITY_USD)
    p_init.add_argument("--overwrite", action="store_true")
    p_init.add_argument("--confirm", action="store_true", help="Required for --overwrite when halted or WAL active")
    p_init.add_argument("--reason", type=str, default="", help="Audit reason for --overwrite when halted or WAL active")

    p_dry = sub.add_parser("sync-dry-run", help="Sync Mainnet READ-ONLY dry-run (candles, funding, l2Book, parity)")
    p_dry.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_dry.add_argument("--offline", action="store_true")
    p_dry.add_argument("--max-days", type=int, default=10)

    p_tn = sub.add_parser("sync-testnet", help="Validate/connect Testnet-ONLY execution (isolated testnet_state.json)")
    p_tn.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    grp = p_tn.add_mutually_exclusive_group()
    grp.add_argument("--dry-run-orders", action="store_true", help="Read-only Testnet metadata/rounding/cloid plan (default)")
    grp.add_argument("--execute-live-testnet", action="store_true", help="Read-only Testnet account reconcile (no auto-orders)")

    p_rec = sub.add_parser("reconcile", help="Compare HL Dry-Run state vs Shadow-Paper (and optional Testnet)")
    p_rec.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_rec.add_argument("--check-testnet", action="store_true")

    p_st = sub.add_parser("status", help="Show risk limits, halt status, and 30-day Gate tracker")
    p_st.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)

    p_unl = sub.add_parser("unlock-kill-switch", help="Manually unlock halted kill-switch with audit reason")
    p_unl.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_unl.add_argument("--confirm", action="store_true")
    p_unl.add_argument("--reason", type=str, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "init":
        st = init_adapter_state(
            state_dir=args.state_dir,
            anchor_day=args.anchor_day,
            ref_equity_usd=args.ref_equity_usd,
            overwrite=args.overwrite,
            confirm=args.confirm,
            reason=args.reason,
        )
        print(json.dumps({
            "initialized": True,
            "mode": st["mode"],
            "env_epoch": st["env_epoch"],
            "mainnet_mode": st["mainnet_mode"],
            "anchor_day": st["anchor_day"],
            "ref_equity_usd": st["ref_equity_usd"],
            "mainnet_capital_status": st["mainnet_capital_status"],
        }, indent=2))
        return 0
    if args.cmd == "sync-dry-run":
        res = sync_dry_run(state_dir=args.state_dir, offline=args.offline, max_days_per_run=args.max_days)
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "sync-testnet":
        res = sync_testnet(state_dir=args.state_dir, execute_live_testnet=args.execute_live_testnet)
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "reconcile":
        state = json.loads((args.state_dir / "state.json").read_text(encoding="utf-8"))
        out: Dict[str, Any] = {"shadow_paper_reconcile": reconcile_with_shadow_paper(state, [])}
        if args.check_testnet:
            out["testnet_reconcile"] = sync_testnet(state_dir=args.state_dir, execute_live_testnet=True)
        print(json.dumps(out, indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(get_adapter_status(args.state_dir), indent=2))
        return 0
    if args.cmd == "unlock-kill-switch":
        print(json.dumps(unlock_kill_switch(args.state_dir, confirm=args.confirm, reason=args.reason), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
