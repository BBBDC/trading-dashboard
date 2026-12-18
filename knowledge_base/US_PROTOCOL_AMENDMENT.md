# Protokoll-Amendment: US-Aktien & ETFs (Kurz-TF & Groß-TF)

**Datum:** 2026-12-06  
**Status:** Eingefroren vor jedem Test der neuen Hypothesen K1–K3 und G1–G3  
**Auslöser:** Alle 19 ersten US-IS-Tests auf `2020-08 .. 2022-12` sind gescheitert (ORAX brutto +0.059R, CEX -0.079R, FFX -0.114R, TPQ 1d +0.038R mit 120-Bar-Warmup-Verkürzung und Shorts -0.328R).

---

## 1. Korrekturen am Versuchsdesign & Kontaminations-Erklärung

1. **Keine EOD-Flat-Varianten auf US-Einzelaktien mehr:** Intraday-Edges mit erzwungenem Session-Close-Exit scheiterten bereits brutto (`+0.059R` vs. Gate `0.15R`).
2. **Keine Einzelaktien-Shorts auf `1d`:** Bärenmarktrallyes + unmodellierte Leihgebühren machen Einzelaktien-Shorts toxisch (`-0.328R`). Short-Exposure auf US nur über hochliquide ETFs (`TLT`, `SPY`, `QQQ`) oder Cash.
3. **Mindest-Stop für Kurz-TF US auf `>= 2.0 %` (`>= 20 × RT`):** Dadurch bleiben Kosten `<= 0.05R` (Stop-Exits `<= 0.10R`). Kurz-TF (`30m` / `1h`) dient als **Entry-Timing**, Haltedauer ist Swing (`1–10 Tage`), mit Gap-Through-SL-Fill zum Gap-Open + Slippage.
4. **Protokoll-Split für US Groß-TF (`1d`):**
   - **Datenbasis primär (keine Einzelaktien-Survivorship-Verzerrung):** Die **12 rollfreien Macro/Equity-ETFs** aus `knowledge_base/audit_cache/*_1d.json` (`SPY, QQQ, DIA, EWG, EWJ, EWU, TLT, IEF, GLD, DBC, FXE, FXY`, 2006–2026, inkl. `IRX` T-Bill-Zins).
   - **Zeitsplit (1d ETFs):**
     - **IS:** `2007-03-01 .. 2018-12-31` (enthält 2008 GFC, 2011 Eurokrise, 2015/16 China/Öl, Q4 2018)
     - **Val-1:** `2019-01-01 .. 2022-12-31` (COVID-Crash 2020, Bulle 2021, Zins-Bär 2022)
     - **Val-2:** `2023-01-01 .. 2024-06-30`
     - **Holdout (strictly blind in `us_parquet`):** `2024-07-01 .. 2026-12-02`
   - *Kontaminations-Hinweis:* `2008–2021` und `2022–2026` der Macro-ETFs wurden in früheren Studien (`STRAT_01`, `STRAT_03`, `RP-Trend`, `test_wma233_macro_etfs.py`) teilweise bereits für Trend-Allokationen ausgewertet (`G1` ist daher als *Grad B / konfirmatorisch* zu werten, während `G2`, `G3` und alle Intraday-Hypothesen `K1–K3` auf `2024-07+` strikt blind sind).
5. **US Kurz-TF (`30m` / `1h`, `parquet_lake` ab `2020-07-27`):**
   - **IS:** `2020-08-01 .. 2022-12-31`
   - **Val:** `2023-01-01 .. 2024-06-30`
   - **Holdout (strictly blind):** `2024-07-01 .. 2026-12-02`
   - Pflicht-Ablation: Jede Kurz-TF-Hypothese muss ihren `1d`-Open/Close-Zwilling ohne Intraday-Trigger um **mindestens `+0.05R`** schlagen, sonst bleibt der Bucket ehrlich leer!

---

## 2. Eingefrorene neue Hypothesen-Familie (eigene BH-FDR-Familie)

### Kurz-TF US (`30m` / `1h`, Entry-Timing für Swing)
- **K1 — Trend-Pullback mit Intraday-VWAP-Reclaim (`1h` Trigger, 2–5 Tage Swing):**
  - Regime: `Stock > SMA200(1d)` AND `SPY > SMA200(1d)`.
  - Setup (`1d` Vortag geschlossen): `RSI(2) < 15` oder `Close < DonchianLow(5)`.
  - Intraday-Trigger (`1h`, nach `10:30 NY`): `Close(1h) > Session-VWAP` UND `Close(1h) > EMA(8, 1h)` UND kein Volumen-Abverkauf (`Close > Open`).
  - Stop: `max(Pullback-Tief-Abstand, 2.5 * ATR_1d, 2.0%)`. Exit: `Close(1d) > PrevDayHigh` oder `max_hold = 5 Tage`.
  - **Ablation (`K1_ABL_1D`):** Identisches `1d`-Setup mit blindem Entry am nächsten `Open` ohne `1h`-Trigger.
- **K2 — News-Gap mit RVOL-Interaktion (`30m`, 2×2-Design, 3–10 Tage Hold):**
  - Event: `|Gap| >= max(3.0%, 1.5 * ATR20(1d))`.
  - 2×2-Zellen: `High RVOL (30m Slot-RVOL >= 2.5)` vs `Low RVOL (< 1.5)` × `Continuation` vs `Fade`.
  - Kosten: **2× Kosten (`20 bp`) als Basisfall** (Gap-Tage haben breitere Spreads!).
- **K3 — Residual-Dispersion Aktie vs `SPY` (`1h`, 1–3 Tage Hold, beta-gehedgt):**
  - Idiosynkratischer `1h`-Residual-Return über `6` Bars minus `beta_60 * SPY_return`, z-Score `<= -2.5` (Long Aktie, Short `beta * SPY`), `20 bp` Kosten (2 Beine). Kill-Gate: Brutto-Spread `< 30 bp` -> sofort verwerfen.

### Groß-TF US (`1d`, IS `2007-03 .. 2018-12`)
- **G1 — Multi-Asset ETF Time-Series Momentum mit Vol-Targeting (`12 ETFs`, wöchentliches Rebalancing):**
  - Signal: Durchschnitt der Vol-skalierten `21/63/252`-Tage-Excess-Renditen (vs `IRX`). Gewicht proportional zu `sign(Signal) * (TargetVol / Vol_60)` (Long & Short auf liquide Macro-ETFs), Portfolio-Sharpe & MaxDD vs `SPY` und `60/40`.
- **G2 — IBS / RSI(2) Mean-Reversion auf liquide Index-/Sektor-ETFs (`SPY, QQQ, DIA, EWG, EWJ, EWU`):**
  - Regime: `SPY > SMA200` AND `ETF > SMA200`. Entry bei `IBS < 0.20` und `RSI(2) < 15`. Exit bei `Close > PrevHigh` oder nach `5` Tagen; Katastrophen-Stop `max(3.5 * ATR14, 4%)`. Pflicht-Check: Trimmed `E[R] > 0` und `CVaR(5%) >= -2.5R`.
- **G3 — Wöchentliche kurzfristige Residual-Umkehr (Cross-Sectional Long-Minus-Short Spread auf US Large-Caps):**
  - 5-Tage Residual-Return vs `SPY` (`t-5..t`), Long unterstes Quintil, Short oberstes Quintil (marktneutral), Rebalancing alle 5 Handelstage, Konditionierung auf `SPY`-Volatilitäts-Regime prüfen.
