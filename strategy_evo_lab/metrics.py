"""
metrics.py
==========
Quantitative statistics, Anti-Starvation feasibility, Opus v2.0 Fitness,
Random-Thinning Gate, Circular-Shift Placebo, Max-Stat Bootstrap (WRC), PBO (CSCV),
and Deflated Sharpe Ratio (DSR) diagnostics.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import (
    DEFAULT_EPISODE_COOLDOWN_BARS,
    DEFAULT_FILTER_MIN_COMBINED_PASS,
    DEFAULT_MIN_LIVE_EPISODES_PER_YEAR,
    MIN_EFF_EPISODES_OUTER_FOLD,
    MIN_EFF_EPISODES_ZONE1,
    US_NON_TECH_SET,
    US_TECH_SET,
)
from .engine import PortfolioSimResult, TradeRecord

EULER_MASCHERONI = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation to standard normal inverse CDF (accurate to ~1e-9)."""
    p = min(max(float(p), 1e-15), 1.0 - 1e-15)
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
          1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
          6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1.0)
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1.0)
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1.0)


# ---------------------------------------------------------------------------
# 1. Episode Clustering & Effective Independent Episodes (Opus §6.4)
# ---------------------------------------------------------------------------

@dataclass
class Episode:
    symbol: str
    direction: int
    entry_day: int
    exit_day: int
    entry_idx: int
    exit_idx: int
    net_r: float
    net_ret: float
    n_trades: int


def cluster_episodes(
    trades: List[TradeRecord],
    cooldown_bars: int = DEFAULT_EPISODE_COOLDOWN_BARS,
) -> List[Episode]:
    """
    Merge same-asset, same-direction re-entries with < `cooldown_bars` gap into 1 Episode
    (prevents trade-splitting reward hacking, Opus §2.1 #2 & §6.4).
    """
    by_sym: Dict[str, List[TradeRecord]] = {}
    for tr in trades:
        by_sym.setdefault(tr.symbol, []).append(tr)

    episodes: List[Episode] = []
    for sym, trs in by_sym.items():
        trs_sorted = sorted(trs, key=lambda t: (t.entry_idx, t.exit_idx))
        cur: Optional[Episode] = None
        for tr in trs_sorted:
            if (
                cur is not None
                and tr.direction == cur.direction
                and (tr.entry_idx - cur.exit_idx) < cooldown_bars
            ):
                cur.exit_day = max(cur.exit_day, tr.exit_day)
                cur.exit_idx = max(cur.exit_idx, tr.exit_idx)
                cur.net_r += tr.net_r
                cur.net_ret += tr.net_ret
                cur.n_trades += 1
            else:
                if cur is not None:
                    episodes.append(cur)
                cur = Episode(
                    symbol=sym,
                    direction=tr.direction,
                    entry_day=tr.entry_day,
                    exit_day=tr.exit_day,
                    entry_idx=tr.entry_idx,
                    exit_idx=tr.exit_idx,
                    net_r=tr.net_r,
                    net_ret=tr.net_ret,
                    n_trades=1,
                )
        if cur is not None:
            episodes.append(cur)
    return episodes


def compute_effective_episodes(
    episodes: List[Episode],
    sim: PortfolioSimResult,
) -> Tuple[float, float, float]:
    """
    N_eff_ep = N_ep / (1 + (m_bar - 1) * rho_bar)  (Opus §6.4).
    m_bar = mean number of concurrent active positions on active days.
    rho_bar = mean pairwise correlation of daily asset returns (clamped to [0.05, 0.95]).
    """
    n_ep = len(episodes)
    if n_ep == 0:
        return 0.0, 0.0, 0.0

    active_days = sim.daily_active_positions[sim.daily_active_positions > 0]
    m_bar = float(np.mean(active_days)) if len(active_days) > 0 else 1.0
    m_bar = max(1.0, m_bar)

    # Estimate cross-asset episode correlation via per-day episode overlap by asset
    # Conservative default rho_bar based on asset class if <2 assets have overlap
    if len(sim.per_asset_trades) < 2 or len(sim.days) < 20:
        rho_bar = 0.55 if sim.days.size > 0 else 0.5
    else:
        # Build binary/signed episode return matrix (days x assets) for assets with >=3 episodes
        day_map = {int(d): idx for idx, d in enumerate(sim.days.tolist())}
        cols = []
        for sym, trs in sim.per_asset_trades.items():
            if len(trs) < 3:
                continue
            v = np.zeros(len(sim.days), dtype=np.float64)
            for tr in trs:
                p = day_map.get(tr.exit_day, -1)
                if p >= 0:
                    v[p] += tr.net_r
            if np.std(v) > 1e-12:
                cols.append(v)
        if len(cols) >= 2:
            mat = np.vstack(cols)
            corr = np.corrcoef(mat)
            iu = np.triu_indices(len(cols), k=1)
            vals = corr[iu]
            vals = vals[np.isfinite(vals)]
            # Combine empirical correlation with conservative floor (crypto ~0.45, US ~0.20)
            emp_rho = float(np.mean(np.maximum(0.0, vals))) if len(vals) > 0 else 0.25
            rho_floor = 0.45 if len(sim.per_asset_trades) <= 6 else 0.20
            rho_bar = float(np.clip(max(emp_rho, rho_floor), 0.10, 0.95))
        else:
            rho_bar = 0.45

    n_eff = float(n_ep) / (1.0 + (m_bar - 1.0) * rho_bar)
    return n_eff, m_bar, rho_bar


# ---------------------------------------------------------------------------
# 2. Beta-Neutral Excess Sharpe SR_alpha & Inner-Fold CVaR (Opus §6.5)
# ---------------------------------------------------------------------------

def estimate_beta(strat_excess: np.ndarray, bm_excess: np.ndarray) -> float:
    """OLS beta of strategy excess returns vs equal-sector benchmark excess returns."""
    if len(strat_excess) < 10:
        return 0.0
    x = bm_excess - np.mean(bm_excess)
    y = strat_excess - np.mean(strat_excess)
    var_x = float(np.dot(x, x))
    if var_x <= 1e-15:
        return 0.0
    return float(np.dot(x, y) / var_x)


def compute_alpha_returns(
    daily_net_ret: np.ndarray,
    daily_bm_ret: np.ndarray,
    daily_rf_ret: np.ndarray,
    fixed_beta: Optional[float] = None,
) -> Tuple[np.ndarray, float]:
    """
    r_alpha[t] = (r_strat[t] - r_f[t]) - beta * (r_bm[t] - r_f[t])
    When evaluating OOS, pass `fixed_beta` estimated strictly on training!
    """
    strat_ex = daily_net_ret - daily_rf_ret
    bm_ex = daily_bm_ret - daily_rf_ret
    beta = float(fixed_beta) if fixed_beta is not None else estimate_beta(strat_ex, bm_ex)
    alpha = strat_ex - beta * bm_ex
    return alpha, beta


def annualized_sharpe(daily_ret: np.ndarray, ann_factor: float) -> float:
    if len(daily_ret) < 5:
        return 0.0
    sd = float(np.std(daily_ret, ddof=1))
    if sd <= 1e-12:
        return 0.0
    return float(np.mean(daily_ret) / sd * math.sqrt(ann_factor))


def non_annualized_sharpe(daily_ret: np.ndarray) -> float:
    if len(daily_ret) < 5:
        return 0.0
    sd = float(np.std(daily_ret, ddof=1))
    if sd <= 1e-12:
        return 0.0
    return float(np.mean(daily_ret) / sd)


def max_drawdown_from_returns(daily_ret: np.ndarray) -> float:
    if len(daily_ret) == 0:
        return 0.0
    eq = np.cumprod(1.0 + np.clip(daily_ret, -0.99, 10.0))
    peak = np.maximum.accumulate(eq)
    dd = (peak - eq) / np.maximum(peak, 1e-12)
    return float(np.max(dd))


def compute_inner_fold_cvar_sr(
    sim: PortfolioSimResult,
    episodes: List[Episode],
    ann_factor: float,
    n_inner_folds: int = 8,
    cvar_frac: float = 0.40,
    shrink_k: float = 30.0,
) -> Tuple[float, List[float]]:
    """
    Split daily alpha returns into `n_inner_folds` (8) chronological folds,
    compute shrunk SR_alpha_f = SR_f * n_f / (n_f + 30),
    and return CVaR_{40%} = mean of the worst ceil(0.40 * 8) = 4 folds (Opus §6.5).
    """
    alpha, _ = compute_alpha_returns(sim.daily_net_ret, sim.daily_bm_ret, sim.daily_rf_ret)
    n_days = len(alpha)
    if n_days < n_inner_folds * 10:
        return 0.0, [0.0] * n_inner_folds

    bounds = np.linspace(0, n_days, n_inner_folds + 1, dtype=int)
    ep_days = np.array([ep.entry_day for ep in episodes], dtype=np.int32) if episodes else np.empty(0, dtype=np.int32)

    shrunk_srs: List[float] = []
    for f in range(n_inner_folds):
        i0, i1 = int(bounds[f]), int(bounds[f + 1])
        seg = alpha[i0:i1]
        d0, d1 = int(sim.days[i0]), int(sim.days[i1 - 1])
        n_f = int(np.sum((ep_days >= d0) & (ep_days <= d1))) if len(ep_days) > 0 else 0
        sr_f = annualized_sharpe(seg, ann_factor)
        sr_shrunk = sr_f * (float(n_f) / (float(n_f) + shrink_k))
        shrunk_srs.append(float(sr_shrunk))

    k_worst = max(1, int(math.ceil(cvar_frac * n_inner_folds)))
    sorted_srs = sorted(shrunk_srs)
    cvar = float(np.mean(sorted_srs[:k_worst]))
    return cvar, shrunk_srs


def complexity_lambda(t_years: float, m_filters: int = 5, rho_hat: float = 0.80) -> float:
    """
    Opus §6.5 complexity penalty per active filter:
        lambda_f = sqrt(2 * (1 - rho_hat) / T_years) * E_max(m)
    where E_max(m) is expected max of m standard normals (~1.163 for m=5).
    """
    t_eff = max(1.0, float(t_years))
    # Exact/tight approximation for expected max of m standard normals (Blom / Harter)
    e_max_table = {1: 0.0, 2: 0.564, 3: 0.846, 4: 1.029, 5: 1.163, 6: 1.267, 7: 1.352, 8: 1.424}
    e_max = e_max_table.get(m_filters, math.sqrt(2.0 * math.log(max(2, m_filters))))
    return math.sqrt(2.0 * (1.0 - rho_hat) / t_eff) * e_max


# ---------------------------------------------------------------------------
# 3. Continuous Feasibility & Anti-Starvation Checks (Opus §6.4)
# ---------------------------------------------------------------------------

@dataclass
class FeasibilityReport:
    is_feasible: bool
    violation_score: float       # 0.0 when feasible; >0 measures magnitude of violations
    n_episodes_all: int
    n_episodes_exec: int
    n_eff_episodes: float
    exec_episodes_per_year: float
    active_asset_frac: float
    median_asset_er: float
    min_loo_er: float
    max_asset_profit_share: float
    max_year_profit_share: float
    filter_pass_frac: float
    reasons: List[str] = field(default_factory=list)


def evaluate_feasibility(
    sim: PortfolioSimResult,
    asset_class: str,
    tf: str,
    t_years: float,
    filter_pass_frac: float = 1.0,
    is_outer_fold: bool = False,
) -> FeasibilityReport:
    """
    Strict AND feasibility check with continuous violation score (Opus §6.4).
    """
    ep_all = cluster_episodes(sim.trades_all)
    ep_exec = cluster_episodes(sim.trades_executed)
    n_eff, _, _ = compute_effective_episodes(ep_exec, sim)
    t_yr = max(0.25, float(t_years))
    ep_per_yr = float(len(ep_exec)) / t_yr

    min_eff = float(MIN_EFF_EPISODES_OUTER_FOLD.get(tf, 15) if is_outer_fold else MIN_EFF_EPISODES_ZONE1.get(tf, 150))
    # Scale Zone-1 floor proportionally if training fold is shorter than full Zone 1
    if not is_outer_fold and t_yr < 4.0:
        min_eff = max(40.0, min_eff * (t_yr / 4.0))

    n_total_assets = max(1, len(sim.per_asset_trades))
    by_sym_r: Dict[str, List[float]] = {}
    for ep in ep_exec:
        by_sym_r.setdefault(ep.symbol, []).append(ep.net_r)
    active_frac = float(len(by_sym_r)) / float(n_total_assets)

    asset_ers = [float(np.mean(rs)) for rs in by_sym_r.values() if len(rs) > 0]
    med_er = float(np.median(asset_ers)) if asset_ers else -1.0

    # Leave-one-out E[R] for every asset (Opus §6.4)
    all_rs = [ep.net_r for ep in ep_exec]
    sum_all_r = float(sum(all_rs))
    n_all_r = len(all_rs)
    min_loo_er = -1.0
    if n_all_r >= 5 and len(by_sym_r) >= 2:
        loo_vals = []
        for sym, rs in by_sym_r.items():
            rem_n = n_all_r - len(rs)
            if rem_n > 0:
                loo_vals.append((sum_all_r - float(sum(rs))) / float(rem_n))
        min_loo_er = float(min(loo_vals)) if loo_vals else -1.0

    # Single-asset profit concentration cap (<= 35% Crypto, <= 15% US)
    max_asset_cap = 0.35 if asset_class.upper() == "CRYPTO" else 0.15
    pos_sym_sums = [max(0.0, float(sum(rs))) for rs in by_sym_r.values()]
    tot_pos_sym = float(sum(pos_sym_sums))
    max_asset_share = (max(pos_sym_sums) / tot_pos_sym) if tot_pos_sym > 1e-12 else 1.0

    # Single-year profit concentration cap (<= 40% on full Zone 1 >= 3.6y; smoothly relaxed on short 2y train folds
    # where even uniform profits mathematically have 50% in one of 2 years!)
    by_yr: Dict[int, float] = {}
    for ep in ep_exec:
        yr = ep.entry_day // 10000
        by_yr[yr] = by_yr.get(yr, 0.0) + ep.net_r
    pos_yr = [max(0.0, v) for v in by_yr.values()]
    tot_pos_yr = float(sum(pos_yr))
    max_yr_share = (max(pos_yr) / tot_pos_yr) if tot_pos_yr > 1e-12 else 1.0
    yr_cap = max(0.40, 1.45 / max(1.0, t_yr))

    viol = 0.0
    reasons: List[str] = []

    if n_eff < min_eff:
        viol += (min_eff - n_eff) / max(1.0, min_eff)
        reasons.append(f"n_eff={n_eff:.1f}<{min_eff:.0f}")
    if ep_per_yr < DEFAULT_MIN_LIVE_EPISODES_PER_YEAR:
        viol += (DEFAULT_MIN_LIVE_EPISODES_PER_YEAR - ep_per_yr) / DEFAULT_MIN_LIVE_EPISODES_PER_YEAR
        reasons.append(f"ep/yr={ep_per_yr:.1f}<{DEFAULT_MIN_LIVE_EPISODES_PER_YEAR:.0f}")
    if filter_pass_frac < DEFAULT_FILTER_MIN_COMBINED_PASS:
        viol += (DEFAULT_FILTER_MIN_COMBINED_PASS - filter_pass_frac) / DEFAULT_FILTER_MIN_COMBINED_PASS
        reasons.append(f"filt_pass={filter_pass_frac:.2f}<{DEFAULT_FILTER_MIN_COMBINED_PASS:.2f}")
    if active_frac < 0.60:
        viol += (0.60 - active_frac) / 0.60
        reasons.append(f"active={active_frac:.2f}<0.60")
    if med_er <= 0.0:
        viol += min(2.0, abs(med_er) + 0.1)
        reasons.append(f"med_er={med_er:.3f}<=0")
    if min_loo_er <= 0.0:
        viol += min(2.0, abs(min_loo_er) + 0.1)
        reasons.append(f"min_loo_er={min_loo_er:.3f}<=0")
    if max_asset_share > max_asset_cap:
        viol += (max_asset_share - max_asset_cap) / max_asset_cap
        reasons.append(f"asset_conc={max_asset_share:.2f}>{max_asset_cap:.2f}")
    if len(by_yr) >= 2 and max_yr_share > yr_cap:
        viol += (max_yr_share - yr_cap) / yr_cap
        reasons.append(f"yr_conc={max_yr_share:.2f}>{yr_cap:.2f}")

    return FeasibilityReport(
        is_feasible=(len(reasons) == 0),
        violation_score=float(viol),
        n_episodes_all=len(ep_all),
        n_episodes_exec=len(ep_exec),
        n_eff_episodes=float(n_eff),
        exec_episodes_per_year=float(ep_per_yr),
        active_asset_frac=float(active_frac),
        median_asset_er=float(med_er),
        min_loo_er=float(min_loo_er),
        max_asset_profit_share=float(max_asset_share),
        max_year_profit_share=float(max_yr_share),
        filter_pass_frac=float(filter_pass_frac),
        reasons=reasons,
    )


# ---------------------------------------------------------------------------
# 4. Random-Thinning Filter Gate (Opus §2.2 & §6.6)
# ---------------------------------------------------------------------------

def random_thinning_test(
    parent_episodes: List[Episode],
    child_episodes: List[Episode],
    seed: int,
    n_draws: int = 1000,
) -> Tuple[bool, float, float, float]:
    """
    Day-blocked Random-Thinning Test:
    If child keeps fraction q of parent episodes (must satisfy q >= 0.40 for single add),
    draw `n_draws` random day-blocked subsets of parent episodes of approximate fraction q.
    Child passes ONLY if child's mean net_r beats the 95th percentile of random thinnings!
    Returns (passed, q, child_mean_r, p95_random_r).
    """
    n_par = len(parent_episodes)
    n_ch = len(child_episodes)
    if n_par < 20 or n_ch == 0:
        return False, 0.0, -999.0, 999.0
    q = float(n_ch) / float(n_par)
    if q < 0.40:
        return False, q, float(np.mean([e.net_r for e in child_episodes])), 999.0

    child_er = float(np.mean([e.net_r for e in child_episodes]))

    # Group parent episodes by entry_day (day-blocked thinning preserves cross-asset clustering!)
    by_day: Dict[int, List[float]] = {}
    for ep in parent_episodes:
        by_day.setdefault(ep.entry_day, []).append(ep.net_r)
    day_sums = np.array([sum(v) for v in by_day.values()], dtype=np.float64)
    day_cnts = np.array([len(v) for v in by_day.values()], dtype=np.float64)
    n_days = len(day_sums)
    if n_days < 10:
        return False, q, child_er, 999.0

    rng = np.random.default_rng(seed)
    k_keep = max(1, int(round(q * n_days)))
    rand_ers = np.empty(n_draws, dtype=np.float64)
    for b in range(n_draws):
        idx = rng.choice(n_days, size=k_keep, replace=False)
        cnt = float(np.sum(day_cnts[idx]))
        rand_ers[b] = float(np.sum(day_sums[idx])) / max(1.0, cnt)

    p95 = float(np.quantile(rand_ers, 0.95))
    return (child_er > p95), q, child_er, p95


# ---------------------------------------------------------------------------
# 5. Multiple-Testing Statistics: Max-Stat Bootstrap (G2), PBO (G5), DSR
# ---------------------------------------------------------------------------

def max_stat_block_bootstrap(
    trial_alpha_matrix: np.ndarray,  # shape (N_trials, T_days)
    champion_idx: int,
    seed: int = 42,
    block_len: int = 20,
    n_boot: int = 5000,
) -> Tuple[float, float, float]:
    """
    White's Reality Check / Max-Statistic Circular Block Bootstrap (Opus §6.7 G2).
    Directly accounts for arbitrary correlation across all trials/mutations!
    Returns (p_value, champion_sr_non_ann, p95_max_null_sr).
    """
    n_trials, t_days = trial_alpha_matrix.shape
    if n_trials == 0 or t_days < 30:
        return 1.0, 0.0, 0.0

    # Center each trial under H0: E[r_k] = 0
    means = np.mean(trial_alpha_matrix, axis=1, keepdims=True)
    stds = np.std(trial_alpha_matrix, axis=1, ddof=1)
    obs_sr = np.where(stds > 1e-12, means[:, 0] / stds, 0.0)
    champ_sr = float(obs_sr[champion_idx])

    centered = trial_alpha_matrix - means
    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(t_days / float(block_len)))
    max_null = np.empty(n_boot, dtype=np.float64)

    # Precompute circular wrap indices
    offsets = np.arange(block_len, dtype=np.int64)
    for b in range(n_boot):
        starts = rng.integers(0, t_days, size=n_blocks)
        idx = ((starts[:, None] + offsets[None, :]) % t_days).ravel()[:t_days]
        sample = centered[:, idx]
        m_b = np.mean(sample, axis=1)
        s_b = np.std(sample, axis=1, ddof=1)
        sr_b = np.where(s_b > 1e-12, m_b / s_b, 0.0)
        max_null[b] = float(np.max(sr_b))

    p_val = float((1 + np.sum(max_null >= champ_sr)) / (n_boot + 1))
    p95 = float(np.quantile(max_null, 0.95))
    return p_val, champ_sr, p95


def compute_pbo_cscv(
    trial_alpha_matrix: np.ndarray,  # shape (N_trials, T_days)
    n_slices: int = 16,
    max_combos: int = 500,
    seed: int = 42,
) -> float:
    """
    Probability of Backtest Overfitting (PBO) via Combinatorially Symmetric Cross-Validation
    (Bailey et al. 2014, S = 16, Opus §6.7 G5).
    """
    from itertools import combinations

    n_trials, t_days = trial_alpha_matrix.shape
    if n_trials < 2 or t_days < n_slices * 5:
        return 1.0

    # Trim T to multiple of n_slices
    usable = (t_days // n_slices) * n_slices
    mat = trial_alpha_matrix[:, :usable].reshape(n_trials, n_slices, usable // n_slices)
    # Precompute mean and sum-of-squares per slice for blazing speed
    sl_sum = np.sum(mat, axis=2)          # (N, S)
    sl_sq = np.sum(mat * mat, axis=2)     # (N, S)
    sl_len = float(usable // n_slices)

    half = n_slices // 2
    all_combos = list(combinations(range(n_slices), half))
    rng = np.random.default_rng(seed)
    if len(all_combos) > max_combos:
        pick = rng.choice(len(all_combos), size=max_combos, replace=False)
        combos = [all_combos[int(i)] for i in pick]
    else:
        combos = all_combos

    all_set = set(range(n_slices))
    n_half_days = half * sl_len
    underperform_cnt = 0

    for is_idx in combos:
        is_list = list(is_idx)
        oos_list = sorted(all_set - set(is_list))

        m_is = np.sum(sl_sum[:, is_list], axis=1) / n_half_days
        v_is = np.maximum(1e-18, np.sum(sl_sq[:, is_list], axis=1) / n_half_days - m_is * m_is)
        sr_is = m_is / np.sqrt(v_is)

        m_oos = np.sum(sl_sum[:, oos_list], axis=1) / n_half_days
        v_oos = np.maximum(1e-18, np.sum(sl_sq[:, oos_list], axis=1) / n_half_days - m_oos * m_oos)
        sr_oos = m_oos / np.sqrt(v_oos)

        best_is = int(np.argmax(sr_is))
        # Relative rank of IS winner in OOS
        rank_oos = float(np.sum(sr_oos <= sr_oos[best_is])) / float(n_trials)
        if rank_oos <= 0.5:
            underperform_cnt += 1

    return float(underperform_cnt) / float(len(combos))


def compute_dsr_diagnostic(
    champion_daily_alpha: np.ndarray,
    all_trial_non_ann_srs: np.ndarray,
    n_trials_n: int,
) -> Tuple[float, float]:
    """
    Deflated Sharpe Ratio diagnostic (Bailey & Lopez de Prado, Opus §6.7).
    Uses NON-annualized Sharpe, V = max(empirical_var, 1/T), skewness gamma3, excess kurtosis gamma4.
    Returns (dsr_prob, sr0_threshold).
    """
    t = len(champion_daily_alpha)
    if t < 10 or n_trials_n <= 1:
        return 0.0, 0.0
    sr = non_annualized_sharpe(champion_daily_alpha)
    mu = float(np.mean(champion_daily_alpha))
    sd = float(np.std(champion_daily_alpha, ddof=1))
    if sd <= 1e-12:
        return 0.0, 0.0
    z = (champion_daily_alpha - mu) / sd
    gamma3 = float(np.mean(z ** 3))
    gamma4 = float(np.mean(z ** 4))  # raw kurtosis (normal = 3.0)

    emp_var = float(np.var(all_trial_non_ann_srs, ddof=1)) if len(all_trial_non_ann_srs) > 1 else 0.0
    v_sr = max(emp_var, 1.0 / float(t))

    z1 = _norm_ppf(1.0 - 1.0 / float(n_trials_n))
    z2 = _norm_ppf(1.0 - 1.0 / (float(n_trials_n) * math.e))
    sr0 = math.sqrt(v_sr) * ((1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2)

    denom_sq = 1.0 - gamma3 * sr + ((gamma4 - 1.0) / 4.0) * (sr * sr)
    denom = math.sqrt(max(1e-9, denom_sq))
    stat = ((sr - sr0) * math.sqrt(float(t - 1))) / denom
    return _norm_cdf(stat), float(sr0)


# ---------------------------------------------------------------------------
# 6. Long/Short & Tech/Non-Tech Breakdown Telemetry
# ---------------------------------------------------------------------------

def summarize_trades_breakdown(trades: List[TradeRecord]) -> Dict:
    def _stats(trs: List[TradeRecord]) -> Dict:
        if not trs:
            return {"n": 0, "win_rate": 0.0, "e_r": 0.0, "pf": 0.0, "sum_r": 0.0}
        rs = np.array([t.net_r for t in trs], dtype=np.float64)
        wins = rs[rs > 0.0]
        losses = rs[rs < 0.0]
        gp = float(np.sum(wins)) if len(wins) else 0.0
        gl = float(-np.sum(losses)) if len(losses) else 0.0
        pf = gp / gl if gl > 1e-12 else (99.0 if gp > 0 else 0.0)
        return {
            "n": int(len(rs)),
            "win_rate": float(np.mean(rs > 0.0)),
            "e_r": float(np.mean(rs)),
            "pf": float(pf),
            "sum_r": float(np.sum(rs)),
        }

    longs = [t for t in trades if t.direction == 1]
    shorts = [t for t in trades if t.direction == -1]
    tech = [t for t in trades if t.symbol in US_TECH_SET]
    non_tech = [t for t in trades if t.symbol in US_NON_TECH_SET]

    out = {
        "all": _stats(trades),
        "long": _stats(longs),
        "short": _stats(shorts),
    }
    if tech or non_tech:
        out["tech"] = _stats(tech)
        out["non_tech"] = _stats(non_tech)
    return out
