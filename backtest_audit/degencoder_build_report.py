#!/usr/bin/env python3
"""
backtest_audit/degencoder_build_report.py
=========================================
Generates knowledge_base/degencoder_single_study/REPORT.md from summary.json
(and prints key findings to stdout).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
STUDY_DIR = BASE_DIR / "knowledge_base" / "degencoder_single_study"
SUMMARY_PATH = STUDY_DIR / "summary.json"
REPORT_PATH = STUDY_DIR / "REPORT.md"


def _fmt_tbl(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "_Keine Einträge vorhanden._\n"
    lines = [
        "| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            f"| `{r['indicator']}` | {r['trades']:,} | {r['wr']:.1f} | {r['pf']:.2f} | "
            f"{r['exp_r']:+.3f} | {r['exp_r_2x']:+.3f} | {r['total_r']:+.1f} | {r['max_dd_r']:.1f} | "
            f"{r['t_clustered']:+.2f} | {r['q_fdr']:.4f} | {r['hit_5']:.1f} | {r['avg_ret_5']:+.2f} | {r['asym_5']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def build_report(summary_path: Path = SUMMARY_PATH, out_path: Path = REPORT_PATH) -> str:
    s = json.loads(summary_path.read_text(encoding="utf-8"))
    lines: List[str] = []
    lines.append("# degencoder Einzel-Indikator Studie (Alle Assets × Timeframes 5m–1w)")
    lines.append("")
    lines.append(f"- **Abgeschlossen:** `{s.get('completed_at')}` (Laufzeit: `{s.get('elapsed_sec')}s` auf `{s.get('compute_host')}`, Numba: `{s.get('has_numba')}`)")
    lines.append(f"- **Kausalitäts- & Paritäts-Selbsttest:** `causality={s.get('causality_self_test')}`, `parity={s.get('parity_self_test')}`")
    lines.append(f"- **Abdeckung:** **{s.get('unique_assets')}** eindeutige Assets · **{s.get('total_series')}** Asset×TF-Serien · **{s.get('total_bars', 0):,}** Kerzen (`5m` bis `1w`, ohne `1m`)")
    lines.append(f"- **Einzel-Ergebnisse gesamt:** `{s.get('total_indiv_rows', 0):,}` (`Asset × TF × Indikator × Richtung`) · **Gepoolte Aggregate:** `{s.get('total_pooled_rows', 0):,}`")
    lines.append(f"- **Split-Verteilung:** `{s.get('counts_by_split')}`")
    lines.append(f"- **Asset-Klassen:** `{s.get('counts_by_class')}`")
    lines.append(f"- **Quellen:** `{s.get('counts_by_source')}`")
    lines.append("")
    lines.append("## 1. Multiple-Testing-Bilanz (Benjamini-Hochberg FDR, `q < 0.05`, `E[R] > 0`)")
    lines.append("")
    lines.append("### Einzel-Tests (`Asset × TF × Indikator`, `IS trades ≥ 20`)")
    for d, cnt in (s.get("indiv_fdr_tested") or {}).items():
        ps = (s.get("indiv_fdr_passers_pos") or {}).get(d, 0)
        lines.append(f"- **{d}:** `{ps} / {cnt}` positiv & FDR-signifikant")
    lines.append("")
    lines.append("### Gepoolte Tests (`IS trades ≥ 30`)")
    for k, v in sorted((s.get("pooled_fdr_passers") or {}).items()):
        lines.append(f"- `{k}`: **{v['pass_pos']} / {v['tested']}** positiv & FDR-signifikant")
    lines.append("")
    lines.append("## 2. Globales Ranking aller 14 Indikatoren (Alle Serien, Alle TFs, ALL L&S)")
    lines.append("")
    lines.append("### IS+Val")
    lines.append(_fmt_tbl(s.get("global_all_tfs_is_all_dir", [])))
    lines.append("### OOS / Holdout")
    lines.append(_fmt_tbl(s.get("global_all_tfs_oos_all_dir", [])))
    lines.append("## 3. Globales Ranking – Nur Kalender-Holdout-Serien (ALL L&S)")
    lines.append("")
    lines.append("### IS+Val")
    lines.append(_fmt_tbl(s.get("global_all_tfs_is_cal_all_dir", [])))
    lines.append("### OOS / Holdout")
    lines.append(_fmt_tbl(s.get("global_all_tfs_oos_cal_all_dir", [])))
    lines.append("## 4. Long vs. Short Asymmetrie (IS+Val, Alle Serien, Alle TFs)")
    lines.append("")
    lines.append("### Nur LONG")
    lines.append(_fmt_tbl(s.get("global_all_tfs_is_long", [])))
    lines.append("### Nur SHORT")
    lines.append(_fmt_tbl(s.get("global_all_tfs_is_short", [])))
    lines.append("## 5. Gepoolte Gate-Passer (`trades ≥ 100`, `PF ≥ 1.25`, `E[R] ≥ 0.12`, `2× > 0`, `q_FDR < 0.05`)")
    lines.append("")
    gates = s.get("pooled_gate_passers", [])
    if gates:
        lines.append("| Scope | Klasse | TF | Richtung | Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | t_cl | q_FDR |")
        lines.append("|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for g in gates:
            lines.append(
                f"| `{g['scope']}` | `{g['cls']}` | `{g['tf']}` | `{g['dir']}` | `{g['indicator']}` | "
                f"{g['trades']:,} | {g['wr']:.1f} | {g['pf']:.2f} | {g['exp_r']:+.3f} | {g['exp_r_2x']:+.3f} | "
                f"{g['t_clustered']:+.2f} | {g['q_fdr']:.4f} |"
            )
    else:
        lines.append("_Keine gepoolte Kombination hat alle strengen IS+Val-Gates gleichzeitig passiert._")
    lines.append("")
    lines.append("## 6. Top 20 IS & OOS konsistent positive Einzel-Zellen (`ALL`, `IS ≥ 30`, `OOS ≥ 10`)")
    lines.append("")
    cons = s.get("top_consistent_indiv", [])[:20]
    if cons:
        lines.append("| Symbol | Klasse | TF | Split | Indikator | IS Tr. | IS PF | IS E[R] | IS 2× | q_FDR | OOS Tr. | OOS PF | OOS E[R] |")
        lines.append("|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for c in cons:
            lines.append(
                f"| `{c['symbol']}` | `{c['asset_class']}` | `{c['tf']}` | `{c['split_type']}` | `{c['indicator']}` | "
                f"{c['is_trades']} | {c['is_pf']:.2f} | {c['is_exp_r']:+.3f} | {c['is_exp_r_2x']:+.3f} | {c['q_fdr']:.4f} | "
                f"{c['oos_trades']} | {c['oos_pf']:.2f} | {c['oos_exp_r']:+.3f} |"
            )
    else:
        lines.append("_Keine Einzel-Zelle erfüllt diese Kriterien._")
    lines.append("")
    lines.append("## 7. Hinweis zu Datenbasis & Parität")
    lines.append("")
    lines.append("- `DGC_BuySellArea`, `DGC_NoTradeZone` (~100%) und `DGC_OB_All` (99.5%) sind exakt gegen TradingView-Exporte verifiziert; `DGC_GoodBuySell` und `DGC_AlignmentEnds` entsprechen dem kalibrierten Nachbau in `degencoder_engine.py`.")
    lines.append("- Bei tausenden Einzel-Tests treten rein zufällige Treffer mit `p < 0.05` zahlreich auf. Maßgeblich für echte Robustheit sind primär die **gepoolten Ergebnisse auf Kalender-Holdout-Serien** mit `q_FDR < 0.05`, positivem `2×`-Kosten-Test und Bestätigung im `OOS / Holdout`.")

    md = "\n".join(lines) + "\n"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    print(f"REPORT.md geschrieben: {out_path} ({len(md)} bytes)")
    return md


if __name__ == "__main__":
    build_report()
