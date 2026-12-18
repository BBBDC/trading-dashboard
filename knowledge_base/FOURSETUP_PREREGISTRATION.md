# Pre-Registration: 2 Strategien + 2 Indikatoren × 2 Assetklassen (4 Setups)

**Status:** Eingefroren vor IS-Screening (2026-12-06)  
**Beteiligt:** Antigravity Quant-Engine + Claude Opus 5.5 (`--model opus --effort high`)  
**Leitprinzip:** Keine Versteifung auf einen einzelnen Ansatz. Wir testen **6 orthogonale Hypothesen-Richtungen** (3 Kurz-TF, 3 Groß-TF) zuerst ausschließlich auf **IS**, verwerfen tote Äste gnadenlos, prüfen Überlebende auf **Val** (max. 2 Läufe je Richtung) und öffnen den **Holdout genau 1×** für höchstens 1 Kandidaten je Bucket (Kurz-Crypto, Kurz-US, Groß-Crypto, Groß-US).

---

## 1. Daten & Zeitsplits (strikt getrennt, mit Embargo)

### Crypto (`BTCUSDT, ETHUSDT, BNBUSDT, XRPUSDT, SOLUSDT`)
- **Daten:** Lokaler `parquet_lake` (`15m, 30m, 1h, 4h, 8h, 1d`), Schema `(t, o, h, l, c, v, qv, trades)`.
- **Kosten:** `20 bp` Roundtrip (`0.0020`), Stress `2× = 40 bp` (`0.0040`), plus `+20 bp` Stop-Slippage-Zuschlag auf Stop-Exits.
- **Mindest-Stop-Distanz pro Trade:** `>= 10 × RT = 2.0 %`.
- **Splits:**
  - Warmup: `2017-08-17 .. 2017-12-31`
  - **IS:** `2018-01-01 .. 2021-06-30` (Bär 2018, Range 2019, Crash 03/2020, Bulle 2020/21, Crash 05/2021)
  - **Val:** `2021-07-01 .. 2022-12-31` (Top 2021, Bär 2022)
  - **Holdout (Grad B, halb-blind, da frühere Studien 2023–2026 sahen):** `2023-01-01 .. 2026-11-28` *(SOLUSDT startet erst 2020-08 und wird in der Konzentrationsprüfung separat ausgewiesen)*.

### US-Aktien & ETFs (`46` liquide Titel mit voller Historie `2020-07-27 .. 2026-12-02`)
- **Daten:** Lokaler `parquet_lake` (`us_15m, us_30m, us_1h, us_1d`), RTH-Session (09:30–16:00 NY). *Hinweis: `us_1h` hat am Tagesende eine Halb-Bar; Intraday-Slot-Normierung verwendet `us_15m`/`us_30m`.*
- **Kosten:** `10 bp` Roundtrip (`0.0010`), Stress `2× = 20 bp` (`0.0020`), plus `+10 bp` Stop-Slippage-Zuschlag auf Stop-Exits.
- **Mindest-Stop-Distanz pro Trade:** `>= 10 × RT = 1.0 %`. Split-adjustierte Preise: keine absoluten Dollar-Level-Filter!
- **Splits:**
  - **IS:** `2020-08-01 .. 2022-12-31` (Bulle/Meme 2021 + Zins-Bärenmarkt 2022)
  - **Val:** `2023-01-01 .. 2024-06-30` (Bankenkrise 03/2023, AI-Rally, Korrektur 10/2023)
  - **Holdout (strictly blind in `us_parquet`):** `2024-07-01 .. 2026-12-02` (Aug 2024 Vol-Schock, Apr 2025 Zoll-Crash, 2025/26).

---

## 2. Hypothesen-Fächer (6 orthogonale Richtungen)

### Kurz-Timeframe-Richtungen (`15m / 30m / 1h`)
1. **Richtung A (`ORAX` — Opening-Range / Session-Acceptance-Index):**
   - Mechanismus: Informations- & Orderflow-Fortsetzung nach der Eröffnungsauktion (`09:30–10:00 NY`), Exit spätestens Session-Close (eliminiert Overnight-Gap-Risiko). Bei Crypto analog auf `00:00 UTC` / `13:30 UTC` Session-Open getestet.
   - Indikator-Metriken: `Gap / ATR_1d(20)`, `RVOL_slot` (Volumen / 20d-Median im selben Slot), `OR Efficiency Ratio` (`|C-O|/Sum|Δ|`), `Beta-bereinigte Residualrendite vs SPY/BTC`, `VWAP-Acceptance`, `Trade-Intensität (trades_z)`.
2. **Richtung B (`FFX` — Forced-Flow Exhaustion Index) mit Crash-Guard:**
   - Mechanismus: Zwangsliquidationen / Margin-Flows zahlen eine Liquiditätsprämie an konträren Liquiditätsgeber (symmetrisch Long & Short testbar, mit hartem `Crash-Guard`, damit man in strukturellen Crashs nicht ins fallende Messer greift).
   - Indikator-Metriken: `Return-Shock-z` (k-Bar-Return / EWMA-Vol), `Slot-bereinigter Log-Volume-z`, `Trade-Count-Spike (trades_z)` & `Avg-Trade-Size-z` (`qv/trades`), `Absorption / CLV-Wick-Ratio`, `Range-Expansion (Range / Median-Range(50))`, `Crash-Guard` (HTF-Slope + Vol-of-Vol + 30d-Drawdown-Guard), `VWAP-Abstand in ATR`.
3. **Richtung C (`CEX` — Multi-Day Volatility Compression-Expansion) + Donchian-Ablation:**
   - Mechanismus: Volatilität clustert und kehrt zurück; Multi-Tages-Kompression mit kostenfester Box (`>= 10x RT`) + Volumen-Austrocknung gefolgt von RVOL-Expansion + ER-Bestätigung, getriggert auf Kurz-TF (`30m`/`1h`). Pflicht-Ablation gegen simplen Donchian-Breakout mit gleichem Exit.

### Groß-Timeframe-Richtungen (`4h / 8h / 1d`)
4. **Richtung 1 (`TPQ` — Trend Persistence Quality mit asymmetrischer Semivarianz):**
   - Mechanismus: Multi-Horizont-Trend-Persistenz (Underreaction/Herding), gefiltert durch Pfad-Effizienz (`Kaufman ER`) und Frühwarnsignal über Downside-Semivarianz (`RS⁻ / RS⁺`) + Überdehnungs-Guard + Vol-Managed Sizing statt starrem Take-Profit.
5. **Richtung 2 (`XSM` — Cross-Sectional Residual-Momentum mit Markt-Regime & Dispersion):**
   - Mechanismus: Beta-bereinigtes Residual-Momentum (vermeidet reine SPY/BTC-Drift-Illusion), nur aktiv bei ausreichender Cross-Sectional Dispersion und kontrolliertem Markt-Regime; invertiertes Ranking als Placebo-Kontrolle.
6. **Richtung 3 (`REG` — Variance-Ratio Regime-Adaptive Dual-Engine):**
   - Mechanismus: Lo-MacKinlay Variance Ratio (`VR(q=5)`) + `ER` + `Vol-Regime` mit Hysterese schalten zwischen Trend-Engine (`VR > 1 + h`) und Mean-Reversion-Engine (`VR < 1 - h`). Pflicht-Ablation gegen Einzel-Engines und Zufalls-Regime.

---

## 3. Harte Falsifikations-Gates

- **Gate 0 (Kausalität):** Bitidentisches Signal bei vergifteter Zukunft (`t+1..N` durch Rauschen ersetzt); Entry `Open(t+1)`, SL vor TP, Gap-Through-SL zum Gap-Open.
- **Gate 1 (Ökonomie & IS-Vorscreening):** Stop `>= 10x RT` pro Trade; Brutto-IS `E[R] >= 0.15` und `PF >= 1.15`; Netto `E[R] > 0` bei `1x` und `2x` Kosten (inkl. Stop-Slippage).
- **Gate 2 (Statistik IS+Val):** `N >= 300` (Kurz-TF) bzw. `>= 120` (Groß-TF), `t_clustered >= 2.5` (nach Kalenderdatum), `BH-FDR q <= 0.10`, Block-Bootstrap `p < 0.05`.
- **Gate 3 (Placebo & Beta):** `E[R] > p95` (1.000 Seeds Beta-matched Placebo); Long & Short getrennt ausgewiesen; Portfolio-Sharpe & Alpha vs Buy&Hold.
- **Gate 4 (Tail & Konzentration):** Trimmed `E[R]` ohne Top 5% (`> 0` für Mean-Rev, `>= Placebo-p95` für Trend); Bottom-5%-CVaR `>= -2.5R` für Mean-Rev; kein Asset `> 40%` und kein Jahr `> 40%` des Gesamt-R; Leave-One-Asset-Out & Leave-One-Year-Out `E[R] > 0`.
- **Gate 5 (Stabilität):** `Val-E[R] >= 50% IS-E[R]`, `+1 Bar`-Verzögerung bleibt positiv, Parameter-Plateau `±25%` stabil.
- **Gate 6 (Orthogonalität):** Tägliche PnL-Korrelation zu `STRAT_01 < 0.50`.
- **Gate 7 (Holdout):** Max. 1 Kandidat pro Bucket, einmalig, `N >= 100` (Kurz) bzw. `>= 40` (Groß), `E[R] > 0` bei `1x` & `2x` Kosten, `PF >= 1.20`, `t_clustered >= 1.65`.
