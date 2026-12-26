"""
colab_dispatcher.py
===================
Safe, automated Google Colab compute dispatcher for heavy strategy evolution / calibration runs.

Safety & Reproducibility Guarantees:
1. Physically exports ONLY Zone-1 (and optionally explicit Grade-B replication) bundles as compact
   compressed `.npz` archives — Zone 2/3 holdout rows NEVER leave the Pi unless explicitly requested!
2. Packages `strategy_evo_lab/` code + serialized bundle + job spec into `/content/evo_job/`.
3. Uses `/home/admin/.local/bin/colab` non-interactively (pre-authenticated oauth2 keyring).
4. GUARANTEES `colab stop -s <session>` inside `try / finally` so idle Colab VMs NEVER burn credits!
"""

from __future__ import annotations

import json
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from .config import LAB_DIR, RESULTS_DIR
from .data_loader import AssetBars, MarketBundle

COLAB_BIN = "/home/admin/.local/bin/colab"


def save_bundle_npz(bundle: MarketBundle, out_path: Path) -> Path:
    """Serialize a MarketBundle (float64 arrays + metadata) into a single compressed .npz file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    arrays: Dict[str, np.ndarray] = {}
    meta = {
        "bundle_id": bundle.bundle_id,
        "asset_class": bundle.asset_class,
        "tf": bundle.tf,
        "weights": bundle.weights,
        "rf_daily": {str(k): v for k, v in bundle.rf_daily.items()},
        "max_ts_enforced": bundle.max_ts_enforced,
        "data_sha256": bundle.data_sha256,
        "symbols": sorted(bundle.assets.keys()),
    }
    arrays["__meta_json__"] = np.array([json.dumps(meta)], dtype=object)
    for sym in meta["symbols"]:
        b = bundle.assets[sym]
        arrays[f"{sym}__t_open"] = b.t_open
        arrays[f"{sym}__t_close"] = b.t_close
        arrays[f"{sym}__o"] = b.o
        arrays[f"{sym}__h"] = b.h
        arrays[f"{sym}__l"] = b.l
        arrays[f"{sym}__c"] = b.c
        arrays[f"{sym}__v"] = b.v
        arrays[f"{sym}__n_min"] = b.n_min
        arrays[f"{sym}__is_stub"] = b.is_stub
        arrays[f"{sym}__daily_atr20"] = b.daily_atr20
        arrays[f"{sym}__day_id"] = b.day_id
        arrays[f"{sym}__mod"] = b.minute_of_day
    np.savez_compressed(out_path, **arrays)
    return out_path


def load_bundle_npz(path: Path) -> MarketBundle:
    """Reconstruct a MarketBundle bit-for-bit in float64 from an .npz archive."""
    data = np.load(path, allow_pickle=True)
    meta = json.loads(str(data["__meta_json__"][0]))
    assets: Dict[str, AssetBars] = {}
    for sym in meta["symbols"]:
        assets[sym] = AssetBars(
            symbol=sym,
            asset_class=meta["asset_class"],
            tf=meta["tf"],
            t_open=data[f"{sym}__t_open"].astype(np.int64),
            t_close=data[f"{sym}__t_close"].astype(np.int64),
            o=data[f"{sym}__o"].astype(np.float64),
            h=data[f"{sym}__h"].astype(np.float64),
            l=data[f"{sym}__l"].astype(np.float64),
            c=data[f"{sym}__c"].astype(np.float64),
            v=data[f"{sym}__v"].astype(np.float64),
            n_min=data[f"{sym}__n_min"].astype(np.int32),
            is_stub=data[f"{sym}__is_stub"].astype(bool),
            daily_atr20=data[f"{sym}__daily_atr20"].astype(np.float64),
            day_id=data[f"{sym}__day_id"].astype(np.int32),
            minute_of_day=data[f"{sym}__mod"].astype(np.int32),
        )
    rf = {int(k): float(v) for k, v in meta["rf_daily"].items()}
    return MarketBundle(
        bundle_id=meta["bundle_id"],
        asset_class=meta["asset_class"],
        tf=meta["tf"],
        assets=assets,
        weights={k: float(v) for k, v in meta["weights"].items()},
        rf_daily=rf,
        max_ts_enforced=meta["max_ts_enforced"],
        data_sha256=meta["data_sha256"],
    )


def _run_colab_cmd(args: List[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    cmd = [COLAB_BIN] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"colab cmd failed ({' '.join(args)}): {proc.stderr or proc.stdout}")
    return proc


def dispatch_job_to_colab(
    session_name: str,
    job_config: Dict,
    zone1_bundle: MarketBundle,
    rep_bundle: Optional[MarketBundle] = None,
    result_out_path: Optional[Path] = None,
    timeout_sec: int = 2400,
) -> Dict:
    """
    Full lifecycle Colab dispatch:
    1. Package strategy_evo_lab/*.py + zone1.npz (+ optional rep.npz) + job_config.json
    2. `colab new -s <session_name>` (CPU VM — Numba + multi-core x86)
    3. Upload tarball & execute remote runner script
    4. Download `remote_result.json`
    5. ALWAYS `colab stop -s <session_name>` in finally!
    """
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="evo_colab_") as tmp:
        tmp_dir = Path(tmp)
        z1_path = save_bundle_npz(zone1_bundle, tmp_dir / "zone1.npz")
        rep_path = save_bundle_npz(rep_bundle, tmp_dir / "rep.npz") if rep_bundle is not None else None
        cfg_path = tmp_dir / "job_config.json"
        cfg_path.write_text(json.dumps(job_config, indent=2))

        # Package clean python source tree (no results/ or data/)
        tar_path = tmp_dir / "evo_payload.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            for pyf in sorted(LAB_DIR.glob("*.py")):
                tf.add(pyf, arcname=f"strategy_evo_lab/{pyf.name}")
            tf.add(z1_path, arcname="zone1.npz")
            if rep_path is not None:
                tf.add(rep_path, arcname="rep.npz")
            tf.add(cfg_path, arcname="job_config.json")

        # Remote execution script
        remote_script = tmp_dir / "remote_runner.py"
        remote_script.write_text('''import json, os, sys, tarfile, time
from pathlib import Path

t0 = time.time()
work = Path("/content/evo_work")
work.mkdir(parents=True, exist_ok=True)
with tarfile.open("/content/evo_payload.tar.gz", "r:gz") as tf:
    tf.extractall(work, filter="data")

sys.path.insert(0, str(work))
import numpy as np
from strategy_evo_lab.colab_dispatcher import load_bundle_npz
from strategy_evo_lab.config import SCHEDULES
from strategy_evo_lab.evolution import run_nested_wfa_experiment
from strategy_evo_lab.calibration import (
    generate_block_permuted_null_bundle,
    generate_planted_edge_bundle,
    run_baseline_screen,
)
from strategy_evo_lab.indicators import HAS_NUMBA

cfg = json.loads((work / "job_config.json").read_text())
z1 = load_bundle_npz(work / "zone1.npz")
rep = load_bundle_npz(work / "rep.npz") if (work / "rep.npz").exists() else None
sched = SCHEDULES[cfg["setup_id"]]
mode = cfg.get("mode", "evolve")
print(f"[COLAB] mode={mode} setup={cfg['setup_id']} tf={z1.tf} assets={len(z1.assets)} numba={HAS_NUMBA} cpus={os.cpu_count()}")

if mode == "baseline":
    res = {
        "mode": "baseline",
        "setup_id": cfg["setup_id"],
        "tf": z1.tf,
        "numba": HAS_NUMBA,
        "results": run_baseline_screen(z1, sched, cfg["families"], n_placebo_shifts=cfg.get("n_placebo_shifts", 500)),
    }
elif mode == "evolve":
    res = run_nested_wfa_experiment(
        bundle_zone1=z1,
        schedule=sched,
        families=cfg["families"],
        run_id=cfg["run_id"],
        max_unique_per_fold=cfg.get("max_unique_per_fold", 400),
        n_generations=cfg.get("n_generations", 10),
        children_per_gen=cfg.get("children_per_gen", 20),
        n_placebo_shifts=cfg.get("n_placebo_shifts", 500),
        n_maxstat_boot=cfg.get("n_maxstat_boot", 2000),
        n_thinning_draws=cfg.get("n_thinning_draws", 500),
        bundle_replication=rep,
        checkpoint_dir=work / "checkpoints",
    )
    res["numba"] = HAS_NUMBA
    res["compute_host"] = "google_colab"
elif mode == "calibrate":
    from concurrent.futures import ProcessPoolExecutor
    n_null = cfg.get("n_null_runs", 40)
    power_grid = cfg.get("power_grid", [
        {"label": "SR_0.5", "drift": 0.055, "runs": 8},
        {"label": "SR_1.0", "drift": 0.085, "runs": 8},
        {"label": "SR_1.5", "drift": 0.120, "runs": 8},
        {"label": "SR_2.0", "drift": 0.160, "runs": 8},
    ])
    budget = cfg.get("max_unique_per_fold", 150)
    n_gen = cfg.get("n_generations", 6)
    n_ch = cfg.get("children_per_gen", 12)
    n_plac = cfg.get("n_placebo_shifts", 150)
    n_boot = cfg.get("n_maxstat_boot", 1000)
    n_thin = cfg.get("n_thinning_draws", 250)

    null_runs = []
    for i in range(n_null):
        nb = generate_block_permuted_null_bundle(z1, seed=1000 + i)
        r = run_nested_wfa_experiment(
            nb, sched, cfg["families"], run_id=f"null_{i}",
            max_unique_per_fold=budget, n_generations=n_gen, children_per_gen=n_ch,
            n_placebo_shifts=n_plac, n_maxstat_boot=n_boot, n_thinning_draws=n_thin,
            g1_null_p95_floor=0.0,
        )
        null_runs.append({
            "seed": 1000 + i,
            "stage": r["stage"],
            "oos_sr": r["gates"]["G1_nested_oos"]["concat_oos_sr_alpha"],
            "identity_ok": r["gates"]["G1_nested_oos"].get("identity_consistent", False),
        })
        if (i + 1) % 10 == 0:
            print(f"[COLAB CAL] Null {i+1}/{n_null} done ({time.time()-t0:.1f}s)", flush=True)

    null_oos_srs = [x["oos_sr"] for x in null_runs]
    emp_null_p95 = float(np.quantile(null_oos_srs, 0.95)) if null_oos_srs else 0.25

    power_curve = []
    for lvl in power_grid:
        lvl_runs = []
        for i in range(int(lvl["runs"])):
            pb = generate_planted_edge_bundle(z1, seed=5000 + int(lvl["drift"] * 10000) + i, drift_per_bar_sigma=float(lvl["drift"]))
            r = run_nested_wfa_experiment(
                pb, sched, cfg["families"], run_id=f"pos_{lvl['label']}_{i}",
                max_unique_per_fold=budget, n_generations=n_gen, children_per_gen=n_ch,
                n_placebo_shifts=n_plac, n_maxstat_boot=n_boot, n_thinning_draws=n_thin,
                g1_null_p95_floor=max(0.20, emp_null_p95),
            )
            lvl_runs.append({
                "stage": r["stage"],
                "oos_sr": r["gates"]["G1_nested_oos"]["concat_oos_sr_alpha"],
                "z1_sr": r.get("zone1_champion", {}).get("sr_alpha_15x", 0.0),
                "g2_p": r.get("gates", {}).get("G2_maxstat_bootstrap", {}).get("p_value", 1.0),
            })
        stage_a_r = sum(1 for x in lvl_runs if x["stage"] == "STAGE_A") / max(1, len(lvl_runs))
        stage_ab_r = sum(1 for x in lvl_runs if x["stage"] in ("STAGE_A", "STAGE_B")) / max(1, len(lvl_runs))
        med_oos = float(np.median([x["oos_sr"] for x in lvl_runs])) if lvl_runs else 0.0
        power_curve.append({
            "label": lvl["label"],
            "drift_sigma": lvl["drift"],
            "runs": len(lvl_runs),
            "median_realized_oos_sr": round(med_oos, 3),
            "stage_a_rate": round(stage_a_r, 3),
            "stage_ab_rate": round(stage_ab_r, 3),
            "details": lvl_runs,
        })
        print(f"[COLAB CAL] Power {lvl['label']} (med OOS SR={med_oos:.2f}): A={stage_a_r:.0%}, A+B={stage_ab_r:.0%} ({time.time()-t0:.1f}s)", flush=True)

    n_fp_a = sum(1 for x in null_runs if x["stage"] == "STAGE_A")
    n_fp_ab = sum(1 for x in null_runs if x["stage"] in ("STAGE_A", "STAGE_B"))
    n_no_champ = sum(1 for x in null_runs if x["stage"] == "NO_CHAMPION")
    res = {
        "mode": "calibrate",
        "numba": HAS_NUMBA,
        "n_null_runs": n_null,
        "null_stage_a_count": n_fp_a,
        "null_stage_a_rate": round(n_fp_a / max(1, n_null), 4),
        "null_stage_ab_rate": round(n_fp_ab / max(1, n_null), 4),
        "null_no_champion_rate": round(n_no_champ / max(1, n_null), 4),
        "empirical_null_oos_sr_p95": round(emp_null_p95, 4),
        "power_curve": power_curve,
        "elapsed_sec": round(time.time() - t0, 2),
    }
else:
    raise ValueError(f"Unknown mode: {mode}")

out_p = Path("/content/remote_result.json")
out_p.write_text(json.dumps(res, indent=2))
print(f"[COLAB] DONE in {time.time() - t0:.1f}s -> {out_p}")
''')

        created = False
        try:
            for attempt in range(4):
                try:
                    _run_colab_cmd(["new", "-s", session_name], timeout=180)
                    created = True
                    break
                except RuntimeError as exc:
                    if ("503" in str(exc) or "temporarily unavailable" in str(exc)) and attempt < 3:
                        time.sleep(20 * (attempt + 1))
                        continue
                    raise
            _run_colab_cmd(["upload", "-s", session_name, str(tar_path), "/content/evo_payload.tar.gz"], timeout=300)
            exec_proc = _run_colab_cmd(
                ["exec", "-s", session_name, "--timeout", str(timeout_sec), "-f", str(remote_script)],
                timeout=timeout_sec + 60,
            )
            print(exec_proc.stdout)
            local_res = result_out_path or (RESULTS_DIR / f"{job_config.get('run_id', session_name)}_colab.json")
            local_res.parent.mkdir(parents=True, exist_ok=True)
            _run_colab_cmd(["download", "-s", session_name, "/content/remote_result.json", str(local_res)], timeout=180)
            return json.loads(local_res.read_text())
        finally:
            if created:
                try:
                    subprocess.run([COLAB_BIN, "stop", "-s", session_name], capture_output=True, text=True, timeout=60)
                except Exception:
                    pass
