# Pre-Registration Amendment #3: Effekt-Diagnosen R1 & R2 + Placebo-/Korrelations-Fix

**Datum:** 2026-12-06  
**Status:** Eingefroren vor jeder Diagnose (IS only; Crypto Holdout `2023+` & US Holdout `2024-07+` bleiben gesperrt).

---

## 1. Methoden-Korrekturen (Step 1)
1. **Fairer Placebo (ohne Monatsrichtungs- und Haltedauer-Leck):**
   - Gleiche Anzahl Trades, gleiches Symbol, zufällige Entry-Bars gleichmäßig über das gesamte IS-Fenster.
   - Richtung zufällig gemäß unbedingter Long-Quote der Strategie (kein Monats-Leck!).
   - Identische Exit-Regel (`D20 + 3.5×ATR`-Trail) statt vorgegebener Haltedauer.
   - Zweite Nullhypothese: Richtung = Vorzeichen der vorherigen 55-Bar-Rendite (naives Momentum).
2. **Saubere Korrelationsmessung (Gate 6):**
   - Statt Buchung der gesamten Trade-PnL auf den Exit-Tag wird die **tägliche Mark-to-Market-PnL** über alle gehaltenen Bars berechnet. Damit verschwindet das Asynchronitäts-Artefakt zwischen `4h` und `8h` Exits.

---

## 2. Bucket-Neudefinition & Effekt-Diagnosen im IS (Step 2 & 3)

Nach dem Scheitern von 9 US-Kurz-TF-Hypothesen (`ORAX, FFX, CEX_US, K1–K4`) und dem Post-Publication-Decay von `G2` (`Val PF 1.06`, `Val-2 0.84`) sowie dem `Val`-Kollaps von `CEX_1h` (`PF 0.49`) gilt das Prinzip **"First measure the effect, then build a strategy"**:

### R1: Crypto `Alt/BTC` Rotation (`ETH/BTC, BNB/BTC, XRP/BTC, SOL/BTC`, IS `2018-01 .. 2021-06`)
- **Ökonomischer Mechanismus:** Kapitalrotation zwischen BTC und großen Altcoins erzeugt einen BTC-richtungsneutralen Trend (oder Intraday-Reversion) unabhängig von `STRAT_01`.
- **Effekt-Diagnose (vor jedem Regelwerk):** Lo-MacKinlay Variance Ratio (`VR`) mit heteroskedastizitätsrobustem `z`-Test auf `log(ALT/BTC)` für `1h` (`q = 6, 24`) und `1d` (`q = 5, 20`) sowie `4h` (`q = 6, 18`), plus `Leave-XRP-Out` (SEC-Klage 12/2020) und `Leave-SOL-Out` (Start 08/2020).
- **Bauen-oder-Verwerfen-Schwelle:**
  - Für Trend (`RTI` auf `1d`/`4h`): gepooltes `VR > 1.0` mit `z >= 2.0` und einheitlichem Vorzeichen über `>= 3` von `4` Ratios (ohne reinen XRP-Effekt).
  - Für Intraday-Reversion (`C-K1` auf `1h`): `VR < 1.0` mit `z <= -2.0` und implizierter Reversion `>= 50 bp` (oberhalb 40bp 2-Bein-Kosten).
  - Sonst: **R1/C-K1 verwerfen, kein Regelwerk bauen!**

### R2: US `1d` Monatsende-Rebalancing-Druck (`SPY` vs `TLT` / `IEF`, IS `2007-03 .. 2018-12`)
- **Ökonomischer Mechanismus:** Vorgeschriebenes Monats-/Quartalsende-Rebalancing institutioneller Balanced-/Target-Date-Fonds (Harvey, Mazzoleni & Melone). Wenn Aktien (`SPY`) im Monat stark über Anleihen (`TLT`) liegen, entsteht in den letzten 5 Handelstagen vorhersehbarer Verkaufsdruck auf `SPY` (und Kaufdruck auf `TLT`).
- **Effekt-Diagnose (vor jedem Regelwerk):**
  - `RPI_t = (MTD_Return(SPY) - MTD_Return(TLT)) / Std60(r_SPY - r_TLT)`, kausal gemessen am Close **6 Handelstage vor Monatsende** (`t_end - 5`).
  - Zeitreihen-Regression der kumulierten 5-Tages-Spread-Rendite `R_{SPY-TLT}[t_end-4 .. t_end]` auf `-RPI_t` (ohne Schwellenwert-Tuning!) mit Newey-West HAC-t-Statistik, zusätzlich **Quartalsende vs. Nicht-Quartalsende** (vorab registrierte Interaktion!) sowie **Placebo-Check** gegen alle Nicht-Monatsende-5-Tages-Fenster (`t_end - 15 .. t_end - 11`).
- **Bauen-oder-Verwerfen-Schwelle:**
  - `HAC-t >= 2.0` (oder Netto-Sharpe nach `20 bp` Spread-Turnover `>= 0.45` und stärkerer Effekt am Quartalsende als an regulären Monatsenden, sowie `> Nicht-Monatsende-Placebo`).
  - Sonst: **R2 verwerfen!**

### US Kurz-TF Bucket (`<= 1h`)
- Nach 9 falsifizierten Hypothesen vorerst **als strukturell leer vorgemerkt** (wird nur wieder geöffnet, falls R1 oder R2 eine echte Intraday-Komponente begründen).
