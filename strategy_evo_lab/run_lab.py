#!/usr/bin/env python3
"""
run_lab.py
==========
Unified CLI entrypoint for Strategy Evolution Lab v2.0 (Local Raspberry Pi & Google Colab).

Examples:
  python -m strategy_evo_lab.run_lab baseline --setup US_1D --tf 1d
  python -m strategy_evo_lab.run_lab calibrate --setup US_1D --tf 1d --null-runs 6 --pos-runs 3
  python -m strategy_evo_lab.run_lab evolve --setup US_1D --tf 1d --run-id us1d_v2_r1
  python -m strategy_evo_lab.run_lab evolve --setup CRYPTO_SWING --tf 4h --run-id crypto4h_v2_r1 --colab
  python -m strategy_evo_lab.run_lab download-sip --start 2017-01-01
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import List, Optional

from .calibration import (
    generate_block_permuted_null_bundle,
    generate_planted_edge_bundle,
    run_baseline_screen,
)
from .colab_dispatcher import dispatch_job_to_colab
from .config import (
    CRYPTO_5_SYMBOLS,
    RESULTS_DIR,
    SCHEDULES,
    US_30_SYMBOLS,
    US_SURVIVORSHIP_CONTROLS,
)
from .data_loader import MarketBundle, build_market_bundle
from .evolution import run_nested_wfa_experiment
from .sip_downloader import download_sip_snapshot
from .strategies import FAMILIES_ALL, FAMILIES_SWING


def _select_symbols(asset_class: str, include_survivorship_controls: bool = False) -> List[str]:
    if asset_class.upper() == "CRYPTO":
        return list(CRYPTO_5_SYMBOLS)
    syms = list(US_30_SYMBOLS)
    if include_survivorship_controls:
        syms.extend(US_SURVIVORSHIP_CONTROLS)
    return syms


def _select_families(asset_class: str, tf: str) -> List[str]:
    if asset_class.upper() == "US" and tf in ("5m", "15m", "30m", "1h"):
        return list(FAMILIES_ALL)
    return list(FAMILIES_SWING)


def _load_bundles(setup_id: str, tf: str, with_replication: bool = False):
    sched = SCHEDULES[setup_id]
    syms = _select_symbols(sched.asset_class)
    # Zone 1 bundle PHYSICALLY strips all rows with t_close > zone1_end_ts!
    z1 = build_market_bundle(
        bundle_id=f"{setup_id}_{tf}_Z1",
        symbols=syms,
        asset_class=sched.asset_class,
        tf=tf,
        min_ts=None,
        max_ts=sched.zone1_end_ts,
    )
    rep = None
    if with_replication:
        rep = build_market_bundle(
            bundle_id=f"{setup_id}_{tf}_REP",
            symbols=syms,
            asset_class=sched.asset_class,
            tf=tf,
            min_ts=None,
            max_ts=sched.replication_end_ts,
        )
    return sched, z1, rep


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Strategy Evolution Lab v2.0")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dl = sub.add_parser("download-sip", help="Download Alpaca SIP consolidated intraday snapshot")
    p_dl.add_argument("--start", default="2017-01-01")
    p_dl.add_argument("--end", default="2026-12-02")
    p_dl.add_argument("--include-5m", action="store_true")
    p_dl.add_argument("--overwrite", action="store_true")

    p_base = sub.add_parser("baseline", help="Run Gen-0 zero-filter baselines vs Circular-Shift Placebo")
    p_base.add_argument("--setup", choices=list(SCHEDULES.keys()), required=True)
    p_base.add_argument("--tf", required=True)
    p_base.add_argument("--placebo-shifts", type=int, default=300)
    p_base.add_argument("--colab", action="store_true")

    p_cal = sub.add_parser("calibrate", help="Run Negative (Null) & Positive (Planted Edge) Lab Calibration")
    p_cal.add_argument("--setup", choices=list(SCHEDULES.keys()), required=True)
    p_cal.add_argument("--tf", required=True)
    p_cal.add_argument("--null-runs", type=int, default=5)
    p_cal.add_argument("--pos-runs", type=int, default=3)
    p_cal.add_argument("--budget", type=int, default=150)
    p_cal.add_argument("--colab", action="store_true")

    p_ev = sub.add_parser("evolve", help="Run Nested WFA MAP-Elites Evolution & 6 Champion Gates")
    p_ev.add_argument("--setup", choices=list(SCHEDULES.keys()), required=True)
    p_ev.add_argument("--tf", required=True)
    p_ev.add_argument("--run-id", required=True)
    p_ev.add_argument("--budget", type=int, default=350)
    p_ev.add_argument("--generations", type=int, default=10)
    p_ev.add_argument("--children", type=int, default=20)
    p_ev.add_argument("--placebo-shifts", type=int, default=500)
    p_ev.add_argument("--maxstat-boot", type=int, default=2000)
    p_ev.add_argument("--with-replication", action="store_true")
    p_ev.add_argument("--colab", action="store_true")

    args = parser.parse_args(argv)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    if args.cmd == "download-sip":
        res = download_sip_snapshot(
            start_date=args.start, end_date=args.end,
            include_5m=args.include_5m, overwrite=args.overwrite,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "baseline":
        sched, z1, _ = _load_bundles(args.setup, args.tf, with_replication=False)
        fams = _select_families(sched.asset_class, args.tf)
        out_p = RESULTS_DIR / f"baseline_{args.setup}_{args.tf}.json"
        if args.colab:
            res = dispatch_job_to_colab(
                session_name=f"base-{args.tf}",
                job_config={"mode": "baseline", "setup_id": args.setup, "families": fams, "n_placebo_shifts": args.placebo_shifts, "run_id": f"base_{args.setup}_{args.tf}"},
                zone1_bundle=z1, result_out_path=out_p,
            )
        else:
            rows = run_baseline_screen(z1, sched, fams, n_placebo_shifts=args.placebo_shifts)
            res = {"mode": "baseline", "setup_id": args.setup, "tf": args.tf, "n_assets": len(z1.assets), "results": rows}
            out_p.write_text(json.dumps(res, indent=2))
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "calibrate":
        sched, z1, _ = _load_bundles(args.setup, args.tf, with_replication=False)
        fams = _select_families(sched.asset_class, args.tf)
        out_p = RESULTS_DIR / f"calibration_{args.setup}_{args.tf}.json"
        if args.colab:
            res = dispatch_job_to_colab(
                session_name=f"cal-{args.tf}",
                job_config={
                    "mode": "calibrate", "setup_id": args.setup, "families": fams,
                    "n_null_runs": args.null_runs, "n_pos_runs": args.pos_runs,
                    "max_unique_per_fold": args.budget, "n_generations": 6, "children_per_gen": 12,
                    "n_placebo_shifts": 200, "n_maxstat_boot": 1000, "n_thinning_draws": 300,
                    "run_id": f"cal_{args.setup}_{args.tf}",
                },
                zone1_bundle=z1, result_out_path=out_p,
            )
        else:
            t0 = time.time()
            null_stages = []
            for i in range(args.null_runs):
                nb = generate_block_permuted_null_bundle(z1, seed=1000 + i)
                r = run_nested_wfa_experiment(
                    nb, sched, fams, run_id=f"null_{i}",
                    max_unique_per_fold=args.budget, n_generations=6, children_per_gen=12,
                    n_placebo_shifts=200, n_maxstat_boot=1000, n_thinning_draws=300,
                )
                null_stages.append({"seed": 1000 + i, "stage": r["stage"], "oos_sr": r["gates"]["G1_nested_oos"]["concat_oos_sr_alpha"]})
            pos_stages = []
            for i in range(args.pos_runs):
                pb = generate_planted_edge_bundle(z1, seed=5000 + i)
                r = run_nested_wfa_experiment(
                    pb, sched, fams, run_id=f"pos_{i}",
                    max_unique_per_fold=args.budget, n_generations=6, children_per_gen=12,
                    n_placebo_shifts=200, n_maxstat_boot=1000, n_thinning_draws=300,
                )
                pos_stages.append({"seed": 5000 + i, "stage": r["stage"], "oos_sr": r["gates"]["G1_nested_oos"]["concat_oos_sr_alpha"]})
            res = {
                "mode": "calibrate", "setup_id": args.setup, "tf": args.tf,
                "null_runs": null_stages,
                "null_stage_a_rate": sum(1 for x in null_stages if x["stage"] == "STAGE_A") / max(1, len(null_stages)),
                "pos_runs": pos_stages,
                "pos_detect_rate": sum(1 for x in pos_stages if x["stage"] in ("STAGE_A", "STAGE_B")) / max(1, len(pos_stages)),
                "elapsed_sec": round(time.time() - t0, 2),
            }
            out_p.write_text(json.dumps(res, indent=2))
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "evolve":
        sched, z1, rep = _load_bundles(args.setup, args.tf, with_replication=args.with_replication)
        fams = _select_families(sched.asset_class, args.tf)
        out_p = RESULTS_DIR / f"{args.run_id}.json"
        if args.colab:
            res = dispatch_job_to_colab(
                session_name=f"evo-{args.run_id[:12]}",
                job_config={
                    "mode": "evolve", "setup_id": args.setup, "families": fams,
                    "run_id": args.run_id, "max_unique_per_fold": args.budget,
                    "n_generations": args.generations, "children_per_gen": args.children,
                    "n_placebo_shifts": args.placebo_shifts, "n_maxstat_boot": args.maxstat_boot,
                },
                zone1_bundle=z1, rep_bundle=rep, result_out_path=out_p,
            )
        else:
            res = run_nested_wfa_experiment(
                bundle_zone1=z1, schedule=sched, families=fams, run_id=args.run_id,
                max_unique_per_fold=args.budget, n_generations=args.generations,
                children_per_gen=args.children, n_placebo_shifts=args.placebo_shifts,
                n_maxstat_boot=args.maxstat_boot, bundle_replication=rep,
                checkpoint_dir=RESULTS_DIR / "checkpoints",
            )
            res["compute_host"] = "raspberry_pi"
            out_p.write_text(json.dumps(res, indent=2))
        print(json.dumps({k: v for k, v in res.items() if k != "archive_top16"}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
