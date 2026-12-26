"""
genome.py
=========
Bounded modular Strategy Genome with coarse discrete parameter grids (Opus v2.0 §6.2).
Hard guarantees:
- Max 6 searched parameters total: (p1, p2, sl_mult, exit_mode/param, 0..2 fixed-threshold filters)
- F06_TREND_PULLBACK counts its built-in trend alignment as 1 consumed filter slot (so max +1 extra filter!)
- Fixed max_hold per (tf, horizon_bucket) — NOT a free parameter
- Deterministic genome SHA-256 hash & per-genome deterministic RNG seed
- Coarse ±1-step neighbor generation for embedded Plateau Fitness!
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import MAX_HOLD_BARS
from .strategies import FAMILIES_ALL, FAMILIES_SWING, FILTER_MENU

# Coarse discrete parameter grids per family (p1_grid, p2_grid)
FAMILY_GRIDS: Dict[str, Tuple[List[float], List[float]]] = {
    "F01_DONCHIAN_BREAKOUT":   ([15, 20, 30, 50, 80],      [0.0, 0.25, 0.5]),
    "F03_VOL_SQUEEZE_BREAK":   ([15, 20, 30, 40],          [0.85, 1.0, 1.15]),
    "F05_MEAN_REV_ZSCORE_RSI": ([10, 15, 20, 30],          [1.5, 2.0, 2.5]),
    "F06_TREND_PULLBACK":      ([50, 100, 150, 200],       [35.0, 40.0, 45.0]),
    "F07_TSMOM_THRUST":        ([10, 20, 40, 60, 100],     [1.0, 1.5, 2.0]),
    "F11_FAILED_BREAKOUT":     ([10, 15, 20, 30, 50],      [0.1, 0.25, 0.5]),
    "F09_OPENING_RANGE_US":    ([1, 2, 3],                 [0.0, 0.25, 0.5]),
    "F13_INTRADAY_SHORT_US":   ([6, 10, 15, 20],           [0.0, 0.25, 0.5]),
    "F02_EMA_CROSS_BASE":      ([12, 20, 50],              [50, 100, 200]),
}

# SL defined in multiples of Daily ATR(20) — decoupled from signal TF (Opus §6.2)
SL_ATR_GRID: List[float] = [0.5, 0.75, 1.0, 1.5, 2.0]

# Exit modes: 0=ATR_TRAIL, 1=FIXED_RR, 2=SIGNAL_EXIT, 3=HYBRID_TRAIL_TIME
EXIT_PARAM_GRIDS: Dict[int, List[float]] = {
    0: [1.0, 1.5, 2.0, 3.0],   # trail_mult * Daily_ATR20
    1: [1.5, 2.0, 3.0, 4.0],   # fixed RR multiple
    2: [1.0],                  # signal exit (no free exit param!)
    3: [1.5, 2.0, 3.0],        # hybrid trail + shorter max_hold
}

HORIZON_BUCKETS: Tuple[str, str] = ("SHORT_HOLD", "SWING_HOLD")


@dataclass(frozen=True)
class StrategyGenome:
    family: str
    horizon: str                 # "SHORT_HOLD" or "SWING_HOLD"
    p1_idx: int
    p2_idx: int
    sl_idx: int
    exit_mode: int               # 0, 1, 2, 3
    exit_param_idx: int
    filters: Tuple[str, ...]     # sorted tuple of unique filter names

    def __post_init__(self) -> None:
        # Enforce canonical filter ordering and hard complexity cap
        if self.family not in FAMILY_GRIDS:
            raise ValueError(f"Unknown family: {self.family}")
        if self.horizon not in HORIZON_BUCKETS:
            raise ValueError(f"Unknown horizon: {self.horizon}")
        max_extra = 1 if self.family == "F06_TREND_PULLBACK" else 2
        if len(self.filters) > max_extra:
            raise ValueError(f"Too many filters ({len(self.filters)} > {max_extra}) for {self.family}")
        if tuple(sorted(set(self.filters))) != self.filters:
            object.__setattr__(self, "filters", tuple(sorted(set(self.filters))))
        # Disallow incompatible TREND_ALIGN duplicate on F06
        if self.family == "F06_TREND_PULLBACK" and "TREND_ALIGN" in self.filters:
            raise ValueError("F06_TREND_PULLBACK already has built-in trend alignment")
        # Disallow mutually contradictory ADX_TREND + ADX_RANGE
        if "ADX_TREND" in self.filters and "ADX_RANGE" in self.filters:
            raise ValueError("Cannot combine ADX_TREND and ADX_RANGE")

    @property
    def p1(self) -> float:
        return float(FAMILY_GRIDS[self.family][0][self.p1_idx])

    @property
    def p2(self) -> float:
        return float(FAMILY_GRIDS[self.family][1][self.p2_idx])

    @property
    def sl_atr_mult(self) -> float:
        return float(SL_ATR_GRID[self.sl_idx])

    @property
    def exit_param(self) -> float:
        return float(EXIT_PARAM_GRIDS[self.exit_mode][self.exit_param_idx])

    @property
    def effective_n_filters(self) -> int:
        """Built-in trend gate in F06 counts as 1 filter (Opus §5.2)."""
        return len(self.filters) + (1 if self.family == "F06_TREND_PULLBACK" else 0)

    @property
    def cell_key(self) -> Tuple[str, str]:
        """MAP-Elites 16-cell archive key: (family, horizon) (Opus §6.6)."""
        return (self.family, self.horizon)

    def max_hold_bars(self, tf: str) -> int:
        return MAX_HOLD_BARS[tf][self.horizon]

    def eod_flat_min(self, asset_class: str, tf: str) -> int:
        if asset_class.upper() == "US" and self.family in ("F09_OPENING_RANGE_US", "F13_INTRADAY_SHORT_US"):
            return 945 if tf in ("5m", "15m") else 930  # 15:45 or 15:30 NY
        return 0

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["p1"] = self.p1
        d["p2"] = self.p2
        d["sl_atr_mult"] = self.sl_atr_mult
        d["exit_param"] = self.exit_param
        d["effective_n_filters"] = self.effective_n_filters
        d["genome_hash"] = self.genome_hash
        return d

    @property
    def genome_hash(self) -> str:
        payload = json.dumps({
            "f": self.family, "h": self.horizon,
            "p1": self.p1_idx, "p2": self.p2_idx,
            "sl": self.sl_idx, "em": self.exit_mode, "ep": self.exit_param_idx,
            "fl": list(self.filters),
        }, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def genome_seed(run_id: str, genome_hash: str) -> int:
    """Deterministic per-genome seed independent of worker order (Opus §6.10)."""
    h = hashlib.sha256(f"{run_id}:{genome_hash}".encode("utf-8")).digest()
    return int.from_bytes(h[:4], "big")


def default_seed_genomes(families: List[str]) -> List[StrategyGenome]:
    """
    Generation-0 zero-filter baseline genomes across all (family x horizon) cells.
    Uses canonical middle-of-grid defaults (no optimization!).
    """
    seeds: List[StrategyGenome] = []
    for fam in families:
        g1, g2 = FAMILY_GRIDS[fam]
        p1_mid = len(g1) // 2
        p2_mid = len(g2) // 2
        sl_mid = 2  # 1.0 * Daily ATR(20)
        for hor in HORIZON_BUCKETS:
            em = 2 if fam in ("F05_MEAN_REV_ZSCORE_RSI", "F11_FAILED_BREAKOUT") else 0
            ep = 0 if em == 2 else 1  # trail 1.5x Daily ATR
            seeds.append(StrategyGenome(
                family=fam, horizon=hor,
                p1_idx=p1_mid, p2_idx=p2_mid,
                sl_idx=sl_mid, exit_mode=em, exit_param_idx=ep,
                filters=(),
            ))
    return seeds


def generate_plateau_neighbors(g: StrategyGenome) -> List[StrategyGenome]:
    """
    Generate immediate ±1-step discrete grid neighbors around genome `g`
    for embedded Plateau Fitness (Opus §6.5). Keeps filters & exit_mode fixed.
    """
    neighbors: List[StrategyGenome] = []
    g1, g2 = FAMILY_GRIDS[g.family]
    ep_grid = EXIT_PARAM_GRIDS[g.exit_mode]

    for delta in (-1, 1):
        np1 = g.p1_idx + delta
        if 0 <= np1 < len(g1):
            neighbors.append(StrategyGenome(
                g.family, g.horizon, np1, g.p2_idx, g.sl_idx, g.exit_mode, g.exit_param_idx, g.filters
            ))
        np2 = g.p2_idx + delta
        if 0 <= np2 < len(g2):
            neighbors.append(StrategyGenome(
                g.family, g.horizon, g.p1_idx, np2, g.sl_idx, g.exit_mode, g.exit_param_idx, g.filters
            ))
        nsl = g.sl_idx + delta
        if 0 <= nsl < len(SL_ATR_GRID):
            neighbors.append(StrategyGenome(
                g.family, g.horizon, g.p1_idx, g.p2_idx, nsl, g.exit_mode, g.exit_param_idx, g.filters
            ))
        nep = g.exit_param_idx + delta
        if 0 <= nep < len(ep_grid):
            neighbors.append(StrategyGenome(
                g.family, g.horizon, g.p1_idx, g.p2_idx, g.sl_idx, g.exit_mode, nep, g.filters
            ))
    return neighbors


def _valid_addable_filters(g: StrategyGenome) -> List[str]:
    max_extra = 1 if g.family == "F06_TREND_PULLBACK" else 2
    if len(g.filters) >= max_extra:
        return []
    out = []
    for f in FILTER_MENU:
        if f in g.filters:
            continue
        if g.family == "F06_TREND_PULLBACK" and f == "TREND_ALIGN":
            continue
        if f == "ADX_TREND" and "ADX_RANGE" in g.filters:
            continue
        if f == "ADX_RANGE" and "ADX_TREND" in g.filters:
            continue
        out.append(f)
    return out


def mutate_genome(g: StrategyGenome, rng: np.random.Generator) -> Tuple[StrategyGenome, str]:
    """
    Apply a single structured mutation with explicit Simplification Bias:
    - 40% Entry param ±1 step
    - 25% Exit / SL mutation
    - 20% Simplification (drop a filter if present, else step toward simpler exit)
    - 15% Filter Add (subject to Random-Thinning Gate in evolution!)
    Returns (child_genome, mutation_type).
    """
    u = float(rng.random())
    g1, g2 = FAMILY_GRIDS[g.family]

    if u < 0.40:
        # Entry parameter step
        if rng.random() < 0.55 and len(g1) > 1:
            step = -1 if rng.random() < 0.5 else 1
            np1 = int(np.clip(g.p1_idx + step, 0, len(g1) - 1))
            if np1 == g.p1_idx:
                np1 = int(np.clip(g.p1_idx - step, 0, len(g1) - 1))
            return StrategyGenome(g.family, g.horizon, np1, g.p2_idx, g.sl_idx, g.exit_mode, g.exit_param_idx, g.filters), "MUT_P1"
        elif len(g2) > 1:
            step = -1 if rng.random() < 0.5 else 1
            np2 = int(np.clip(g.p2_idx + step, 0, len(g2) - 1))
            if np2 == g.p2_idx:
                np2 = int(np.clip(g.p2_idx - step, 0, len(g2) - 1))
            return StrategyGenome(g.family, g.horizon, g.p1_idx, np2, g.sl_idx, g.exit_mode, g.exit_param_idx, g.filters), "MUT_P2"

    elif u < 0.65:
        # Exit or SL mutation
        sub = float(rng.random())
        if sub < 0.45:
            step = -1 if rng.random() < 0.5 else 1
            nsl = int(np.clip(g.sl_idx + step, 0, len(SL_ATR_GRID) - 1))
            if nsl == g.sl_idx:
                nsl = int(np.clip(g.sl_idx - step, 0, len(SL_ATR_GRID) - 1))
            return StrategyGenome(g.family, g.horizon, g.p1_idx, g.p2_idx, nsl, g.exit_mode, g.exit_param_idx, g.filters), "MUT_SL"
        elif sub < 0.75:
            ep_grid = EXIT_PARAM_GRIDS[g.exit_mode]
            if len(ep_grid) > 1:
                step = -1 if rng.random() < 0.5 else 1
                nep = int(np.clip(g.exit_param_idx + step, 0, len(ep_grid) - 1))
                if nep == g.exit_param_idx:
                    nep = int(np.clip(g.exit_param_idx - step, 0, len(ep_grid) - 1))
                return StrategyGenome(g.family, g.horizon, g.p1_idx, g.p2_idx, g.sl_idx, g.exit_mode, nep, g.filters), "MUT_EXIT_PARAM"
        # Switch exit mode
        other_modes = [m for m in EXIT_PARAM_GRIDS.keys() if m != g.exit_mode]
        nm = int(other_modes[int(rng.integers(0, len(other_modes)))])
        nep = int(rng.integers(0, len(EXIT_PARAM_GRIDS[nm])))
        return StrategyGenome(g.family, g.horizon, g.p1_idx, g.p2_idx, g.sl_idx, nm, nep, g.filters), "MUT_EXIT_MODE"

    elif u < 0.85:
        # Simplification mutation (drop a filter!)
        if len(g.filters) > 0:
            drop_i = int(rng.integers(0, len(g.filters)))
            nf = tuple(f for idx, f in enumerate(g.filters) if idx != drop_i)
            return StrategyGenome(g.family, g.horizon, g.p1_idx, g.p2_idx, g.sl_idx, g.exit_mode, g.exit_param_idx, nf), "SIMPLIFY_DROP_FILTER"
        # If already 0 filters, try horizon toggle or simple param step
        nh = HORIZON_BUCKETS[1] if g.horizon == HORIZON_BUCKETS[0] else HORIZON_BUCKETS[0]
        return StrategyGenome(g.family, nh, g.p1_idx, g.p2_idx, g.sl_idx, g.exit_mode, g.exit_param_idx, ()), "MUT_HORIZON"

    else:
        # Filter Add (subject to Random-Thinning Gate during evaluation!)
        addable = _valid_addable_filters(g)
        if addable:
            chosen = addable[int(rng.integers(0, len(addable)))]
            nf = tuple(sorted(g.filters + (chosen,)))
            return StrategyGenome(g.family, g.horizon, g.p1_idx, g.p2_idx, g.sl_idx, g.exit_mode, g.exit_param_idx, nf), "FILTER_ADD"

    # Fallback: random SL step
    nsl = int(rng.integers(0, len(SL_ATR_GRID)))
    return StrategyGenome(g.family, g.horizon, g.p1_idx, g.p2_idx, nsl, g.exit_mode, g.exit_param_idx, g.filters), "MUT_SL_FALLBACK"


def crossover_genomes(a: StrategyGenome, b: StrategyGenome, rng: np.random.Generator) -> StrategyGenome:
    """Modular slot crossover: take Entry from A, Exit/SL from B, and simpler filter subset."""
    fl = a.filters if len(a.filters) <= len(b.filters) else b.filters
    max_extra = 1 if a.family == "F06_TREND_PULLBACK" else 2
    if a.family == "F06_TREND_PULLBACK":
        fl = tuple(f for f in fl if f != "TREND_ALIGN")
    fl = tuple(sorted(fl[:max_extra]))
    return StrategyGenome(
        family=a.family,
        horizon=a.horizon if rng.random() < 0.5 else b.horizon,
        p1_idx=a.p1_idx,
        p2_idx=a.p2_idx,
        sl_idx=b.sl_idx,
        exit_mode=b.exit_mode,
        exit_param_idx=b.exit_param_idx,
        filters=fl,
    )


def random_immigrant(families: List[str], rng: np.random.Generator) -> StrategyGenome:
    """Low-complexity random genome (0 or 1 filter) to prevent premature convergence."""
    fam = families[int(rng.integers(0, len(families)))]
    hor = HORIZON_BUCKETS[int(rng.integers(0, len(HORIZON_BUCKETS)))]
    g1, g2 = FAMILY_GRIDS[fam]
    p1_i = int(rng.integers(0, len(g1)))
    p2_i = int(rng.integers(0, len(g2)))
    sl_i = int(rng.integers(0, len(SL_ATR_GRID)))
    em = int(rng.integers(0, 4))
    ep_i = int(rng.integers(0, len(EXIT_PARAM_GRIDS[em])))
    # 80% zero filters, 20% one filter
    fl: Tuple[str, ...] = ()
    if rng.random() < 0.20:
        pool = [f for f in FILTER_MENU if not (fam == "F06_TREND_PULLBACK" and f == "TREND_ALIGN")]
        fl = (pool[int(rng.integers(0, len(pool)))],)
    return StrategyGenome(fam, hor, p1_i, p2_i, sl_i, em, ep_i, fl)
