# Pre-Registration: Experimente 1–4 (Holm-Bonferroni-Familie, FWER = 5 %)

**Stand:** 2026-12-26  
**Basis-Commit (eingefrorener Shadow-Paper Tracker v2.0):** `776ffb750a54` (`freeze_hash=d780c0b78c9c0fda`)  
**Audits:** `OPUS_AUDIT_ETF_AND_SINGLE_ASSET.md`, `OPUS_AUDIT_SELF_LEARNING_AND_TF_TRANSFER.md`

> **Unveränderlichkeits-Regel:** Keines der 9 eingefrorenen `CORE_SOURCE_FILES` des laufenden Prospective Shadow-Paper Trackers (`shadow_paper.py`, `engine.py`, `strategies.py`, `indicators.py`, `p2_panel_hedged_weakness.py`, `config.py`, `data_loader.py`, `p1_crypto_breadth.py`, `sip_downloader.py`) wird im Rahmen dieser 4 Experimente verändert. Alle 4 Primär-Endpunkte werden **vor** dem ersten Code-Lauf von Experiment 1 per Git-Commit eingefroren.

---

## 0. Globale Testfamilie & Holm-Korrektur

- **Familiengröße:** `m = 4` konfirmatorische Primär-Endpunkte (`p_1, p_2, p_3, p_4`), jeweils **einseitig**.
- **Family-Wise Error Rate (FWER):** `5 %` nach Holm-Bonferroni.
- **Schwellen für sortierte p-Werte `p_(1) ≤ p_(2) ≤ p_(3) ≤ p_(4)`:**
  - Rang 1: `0,0125` (1,25 %)
  - Rang 2: `0,0167` (1,67 %)
  - Rang 3: `0,0250` (2,50 %)
  - Rang 4: `0,0500` (5,00 %)
- Abgebrochene oder wegen technischem Stopp verworfene Experimente zählen als `p = 1,0`.
- Nach Sichtung eines Ergebnisses erfolgt **keine** Parameter-Nachbesserung und **keine** Anpassung der Folge-Endpunkte.

---

## 1. Experiment 1: Sleeve-B-Leg-Zerlegung & Sektor-ETF-Hedge (Variante A1)

### Transparenz zu Commit `776ffb750a54` & Panel-Selektion
- **Sleeve-B-Definition (`p2_panel_hedged_weakness.py`):** `SECTOR_NEUTRAL_MOM` mit `lookback=180`, `skip_days=10`, `rebal_days=21`, `quantile=0.20`, Score `((C[t-10]/C[t-190]) - 1) / (ATR20_pct[t] * sqrt(180))`. Gleichgewichtung über alle aktiven Sektoren (`≥ 4` gültige Titel je Sektor, `≥ 12` gesamt), `w_sec_budget = 0,5 / n_active_sectors` (Long `+0,50`, Short `-0,50`, 1,0× Brutto-Exposure).
- **Panel-Selektion (`PANEL_SECTORS`, 145 Titel):** Manuell zusammengestelltes 9-Sektor-US-Panel aus 2026er Sicht (inkl. bewusst aufgenommener gefallener Large Caps wie `INTC, PYPL, BA, WBA, PARA, VFC, KSS, M, PTON, ZM, DOCU, MRNA, F, T, VZ, CVS, NKE, SBUX, TGT, DG, DLTR, ALB, ENPH, LUV, AAL, CCL, MMM, HPQ`, jedoch **kein** strikt Point-in-Time-Index). Daher enthält `W − E` potenziell einseitigen Panel-/Survivorship-Bias, den wir über `W − U` und `U − E` explizit isolieren.

### Verbindliche Spezifikation (18 Opus-Punkte)
- **Notationen:** `W` = Top-20%-Gewinner je Sektor, `L` = Bottom-20%-Verlierer je Sektor, `U` = alle gültigen Panel-Aktien des Sektors gleichgewichtet, `E` = zugehöriger Sektor-ETF (bzw. fixer Composite-ETF).
- **Signal:** Unveränderte Sleeve-B-Regel aus `776ffb750a54`, kein Tuning.
- **Daten:** `us_panel_1d_sip` + Alpaca SIP `adjustment=all` Tagesdaten für Sektor-ETFs & `SPY` (`2016-01-01` bis letzter gemeinsamer Datentag `2026-12-02`). Warm-up 2016; Auswertung ab erstem Rebalance `≥ 2017-01-01`.
- **Algebraische Zerlegung:**
  - `W − L = (W − U) + (U − L)`
  - `A1 = W − E = (W − U) + (U − E)`
- **Gewichtung:** Dollarneutral je Sektor, identische Sektorgewichte `w_sec_budget = 0,5 / n_active_sectors`.
- **Vorab festgelegtes Sektor-ETF-Mapping (vor Renditesichtung fixiert):**
  - `TECH` → `XLK` (100 %)
  - `CONS_DISC` → `XLY` (100 %)
  - `CONS_STAPLES` → `XLP` (100 %)
  - `FINANCIALS` → `XLF` (100 %)
  - `HEALTHCARE` → `XLV` (100 %)
  - `INDUSTRIALS` → `XLI` (100 %)
  - `ENERGY_MAT` (16 Titel) → `9/16 XLB?` **NEIN**, exakt nach Titelzahl: Energy (`XOM, CVX, COP, SLB, EOG, MPC, PSX, OXY, HAL` = 9) → **`9/16 XLE`**, Materials (`LIN, APD, SHW, FCX, NEM, DOW, ALB` = 7) → **`7/16 XLB`**.
  - `UTIL_REIT` (13 Titel) → Utilities/Power (`NEE, DUK, SO, D, AEP, EXC, ENPH` = 7) → **`7/13 XLU`**, REITs (`PLD, AMT, EQIX, SPG, O, PSA` = 6) → **`6/13 XLRE`**.
  - `COMM_MEDIA` (14 Titel):
    - Ab erstem Rebalance `≥ 2018-07-01`: **`100 % XLC`**.
    - Davor (alte GICS-Zuordnung): Internet/Games/Telekom (`GOOGL, META, T, VZ, TMUS, EA, TTWO, SNAP, PINS` = 9) → **`9/14 XLK`**, Medien/Netflix (`NFLX, DIS, CMCSA, WBD, PARA` = 5) → **`5/14 XLY`**.
- **Ausführung:** Signal `Close[t]`, Handel `Close[t+1]` in allen Armen identisch (keine Look-ahead-Asymmetrie).
- **Kosten (1× Basis / 2× Stress):** Aktien `5 bp`/Seite (`10 bp`), ETFs `2 bp`/Seite (`4 bp`), Short-Leihe p.a. ETFs `0,5 %` (`1,0 %`), Aktien `1,0 %` (`2,0 %`).
- **Primär-Endpunkt (`p_1`):** Annualisiertes `α` von `W − U` abzüglich **aller A1-Kosten**, aus Tagesregression auf `SPY`-Überschussrendite (`r_SPY − r_f`), Newey-West-Standardfehler mit `21` Lags, einseitig `H1: α > 0`.
- **Technischer Stopp vor Ergebnis-Auswertung:** Verletzung der Brutto-Identitäten `|(W−L) − ((W−U)+(U−L))| > 1 bp/Tag` oder `|(W−E) − ((W−U)+(U−E))| > 1 bp/Tag`, oder `> 0,5 %` fehlende ETF-Handelstage.
- **Bestehens-Kriterien (alle Pflicht):** Holm erfüllt **und** A1 (`W − E`) netto `> 0` **und** `α > 0` bei doppelten Kosten (2×) **und** `α > 0` beim Weglassen jedes einzelnen Sektors (Leave-One-Sector-Out).
- **Sekundär (ohne Freigabewirkung):** Alle Beine (`W−L`, `W−U`, `U−L`, `W−E`, `U−E`) brutto/netto, Kalenderjahre, `Open[t+1]`-Paritätscheck, sowie `W − U` ab `2007` auf dem 20-Jahres-37er-Panel (`sp500_1d`).
- **Folge bei Bestehen:** Nur Shadow Arena, **kein Kapital** (2016–2026 bereits gesehen).

---

## 2. Experiment 2: Asset-DNA-Diagnosetest (145 US-Aktien)

- **Fragestellung:** Liefern individuell pro Aktie optimierte OHLCV-Parameter out-of-sample systematisch bessere Ergebnisse als ein gemeinsames gepooltes Standard-Regelwerk?
- **Daten & Split:** `us_panel_1d_sip` (alle Aktien mit vollständiger Historie in beiden Hälften). Strenger 50/50-Split mit 21-Tage-Purge: Hälfte 1 (`2016-01-01..2021-05-31`, Warm-up 100 Tage) = Training; Hälfte 2 (`2021-07-01..2026-12-02`) = Out-of-Sample-Test.
- **Fixiertes Kandidaten-Grid (12 einfache, vol-skalierte Tagesregeln, Standard-US-Kosten 1×, Long-Only + Long/Short klar getrennt bzw. einheitliche Trend/Breakout/Pullback-Familie):**
  - 12 feste Regel-Parameter `θ_1..θ_12`: Donchian-Breakout (`L ∈ {20, 40, 80}`, Long-Only & Long/Short = 6), TSMOM-Trend (`L ∈ {20, 60, 120}`, Long-Only = 3), RSI-Pullback im Aufwärtstrend (`RSI(14) < {30, 35, 40}` über `SMA(100)` = 3). Vol-Targeting `15 % p.a.` (ATR/20d-Vol), `Signal Close[t] → Fill Open[t+1]`, Kosten `5 bp`/Seite + `1 %` Short-Leihe.
- **Wahl in Hälfte 1:** Für jede Aktie `i` wird `θ_own(i) = argmax_θ SR_H1(i, θ)` bestimmt; `θ_pool = argmax_θ Mean_i(SR_H1(i, θ))`.
- **Primär-Endpunkt (`p_2`):** Einseitiger Querschnittstest `H1: Mean_i[SR_H2(i, θ_own(i)) − SR_H2(i, θ_pool)] > 0` mittels Sektor-Cluster-robustem / Block-Bootstrap-Test (10.000 Resamples über die 9 Sektoren bzw. Aktien-Differenzen, inkl. Kontrolle auf gleichzeitige Marktkorrelation über Tages-Rendite-Differenz-Portfolio `r_own(t) − r_pool(t)` Newey-West 21 Lags — wir legen den **täglichen Portfolio-Differenz-Test `mean(r_own(t) − r_pool(t))` bzw. Differenz der Portfolio-Sharpes via Jobson-Korkie/Ledoit-Wolf + Querschnitts-Sign-Test** exakt fest: **Primär = einseitiger Newey-West-Test (21 Lags) auf den täglichen Rendite-Spread `d_t = (1/N) Σ_i [r_i(t, θ_own(i)) − r_i(t, θ_pool)] > 0`**, da dieser Querschnitts-Korrelation über Aktien exakt berücksichtigt!).
- **Sekundär (Diagnose):** Vergleich `θ_own(i)` vs. `1.000` Permutationen fremder Aktien-Parameter `θ_own(π(i))`; Querschnitts-Mittel der `ΔSR_i`; sowie 20-Jahres-Check auf dem 37er-Panel (`2006–2016` vs. `2016–2026`).
- **Folge:** Bei Nichtbestehen wird „ticker-spezifisches OHLCV-Parameter-Tuning“ dauerhaft geschlossen.

---

## 3. Experiment 3: Multi-Asset ETF-Rotation (Long-Only + T-Bills)

- **Spezifikation (nach `OPUS_AUDIT_ETF_AND_SINGLE_ASSET.md` §3.5):**
  - **Universum:** ~30 liquide, ungehebelte US-ETFs über US-Sektoren (`XLK, XLF, XLV, XLE, XLI, XLY, XLP, XLU, XLB`), Branchen (`SMH, IBB/XBI, KRE, XOP, ITA, IYT, XHB, XRT, GDX`), Internationale Aktien (`EFA, EEM, EWG, EWJ, EWU`), Anleihen (`TLT, IEF, SHY, LQD, HYG, TIP`) und Rohstoffe/Edelmetalle (`GLD, SLV, DBC, USO`) — ein ETF je Exposure, dynamische Aufnahme erst nach `252` Handelstagen Historie und Median-Dollarvolumen `≥ 20 Mio. USD/Tag`. Hinweis zu Datenquelle & Survivorship wird explizit ausgewiesen (Alpaca SIP ab 2016 + soweit verfügbar Total-Return-Historie ab 2007 über lokale `audit_cache`-Daten / Yahoo-Download).
  - **Signal:** Ungetuntes `180/10`-Momentum `(C[t-10]/C[t-190] - 1) / Vol_20(t)` — **kein Tuning**.
  - **Portfolio:** Top `20 %` der berechtigten ETFs, invers-volatilitätsgewichtet (`1/Vol_20`), monatlich rebalanciert (`21` Handelstage), Ausführung `Close[t+1]`. Bei negativem Excess-Momentum (`r_180_10 − r_f_180 < 0`) geht der Slot in T-Bills (`IRX`).
  - **Kosten:** Core/SPDR `2 bp`/Seite, Industry `5 bp`/Seite, Stress `10 bp`/Seite.
- **Primär-Endpunkt (`p_3`):** Einseitiger Cross-Sectional Rank-Permutationstest (`≥ 1.000` Permutationen) auf annualisiertes Netto-`α > 0` gegen **sowohl** `SPY` **als auch** den `Equal-Weight-Basket` desselben zulässigen Universums: `p_3 = max(p_perm_SPY, p_perm_EW)` (Intersection-Union-Test).
- **Pflicht-Zusatzkriterien:** `α > 0` in beiden Hälften, ohne das beste Kalenderjahr, ohne den besten ETF, und `SR_ETF > ρ · SR_Portfolio`.
- **Sekundär (ohne Auswahlrecht):** L/S-Version, 11-Sektor-Subset, `252/21`-Signal.

---

## 4. Experiment 4: BTC Spot/Perp Funding-Carry

- **Spezifikation (nach `OPUS_AUDIT_ETF_AND_SINGLE_ASSET.md` §4.6):**
  - **Strategie:** Ungetunter Always-On Carry: `50 %` Eigenkapital in `BTCUSDT` Spot Long + `50 %` als USDT-Margin für `BTCUSDT` Perpetual Futures Short (`0,5×` effektives Carry-Notional auf Gesamt-Eigenkapital → konservativer Sicherheitsabstand gegen Liquidation). Rebalancing-Trigger nur bei festem Margin-Drift (z. B. Spot/Margin-Abweichung `> 15 %`, keine Optimierung).
  - **Daten:** Binance `BTCUSDT` Spot Tagesdaten + `BTCUSDT` Perpetual Futures Tagesdaten + vollständige 8h-Funding-Rate-Historie (`fapi/v1/fundingRate`) ab Perp-Launch (`2019-09-10`) bis `2026-12-25`, plus `IRX` T-Bill-Rendite.
  - **Kosten:** Beide Beine realistisch (`10 bp` Spot + `5 bp` Perp pro Seite bei Auf-/Abbau & Margin-Rebalancing, Stresstest 2×).
- **Primär-Endpunkt (`p_4`):** Einseitiger Newey-West-t-Test (`21` Lags) auf positive tägliche Netto-Überschussrendite über US-T-Bills (`H1: mean(r_carry_net − r_f) > 0`).
- **Pflicht-Stresstests (sekundär):** Negative Funding-Regimes, Basis-Divergenz / maximale Liquidations-Annäherung, sowie Gegenpartei-/Börsenausfall-Haircut (`1 %`, `2 %`, `5 % p.a.`) und dynamischer 7-Tage-Funding-Filter als rein sekundärer Vergleich.
