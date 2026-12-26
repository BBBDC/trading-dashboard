"""
evolution.py
============
Quality-Diversity MAP-Elites Self-Improvement Engine & True Nested Walk-Forward Evaluator (v2.0).

Implements EVERY Opus v2.0 anti-overfitting & anti-starvation guarantee:
1. 16 MAP-Elites cells (up to 8 families x 2 holding horizons), pre-registered budget <= 1,000 unique genomes/fold.
2. Embedded Plateau Fitness: J(g) = 0.5 * Median_{g' in N(g)} SR_alpha(g') + 0.5 * CVaR_{40%}(shrunk_SR_f) - lambda_f * N_filters
   computed at 1.5x costs!
3. Filter-Add mutations MUST pass the day-blocked Random-Thinning Test (95th percentile, 1,000 draws) AND pass-rate >= 40%!
4. Immutable Trial Ledger logs EVERY unique genome (feasible AND infeasible) + its daily alpha return vector.
5. True Nested Walk-Forward: runs the ENTIRE search from scratch inside each outer training window (with Purge + Embargo),
   evaluates the winning champion ONCE on the outer test fold, and concatenates ONLY outer test curves as true OOS!
6. Runs all 6 Champion Gates (G1-G6) including Circular Signal-Shift Placebo (1,000 shifts), Max-Stat Block Bootstrap (WRC),
   2x Cost + Carry Stress, PBO (CSCV S=16), and DSR Diagnostics -> assigns Stage A / B / C!
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import (
    CostModel,
    DEFAULT_MAXSTAT_BLOCK_DAYS,
    DEFAULT_MAXSTAT_BOOTSTRAPS,
    DEFAULT_MAX_UNIQUE_GENOMES_PER_FOLD,
    DEFAULT_PLACEBO_SHIFTS,
    DEFAULT_RANDOM_THINNING_DRAWS,
    ExperimentSchedule,
    MAX_HOLD_BARS,
    OuterFold,
    get_cost_model,
)
from .data_loader import MarketBundle
from .engine import PortfolioSimResult, simulate_bundle
from .genome import (
    StrategyGenome,
    crossover_genomes,
    default_seed_genomes,
    generate_plateau_neighbors,
    genome_seed,
    mutate_genome,
    random_immigrant,
)
from .metrics import (
    FeasibilityReport,
    annualized_sharpe,
    cluster_episodes,
    complexity_lambda,
    compute_alpha_returns,
    compute_dsr_diagnostic,
    compute_inner_fold_cvar_sr,
    compute_pbo_cscv,
    evaluate_feasibility,
    max_drawdown_from_returns,
    max_stat_block_bootstrap,
    non_annualized_sharpe,
    random_thinning_test,
    summarize_trades_breakdown,
)
from .strategies import FeatureCache, build_filtered_signals


@dataclass
class GenomeEvalRecord:
    genome: StrategyGenome
    sr_alpha_15x: float
    beta_train: float
    cvar40_sr: float
    plateau_median_sr: float
    complexity_pen: float
    fitness: float
    feasibility: FeasibilityReport
    daily_alpha_15x: np.ndarray
    daily_days: np.ndarray
    breakdown: Dict
    sim_15x: Optional[PortfolioSimResult] = None
    thinning_passed: Optional[bool] = None
    mutation_origin: str = "SEED"

    def rank_key(self) -> Tuple[int, float]:
        """Feasible genomes always outrank infeasible ones; infeasible ranked by negative violation."""
        if self.feasibility.is_feasible:
            return (1, float(self.fitness))
        return (0, -float(self.feasibility.violation_score) + 0.05 * float(self.sr_alpha_15x))


class FoldEvaluator:
    """
    Fast, cached, deterministic evaluator for a single training window [train_start_ts, train_end_ts].
    Maintains the immutable trial ledger of EVERY unique genome evaluated (including plateau neighbors!).
    """

    def __init__(
        self,
        bundle: MarketBundle,
        feature_caches: Dict[str, FeatureCache],
        eval_start_ts: int,
        eval_end_ts: int,
        run_id: str,
        max_unique_genomes: int = DEFAULT_MAX_UNIQUE_GENOMES_PER_FOLD,
        cost_scale: float = 1.5,
        n_thinning_draws: int = DEFAULT_RANDOM_THINNING_DRAWS,
    ):
        self.bundle = bundle
        self.feature_caches = feature_caches
        self.eval_start_ts = int(eval_start_ts)
        self.eval_end_ts = int(eval_end_ts)
        self.run_id = run_id
        self.max_unique_genomes = int(max_unique_genomes)
        self.cost_model = get_cost_model(bundle.asset_class, scale=cost_scale)
        self.ann_factor = 365.0 if bundle.asset_class.upper() == "CRYPTO" else 252.0
        self.t_years = max(0.5, (self.eval_end_ts - self.eval_start_ts) / (86400.0 * 365.25))
        self.lambda_f = complexity_lambda(self.t_years, m_filters=5, rho_hat=0.80)
        self.n_thinning_draws = int(n_thinning_draws)

        # Immutable ledger: genome_hash -> (GenomeEvalRecord base, full_evaluated_bool)
        self.base_cache: Dict[str, GenomeEvalRecord] = {}
        self.full_cache: Dict[str, GenomeEvalRecord] = {}
        self.trial_order: List[str] = []

    @property
    def n_unique_evaluated(self) -> int:
        return len(self.base_cache)

    def budget_exhausted(self) -> bool:
        return self.n_unique_evaluated >= self.max_unique_genomes

    def _simulate_genome(self, g: StrategyGenome, cost_model: Optional[CostModel] = None) -> Tuple[PortfolioSimResult, float]:
        cm = cost_model or self.cost_model
        sigs: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        pass_fracs: List[float] = []
        for sym, fc in self.feature_caches.items():
            e_sig, x_sig, pf = build_filtered_signals(fc, g.family, g.p1, g.p2, g.filters)
            sigs[sym] = (e_sig, x_sig)
            pass_fracs.append(pf)
        avg_pass = float(np.mean(pass_fracs)) if pass_fracs else 1.0
        sim = simulate_bundle(
            bundle=self.bundle,
            signals_by_sym=sigs,
            cost_model=cm,
            sl_atr_mult=g.sl_atr_mult,
            exit_mode=g.exit_mode,
            exit_param=g.exit_param,
            max_hold=g.max_hold_bars(self.bundle.tf),
            eval_start_ts=self.eval_start_ts,
            eval_end_ts=self.eval_end_ts,
            eod_flat_min=g.eod_flat_min(self.bundle.asset_class, self.bundle.tf),
        )
        return sim, avg_pass

    def evaluate_base(self, g: StrategyGenome, origin: str = "BASE") -> Optional[GenomeEvalRecord]:
        """Evaluate a single genome without plateau expansion; logged in immutable trial ledger."""
        gh = g.genome_hash
        if gh in self.base_cache:
            return self.base_cache[gh]
        if self.budget_exhausted():
            return None

        sim, pass_frac = self._simulate_genome(g)
        alpha, beta = compute_alpha_returns(sim.daily_net_ret, sim.daily_bm_ret, sim.daily_rf_ret)
        sr_a = annualized_sharpe(alpha, self.ann_factor)
        ep_exec = cluster_episodes(sim.trades_executed)
        cvar40, _ = compute_inner_fold_cvar_sr(sim, ep_exec, self.ann_factor)
        feas = evaluate_feasibility(
            sim, self.bundle.asset_class, self.bundle.tf, self.t_years,
            filter_pass_frac=pass_frac, is_outer_fold=False,
        )
        c_pen = self.lambda_f * float(g.effective_n_filters)
        # Provisional fitness before plateau expansion
        prov_fit = 0.5 * sr_a + 0.5 * cvar40 - c_pen
        rec = GenomeEvalRecord(
            genome=g,
            sr_alpha_15x=float(sr_a),
            beta_train=float(beta),
            cvar40_sr=float(cvar40),
            plateau_median_sr=float(sr_a),
            complexity_pen=float(c_pen),
            fitness=float(prov_fit),
            feasibility=feas,
            daily_alpha_15x=alpha,
            daily_days=sim.days,
            breakdown=summarize_trades_breakdown(sim.trades_executed),
            sim_15x=sim,
            mutation_origin=origin,
        )
        self.base_cache[gh] = rec
        self.trial_order.append(gh)
        return rec

    def evaluate_full_with_plateau(
        self,
        g: StrategyGenome,
        origin: str = "EVOLVE",
        parent_for_thinning: Optional[GenomeEvalRecord] = None,
    ) -> Optional[GenomeEvalRecord]:
        """
        Evaluate genome `g`, enforce Random-Thinning Gate if it added a filter,
        and compute exact embedded Plateau Fitness over ±1-step neighbors (Opus §6.5).
        Neighbors count toward the pre-registered unique genome budget!
        """
        gh = g.genome_hash
        if gh in self.full_cache:
            return self.full_cache[gh]

        rec = self.evaluate_base(g, origin=origin)
        if rec is None:
            return None

        # Random-Thinning Gate for filter additions (Opus §2.2 & §6.6)
        if parent_for_thinning is not None and len(g.filters) > len(parent_for_thinning.genome.filters):
            par_eps = cluster_episodes(parent_for_thinning.sim_15x.trades_executed) if parent_for_thinning.sim_15x else []
            ch_eps = cluster_episodes(rec.sim_15x.trades_executed) if rec.sim_15x else []
            seed = genome_seed(self.run_id, gh)
            passed, q, ch_er, p95_er = random_thinning_test(par_eps, ch_eps, seed=seed, n_draws=self.n_thinning_draws)
            rec.thinning_passed = passed
            if not passed:
                rec.feasibility.is_feasible = False
                rec.feasibility.violation_score += 1.0
                rec.feasibility.reasons.append(f"thinning_fail(q={q:.2f},er={ch_er:.3f}<=p95={p95_er:.3f})")

        # Only spend neighbor budget if genome is feasible OR close to feasible (violation < 0.75)
        if rec.feasibility.is_feasible or rec.feasibility.violation_score < 0.75:
            neighbors = generate_plateau_neighbors(g)
            srs = [rec.sr_alpha_15x]
            for nb in neighbors:
                if self.budget_exhausted():
                    break
                nb_rec = self.evaluate_base(nb, origin="PLATEAU_NB")
                if nb_rec is not None:
                    srs.append(nb_rec.sr_alpha_15x)
            med_sr = float(np.median(srs))
            rec.plateau_median_sr = med_sr
            rec.fitness = float(0.5 * med_sr + 0.5 * rec.cvar40_sr - rec.complexity_pen)

        # Free heavy sim object on non-top cache items only if memory constrained? Keep light for now.
        self.full_cache[gh] = rec
        return rec

    def get_trial_alpha_matrix(self) -> Tuple[np.ndarray, List[str]]:
        """Return aligned (N_trials, T_days) daily alpha matrix across ALL evaluated genomes in ledger."""
        if not self.trial_order:
            return np.empty((0, 0), dtype=np.float64), []
        # Find common day union
        all_days_set = set()
        for gh in self.trial_order:
            d = self.base_cache[gh].daily_days
            if len(d) > 0:
                all_days_set.update(d.tolist())
        if not all_days_set:
            return np.empty((0, 0), dtype=np.float64), []
        days = np.array(sorted(all_days_set), dtype=np.int32)
        mat = np.zeros((len(self.trial_order), len(days)), dtype=np.float64)
        for r_i, gh in enumerate(self.trial_order):
            rec = self.base_cache[gh]
            if len(rec.daily_days) > 0:
                pos = np.searchsorted(days, rec.daily_days)
                mat[r_i, pos] = rec.daily_alpha_15x
        return mat, list(self.trial_order)


# ---------------------------------------------------------------------------
# Circular Signal-Shift Placebo Test (Opus §6.7 G3)
# ---------------------------------------------------------------------------

def run_circular_shift_placebo(
    bundle: MarketBundle,
    feature_caches: Dict[str, FeatureCache],
    g: StrategyGenome,
    eval_start_ts: int,
    eval_end_ts: int,
    cost_model: CostModel,
    fixed_beta: Optional[float] = None,
    n_shifts: int = DEFAULT_PLACEBO_SHIFTS,
    seed: int = 12345,
) -> Dict:
    """
    Synchronized circular shift of entry signals across ALL assets (same relative shift fraction),
    re-simulating exits realistically under identical SL/TP/Trail/Cost rules (Opus §6.7 G3)!
    """
    ann_factor = 365.0 if bundle.asset_class.upper() == "CRYPTO" else 252.0
    raw_sigs: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for sym, fc in feature_caches.items():
        e_sig, x_sig, _ = build_filtered_signals(fc, g.family, g.p1, g.p2, g.filters)
        raw_sigs[sym] = (e_sig, x_sig)

    # Real run
    real_sim = simulate_bundle(
        bundle, raw_sigs, cost_model, g.sl_atr_mult, g.exit_mode, g.exit_param,
        g.max_hold_bars(bundle.tf), eval_start_ts, eval_end_ts,
        eod_flat_min=g.eod_flat_min(bundle.asset_class, bundle.tf),
    )
    real_alpha, beta_est = compute_alpha_returns(
        real_sim.daily_net_ret, real_sim.daily_bm_ret, real_sim.daily_rf_ret, fixed_beta=fixed_beta
    )
    real_sr = annualized_sharpe(real_alpha, ann_factor)

    # Pre-identify eval slice indices per asset so we shift strictly within the evaluation window
    eval_slices: Dict[str, Tuple[int, int]] = {}
    for sym, bars in bundle.assets.items():
        idx = np.nonzero((bars.t_open >= eval_start_ts) & (bars.t_close <= eval_end_ts))[0]
        if len(idx) >= 20:
            eval_slices[sym] = (int(idx[0]), int(idx[-1]))

    rng = np.random.default_rng(seed)
    # Draw synchronized fractional shifts in [0.05, 0.95] so shifts never land on 0
    shift_fracs = rng.uniform(0.05, 0.95, size=n_shifts)
    null_srs = np.empty(n_shifts, dtype=np.float64)

    for k in range(n_shifts):
        frac = float(shift_fracs[k])
        shifted_sigs: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        for sym, (e_sig, x_sig) in raw_sigs.items():
            if sym not in eval_slices:
                shifted_sigs[sym] = (e_sig, x_sig)
                continue
            s0, s1 = eval_slices[sym]
            seg_len = s1 - s0 + 1
            sh = max(1, int(round(frac * seg_len))) % seg_len
            e_copy = e_sig.copy()
            x_copy = x_sig.copy()
            e_copy[s0:s1 + 1] = np.roll(e_sig[s0:s1 + 1], sh)
            x_copy[s0:s1 + 1] = np.roll(x_sig[s0:s1 + 1], sh)
            shifted_sigs[sym] = (e_copy, x_copy)

        sim_k = simulate_bundle(
            bundle, shifted_sigs, cost_model, g.sl_atr_mult, g.exit_mode, g.exit_param,
            g.max_hold_bars(bundle.tf), eval_start_ts, eval_end_ts,
            eod_flat_min=g.eod_flat_min(bundle.asset_class, bundle.tf),
        )
        a_k, _ = compute_alpha_returns(
            sim_k.daily_net_ret, sim_k.daily_bm_ret, sim_k.daily_rf_ret, fixed_beta=beta_est
        )
        null_srs[k] = annualized_sharpe(a_k, ann_factor)

    p95 = float(np.quantile(null_srs, 0.95))
    p_val = float((1 + np.sum(null_srs >= real_sr)) / (n_shifts + 1))
    return {
        "real_sr_alpha": float(real_sr),
        "placebo_median_sr": float(np.median(null_srs)),
        "placebo_p95_sr": p95,
        "placebo_p_value": p_val,
        "passed_g3": bool(real_sr > p95 and real_sr > 0.0),
        "n_shifts": int(n_shifts),
    }


# ---------------------------------------------------------------------------
# MAP-Elites Search inside a Single Training Fold
# ---------------------------------------------------------------------------

def run_map_elites_fold(
    bundle: MarketBundle,
    feature_caches: Dict[str, FeatureCache],
    families: List[str],
    eval_start_ts: int,
    eval_end_ts: int,
    run_id: str,
    max_unique_genomes: int = DEFAULT_MAX_UNIQUE_GENOMES_PER_FOLD,
    n_generations: int = 12,
    children_per_gen: int = 24,
    n_thinning_draws: int = DEFAULT_RANDOM_THINNING_DRAWS,
    checkpoint_path: Optional[Path] = None,
) -> Tuple[Dict[Tuple[str, str], GenomeEvalRecord], FoldEvaluator, Optional[GenomeEvalRecord]]:
    """
    Run deterministic Quality-Diversity MAP-Elites search strictly inside [eval_start_ts, eval_end_ts].
    Archive has at most 16 cells (len(families) x 2 horizons).
    """
    evaluator = FoldEvaluator(
        bundle=bundle,
        feature_caches=feature_caches,
        eval_start_ts=eval_start_ts,
        eval_end_ts=eval_end_ts,
        run_id=run_id,
        max_unique_genomes=max_unique_genomes,
        cost_scale=1.5,
        n_thinning_draws=n_thinning_draws,
    )
    rng = np.random.default_rng(genome_seed(run_id, f"map_elites_{eval_start_ts}_{eval_end_ts}"))
    archive: Dict[Tuple[str, str], GenomeEvalRecord] = {}

    def _consider(rec: Optional[GenomeEvalRecord]) -> None:
        if rec is None:
            return
        cell = rec.genome.cell_key
        if cell not in archive or rec.rank_key() > archive[cell].rank_key():
            archive[cell] = rec

    # Generation 0: Clean zero-filter baseline seeds across all cells
    for seed_g in default_seed_genomes(families):
        if evaluator.budget_exhausted():
            break
        rec = evaluator.evaluate_full_with_plateau(seed_g, origin="SEED_GEN0")
        _consider(rec)

    # Evolutionary generations
    for gen in range(1, n_generations + 1):
        if evaluator.budget_exhausted():
            break
        elites = list(archive.values())
        if not elites:
            break

        # Sort elites by rank_key so sampling leans toward better cells while keeping diversity
        elites.sort(key=lambda r: r.rank_key(), reverse=True)
        for _ in range(children_per_gen):
            if evaluator.budget_exhausted():
                break
            u = float(rng.random())
            if u < 0.70:
                # Mutate an elite (uniform across cells to preserve diversity!)
                parent = elites[int(rng.integers(0, len(elites)))]
                child_g, m_type = mutate_genome(parent.genome, rng)
                rec = evaluator.evaluate_full_with_plateau(
                    child_g,
                    origin=f"G{gen}_{m_type}",
                    parent_for_thinning=parent if m_type == "FILTER_ADD" else None,
                )
                _consider(rec)
            elif u < 0.90 and len(elites) >= 2:
                # Modular crossover within same family or across families (keeps entry of A, exit of B)
                a = elites[int(rng.integers(0, len(elites)))]
                b = elites[int(rng.integers(0, len(elites)))]
                child_g = crossover_genomes(a.genome, b.genome, rng)
                rec = evaluator.evaluate_full_with_plateau(child_g, origin=f"G{gen}_XOVER")
                _consider(rec)
            else:
                # Random low-complexity immigrant
                imm_g = random_immigrant(families, rng)
                rec = evaluator.evaluate_full_with_plateau(imm_g, origin=f"G{gen}_IMMIGRANT")
                _consider(rec)

        if checkpoint_path is not None:
            checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
            ckpt = {
                "run_id": run_id,
                "gen": gen,
                "n_unique": evaluator.n_unique_evaluated,
                "n_feasible_cells": sum(1 for r in archive.values() if r.feasibility.is_feasible),
                "top_cell": max(archive.values(), key=lambda r: r.rank_key()).genome.to_dict() if archive else None,
            }
            checkpoint_path.write_text(json.dumps(ckpt, indent=2))

    # P0 Fix (Opus Audit Runde 1): Only crown a champion if FEASIBLE AND plateau_median_sr > 0.0!
    valid_champs = [
        r for r in archive.values()
        if r.feasibility.is_feasible and r.plateau_median_sr > 0.0
    ]
    best_champ = max(valid_champs, key=lambda r: r.rank_key()) if valid_champs else None
    return archive, evaluator, best_champ


# ---------------------------------------------------------------------------
# True Nested Walk-Forward Pipeline + 6 Champion Gates (Opus §6.3 & §6.7)
# ---------------------------------------------------------------------------

def _additive_leg_sr_alpha(
    bundle: MarketBundle,
    sim: PortfolioSimResult,
    ann_factor: float,
) -> Tuple[float, float, float]:
    """
    Exact daily additive leg attribution (Opus Audit Runde 2 §0):
    Decomposes the ACTUAL executed trades' daily MTM PnL into Long PnL + Short PnL == Portfolio PnL,
    then applies linear OLS beta-neutralization so:
        alpha_L[t] + alpha_S[t] == alpha_total[t]  (to < 1e-12 every day!)
    Returns (long_sr_alpha, short_sr_alpha, max_abs_additivity_error).
    """
    from .engine import _attribute_asset_trades_to_days

    n_days = len(sim.days)
    if n_days < 5:
        return 0.0, 0.0, 0.0
    n_assets = max(1, len(bundle.assets))
    long_pnl = np.zeros(n_days, dtype=np.float64)
    short_pnl = np.zeros(n_days, dtype=np.float64)

    for direction, target_arr in ((1, long_pnl), (-1, short_pnl)):
        by_sym: Dict[str, List] = {}
        for tr in sim.trades_executed:
            if tr.direction == direction:
                by_sym.setdefault(tr.symbol, []).append(tr)
        for sym, trs in by_sym.items():
            bars = bundle.assets[sym]
            w_sec = bundle.weights.get(sym, 1.0 / n_assets) * n_assets
            idx_pos = np.searchsorted(sim.days, bars.day_id)
            valid_pos = (idx_pos < n_days) & (sim.days[np.minimum(idx_pos, n_days - 1)] == bars.day_id)
            bar_day_pos = np.where(valid_pos, idx_pos, -1).astype(np.int32)
            _attribute_asset_trades_to_days(
                bars.c, bar_day_pos,
                np.array([t.entry_idx for t in trs], dtype=np.int32),
                np.array([t.exit_idx for t in trs], dtype=np.int32),
                np.array([t.entry_price for t in trs], dtype=np.float64),
                np.array([t.exit_price for t in trs], dtype=np.float64),
                np.array([t.direction for t in trs], dtype=np.float64),
                np.array([t.fee_cost_frac for t in trs], dtype=np.float64),
                np.array([t.carry_cost_frac for t in trs], dtype=np.float64),
                np.array([t.notional_weight * w_sec for t in trs], dtype=np.float64),
                target_arr,
            )

    # Split r_f 50/50 across Long and Short legs so (y_L - 0.5*rf) + (y_S - 0.5*rf) == (net - rf)
    half_rf = 0.5 * sim.daily_rf_ret
    bm_ex = sim.daily_bm_ret - sim.daily_rf_ret
    tot_ex = (long_pnl + short_pnl) - sim.daily_rf_ret
    l_ex = long_pnl - half_rf
    s_ex = short_pnl - half_rf

    from .metrics import estimate_beta
    beta_tot = estimate_beta(tot_ex, bm_ex)
    beta_l = estimate_beta(l_ex, bm_ex)
    beta_s = estimate_beta(s_ex, bm_ex)
    alpha_tot = tot_ex - beta_tot * bm_ex
    alpha_l = l_ex - beta_l * bm_ex
    alpha_s = s_ex - beta_s * bm_ex
    err = float(np.max(np.abs((alpha_l + alpha_s) - alpha_tot)))
    return float(annualized_sharpe(alpha_l, ann_factor)), float(annualized_sharpe(alpha_s, ann_factor)), err


def evaluate_genome_on_window(
    bundle: MarketBundle,
    feature_caches: Dict[str, FeatureCache],
    g: StrategyGenome,
    start_ts: int,
    end_ts: int,
    cost_scale: float = 1.0,
    fixed_beta: Optional[float] = None,
    benchmark_20bp: bool = False,
    compute_dir_sr: bool = False,
) -> Dict:
    cm = get_cost_model(bundle.asset_class, scale=cost_scale, benchmark_20bp=benchmark_20bp)
    ann_factor = 365.0 if bundle.asset_class.upper() == "CRYPTO" else 252.0
    sigs = {}
    for sym, fc in feature_caches.items():
        e_sig, x_sig, _ = build_filtered_signals(fc, g.family, g.p1, g.p2, g.filters)
        sigs[sym] = (e_sig, x_sig)
    sim = simulate_bundle(
        bundle, sigs, cm, g.sl_atr_mult, g.exit_mode, g.exit_param,
        g.max_hold_bars(bundle.tf), start_ts, end_ts,
        eod_flat_min=g.eod_flat_min(bundle.asset_class, bundle.tf),
    )
    alpha, beta = compute_alpha_returns(sim.daily_net_ret, sim.daily_bm_ret, sim.daily_rf_ret, fixed_beta=fixed_beta)
    sr_a = annualized_sharpe(alpha, ann_factor)
    sr_raw = annualized_sharpe(sim.daily_net_ret - sim.daily_rf_ret, ann_factor)
    mdd = max_drawdown_from_returns(sim.daily_net_ret)
    eps = cluster_episodes(sim.trades_executed)
    out = {
        "sim": sim,
        "alpha": alpha,
        "beta": float(beta),
        "sr_alpha": float(sr_a),
        "sr_excess": float(sr_raw),
        "max_dd": float(mdd),
        "n_trades_exec": len(sim.trades_executed),
        "n_episodes_exec": len(eps),
        "e_r": float(np.mean([t.net_r for t in sim.trades_executed])) if sim.trades_executed else 0.0,
        "breakdown": summarize_trades_breakdown(sim.trades_executed),
    }
    if compute_dir_sr:
        l_sr, s_sr, add_err = _additive_leg_sr_alpha(bundle, sim, ann_factor)
        out["long_sr_alpha"] = round(l_sr, 4)
        out["short_sr_alpha"] = round(s_sr, 4)
        out["leg_additivity_err"] = add_err
    return out


def run_nested_wfa_experiment(
    bundle_zone1: MarketBundle,
    schedule: ExperimentSchedule,
    families: List[str],
    run_id: str,
    max_unique_per_fold: int = DEFAULT_MAX_UNIQUE_GENOMES_PER_FOLD,
    n_generations: int = 12,
    children_per_gen: int = 24,
    n_placebo_shifts: int = DEFAULT_PLACEBO_SHIFTS,
    n_maxstat_boot: int = DEFAULT_MAXSTAT_BOOTSTRAPS,
    n_thinning_draws: int = DEFAULT_RANDOM_THINNING_DRAWS,
    bundle_replication: Optional[MarketBundle] = None,
    checkpoint_dir: Optional[Path] = None,
    g1_null_p95_floor: float = 0.25,
) -> Dict:
    """
    Full Opus v2.0 Nested Walk-Forward Evolution & Gate Verification:
    1. Physically verifies Zone-1 bundle contains ZERO rows past schedule.zone1_end_ts!
    2. For each outer fold (with Purge + Embargo), runs MAP-Elites from scratch on training,
       freezes the champion + beta_train, and measures ONCE on the outer test fold.
    3. Concatenates outer test folds -> true Nested OOS curve (Gate G1).
    4. Runs final Zone-1 evolution to obtain the deployable champion & full Trial Ledger,
       then executes Gates G2 (Max-Stat Bootstrap), G3 (Circular-Shift Placebo),
       G4 (2x Cost + Carry Stress), G5 (PBO CSCV S=16), DSR diagnostics, and optional G6 (Grade-B Replication).
    """
    t0 = time.time()
    # Physical firewall check
    for sym, b in bundle_zone1.assets.items():
        if len(b) > 0:
            assert int(b.t_close[-1]) <= schedule.zone1_end_ts, (
                f"FIREWALL VIOLATION: {sym} has t_close={b.t_close[-1]} > zone1_end={schedule.zone1_end_ts}"
            )

    ann_factor = 365.0 if bundle_zone1.asset_class.upper() == "CRYPTO" else 252.0
    tf_sec = 86400 if bundle_zone1.tf == "1d" else 3600
    max_hold_worst = MAX_HOLD_BARS[bundle_zone1.tf]["SWING_HOLD"]
    purge_sec = (max_hold_worst + 1) * tf_sec
    embargo_sec = schedule.embargo_days * 86400

    # Precompute causal FeatureCache ONCE on Zone-1 bundle (indicators strictly causal!)
    fc_z1 = {sym: FeatureCache(bars) for sym, bars in bundle_zone1.assets.items()}

    # ------------------------------------------------------------------
    # STEP A: Nested Outer Walk-Forward Folds (True OOS)
    # ------------------------------------------------------------------
    outer_fold_reports: List[Dict] = []
    oos_days_parts: List[np.ndarray] = []
    oos_alpha_parts: List[np.ndarray] = []
    oos_net_parts: List[np.ndarray] = []

    for fold in schedule.outer_folds:
        # Enforce Purge before outer test start & Embargo on test start
        eff_train_end = fold.train_end_ts - purge_sec
        eff_test_start = fold.test_start_ts + embargo_sec
        ckpt = (checkpoint_dir / f"{run_id}_{fold.name}.json") if checkpoint_dir else None

        archive_f, eval_f, champ_f = run_map_elites_fold(
            bundle=bundle_zone1,
            feature_caches=fc_z1,
            families=families,
            eval_start_ts=fold.train_start_ts,
            eval_end_ts=eff_train_end,
            run_id=f"{run_id}_{fold.name}",
            max_unique_genomes=max_unique_per_fold,
            n_generations=n_generations,
            children_per_gen=children_per_gen,
            n_thinning_draws=n_thinning_draws,
            checkpoint_path=ckpt,
        )

        if champ_f is None:
            outer_fold_reports.append({
                "fold": fold.name,
                "status": "NO_CHAMPION",
                "n_unique_trials": eval_f.n_unique_evaluated,
                "train_feasible": False,
                "oos_sr_alpha": 0.0,
                "oos_trades": 0,
            })
            continue

        # Measure frozen champion ONCE on outer test fold at 1.0x realistic costs & beta_train
        oos_eval = evaluate_genome_on_window(
            bundle_zone1, fc_z1, champ_f.genome,
            start_ts=eff_test_start, end_ts=fold.test_end_ts,
            cost_scale=1.0, fixed_beta=champ_f.beta_train,
        )
        oos_days_parts.append(oos_eval["sim"].days)
        oos_alpha_parts.append(oos_eval["alpha"])
        oos_net_parts.append(oos_eval["sim"].daily_net_ret)

        outer_fold_reports.append({
            "fold": fold.name,
            "status": "OK",
            "n_unique_trials": eval_f.n_unique_evaluated,
            "train_feasible": champ_f.feasibility.is_feasible,
            "train_fitness": champ_f.fitness,
            "train_sr_alpha_15x": champ_f.sr_alpha_15x,
            "train_beta": champ_f.beta_train,
            "champion_genome": champ_f.genome.to_dict(),
            "oos_sr_alpha": oos_eval["sr_alpha"],
            "oos_sr_excess": oos_eval["sr_excess"],
            "oos_max_dd": oos_eval["max_dd"],
            "oos_trades": oos_eval["n_trades_exec"],
            "oos_episodes": oos_eval["n_episodes_exec"],
            "oos_e_r": oos_eval["e_r"],
            "oos_breakdown": oos_eval["breakdown"],
        })

    # Concatenate outer OOS curves
    if oos_alpha_parts:
        oos_alpha_cat = np.concatenate(oos_alpha_parts)
        oos_net_cat = np.concatenate(oos_net_parts)
        oos_sr_cat = annualized_sharpe(oos_alpha_cat, ann_factor)
        oos_mdd_cat = max_drawdown_from_returns(oos_net_cat)
    else:
        oos_alpha_cat = np.empty(0, dtype=np.float64)
        oos_sr_cat = 0.0
        oos_mdd_cat = 0.0

    pos_folds = sum(1 for r in outer_fold_reports if r.get("status") == "OK" and r.get("oos_sr_alpha", -1.0) > 0.0)
    req_pos_folds = max(1, len(schedule.outer_folds) - 1)  # 3/4 for US, 2/3 for Crypto

    # ------------------------------------------------------------------
    # STEP B: Final Full Zone-1 Evolution & Gates G2, G3, G4, G5, DSR
    # ------------------------------------------------------------------
    ckpt_final = (checkpoint_dir / f"{run_id}_ZONE1_FINAL.json") if checkpoint_dir else None
    archive_z1, eval_z1, champ_z1 = run_map_elites_fold(
        bundle=bundle_zone1,
        feature_caches=fc_z1,
        families=families,
        eval_start_ts=schedule.zone1_start_ts,
        eval_end_ts=schedule.zone1_end_ts,
        run_id=f"{run_id}_ZONE1_FINAL",
        max_unique_genomes=max_unique_per_fold,
        n_generations=n_generations,
        children_per_gen=children_per_gen,
        n_thinning_draws=n_thinning_draws,
        checkpoint_path=ckpt_final,
    )

    archive_summary = [
        {
            "cell": list(k),
            "feasible": r.feasibility.is_feasible,
            "violation": round(r.feasibility.violation_score, 3),
            "fitness": round(r.fitness, 4),
            "sr_alpha_15x": round(r.sr_alpha_15x, 4),
            "plateau_med_sr": round(r.plateau_median_sr, 4),
            "cvar40_sr": round(r.cvar40_sr, 4),
            "n_eff_ep": round(r.feasibility.n_eff_episodes, 1),
            "ep_per_yr": round(r.feasibility.exec_episodes_per_year, 1),
            "genome": r.genome.to_dict(),
            "breakdown": r.breakdown,
        }
        for k, r in sorted(archive_z1.items(), key=lambda kv: kv[1].rank_key(), reverse=True)
    ]

    if champ_z1 is None:
        return {
            "run_id": run_id,
            "setup_id": schedule.setup_id,
            "asset_class": bundle_zone1.asset_class,
            "tf": bundle_zone1.tf,
            "data_sha256": bundle_zone1.data_sha256,
            "n_assets": len(bundle_zone1.assets),
            "stage": "NO_CHAMPION",
            "reason": "No feasible genome with plateau_median_sr > 0.0 in Zone 1",
            "elapsed_sec": round(time.time() - t0, 2),
            "gates": {
                "G1_nested_oos": {
                    "passed": False,
                    "concat_oos_sr_alpha": round(oos_sr_cat, 4),
                    "concat_oos_max_dd": round(oos_mdd_cat, 4),
                    "pos_folds": pos_folds,
                    "total_folds": len(schedule.outer_folds),
                    "required_pos_folds": req_pos_folds,
                    "g1_null_p95_floor": g1_null_p95_floor,
                    "family_match_folds": 0,
                    "identity_consistent": False,
                },
            },
            "outer_folds": outer_fold_reports,
            "archive_top16": archive_summary,
        }

    # P0 Fix (Opus Audit Runde 1): Champion-Identity Check in G1 (>= 2/3 of outer folds chose champion's family)
    n_outer = len(schedule.outer_folds)
    req_identity_folds = max(1, int(math.ceil((2.0 / 3.0) * n_outer)))
    family_match_folds = sum(
        1 for r in outer_fold_reports
        if r.get("status") == "OK" and r.get("champion_genome", {}).get("family") == champ_z1.genome.family
    )
    identity_ok = family_match_folds >= req_identity_folds
    g1_pass = bool(oos_sr_cat > g1_null_p95_floor and pos_folds >= req_pos_folds and identity_ok)

    # Gate G2: Max-Stat Block Bootstrap over ENTIRE Zone-1 Trial Ledger
    trial_mat, trial_hashes = eval_z1.get_trial_alpha_matrix()
    champ_idx = trial_hashes.index(champ_z1.genome.genome_hash)
    g2_p, g2_sr_na, g2_p95 = max_stat_block_bootstrap(
        trial_mat, champ_idx,
        seed=genome_seed(run_id, "maxstat_g2"),
        block_len=DEFAULT_MAXSTAT_BLOCK_DAYS,
        n_boot=n_maxstat_boot,
    )
    g2_pass = bool(g2_p < 0.05)

    # Gate G3 (Fixed-Genome Diagnostic at 1.5x costs — Opus P0 #5)
    cm_15x = get_cost_model(bundle_zone1.asset_class, scale=1.5)
    g3_res = run_circular_shift_placebo(
        bundle_zone1, fc_z1, champ_z1.genome,
        schedule.zone1_start_ts, schedule.zone1_end_ts,
        cost_model=cm_15x, fixed_beta=champ_z1.beta_train,
        n_shifts=n_placebo_shifts,
        seed=genome_seed(run_id, "placebo_g3"),
    )
    g3_res["diagnostic_note"] = "Fixed-genome circular-shift at 1.5x costs (selection not re-simulated; see G2 & Null Cal)"
    g3_pass = bool(g3_res["passed_g3"])

    # Gate G4: 2x Cost + Carry Stress (E[R] > 0)
    g4_eval = evaluate_genome_on_window(
        bundle_zone1, fc_z1, champ_z1.genome,
        schedule.zone1_start_ts, schedule.zone1_end_ts,
        cost_scale=2.0, fixed_beta=champ_z1.beta_train,
    )
    g4_pass = bool(g4_eval["e_r"] > 0.0)

    # Separate Long/Short SR_alpha diagnostics on Zone 1 (1.5x costs)
    z1_dir_eval = evaluate_genome_on_window(
        bundle_zone1, fc_z1, champ_z1.genome,
        schedule.zone1_start_ts, schedule.zone1_end_ts,
        cost_scale=1.5, fixed_beta=champ_z1.beta_train, compute_dir_sr=True,
    )

    # Benchmark 20bp RT comparison run (Opus §6.8)
    bench20_eval = evaluate_genome_on_window(
        bundle_zone1, fc_z1, champ_z1.genome,
        schedule.zone1_start_ts, schedule.zone1_end_ts,
        benchmark_20bp=True, fixed_beta=champ_z1.beta_train,
    )

    # Gate G5: PBO via CSCV (S = 16) <= 0.20 (diagnostic + gate)
    pbo_val = compute_pbo_cscv(trial_mat, n_slices=16, seed=genome_seed(run_id, "pbo_g5"))
    g5_pass = bool(pbo_val <= 0.20)

    # DSR Diagnostics (report BOTH full-trial V and trimmed 5-95% V for transparent units — Opus Audit §1)
    all_na_srs = np.array([non_annualized_sharpe(trial_mat[r]) for r in range(trial_mat.shape[0])], dtype=np.float64)
    q05, q95 = (float(np.quantile(all_na_srs, 0.05)), float(np.quantile(all_na_srs, 0.95))) if len(all_na_srs) >= 10 else (-1.0, 1.0)
    trimmed_srs = all_na_srs[(all_na_srs >= q05) & (all_na_srs <= q95)]
    dsr_total, sr0_total = compute_dsr_diagnostic(champ_z1.daily_alpha_15x, all_na_srs, max(2, len(trial_hashes)))
    dsr_cluster, sr0_cluster = compute_dsr_diagnostic(champ_z1.daily_alpha_15x, all_na_srs, max(2, len(archive_z1)))
    dsr_trim, sr0_trim = compute_dsr_diagnostic(champ_z1.daily_alpha_15x, trimmed_srs, max(2, len(trial_hashes)))

    # Gate G6: Optional Replication (Grade B veto check — Opus P0 #6: MUST ALSO satisfy rep_sr_alpha > 0.0!)
    g6_report = None
    g6_pass = True
    if bundle_replication is not None:
        fc_rep = {sym: FeatureCache(bars) for sym, bars in bundle_replication.assets.items()}
        rep_eval = evaluate_genome_on_window(
            bundle_replication, fc_rep, champ_z1.genome,
            schedule.replication_start_ts, schedule.replication_end_ts,
            cost_scale=1.0, fixed_beta=champ_z1.beta_train, compute_dir_sr=True,
        )
        t_rep = len(rep_eval["alpha"])
        rng_g6 = np.random.default_rng(genome_seed(run_id, "g6_veto"))
        z1_a = champ_z1.daily_alpha_15x
        if len(z1_a) >= 40 and t_rep >= 20:
            b_srs = []
            bl = 20
            nb = int(math.ceil(t_rep / float(bl)))
            offs = np.arange(bl, dtype=np.int64)
            for _ in range(1000):
                st = rng_g6.integers(0, len(z1_a), size=nb)
                idx = ((st[:, None] + offs[None, :]) % len(z1_a)).ravel()[:t_rep]
                b_srs.append(annualized_sharpe(z1_a[idx], ann_factor))
            q10_exp = float(np.quantile(b_srs, 0.10))
        else:
            q10_exp = 0.0
        g6_pass = bool(rep_eval["sr_alpha"] > 0.0 and rep_eval["sr_alpha"] > q10_exp)
        g6_report = {
            "grade": schedule.replication_grade,
            "rep_sr_alpha": rep_eval["sr_alpha"],
            "rep_long_sr_alpha": rep_eval.get("long_sr_alpha", 0.0),
            "rep_short_sr_alpha": rep_eval.get("short_sr_alpha", 0.0),
            "rep_sr_excess": rep_eval["sr_excess"],
            "rep_max_dd": rep_eval["max_dd"],
            "rep_trades": rep_eval["n_trades_exec"],
            "rep_episodes": rep_eval["n_episodes_exec"],
            "rep_e_r": rep_eval["e_r"],
            "bootstrap_q10_veto_floor": q10_exp,
            "passed_g6": g6_pass,
            "rep_breakdown": rep_eval["breakdown"],
        }

    # Final Stage Assignment (Opus §6.7 + Runde-1 P0 Fixes)
    if champ_z1.feasibility.is_feasible and g1_pass and g2_pass and g3_pass and g4_pass and g5_pass and g6_pass:
        stage = "STAGE_A"
    elif champ_z1.feasibility.is_feasible and g1_pass and g3_pass and g4_pass and g6_pass and (g2_p < 0.20):
        stage = "STAGE_B"
    else:
        stage = "STAGE_C"

    return {
        "run_id": run_id,
        "setup_id": schedule.setup_id,
        "asset_class": bundle_zone1.asset_class,
        "tf": bundle_zone1.tf,
        "data_sha256": bundle_zone1.data_sha256,
        "n_assets": len(bundle_zone1.assets),
        "stage": stage,
        "elapsed_sec": round(time.time() - t0, 2),
        "zone1_champion": {
            "genome": champ_z1.genome.to_dict(),
            "feasible": champ_z1.feasibility.is_feasible,
            "feasibility_reasons": champ_z1.feasibility.reasons,
            "fitness": round(champ_z1.fitness, 4),
            "sr_alpha_15x": round(champ_z1.sr_alpha_15x, 4),
            "long_sr_alpha_15x": z1_dir_eval.get("long_sr_alpha", 0.0),
            "short_sr_alpha_15x": z1_dir_eval.get("short_sr_alpha", 0.0),
            "plateau_median_sr": round(champ_z1.plateau_median_sr, 4),
            "cvar40_sr": round(champ_z1.cvar40_sr, 4),
            "complexity_pen": round(champ_z1.complexity_pen, 4),
            "beta_train": round(champ_z1.beta_train, 4),
            "n_episodes_exec": champ_z1.feasibility.n_episodes_exec,
            "n_eff_episodes": round(champ_z1.feasibility.n_eff_episodes, 1),
            "ep_per_yr": round(champ_z1.feasibility.exec_episodes_per_year, 1),
            "breakdown": champ_z1.breakdown,
        },
        "gates": {
            "G1_nested_oos": {
                "passed": g1_pass,
                "concat_oos_sr_alpha": round(oos_sr_cat, 4),
                "concat_oos_max_dd": round(oos_mdd_cat, 4),
                "pos_folds": pos_folds,
                "total_folds": n_outer,
                "required_pos_folds": req_pos_folds,
                "g1_null_p95_floor": g1_null_p95_floor,
                "family_match_folds": family_match_folds,
                "required_identity_folds": req_identity_folds,
                "identity_consistent": identity_ok,
            },
            "G2_maxstat_bootstrap": {
                "passed": g2_pass,
                "p_value": round(g2_p, 4),
                "n_trials_logged": len(trial_hashes),
                "champ_sr_non_ann": round(g2_sr_na, 5),
                "p95_null_sr_non_ann": round(g2_p95, 5),
            },
            "G3_fixed_genome_placebo_diag": g3_res,
            "G4_cost_2x_stress": {
                "passed": g4_pass,
                "e_r_2x": round(g4_eval["e_r"], 4),
                "sr_alpha_2x": round(g4_eval["sr_alpha"], 4),
                "trades_2x": g4_eval["n_trades_exec"],
                "bench_20bp_e_r": round(bench20_eval["e_r"], 4),
                "bench_20bp_sr_alpha": round(bench20_eval["sr_alpha"], 4),
            },
            "G5_pbo_cscv": {
                "passed": g5_pass,
                "pbo": round(pbo_val, 4),
            },
            "G6_replication": g6_report,
            "DSR_diagnostics": {
                "dsr_n_total": round(dsr_total, 4),
                "sr0_n_total": round(sr0_total, 5),
                "dsr_n_cluster": round(dsr_cluster, 4),
                "sr0_n_cluster": round(sr0_cluster, 5),
                "dsr_trimmed_5_95": round(dsr_trim, 4),
                "sr0_trimmed_5_95": round(sr0_trim, 5),
                "trial_sr_std_all": round(float(np.std(all_na_srs, ddof=1)) if len(all_na_srs) > 1 else 0.0, 5),
                "trial_sr_std_trimmed": round(float(np.std(trimmed_srs, ddof=1)) if len(trimmed_srs) > 1 else 0.0, 5),
                "inv_sqrt_T": round(1.0 / math.sqrt(max(1, len(champ_z1.daily_alpha_15x))), 5),
            },
        },
        "outer_folds": outer_fold_reports,
        "archive_top16": archive_summary,
    }
