#!/usr/bin/env python3
"""
export_custom_report.py
=======================
Konsolidiert alle verifizierten Ergebnisse, Metrik-Begruendungen, Opus-Reviews,
Holdout-Ledger und Familien-Uebersicht aus knowledge_base/audit_cache/custom_lab_*.json
nach dashboard/custom_strategies_report.json fuer den Admin-Bereich.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent.parent
AUDIT_CACHE = BASE_DIR / "knowledge_base" / "audit_cache"
OUT_FILE = BASE_DIR / "dashboard" / "custom_strategies_report.json"


def _load(name: str) -> Dict[str, Any]:
    p = AUDIT_CACHE / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def build_report() -> Dict[str, Any]:
    s1 = _load("custom_lab_is_screen.json")
    c_aud = _load("custom_lab_crypto_is_audit.json")
    us_piv = _load("custom_lab_us_is_pivots.json")
    p1 = _load("custom_lab_phase1_is_checks.json")
    p2 = _load("custom_lab_phase2_val.json")
    p3 = _load("custom_lab_phase3_diagnoses.json")
    p3b = _load("custom_lab_phase3b_is.json")
    p4 = _load("custom_lab_phase4_r2_val_r1_is.json")
    p4b = _load("custom_lab_phase4b_r1_is_audit.json")
    p5 = _load("custom_lab_phase5_holdouts.json")

    sig_s1 = {r["name"]: r for r in s1.get("signal_strategies", [])}
    xsm_s1 = {r["name"]: r for r in s1.get("xsm_portfolio_strategies", [])}
    sig_us = {r["name"]: r for r in us_piv.get("signal_strategies", [])}

    hypotheses: List[Dict[str, Any]] = [
        # 1. CEX (Crypto Kurz-TF 1h)
        {
            "id": "CEX_CRYPTO_1H",
            "title": "CEX: Multi-Day Compression-Expansion (Crypto 1h)",
            "bucket": "KURZ_TF_CRYPTO",
            "bucket_label": "Crypto Kurz-TF (1h)",
            "family": "Volatilitäts-Kompression & Ausbruch",
            "indicator_name": "CEX (Compression-Expansion Quality Index)",
            "timeframe": "1h (getestet 30m/45m/1h/2h)",
            "timeframe_rationale": "30m & 45m scheitern an 20 bp RT-Kosten + Rauschen; 1h bietet ≥ 2.0 % Stop-Distanz (≥ 10× RT) und sauberes Ausbruchsvolumen bei ausreichendem N.",
            "prereg": "FOURSETUP_PREREGISTRATION.md + AMENDMENT_2.md",
            "stage_reached": "VAL_FAIL",
            "status": "FAILED_IN_VAL",
            "mechanism": "Volatilität clustert und kehrt zurück. Nach mehrtägiger Range-Kompression mit Angebots-Austrocknung signalisiert ein volumen- und effizienzbestätigter Ausbruch gerichtete Expansion.",
            "metrics_rationale": [
                {"metric": "Garman-Klass Vol-Ratio (2d ÷ 20d) Perzentil ≤ 35 %", "why": "Range-basierter Schätzer ist effizienter als Close-to-Close; Perzentil-Normierung macht Kompression über Assets und Regime vergleichbar."},
                {"metric": "Harte Boxbreite ≥ 10× RT (≥ 2.0 %)", "why": "Ökonomische Existenzbedingung: Verhindert enge Trades, bei denen 20–40 bp Kosten/Slippage > 30 % des Edges fressen."},
                {"metric": "RVOL_break ≥ 1.25 + Kaufman ER(6) ≥ 0.45", "why": "Trennt echte institutionelle/Momentum-Expansion von volumenlosen Fehlausbrüchen (Spike-and-Fade)."},
                {"metric": "20d Higher-TF Momentum-Vorzeichen", "why": "Richtet den an sich richtungsagnostischen Vola-Ausbruch mit dem übergeordneten Fluss aus (Long & Short)."},
            ],
            "results": {
                "IS (2018-01 .. 2021-06)": {
                    "trades": sig_s1["CEX_CRYPTO_1h_LS"]["trades"],
                    "wr_pct": sig_s1["CEX_CRYPTO_1h_LS"]["wr"],
                    "pf": sig_s1["CEX_CRYPTO_1h_LS"]["pf"],
                    "exp_r": sig_s1["CEX_CRYPTO_1h_LS"]["exp_r"],
                    "exp_r_2x": sig_s1["CEX_CRYPTO_1h_LS"]["exp_r_2x_cost"],
                    "trimmed_r": sig_s1["CEX_CRYPTO_1h_LS"]["trimmed_exp_r_95"],
                    "t_stat": sig_s1["CEX_CRYPTO_1h_LS"]["t_clustered"],
                    "note": f"Ablation Raw Donchian: +0.074R | Placebo p95: {c_aud['placebo_CEX_1h']['p95_exp_r']:+.3f}R | 27/27 Plateau positiv | Corr zu STRAT_01: {p1['CEX_1h_vs_Donchian']['overlap_with_STRAT01']['active_days_corr'] if 'CEX_1h_vs_Donchian' in p1 else p1['CEX_1h_vs_Donch']['overlap_with_STRAT01']['active_days_corr']}",
                },
                "VAL (2021-07 .. 2022-12)": {
                    "trades": p2["CEX_CRYPTO_1h"]["val_1x"]["trades"],
                    "wr_pct": p2["CEX_CRYPTO_1h"]["val_1x"]["wr"],
                    "pf": p2["CEX_CRYPTO_1h"]["val_1x"]["pf"],
                    "exp_r": p2["CEX_CRYPTO_1h"]["val_1x"]["exp_r"],
                    "exp_r_2x": p2["CEX_CRYPTO_1h"]["val_2x"]["exp_r"],
                    "trimmed_r": p2["CEX_CRYPTO_1h"]["val_1x"]["trimmed_exp_r_95"],
                    "t_stat": p2["CEX_CRYPTO_1h"]["val_1x"]["t_clustered"],
                    "note": f"Long: {p2['CEX_CRYPTO_1h']['val_1x']['long_stats']['exp_r']:+.3f}R | Short: {p2['CEX_CRYPTO_1h']['val_1x']['short_stats']['exp_r']:+.3f}R | Placebo p95: {p2['CEX_CRYPTO_1h']['val_placebo']['p95_exp_r']:+.3f}R | 2h-Sens.: {p2['CEX_CRYPTO_1h']['val_2h_sensitivity']['exp_r']:+.3f}R",
                },
            },
            "benchmark_vs_placebo": f"IS (+0.148R) schlug 1.000-Seed Placebo p95 (+0.118R) und Exposure-matched B&H (+81.5% vs +29.4%), brach aber in Val (-0.241R) massiv unter Placebo p95 (+0.025R) ein.",
            "opus_review_and_failure": "Opus diagnostizierte bereits vor Val den steilen TF-Gradienten (45m +0.045R -> 1h +0.148R -> 2h +0.299R) als Warnzeichen eines verrauschten Kurz-TF-Signals. Im Perp-Chop 2021H2–2022 wurden 1h-Ausbrüche auf beiden Seiten (25.9% WR) ausgestoppt. Sauber verworfen ohne Nachtuning.",
        },
        # 2. C-K1 (Crypto 1h Alt/BTC Event Study)
        {
            "id": "CK1_ALT_BTC_1H",
            "title": "C-K1: Alt/BTC Intraday-Ratio-Reversion (Crypto 1h)",
            "bucket": "KURZ_TF_CRYPTO",
            "bucket_label": "Crypto Kurz-TF (1h)",
            "family": "Kurzfristige Ratio-/Spread-Reversion",
            "indicator_name": "Ratio-Shock z-Score (Δ_6h log(ALT/BTC) ÷ σ_720h)",
            "timeframe": "1h (Horizonte 1/3/6/12/24h)",
            "timeframe_rationale": "Variance Ratio auf 1h (q=6) war über alle 4 Alt/BTC-Paare negativ (0.85–0.93, z_het -1.98 bis -3.38).",
            "prereg": "FOURSETUP_AMENDMENT_3.md + AMENDMENT_4.md",
            "stage_reached": "IS_FAIL",
            "status": "FAILED_IN_IS",
            "mechanism": "Kurzfristige Liquiditäts-Überdehnungen zwischen Altcoins und BTC sollten bei |z| ≥ 2.0 über 1–6 Stunden zurückkehren.",
            "metrics_rationale": [
                {"metric": "Δ_6h log(ALT/BTC) ÷ kausale 720h-Std", "why": "Misst relative Überdehnung zum 30-Tage-Volatilitätsregime statt starrer Prozent-Schwellen."},
                {"metric": "6h Cooldown & Tages-Clusterung", "why": "Verhindert Mehrfachzählung derselben BTC-Schockwelle über 4 Paare gleichzeitig."},
            ],
            "results": {
                "IS Event-Studie (2018-01 .. 2021-06)": {
                    "trades": p3b["CK1_event_study"]["k6_by_horizon"]["h3"]["n"],
                    "wr_pct": None,
                    "pf": None,
                    "exp_r": None,
                    "exp_r_2x": None,
                    "trimmed_r": None,
                    "t_stat": p3b["CK1_event_study"]["k6_by_horizon"]["h3"]["t_cl_net40"],
                    "note": f"Bestes Horizon h=3h: Brutto +{p3b['CK1_event_study']['k6_by_horizon']['h3']['gross_bps']} bps (t_cl +{p3b['CK1_event_study']['k6_by_horizon']['h3']['t_cl_gross']}), aber Netto @ 40 bp = {p3b['CK1_event_study']['k6_by_horizon']['h3']['net40_bps']} bps! |z|≥3 nur +9.51 bps brutto.",
                },
            },
            "benchmark_vs_placebo": "Brutto-Reversion (+15.84 bps) liegt klar unter der 50-bp-Mindesthürde und wird von 40 bp 2-Bein-Kosten (-24.16 bps) aufgefressen.",
            "opus_review_and_failure": "Obwohl VR(6) < 1 statistisch hochsignifikant war, ist der lineare Effekt ökonomisch zu klein für Spot-Kosten. Ohne Regelwerk-Bau direkt nach der Effekt-Diagnose sauber verworfen.",
        },
        # 3. FFX & ORAX (Crypto & US Kurz-TF)
        {
            "id": "FFX_ORAX_SHORT_TF",
            "title": "FFX (Forced-Flow Exhaustion) & ORAX (Opening-Range Acceptance)",
            "bucket": "KURZ_TF_US",
            "bucket_label": "Kurz-TF (Crypto & US 15m/30m/1h)",
            "family": "Intraday Session-Auktion & Liquidations-Exhaustion",
            "indicator_name": "FFX-Index & ORAX-Index",
            "timeframe": "15m / 30m / 1h",
            "timeframe_rationale": "Auf 15m/30m getestet; ORAX nur dort möglich, da erste 30m die Opening Range bilden.",
            "prereg": "FOURSETUP_PREREGISTRATION.md",
            "stage_reached": "IS_FAIL",
            "status": "FAILED_IN_IS",
            "mechanism": "ORAX: Institutioneller Eröffnungsfluss setzt sich intraday bis Session-Close fort. FFX: Zwangsliquidationen (Return-Schock + Slot-Vol-Spike + Absorptionsdocht) zahlen Liquiditätsprämie.",
            "metrics_rationale": [
                {"metric": "ORAX: Gap/ATR_1d(20), Slot-RVOL(20d), OR-ER, Residual vs SPY, VWAP-Acceptance", "why": "Trennt echte Auktionsteilnahme vom typischen U-Profil und vom SPY-Beta; Exit zum Session-Close eliminiert Overnight-Gap-Risiko."},
                {"metric": "FFX: Shock-z (EWMA), Slot-Log-Vol-z, Wick/CLV-Absorption, Crash-Guard (DD30 & Vol-Regime)", "why": "Verhindert Griff ins fallende Messer in strukturellen Crashs und misst Absorptionskraft der Gegenpartei."},
            ],
            "results": {
                "ORAX US 30m Long (IS)": {
                    "trades": sig_s1["ORAX_US_30m_LONG"]["trades"], "wr_pct": sig_s1["ORAX_US_30m_LONG"]["wr"],
                    "pf": sig_s1["ORAX_US_30m_LONG"]["pf"], "exp_r": sig_s1["ORAX_US_30m_LONG"]["exp_r"],
                    "exp_r_2x": sig_s1["ORAX_US_30m_LONG"]["exp_r_2x_cost"], "trimmed_r": sig_s1["ORAX_US_30m_LONG"]["trimmed_exp_r_95"],
                    "t_stat": sig_s1["ORAX_US_30m_LONG"]["t_clustered"],
                    "note": f"Brutto nur +{sig_s1['ORAX_US_30m_LONG']['gross_exp_r']}R (< 0.15R Gate); Crypto ORAX 30m PF 0.769.",
                },
                "FFX Crypto 15m/1h & US 15m (IS)": {
                    "trades": sig_s1["FFX_CRYPTO_15m_LS"]["trades"], "wr_pct": sig_s1["FFX_CRYPTO_15m_LS"]["wr"],
                    "pf": sig_s1["FFX_CRYPTO_15m_LS"]["pf"], "exp_r": sig_s1["FFX_CRYPTO_15m_LS"]["exp_r"],
                    "exp_r_2x": sig_s1["FFX_CRYPTO_15m_LS"]["exp_r_2x_cost"], "trimmed_r": sig_s1["FFX_CRYPTO_15m_LS"]["trimmed_exp_r_95"],
                    "t_stat": sig_s1["FFX_CRYPTO_15m_LS"]["t_clustered"],
                    "note": f"Alle 9 FFX-Runs negativ: Crypto 1h PF {sig_s1['FFX_CRYPTO_1h_LS']['pf']} | US 15m PF {sig_s1['FFX_US_15m_LS']['pf']} | US 1h PF {sig_s1['FFX_US_1h_LS']['pf']}.",
                },
            },
            "benchmark_vs_placebo": "Bereits brutto negativ oder weit unter 0.15R; CEX_US_1h-Zerlegung zeigte zudem: +32.09R brutto über Nacht vs -13.42R brutto intraday.",
            "opus_review_and_failure": "Intraday-RTH auf liquiden US-Large-Caps ist bei 10 bp Kosten effizient; EOD-Zwangs-Exits vernichten den Overnight-Ertrag. Ohne Funding/Liquidationsdaten fehlen bei Crypto auf 15m/1h echte Zwangsfluss-Signale.",
        },
        # 4. US Kurz-TF Pivots K1-K4
        {
            "id": "US_SHORT_TF_K1_K4",
            "title": "K1–K4: Swing-Timing auf US 15m/30m/1h (VWAP-Reclaim, News-Gap, Residual, 15:45-NY)",
            "bucket": "KURZ_TF_US",
            "bucket_label": "US Kurz-TF (15m/30m/1h)",
            "family": "Intraday Entry-Timing für Multi-Day Swing",
            "indicator_name": "Session-VWAP / Slot-RVOL / 1h-Residual-z / Live-IBS(15:30 NY)",
            "timeframe": "15m / 30m / 1h (Stop ≥ 2.0 %)",
            "timeframe_rationale": "Kurz-TF ausschließlich als Timing-Trigger (Haltedauer 1–10 Tage über Nacht), um Intraday-Kostenproblem zu umgehen; Pflicht-Ablation gegen 1d-Open.",
            "prereg": "US_PROTOCOL_AMENDMENT.md + AMENDMENT_2.md",
            "stage_reached": "IS_FAIL",
            "status": "FAILED_IN_IS",
            "mechanism": "K1: Pullback im Trend + 1h-VWAP-Reclaim. K2: 3%-News-Gap × RVOL-Interaktion. K3: Beta-gehedgte 1h-Residual-Dispersion. K4: 15:45-NY Late-Session Exhaustion.",
            "metrics_rationale": [
                {"metric": "K1 vs K1_ABL_1D (+0.05R Hürde)", "why": "Prüft, ob der 1h-Trigger überhaupt einen Mehrwert gegenüber blindem 1d-Open-Entry liefert."},
                {"metric": "K4 vs 15:45-NY-Regime-Placebo", "why": "Trennt echtes Erschöpfungssignal von der allgemeinen Overnight-Prämie bei Close-Entries."},
            ],
            "results": {
                "K1 (1h VWAP) vs 1d-Open Ablation": {
                    "trades": sig_us["K1_US_1h_VWAP_PULLBACK"]["trades"], "wr_pct": sig_us["K1_US_1h_VWAP_PULLBACK"]["wr"],
                    "pf": sig_us["K1_US_1h_VWAP_PULLBACK"]["pf"], "exp_r": sig_us["K1_US_1h_VWAP_PULLBACK"]["exp_r"],
                    "exp_r_2x": None, "trimmed_r": sig_us["K1_US_1h_VWAP_PULLBACK"]["trimmed_exp_r_95"],
                    "t_stat": sig_us["K1_US_1h_VWAP_PULLBACK"]["t_clustered"],
                    "note": f"1h-VWAP (+0.003R) SCHLECHTER als blinder 1d-Open ({sig_us['K1_ABL_1D_OPEN']['exp_r']:+.3f}R, PF {sig_us['K1_ABL_1D_OPEN']['pf']})!",
                },
                "K2 (30m Gap), K3 (1h Hedged), K4 (15:45 NY)": {
                    "trades": p1["K4_US_15m_1545NY"]["K4_SIGNAL"]["trades"], "wr_pct": p1["K4_US_15m_1545NY"]["K4_SIGNAL"]["wr"],
                    "pf": p1["K4_US_15m_1545NY"]["K4_SIGNAL"]["pf"], "exp_r": p1["K4_US_15m_1545NY"]["K4_SIGNAL"]["exp_r"],
                    "exp_r_2x": None, "trimmed_r": p1["K4_US_15m_1545NY"]["K4_SIGNAL"]["trimmed_exp_r_95"],
                    "t_stat": p1["K4_US_15m_1545NY"]["K4_SIGNAL"]["t_clustered"],
                    "note": f"K2 alle 4 Zellen negativ (-0.13 bis -0.45R) | K3 brutto {us_piv['K3_US_1h_Residual_Hedged']['gross_mean_bps']} bps (Kill) | K4 (+0.0025R) verfehlt K1_ABL_1D (+0.037R).",
                },
            },
            "benchmark_vs_placebo": "Kein einziges US-Kurz-TF-Modell (0 von 9 Hypothesen + 0 von 36 Einzelindikatoren) bringt einen Mehrwert über 1d.",
            "opus_review_and_failure": "Ehrliches Gesamtfazit für US Kurz-TF: Der Bucket bleibt leer. Bei liquiden US-Large-Caps und 10 bp Kosten liegt die Rendite im Overnight-/Close-to-Close-Abschnitt, nicht im Intraday-Timing.",
        },
        # 5. R1_RESID (Crypto Groß-TF)
        {
            "id": "R1_RESID_CRYPTO",
            "title": "R1_RESID: Beta-neutrale Alt/BTC-Rotation (Crypto 1d / 4h)",
            "bucket": "GROSS_TF_CRYPTO",
            "bucket_label": "Crypto Groß-TF (1d / 4h)",
            "family": "Cross-Asset Relative-Rotation (Beta-neutral)",
            "indicator_name": "RTI_RESID (Residual Rotation Trend Index)",
            "timeframe": "1d (Primär) & 4h (Sensitivität)",
            "timeframe_rationale": "Auf 4h (q=6) und 1d (q=20) zeigte das BTC-bereinigte Residuum gepoolte VR > 1.0 (1.378 auf 1d, z_boot = +2.01) bei 12–18 % 20d-Spreads.",
            "prereg": "FOURSETUP_AMENDMENT_3.md + AMENDMENT_4.md + AMENDMENT_5.md",
            "stage_reached": "ASSET_HO_FAIL",
            "status": "FAILED_IN_HOLDOUT",
            "mechanism": "Kapital rotiert mehrtägig zwischen BTC und großen Altcoins; Abzug des kausalen 90d-BTC-Betas trennt Rotation von bloßem gehebelten BTC-Beta.",
            "metrics_rationale": [
                {"metric": "Kausales 90d-Beta (r_ALT − β_90·r_BTC) ÷ (1+β)", "why": "Neutralisiert BTC-Richtungsdrift und hält Brutto-Exposure bei 1.0 (40 bp 2-Bein-RT + 10 % p.a. Borrow)."},
                {"metric": "Vol-normierter 20d-Log-Residuen-Return × Kaufman ER(20)", "why": "Bevorzugt saubere, rauscharme Rotationstrends gegenüber zackigen Spikes."},
                {"metric": "Stop max(3×Vol_1d, 4 %), Trail max(4×Vol_1d, 5 %)", "why": "Garantiert ≥ 10× 40-bp-RT-Stop und lässt Rotationstrends ohne hartes TP auslaufen."},
            ],
            "results": {
                "IS 4 Majors (2018-01 .. 2021-06, 1d)": {
                    "trades": p4["R1_RESID_IS"]["1d"]["1x"]["trades"], "wr_pct": p4["R1_RESID_IS"]["1d"]["1x"]["wr"],
                    "pf": p4["R1_RESID_IS"]["1d"]["1x"]["pf"], "exp_r": p4["R1_RESID_IS"]["1d"]["1x"]["exp_r"],
                    "exp_r_2x": p4["R1_RESID_IS"]["1d"]["2x_exp_r"], "trimmed_r": p4["R1_RESID_IS"]["1d"]["1x"]["trimmed_exp_r_95"],
                    "t_stat": p4["R1_RESID_IS"]["1d"]["1x"]["t_clustered"],
                    "note": f"Formal FAIL an Gate 4: 2021H1 = {p4['R1_RESID_IS']['1d']['1x']['max_year_share_pct']}% (>40%), Trim {p4['R1_RESID_IS']['1d']['1x']['trimmed_exp_r_95']} < Placebo p95 ({p4b['R1_1d']['fair_placebo']['p95_exp_r']}). MTM-Corr STRAT_01: {p4['R1_RESID_IS']['1d']['corr_with_STRAT01']['mtm_corr_all_days']}.",
                },
                "Blind Asset-Holdout 12 Altcoins (2018-01 .. 2022-12)": {
                    "trades": p5["R1_asset_holdout_12coins"]["metrics_1x"]["trades"],
                    "wr_pct": p5["R1_asset_holdout_12coins"]["metrics_1x"]["wr"],
                    "pf": p5["R1_asset_holdout_12coins"]["metrics_1x"]["pf"],
                    "exp_r": p5["R1_asset_holdout_12coins"]["metrics_1x"]["exp_r"],
                    "exp_r_2x": p5["R1_asset_holdout_12coins"]["metrics_2x_80bp"]["exp_r"],
                    "trimmed_r": p5["R1_asset_holdout_12coins"]["metrics_1x"]["trimmed_exp_r_95"],
                    "t_stat": p5["R1_asset_holdout_12coins"]["metrics_1x"]["t_clustered"],
                    "note": f"1000-Seed Placebo p95: +{p5['R1_asset_holdout_12coins']['fair_placebo_1000']['p95_exp_r']}R | 2022: -30.55R (PF 0.571, WR 25.2%).",
                },
            },
            "benchmark_vs_placebo": "Im IS schlug R1_1d zwar den unbedingten Placebo (+0.846R vs +0.474R), verfehlte aber Gate 4 (54.1% aus 2021H1, Trimmed < Placebo p95). Im blinden 12-Coin Asset-Holdout komplett eingebrochen (PF 1.001, E[R] +0.0006 < Placebo p95 +0.0582).",
            "opus_review_and_failure": "Altcoin-Rotation 2018–2021H1 profitierte stark von spezifischen Altseasons (2021H1). Im Bärenmarkt 2022 brachen Altcoins relativ zu BTC chaotisch ein und verursachten auf 12 unberührten Coins -30.55R. Sauber als falsifiziert verbucht.",
        },
        # 6. TPQ, TPQ-O, REG & XSM (Crypto & US Groß-TF)
        {
            "id": "TPQ_REG_XSM_CRYPTO",
            "title": "TPQ / TPQ-O (Trend Persistence Quality), REG Dual-Engine & XSM Rotation",
            "bucket": "GROSS_TF_CRYPTO",
            "bucket_label": "Crypto Groß-TF (4h / 8h / 1d)",
            "family": "Zeitreihen-Momentum / Regime-Switching",
            "indicator_name": "TPQ (Multi-Horizont Mom × ER ÷ Semivarianz), VR-Regime, XSM-Residual",
            "timeframe": "4h / 8h / 1d",
            "timeframe_rationale": "Groß-TFs gewählt, damit Trends über Wochen laufen und Stop-Distanzen ≥ 7–25 % betragen.",
            "prereg": "FOURSETUP_PREREGISTRATION.md + AMENDMENT_2.md",
            "stage_reached": "IS_FAIL",
            "status": "FAILED_IN_IS",
            "mechanism": "TPQ bewertet Trendqualität über Kaufman-ER und Downside-Semivarianz (RS⁻/RS⁺); REG schaltet per Lo-MacKinlay-VR zwischen Trend und Range.",
            "metrics_rationale": [
                {"metric": "TPQ: Multi-Horizont Mom (20/60/120) × ER ÷ (1 + max(0, RS⁻/RS⁺ − 1))", "why": "Sollte verrauschte Trends und Crash-Anfälligkeit (Daniel/Moskowitz) filtern."},
                {"metric": "REG: Lo-MacKinlay VR(q=5) + Hysterese", "why": "Statistischer Test auf Persistenz (VR>1) vs Mean-Reversion (VR<1)."},
            ],
            "results": {
                "TPQ_8h_LS & TPQ-O Overlay vs Donchian 20/55 (IS)": {
                    "trades": p1["DONCH8h_vs_TPQO"]["TPQ_O"]["trades"], "wr_pct": p1["DONCH8h_vs_TPQO"]["TPQ_O"]["wr"],
                    "pf": p1["DONCH8h_vs_TPQO"]["TPQ_O"]["pf"], "exp_r": p1["DONCH8h_vs_TPQO"]["TPQ_O"]["exp_r"],
                    "exp_r_2x": None, "trimmed_r": p1["DONCH8h_vs_TPQO"]["TPQ_O"]["trimmed_exp_r_95"],
                    "t_stat": p1["DONCH8h_vs_TPQO"]["TPQ_O"]["t_clustered"],
                    "note": f"TPQ_8h_LS (+0.370R) und TPQ-O (+0.690R, SR 1.21) unterlagen naivem Donchian 20/55 (+0.806R, SR 1.56). MTM-Corr zu STRAT_01: {p3['mtm_correlations']['TPQO_vs_STRAT01']['mtm_corr_all_days']} (aktiv {p3['mtm_correlations']['TPQO_vs_STRAT01']['mtm_corr_active_days']}).",
                },
                "REG Dual-Engine & XSM_CRYPTO (IS)": {
                    "trades": sig_s1["REG_CRYPTO_8h_DUAL"]["trades"], "wr_pct": sig_s1["REG_CRYPTO_8h_DUAL"]["wr"],
                    "pf": sig_s1["REG_CRYPTO_8h_DUAL"]["pf"], "exp_r": sig_s1["REG_CRYPTO_8h_DUAL"]["exp_r"],
                    "exp_r_2x": sig_s1["REG_CRYPTO_8h_DUAL"]["exp_r_2x_cost"], "trimmed_r": sig_s1["REG_CRYPTO_8h_DUAL"]["trimmed_exp_r_95"],
                    "t_stat": sig_s1["REG_CRYPTO_8h_DUAL"]["t_clustered"],
                    "note": f"REG Range-Engine zerstörte Trend (PF 0.67–0.76). XSM_8h SR +0.786 = Invertiertes Ranking (+0.783).",
                },
            },
            "benchmark_vs_placebo": "TPQ/TPQ-O bringt keinen Mehrwert über Donchian 20/55 und verfehlt Gate 6 (MTM-Korrelation 0.58–0.65 zu STRAT_01).",
            "opus_review_and_failure": "Die eigenen Exit-Filter von TPQ kosteten Rendite; ohne sie ist TPQ-O eine teurere, langsamer reagierende und stark korrelierte Kopie des bestehenden STRAT_01-Clusters.",
        },
        # 7. R2 (US Groß-TF Monatsende-Rebalancing)
        {
            "id": "R2_US_REBAL_1D",
            "title": "R2: Institutionelles Monatsende-Rebalancing SPY vs. TLT (US 1d)",
            "bucket": "GROSS_TF_US",
            "bucket_label": "US Groß-TF (1d)",
            "family": "Kalender-/Mandatsfluss (Rebalancing)",
            "indicator_name": "RPI (Rebalancing Pressure Index)",
            "timeframe": "1d (5 Handelstage bis Monatsende)",
            "timeframe_rationale": "Balanced-/Target-Date-Fonds rebalancieren an festen Monatsenden; tägliche Ausführung (Open t_end-4 bis Close t_end) minimiert Turnover auf ~12 Trades/Jahr.",
            "prereg": "FOURSETUP_AMENDMENT_3.md + AMENDMENT_4.md + AMENDMENT_5.md",
            "stage_reached": "HO_FAIL",
            "status": "FAILED_IN_HOLDOUT",
            "mechanism": "Liegt SPY im Monat deutlich vor TLT, müssen Fonds mit festen Zielquoten vor Monatsultimo Aktien verkaufen und Anleihen kaufen (bzw. umgekehrt).",
            "metrics_rationale": [
                {"metric": "RPI = (MTD_SPY − MTD_TLT) ÷ (Std60(r_diff) · √Tage_MTD) an t_end−5", "why": "Normiert die bisherige Monats-Outperformance auf das aktuelle Vola-Regime (ohne Schwellenwert-Tuning)."},
                {"metric": "Dollarneutrale Position w = clip(−RPI, −1, +1) auf (SPY − TLT)/2", "why": "Eliminiert direktionales Markt-Beta und handelt proportional zur Rebalancing-Spannung."},
            ],
            "results": {
                "IS (2007-03 .. 2018-12, 142 Mon.)": {
                    "trades": 142, "wr_pct": p4["R2_validation"]["IS"]["trade_2x_20bp"]["wr_pct"],
                    "pf": None, "exp_r": None, "exp_r_2x": None, "trimmed_r": None,
                    "t_stat": p4["R2_validation"]["IS"]["regression"]["t_hac"],
                    "note": f"β = +{p4['R2_validation']['IS']['regression']['beta_bps_per_z']} bps/σ | 2x(20bp): +{p4['R2_validation']['IS']['trade_2x_20bp']['mean_bps']} bps/Mo, SR +{p4['R2_validation']['IS']['trade_2x_20bp']['sharpe_ann']}, MaxDD {p4['R2_validation']['IS']['trade_2x_20bp']['max_dd_pct']}% | Offset-Placebo PASS (48.9 vs p90 19.0).",
                },
                "VAL-1 & VAL-2 (2019-01 .. 2024-06, 66 Mon.)": {
                    "trades": 66, "wr_pct": p4["R2_validation"]["VAL_ALL"]["trade_2x_20bp"]["wr_pct"],
                    "pf": None, "exp_r": None, "exp_r_2x": None, "trimmed_r": None,
                    "t_stat": p4["R2_validation"]["VAL_ALL"]["regression"]["t_hac"],
                    "note": f"β = +{p4['R2_validation']['VAL_ALL']['regression']['beta_bps_per_z']} bps | 2022 Stress: +{p4['R2_validation']['STRESS_2022']['trade_2x_20bp']['mean_bps']} bps (SR +{p4['R2_validation']['STRESS_2022']['trade_2x_20bp']['sharpe_ann']}) | IS+Val gepoolt: t_hac = +{p4['R2_validation']['IS_PLUS_VAL']['regression']['t_hac']}.",
                },
                "BLIND HOLDOUT (2024-07 .. 2026-10, 28 Mon.)": {
                    "trades": 28, "wr_pct": p5["R2"]["holdout_2024_07_to_2026_10"]["trade_2x_20bp"]["wr_pct"],
                    "pf": None, "exp_r": None, "exp_r_2x": None, "trimmed_r": None,
                    "t_stat": p5["R2"]["holdout_2024_07_to_2026_10"]["regression"]["t_hac"],
                    "note": f"β = {p5['R2']['holdout_2024_07_to_2026_10']['regression']['beta_bps_per_z']} bps | 1x: {p5['R2']['holdout_2024_07_to_2026_10']['trade_1x_10bp']['mean_bps']} bps (SR {p5['R2']['holdout_2024_07_to_2026_10']['trade_1x_10bp']['sharpe_ann']}) | 2x: {p5['R2']['holdout_2024_07_to_2026_10']['trade_2x_20bp']['mean_bps']} bps (SR {p5['R2']['holdout_2024_07_to_2026_10']['trade_2x_20bp']['sharpe_ann']}).",
                },
            },
            "benchmark_vs_placebo": "IS+Val schlug alle Lags (t_hac 3.13–3.64) und das 16d-Mid-Month-Placebo (t_hac +0.39). Im einmaligen blinden Holdout (28 Monate) fiel R2 jedoch unter beide Primär-Gates (HO-β -5.04 < 0, 2x -13.4 bps < 0).",
            "opus_review_and_failure": "Gescheitert laut Vorregistrierung (Ursache bei SE ≈ 25 bps statistisch nicht eindeutig zwischen Effektverfall und IS-Überschätzung durch Winner's Curse trennbar). Kein Nachtuning, sauber verworfen.",
        },
        # 8. G2 (+ LEI) US 1d Mean-Reversion
        {
            "id": "G2_US_ETF_1D",
            "title": "G2: Index-ETF IBS/RSI(2) Mean-Reversion (+ LEI-Ablation, US 1d)",
            "bucket": "GROSS_TF_US",
            "bucket_label": "US Groß-TF (1d)",
            "family": "Kurzfristige Index-ETF Mean-Reversion",
            "indicator_name": "IBS + RSI(2) + SMA(200)-Doppelregime (vs LEI-Composite)",
            "timeframe": "1d (6 Index-ETFs: SPY, QQQ, DIA, EWG, EWJ, EWU)",
            "timeframe_rationale": "Einzelaktien 1d zeigten Survivorship-Bias; Index-ETFs sind frei von Delisting-Verzerrung und hatten in 2007–2018 hohe negative Autokorrelation.",
            "prereg": "US_PROTOCOL_AMENDMENT.md + AMENDMENT_2.md",
            "stage_reached": "VAL_FAIL",
            "status": "FAILED_IN_VAL",
            "mechanism": "Kurzfristige Überverkauft-Liquiditätsprämie in liquiden Index-ETFs, geschützt durch doppelten SMA(200)-Aufwärtsregime-Filter.",
            "metrics_rationale": [
                {"metric": "IBS < 0.20 & RSI(2) < 15", "why": "Misst Schlusskurs nahe Tagestief nach zwei Abwärtstagen; sparsamer und stärker als der gleichgewichtete LEI z-Composite (+0.034R)."},
                {"metric": "SPY > SMA200 AND ETF > SMA200", "why": "Blockt Bärenmärkte wie 2008 und 2022 und begrenzt den linken Tail (CVaR5 = -1.05R)."},
            ],
            "results": {
                "IS (2007-03 .. 2018-12)": {
                    "trades": p1["G2_vs_LEI_US_1d"]["G2"]["trades"], "wr_pct": p1["G2_vs_LEI_US_1d"]["G2"]["wr"],
                    "pf": p1["G2_vs_LEI_US_1d"]["G2"]["pf"], "exp_r": p1["G2_vs_LEI_US_1d"]["G2"]["exp_r"],
                    "exp_r_2x": p1["G2_vs_LEI_US_1d"]["G2_2x"], "trimmed_r": p1["G2_vs_LEI_US_1d"]["G2"]["trimmed_exp_r_95"],
                    "t_stat": p1["G2_vs_LEI_US_1d"]["G2"]["t_clustered"],
                    "note": f"27/27 Plateau positiv | Placebo p95: +{p1['G2_vs_LEI_US_1d']['placebo_G2']['p95_exp_r']}R | LEI nur +{p1['G2_vs_LEI_US_1d']['LEI']['exp_r']}R.",
                },
                "VAL-1 (2019-2022) & VAL-2 (2023-2024H1)": {
                    "trades": p2["G2_US_1d_ETF"]["val_all_1x"]["trades"], "wr_pct": p2["G2_US_1d_ETF"]["val_all_1x"]["wr"],
                    "pf": p2["G2_US_1d_ETF"]["val_all_1x"]["pf"], "exp_r": p2["G2_US_1d_ETF"]["val_all_1x"]["exp_r"],
                    "exp_r_2x": p2["G2_US_1d_ETF"]["val_all_2x_exp_r"], "trimmed_r": p2["G2_US_1d_ETF"]["val_all_1x"]["trimmed_exp_r_95"],
                    "t_stat": p2["G2_US_1d_ETF"]["val_all_1x"]["t_clustered"],
                    "note": f"Val-1: +0.032R (PF 1.19) -> Val-2: {p2['G2_US_1d_ETF']['val2_2023_2024H1_1x']['exp_r']:+.4f}R (PF {p2['G2_US_1d_ETF']['val2_2023_2024H1_1x']['pf']}, WR {p2['G2_US_1d_ETF']['val2_2023_2024H1_1x']['wr']}%) | Placebo p95: +{p2['G2_US_1d_ETF']['val_placebo']['p95_exp_r']}R.",
                },
            },
            "benchmark_vs_placebo": "Val (+0.010R) verfehlt das Regime-Placebo (+0.048R) deutlich und fällt schrittweise ab (+0.070R -> +0.032R -> -0.023R).",
            "opus_review_and_failure": "Lehrbuch-Beispiel für Post-Publication Alpha Decay eines seit 2008/2013 bekannten Signals im modernen 0DTE-/Market-Making-Umfeld.",
        },
        # 9. G1 & G3 (US Groß-TF Macro TSMOM & ResRev)
        {
            "id": "G1_G3_US_1D",
            "title": "G1 (12-ETF TSMOM Vol-Targeting) & G3 (Weekly Residual Reversal L-S)",
            "bucket": "GROSS_TF_US",
            "bucket_label": "US Groß-TF (1d)",
            "family": "Multi-Asset TSMOM & Cross-Sectional L-S Reversal",
            "indicator_name": "21/63/252d Excess-Sign Vol-Target & 5d Beta-Residual Quintile",
            "timeframe": "1d (wöchentliches Rebalancing)",
            "timeframe_rationale": "Wöchentliches Rebalancing hält Handelskosten auf 1d extrem niedrig.",
            "prereg": "US_PROTOCOL_AMENDMENT.md",
            "stage_reached": "IS_FAIL",
            "status": "FAILED_IN_IS",
            "mechanism": "G1: Trendfolge über 12 Makro-ETFs. G3: Wöchentliche Liquiditäts-Umkehr (Long unterstes Residual-Quintil, Short oberstes).",
            "metrics_rationale": [
                {"metric": "G1: Sign-Blend (21/63/252d) ÷ Vol_60", "why": "Klassisches Moskowitz/Ooi/Pedersen TSMOM mit Volatilitäts-Skalierung."},
                {"metric": "G3: Long Q1 − Short Q5 der 5d-SPY-Residuen", "why": "Marktneutrale Eliminierung von Survivorship-Long-Drift."},
            ],
            "results": {
                "IS (2007-03 .. 2018-12)": {
                    "trades": None, "wr_pct": None, "pf": None, "exp_r": None, "exp_r_2x": None, "trimmed_r": None, "t_stat": None,
                    "note": f"G1 Excess-Sharpe {us_piv['G1_US_1d_TSMOM_1x']['tsmom']['excess_sharpe']} (2x: {us_piv['G1_US_1d_TSMOM_2x']['tsmom']['excess_sharpe']}) vs SPY {us_piv['G1_US_1d_TSMOM_1x']['spy']['excess_sharpe']} & 60/40 {us_piv['G1_US_1d_TSMOM_1x']['60_40']['excess_sharpe']} | G3 Sharpe {us_piv['G3_US_1d_ResRev_1x']['all']['sharpe']} (2x: {us_piv['G3_US_1d_ResRev_2x']['all']['sharpe']}).",
                },
            },
            "benchmark_vs_placebo": "G1 unterliegt 60/40 (0.307 vs 0.592); G3 ist bei 1x und 2x Kosten stark negativ (Sharpe -0.379 / -0.731).",
            "opus_review_and_failure": "2009–2018 war für FX/Rohstoff-TSMOM eine bekannte Dürrephase; wöchentliche Large-Cap-Residual-Reversal ist durch Kosten und effizientes Arbitrage-Kapital erodiert.",
        },
    ]

    holdout_ledger = [
        {"window": "Crypto Zeit-Holdout (2023-01 .. 2026-11, 5 Majors)", "status": "VERBRAUCHT (Grad B)", "opened_by": "Frühere Audits (STRAT_01..74, b4_vsa, s2) vor diesem Projekt", "finding": "Bullenmarkt-Regime 2023–25 & Abflachung 2026 bekannt; für neue Hypothesen nicht mehr blind."},
        {"window": "Crypto Asset-Holdout (12 unberührte Binance-Altcoins, 2018–2022)", "status": "VERBRAUCHT (FAILED)", "opened_by": "Phase 5 (R1_RESID, 2026-12-06)", "finding": "R1_RESID fiel mit PF 1.001, E[R] +0.0006R (< Placebo p95 +0.0582R) und -30.55R in 2022 durch."},
        {"window": "US ETF Zeit-Holdout (2024-07 .. 2026-10, SPY/TLT, 28 Monate)", "status": "VERBRAUCHT (FAILED)", "opened_by": "Phase 5 (R2 Rebalancing, 2026-12-06)", "finding": "R2 fiel mit β -5.04 bps (t -0.20) und -13.4 bps/Mo bei 2× Kosten durch; Makro-Regime 2024–26 jetzt bekannt."},
        {"window": "US Intraday Parquet-Holdout (2024-07 .. 2026-12, 46 Titel)", "status": "UNBERÜHRT (GESPERRT)", "opened_by": "Nie geöffnet (kein K1–K4-Kandidat bestand IS)", "finding": "Kein Kandidat qualifizierte sich für Validation oder Holdout."},
        {"window": "Binance Futures Funding/Basis (ab 2019-09) / Forward-Paper", "status": "UNBERÜHRT (EXTERN)", "opened_by": "Noch nicht geladen (benötigt User-Freigabe & Vorregistrierung)", "finding": "Einzige lokale Lücke mit neuer Nicht-OHLCV-Informationsklasse (R3 Carry/Positionierung)."},
    ]

    family_summary = [
        {"family": "1. Ausbruch / Trendfolge (OHLCV)", "tested": "CEX (30m/1h/2h), TPQ, TPQ-O, REG_Trend, DONCH8h, G1 TSMOM, K4/RS", "status": "Keine neue unkorrelierte Edge-Quelle über STRAT_01 hinaus (CEX Val PF 0.49; TPQ-O Corr 0.58–0.65 zu STRAT_01)."},
        {"family": "2. Kurzfristige Mean-Reversion / Exhaustion", "tested": "FFX (15m/30m/1h), REG_Range, G2 (IBS/RSI2 1d), LEI, K1 (1h VWAP), K4 (15:45)", "status": "FFX/K1/K4 in IS tot; G2 zeigt klassischen Post-Publication Alpha Decay (IS PF 1.65 -> Val-1 1.19 -> Val-2 0.84)."},
        {"family": "3. Intraday Session- & Gap-Mikrostruktur", "tested": "ORAX (15m/30m Crypto & US), K2 (30m News-Gap 2×2)", "status": "Bei 10–20 bp Kosten nach Slippage bereits brutto zu schwach bzw. negativ."},
        {"family": "4. Statistische Arbitrage / Spread-Reversion", "tested": "K3 (1h Aktie vs SPY), G3 (Weekly ResRev), C-K1 (1h ALT/BTC)", "status": "K3 (-10.4 bp brutto) und G3 (SR -0.38) tot; C-K1 (+15.8 bp brutto) scheitert an 40 bp 2-Bein-Kosten (-24.2 bp netto)."},
        {"family": "5. Cross-Sectional Rotation (Momentum / Beta-neutral)", "tested": "XSM (Crypto 8h/1d, US 1d), R1_RESID (4h/1d, 12-Coin Asset-Holdout)", "status": "XSM scheiterte an invertierter Placebo-Kontrolle; R1_RESID verlor im 12-Coin-Holdout 2022 -30.55R (PF 1.001)."},
        {"family": "6. Kalender- & Mandatsfluss", "tested": "R2 (SPY vs TLT Monatsende-Rebalancing, 2007–2026)", "status": "Bestand IS (t_hac +2.68) und Val-1/Val-2 (gepoolt t_hac +3.13), scheiterte aber im einmaligen blinden Holdout (-13.4 bps, β -5.04)."},
    ]

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "executive_verdict": "HONEST_NULL_RESULT_ON_LOCAL_OHLCV",
        "headline": "Wissenschaftliches Audit (6 Opus-Runden, 5 Vorregistrierungen): Warum alle neuen OHLCV-Kandidaten Out-of-Sample verworfen wurden",
        "summary_points": [
            "Auf rein lokalen Spot-OHLCV-Daten sind die verfügbaren blinden Holdout-Fenster (Crypto Zeit-Holdout, 12-Coin Asset-Holdout, US 2024-07..2026-10) nun vollständig geprüft bzw. verbraucht — ohne dass eine der neuen Hypothesen alle Gates von IS über Val bis in den blinden Holdout überlebt hat.",
            "Kurzfristige Strategien (15m/30m/1h) scheiterten bei Crypto und US strukturell: Entweder reichten die Brutto-Moves nicht über Kosten + Slippage (ORAX, C-K1, K1–K4), oder die Intraday-Logik brach im Regime-Wechsel zusammen (CEX_CRYPTO_1h: IS +0.148R -> Val -0.241R).",
            "Die zwei aussichtsreichsten Groß-TF-Ansätze überstanden IS (und bei R2 sogar Val-1 & Val-2 inkl. 2022 mit SR +1.51), scheiterten aber im blinden Holdout: G2 (IBS/RSI2) verfiel post-publication auf PF 0.84, R1_RESID brach 2022 auf 12 unberührten Coins ein (PF 1.001), und R2 (SPY/TLT Monatsende) fiel 2024–2026 auf -13.4 bps/Mo.",
            "Konsequenz gemäß Opus-Audit: Kein Nachtuning und keine erzwungenen Overfit-Strategien. Für echte neue Information wäre eine Nicht-OHLCV-Datenklasse (R3: Binance Futures Funding/Basis-Carry + verpflichtender 6–12-Monats-Forward-Paper-Lauf) erforderlich.",
        ],
        "hypotheses": hypotheses,
        "holdout_ledger": holdout_ledger,
        "family_summary": family_summary,
    }

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Exported {OUT_FILE} ({len(hypotheses)} entries)")
    return report


if __name__ == "__main__":
    build_report()
