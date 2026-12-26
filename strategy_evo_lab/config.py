"""
config.py
=========
Frozen v2.0 configuration for Strategy Evolution Lab:
- Diversified Asset Pools (US-30 sector-weighted, Reserve, Survivorship Controls, Crypto-5, Macro ETFs)
- TF-independent Cost, Slippage, Stop-Surcharge, and Carry Models (Base, 1.5x, 2x Stress, 20bp Benchmark)
- Temporal Firewall & Nested Walk-Forward Fold Specifications
- Pre-registered Budgets, Anti-Starvation Floors, and Champion Gates
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

LAB_DIR = Path(__file__).resolve().parent
REPO_DIR = LAB_DIR.parent
KB_DIR = REPO_DIR / "knowledge_base"
PARQUET_LAKE_DIR = KB_DIR / "parquet_lake"
AUDIT_CACHE_DIR = KB_DIR / "audit_cache"
SP500_1D_DIR = AUDIT_CACHE_DIR / "sp500_1d"
SIP_DATA_DIR = LAB_DIR / "data" / "sip_parquet"
RESULTS_DIR = LAB_DIR / "results"


def utc_ts(date_str: str, end_of_day: bool = False) -> int:
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59)
    return int(dt.timestamp())


# ---------------------------------------------------------------------------
# 1. Asset Pools & Sector Weights (Equal Sector Weighting for US-30)
# ---------------------------------------------------------------------------

US_SECTORS: Dict[str, List[str]] = {
    "TECH": ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "AMD", "NFLX", "ORCL", "CRM"],
    "FINANCIALS": ["JPM", "GS", "V", "MA"],
    "HEALTHCARE": ["LLY", "UNH", "JNJ", "PFE"],
    "ENERGY_MAT_UTIL": ["XOM", "CVX", "LIN", "NEE"],
    "INDUSTRIALS": ["CAT", "GE", "HON"],
    "CONSUMER": ["COST", "HD", "KO"],
}

US_30_SYMBOLS: List[str] = [s for syms in US_SECTORS.values() for s in syms]
US_TECH_SET = set(US_SECTORS["TECH"])
US_NON_TECH_SET = set(US_30_SYMBOLS) - US_TECH_SET

# Never used in evolution; Grade-B cross-asset generalization check
US_RESERVE_SYMBOLS: List[str] = ["BAC", "WMT", "PG", "DIS", "PEP", "CRWD", "PLTR"]

# Fallen large caps to counter survivorship bias when downloaded via SIP/Daily
US_SURVIVORSHIP_CONTROLS: List[str] = ["INTC", "PYPL", "BA"]

CRYPTO_5_SYMBOLS: List[str] = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
MACRO_ETF_SYMBOLS: List[str] = ["SPY", "QQQ", "GLD", "TLT"]


def get_symbol_sector(symbol: str) -> str:
    if symbol in CRYPTO_5_SYMBOLS:
        return "CRYPTO"
    if symbol in MACRO_ETF_SYMBOLS:
        return "MACRO_ETF"
    for sec, syms in US_SECTORS.items():
        if symbol in syms:
            return sec
    return "OTHER"


def get_equal_sector_weights(symbols: List[str]) -> Dict[str, float]:
    """
    Assign weights so every represented sector carries equal weight,
    and within each sector assets carry equal weight. Sum of weights = 1.0.
    """
    by_sec: Dict[str, List[str]] = {}
    for sym in symbols:
        sec = get_symbol_sector(sym)
        by_sec.setdefault(sec, []).append(sym)
    n_sec = len(by_sec)
    if n_sec == 0:
        return {}
    weights: Dict[str, float] = {}
    for sec, syms in by_sec.items():
        w = 1.0 / (n_sec * len(syms))
        for sym in syms:
            weights[sym] = w
    return weights


# ---------------------------------------------------------------------------
# 2. Cost, Slippage & Carry Models (TF-independent via Daily ATR)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CostModel:
    name: str
    fee_bps_per_side: float              # Commission / exchange taker fee per side
    base_slip_bps_per_side: float        # Fixed base slippage per side
    atr_slip_coeff: float                # Additional slip = coeff * (Daily_ATR20 / Close)
    stop_extra_bps: float                # Extra slippage penalty on Stop-Loss fills
    long_carry_bps_per_8h: float = 0.0   # Crypto Perp: Long pays funding (positive = cost to long)
    short_carry_bps_per_8h: float = 0.0  # Crypto Perp: Short carry cost (positive = cost to short)
    short_borrow_pa: float = 0.0         # US Equities: annual borrow fee on shorts (e.g. 0.01 = 1% p.a.)
    cost_scale: float = 1.0              # Multiplier (1.0=base, 1.5=evolution fitness, 2.0=stress gate)

    def entry_slip_frac(self, daily_atr_pct: float) -> float:
        base = (self.base_slip_bps_per_side * 1e-4) + self.atr_slip_coeff * max(0.0, daily_atr_pct)
        return base * self.cost_scale

    def exit_slip_frac(self, daily_atr_pct: float, is_stop: bool) -> float:
        extra = (self.stop_extra_bps * 1e-4) if is_stop else 0.0
        base = (self.base_slip_bps_per_side * 1e-4) + self.atr_slip_coeff * max(0.0, daily_atr_pct) + extra
        return base * self.cost_scale

    def fee_frac(self) -> float:
        return (self.fee_bps_per_side * 1e-4) * self.cost_scale

    def roundtrip_min_frac(self, daily_atr_pct: float) -> float:
        """Minimum roundtrip friction (2x fee + 2x base+atr slip)."""
        return 2.0 * (self.fee_frac() + self.entry_slip_frac(daily_atr_pct))

    def carry_cost_frac(self, direction: int, hold_seconds: float, stress_carry: bool = False) -> float:
        """
        Positive return value = cost paid by the position as fraction of notional.
        For US Equities total-return prices, dividends are already embedded in prices;
        only short borrow fee is charged explicitly.
        """
        if hold_seconds <= 0.0:
            return 0.0
        days = hold_seconds / 86400.0
        if self.short_borrow_pa > 0.0:
            if direction == -1:
                mult = 3.0 if stress_carry else (1.5 if self.cost_scale >= 1.5 and self.cost_scale < 2.0 else (3.0 if self.cost_scale >= 2.0 else 1.0))
                return self.short_borrow_pa * mult * (days / 365.0)
            return 0.0
        # Crypto Perp funding model (Opus §6.8)
        periods_8h = hold_seconds / 28800.0
        if stress_carry or self.cost_scale >= 2.0:
            l_bp = max(self.long_carry_bps_per_8h * 3.0, 3.0) if self.long_carry_bps_per_8h > 0 else 0.0
            s_bp = 1.0 if self.long_carry_bps_per_8h > 0 else 0.0
        elif self.cost_scale >= 1.5:
            l_bp = self.long_carry_bps_per_8h * 1.5
            s_bp = 0.5 if self.long_carry_bps_per_8h > 0 else 0.0
        else:
            l_bp = self.long_carry_bps_per_8h
            s_bp = self.short_carry_bps_per_8h
        rate_bp = l_bp if direction == 1 else s_bp
        return (rate_bp * 1e-4) * periods_8h


def get_cost_model(asset_class: str, scale: float = 1.0, benchmark_20bp: bool = False) -> CostModel:
    if benchmark_20bp:
        return CostModel(
            name=f"{asset_class}_bench20bp",
            fee_bps_per_side=10.0,
            base_slip_bps_per_side=0.0,
            atr_slip_coeff=0.0,
            stop_extra_bps=0.0,
            cost_scale=1.0,
        )
    if asset_class.upper() == "CRYPTO":
        return CostModel(
            name=f"crypto_perp_{scale}x",
            fee_bps_per_side=5.0,
            base_slip_bps_per_side=3.0,
            atr_slip_coeff=0.01,
            stop_extra_bps=5.0,
            long_carry_bps_per_8h=1.0,
            short_carry_bps_per_8h=0.0,
            short_borrow_pa=0.0,
            cost_scale=scale,
        )
    return CostModel(
        name=f"us_equity_{scale}x",
        fee_bps_per_side=1.5,
        base_slip_bps_per_side=2.0,
        atr_slip_coeff=0.01,
        stop_extra_bps=3.0,
        long_carry_bps_per_8h=0.0,
        short_carry_bps_per_8h=0.0,
        short_borrow_pa=0.01,
        cost_scale=scale,
    )


# ---------------------------------------------------------------------------
# 3. Timeframes, Bar Durations, Max-Hold Horizons & Anti-Starvation Floors
# ---------------------------------------------------------------------------

TF_SECONDS: Dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "us_4h": 11700,   # 195 min exact half-session RTH block
    "4h": 14400,
    "8h": 28800,
    "1d": 86400,
    "1w": 604800,
}

# Fixed max_hold in bars per (tf, horizon_bucket) — NOT searched as free parameter (Opus §6.2)
MAX_HOLD_BARS: Dict[str, Dict[str, int]] = {
    "5m":    {"SHORT_HOLD": 24, "SWING_HOLD": 78},
    "15m":   {"SHORT_HOLD": 12, "SWING_HOLD": 48},
    "30m":   {"SHORT_HOLD": 10, "SWING_HOLD": 36},
    "1h":    {"SHORT_HOLD": 12, "SWING_HOLD": 48},
    "us_4h": {"SHORT_HOLD": 6,  "SWING_HOLD": 20},
    "4h":    {"SHORT_HOLD": 12, "SWING_HOLD": 42},
    "8h":    {"SHORT_HOLD": 9,  "SWING_HOLD": 30},
    "1d":    {"SHORT_HOLD": 10, "SWING_HOLD": 40},
    "1w":    {"SHORT_HOLD": 6,  "SWING_HOLD": 20},
}

# Effective independent episode minima (Opus §6.4)
MIN_EFF_EPISODES_ZONE1: Dict[str, int] = {
    "1d": 150,
    "us_4h": 250,
    "4h": 300,
    "8h": 300,
    "1h": 500,
    "30m": 800,
    "15m": 800,
    "5m": 1000,
    "1w": 40,  # Baselines only
}

MIN_EFF_EPISODES_OUTER_FOLD: Dict[str, int] = {
    "1d": 10,
    "us_4h": 20,
    "4h": 25,
    "8h": 25,
    "1h": 40,
    "30m": 60,
    "15m": 60,
    "5m": 80,
    "1w": 5,
}


# ---------------------------------------------------------------------------
# 4. Temporal Firewall, Nested Walk-Forward Folds & Holdout Registry (Opus §6.3)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OuterFold:
    name: str
    train_start: str
    train_end: str
    test_start: str
    test_end: str

    @property
    def train_start_ts(self) -> int:
        return utc_ts(self.train_start, False)

    @property
    def train_end_ts(self) -> int:
        return utc_ts(self.train_end, True)

    @property
    def test_start_ts(self) -> int:
        return utc_ts(self.test_start, False)

    @property
    def test_end_ts(self) -> int:
        return utc_ts(self.test_end, True)


@dataclass(frozen=True)
class ExperimentSchedule:
    setup_id: str
    asset_class: str
    warmup_start: str
    zone1_start: str
    zone1_end: str
    replication_start: str
    replication_end: str
    replication_grade: str  # "GRADE_B_SEEN" or "GRADE_A_CLEAN_ONESHOT"
    outer_folds: Tuple[OuterFold, ...]
    embargo_days: int = 5
    allow_evolution: bool = True

    @property
    def zone1_start_ts(self) -> int:
        return utc_ts(self.zone1_start, False)

    @property
    def zone1_end_ts(self) -> int:
        return utc_ts(self.zone1_end, True)

    @property
    def replication_start_ts(self) -> int:
        return utc_ts(self.replication_start, False)

    @property
    def replication_end_ts(self) -> int:
        return utc_ts(self.replication_end, True)


SCHEDULES: Dict[str, ExperimentSchedule] = {
    "US_1D": ExperimentSchedule(
        setup_id="US_1D",
        asset_class="US",
        warmup_start="2006-01-01",
        zone1_start="2007-01-01",
        zone1_end="2019-12-31",
        replication_start="2020-01-01",
        replication_end="2026-12-02",
        replication_grade="GRADE_B_SEEN",
        outer_folds=(
            OuterFold("F1_2013_14", "2007-01-01", "2012-12-31", "2013-01-01", "2014-12-31"),
            OuterFold("F2_2015_16", "2007-01-01", "2014-12-31", "2015-01-01", "2016-12-31"),
            OuterFold("F3_2017_18", "2007-01-01", "2016-12-31", "2017-01-01", "2018-12-31"),
            OuterFold("F4_2019",    "2007-01-01", "2018-12-31", "2019-01-01", "2019-12-31"),
        ),
        embargo_days=5,
        allow_evolution=True,
    ),
    "CRYPTO_SWING": ExperimentSchedule(
        setup_id="CRYPTO_SWING",
        asset_class="CRYPTO",
        warmup_start="2017-08-17",
        zone1_start="2018-01-01",
        zone1_end="2022-12-31",
        replication_start="2023-01-01",
        replication_end="2026-11-28",
        replication_grade="GRADE_B_SEEN",
        outer_folds=(
            OuterFold("C1_2020", "2018-01-01", "2019-12-31", "2020-01-01", "2020-12-31"),
            OuterFold("C2_2021", "2018-01-01", "2020-12-31", "2021-01-01", "2021-12-31"),
            OuterFold("C3_2022", "2018-01-01", "2021-12-31", "2022-01-01", "2022-12-31"),
        ),
        embargo_days=5,
        allow_evolution=True,
    ),
    "US_INTRADAY_SIP": ExperimentSchedule(
        setup_id="US_INTRADAY_SIP",
        asset_class="US",
        warmup_start="2020-01-01",
        zone1_start="2020-10-01",
        zone1_end="2024-06-30",
        replication_start="2024-07-01",
        replication_end="2026-12-02",
        replication_grade="GRADE_A_CLEAN_ONESHOT",
        outer_folds=(
            OuterFold("UI1_2022H2", "2020-10-01", "2022-06-30", "2022-07-01", "2022-12-31"),
            OuterFold("UI2_2023H1", "2020-10-01", "2022-12-31", "2023-01-01", "2023-06-30"),
            OuterFold("UI3_2023H2", "2020-10-01", "2023-06-30", "2023-07-01", "2023-12-31"),
            OuterFold("UI4_2024H1", "2020-10-01", "2023-12-31", "2024-01-01", "2024-06-30"),
        ),
        embargo_days=5,
        allow_evolution=True,
    ),
}

# Pre-registered Evolution & Portfolio Constraints
DEFAULT_MAX_UNIQUE_GENOMES_PER_FOLD = 1000
DEFAULT_RISK_PER_TRADE = 0.005       # 0.5% flat risk per trade in lab
DEFAULT_MAX_NOTIONAL_FRAC = 0.25     # Max 25% of portfolio equity per single position (prevents leverage blowup on tight SL)
DEFAULT_MAX_GROSS_LEVERAGE = 2.0
DEFAULT_MAX_CONCURRENT_POS_US = 12
DEFAULT_MAX_CONCURRENT_POS_CRYPTO = 5
DEFAULT_MAX_PER_SECTOR_US = 3
DEFAULT_MIN_SL_COST_MULT = 8.0       # Hard floor: SL >= 8x RT cost
DEFAULT_EPISODE_COOLDOWN_BARS = 3    # Same-asset same-direction trades < 3 bars apart merge into 1 episode
DEFAULT_MIN_LIVE_EPISODES_PER_YEAR = 12.0
DEFAULT_FILTER_MIN_SINGLE_PASS = 0.40
DEFAULT_FILTER_MIN_COMBINED_PASS = 0.25
DEFAULT_RANDOM_THINNING_DRAWS = 1000
DEFAULT_PLACEBO_SHIFTS = 1000
DEFAULT_MAXSTAT_BOOTSTRAPS = 5000
DEFAULT_MAXSTAT_BLOCK_DAYS = 20
