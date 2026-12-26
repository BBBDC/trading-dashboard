# Strategy Evolution Lab (`strategy_evo_lab`) – Frozen Architecture Specification v2.0

**Status:** FROZEN (nach kompromisslosem Claude-Opus-High-Audit in `OPUS_AUDIT_V1.md`; alle 7 P0-Blocker behoben)  
**Design:** Gemini Neon (High) + Claude Opus (High) | **Bestandsaufnahme:** Gemini Helium

---

## 1. Kernänderungen gegenüber V1 (Behebung aller P0-Blocker)

| Blocker | Fix in V2 |
|---|---|
| **P0-1 Pseudo-WFA** | Echtes **Nested Walk-Forward**: In jedem äußeren Testfold wird die *gesamte Evolution* ausschließlich auf früheren Trainingsdaten (mit Purge + Embargo) neu ausgeführt. Nur die verkettete äußere Testkurve heißt „OOS“. |
| **P0-2 Geöffnete Holdouts** | Ehrliches **Holdout-Register**: Bereits in früheren Repo-Studien gesehene Fenster gelten als *Replikation Grad B* (Veto-Check); physische Isolation (Zone-2/3-Zeilen existieren nicht in Evolutions-Bundles); echtes blindes Gate ist Forward-Paper. |
| **P0-3 Drift statt Alpha** | Fitness optimiert **Beta-neutrales Excess-Sharpe `SR_α`** (abzgl. `IRX` T-Bill-Zins und `β × Pool-Benchmark`, `β` strikt aus Training). Hartes **Circular-Signal-Shift-Placebo-Gate** (1.000 Shifts). |
| **P0-4 Dünne IEX-Intraday-Daten** | Verifizierter **Alpaca `feed=sip` + `adjustment=all`** (vollständiger konsolidierter US-Tape ab 2016) für US Intraday; `audit_cache/sp500_1d` (2006–2026, total-return-bereinigt) für US `1d`! |
| **P0-5 US-Warmup & kurze Historie** | US `1d` nutzt 2006 als Warmup und **2007–2019** (13 Jahre, inkl. 2008/2011/2015/2018) für Nested-WFA-Evolution; 2020–2026 dient als Replikation Grad B. |
| **P0-6 Archiv/Budget-Missverhältnis** | **16 MAP-Elites-Zellen** je Lauf (`8 Familien × 2 Haltedauer-Klassen`), vorregistriertes Budget **≤ 1.000 eindeutige Genome** je Lauf/Fold (inkl. Plateau-Nachbarn). |
| **P0-7 Unkalibriertes Labor** | Pflicht-Kalibrierung **vor** echten Läufen: (1) Engine-Paritätstest gegen unabhängige Referenz-Engine, (2) Negativkontrolle auf blockpermutierten Null-Daten (Stufe-A-Rate ≤ 5%), (3) Positivkontrolle mit synthetischem Edge (SR=1,5 → Erkennung ≥ 50%), (4) Baseline-vor-Evolution-Gate. |

---

## 2. Daten-Architektur, Asset-Pools & Holdout-Register

### 2.1 Asset-Pools (Sektorgleich gewichtet + Survivorship-Kontrolle)
- **Pool US-30 (1 gemeinsamer Pool, sektorgleich gewichtet, Tech & Non-Tech getrennt berichtet):**
  - *Big Tech & Semis (12):* `NVDA, AAPL, MSFT, AMZN, GOOGL, META, TSLA, AVGO, AMD, NFLX, ORCL, CRM`
  - *Financials (4):* `JPM, GS, V, MA`
  - *Healthcare (4):* `LLY, UNH, JNJ, PFE`
  - *Energy/Materials/Utilities (4):* `XOM, CVX, LIN, NEE`
  - *Industrials (3):* `CAT, GE, HON`
  - *Consumer (3):* `COST, HD, KO`
- **Asset-Reserve (nie in Evolution; Cross-Asset-Check Grad B):** `BAC, WMT, PG, DIS, PEP, CRWD, PLTR`
- **Survivorship-Kontroll-Erweiterung (via Alpaca SIP nachladbar):** `INTC, PYPL, BA` (gefallene Large Caps gegen Survivorship-Verzerrung!)
- **Pool CRYPTO-5 (24/7 Binance Spot, 2017–2026):** `BTCUSDT, ETHUSDT, BNBUSDT, XRPUSDT, SOLUSDT`
- **Makro-ETFs & Risk-Free Rate:** `SPY, QQQ, GLD, TLT` sowie `IRX` (13W T-Bill aus `audit_cache/IRX_1d.json`).

### 2.2 Datenquellen & Zeitstempel-Vertrag
- Jede Bar trägt explizit `t_open`, `t_close`, `o, h, l, c, v`, `n_min`, `is_stub` (UTC-Sekunden).
- **HTF-Join-Regel (Lookahead-frei):** `t_close_HTF <= t_close_Signal`.
- **US `1d`:** Total-Return-bereinigt aus `audit_cache/sp500_1d/` (2006–2026). Dividenden sind über Total-Return-Adjustment symmetrisch enthalten (für Longs gutgeschrieben, für Shorts belastet).
- **US Intraday (`15m`, `30m`, `1h`, `us_4h`, optional `5m`):** Alpaca **`feed=sip` + `adjustment=all`** gespeichert als eingefrorener Snapshot unter `strategy_evo_lab/data/sip_parquet/` mit SHA-256-Manifest.
  - `us_1h`: Stub `15:30–16:00` wird mit `14:30–15:30` zu einer 90m-Bar verschmolzen (oder sauber 2×195m für `us_4h`: `09:30–12:45` & `12:45–16:00` NY) + Risiko-Normierung immer über **Tages-ATR(20)**!
- **Crypto (`5m`, `15m`, `30m`, `1h`, `4h`, `8h`, `1d`, `1w`):** Eingefrorene Snapshot-Referenz auf `parquet_lake/`. `1w` nur als Baseline/Kontext (keine Evolution).
- **Physische Holdout-Trennung:** Evolutions-Bundles enthalten **physisch keine Zeilen** aus Replikations- oder Holdout-Fenstern (verifiziert via `test_bundle_contains_no_holdout_rows`).

### 2.3 Nested-WFA-Splits & Holdout-Register

| Setup | Warmup | Evolution (Nested Outer Testfolds) | Replikation / Konfirmation |
|---|---|---|---|
| **US `1d`** | 2006 | **2007–2019** (Outer Tests: `2013–14`, `2015–16`, `2017–18`, `2019`) | `2020–2026` (Grad B, gesehen) → Forward |
| **Crypto `1h`/`4h`/`8h`/`1d`** | 2017 | **2018–2022** (Outer Tests: `2020`, `2021`, `2022`) | `2023–2026` (Grad B, gesehen) → Forward |
| **US Intraday (`15m`/`30m`/`1h`/`us_4h`/`5m`)** | 2016–2017 (SIP) bzw. 2020 | **2018–2024-06** (Outer Tests: `2021`, `2022`, `2023`, `2024H1`) | `2024-07 – 2026-12` (einmalig Grad A!) → Forward |
| **`1w` (Crypto & US)** | – | Keine Evolution (nur Baselines & HTF-Kontext) | – |

- **Purge:** `max_hold + 1` Bars zwischen Train und Test. **Embargo:** 5 Handelstage.

---

## 3. Strikte Kausale Execution-, Kosten- & Portfolio-Engine

### 3.1 Ausführungsregeln (float64, `fastmath=False`)
1. Alle Indikatoren auf Bar `t` nutzen nur `0..t`.
2. Signal auf Close(`t`) → Entry/Signal-Exit strikt zu **`Open[t+1]`** ± Slippage.
3. **Stop-Loss ist bereits auf der Entry-Bar aktiv!**
4. Konservative Intrabar-Reihenfolge auf Bar `t`:
   1. Pending Signal-Exit / Time-Stop / Trailing-Exit (falls Close(`t-1`) bereits jenseits des Trails lag) → Fill zu `Open[t]` ± Slippage.
   2. Intrabar Stop-Loss (`Low[t] <= SL` bei Long, `High[t] >= SL` bei Short) → Fill zu `min(Open[t], SL)` / `max(Open[t], SL)` ± Slippage **+ Stop-Fill-Aufschlag**.
   3. Intrabar Limit-Take-Profit → nur bei striktem Durchhandeln (`High[t] > TP` bzw. `Low[t] < TP`), Fill exakt zu **`TP`** (kein Gap-Bonus!).
   4. Bei Mehrdeutigkeit (SL und TP in derselben Bar): konservativ **SL** (optional 1m-Auflösung; Quote mehrdeutiger Bars wird protokolliert).
   5. Trailing-Stop-Update nach Close(`t`), scharf ab `t+1`.
5. **Fold-Ende:** Offene Positionen werden am letzten Bar zum Close **Mark-to-Market** abgerechnet (nie verworfen!).

### 3.2 Kosten-, Slippage- & Carry-Modell (TF-unabhängig via Tages-ATR!)

| Posten | Crypto (Perp-Modell) | US Equities (Large Cap) |
|---|---|---|
| **Fee pro Seite** | `5.0 bps` | `1.5 bps` |
| **Slippage pro Seite** | `3.0 bps + 0.01 × (Daily_ATR20 / Close)` | `2.0 bps + 0.01 × (Daily_ATR20 / Close)` |
| **Stop-Fill-Aufschlag** | `+5.0 bps` | `+3.0 bps` |
| **Carry Basis** | Long zahlt `1.0 bp / 8h`, Short zahlt `0` | Short zahlt `1.0% p.a.` Borrow (Dividenden im Total-Return-Preis) |
| **Carry Stress (2×)** | Long zahlt `3.0 bp / 8h`, Short zahlt `1.0 bp / 8h` | Short zahlt `3.0% p.a.` Borrow |

- **Benchmark-Anschlusslauf:** optionaler Modus mit fix `20 bps RT` für Vergleichbarkeit mit älteren Repo-Audits.
- **Stop-Loss-Raster (entkoppelt von Signal-TF!):** `SL = sl_mult × Daily_ATR20`, `sl_mult ∈ {0.5, 0.75, 1.0, 1.5, 2.0}`, harte Untergrenze `SL >= 8 × RT_cost`.

---

## 4. Genom, 8 Orthogonale Familien & Anti-Starvation

### 4.1 Begrenztes Genom (Max. 6 gesuchte Parameter!)
- **Max. 6 gesuchte Parameter:** `2 Entry-Parameter`, `1 SL-Mult`, `1 Exit-Parameter` (Exit-Typ + Stufe), `0–2 Filter` (mit **festen** Schwellenwerten!).
- **Fest vorgegeben (nicht gesucht):** `ATR_len = 20 (Daily)`, `max_hold` nach Timeframe & Horizont-Klasse (`SHORT_HOLD` vs. `SWING_HOLD`).
- **Richtung:** Immer **`LONG_SHORT`** simuliert; Long- und Short-Beiträge werden stets getrennt protokolliert (kein heimliches Post-hoc-Direction-Picking!). Ausnahme: explizit vorregistrierte US-RTH-Intraday-Short-Familie (`F13`).

### 4.2 Die 8 orthogonalen Strategie-Familien (Long & Short)
1. **`F01_DONCHIAN_BREAKOUT`**: N-Bar Kanal-Ausbruch (Trend/Breakout-Referenz).
2. **`F03_VOL_SQUEEZE_BREAK`**: Volatilitäts-Kompression (BB/Keltner-Squeeze oder ATR-Kontraktion) + Richtungsausbruch.
3. **`F05_MEAN_REV_ZSCORE_RSI`**: Konsolidierte Mean-Reversion (Z-Score/RSI-Extrem + Umkehr-Trigger).
4. **`F06_TREND_PULLBACK`**: Trend-Pullback (übergeordneter Trend zählt automatisch als 1 verbrauchter Filter-Slot!).
5. **`F07_TSMOM_THRUST`**: Volatilitäts-normierter Time-Series-Momentum-Impuls.
6. **`F11_FAILED_BREAKOUT`**: Fehlausbruch / Liquidity-Trap (Ausbruch über N-Bar-Extrem, Schluss zurück im Kanal – stark Long & Short!).
7. **`F09_OPENING_RANGE_US`**: US-RTH Opening-Range Acceptance (nur US Intraday, EOD-Flat).
8. **`F13_INTRADAY_SHORT_US`**: US-RTH Intraday-Schwäche/Fade-Short (nur US Intraday, strikt EOD-Flat → 0 Overnight-Drift, 0 Borrow, 0 Dividende).
*(Referenz-Baseline: `F02_EMA_CROSS` ohne Evolution; Phase 2 Panel-Engine: `F12_HEDGED_WEAKNESS` beta-neutrale Relative-Stärke/Schwäche.)*

### 4.3 Filter-Menü (`m = 5`, feste Schwellenwerte, max. 2 Filter!)
1. `TREND_ALIGN` (Close vs. EMA-200 / HTF-Trend)
2. `ADX_TREND` (`ADX(14) > 22`)
3. `ADX_RANGE` (`ADX(14) < 25`)
4. `VOL_MID_HIGH` (`Daily_ATR20 / Close` über 25%-Perzentil)
5. `RVOL_CONFIRM` (`Volume > 1.2 × RollingMedian(Volume, 20)`)

**Random-Thinning-Gate (Pflicht bei jedem Filter-Add!):**
Behält ein Filter den Anteil `q` der ungefilterten Episoden, muss `q >= 0.40` (kombiniert `>= 0.25`) gelten **UND** der gefilterte Score muss das **95%-Quantil aus 1.000 tag-blockweisen Zufalls-Ausdünnungen** (Anteil `q`) schlagen!

---

## 5. Zulässigkeit, Fitness & MAP-Elites-Evolution

### 5.1 Episoden-Zählung & Zulässigkeits-Gates (UND-verknüpft, kontinuierliches Violation-Ranking)
- **Episode:** Gleichgerichtete Trades desselben Assets mit `< 3` Bars Abstand zählen als **1 Episode**.
- **Effektive Episoden:** $N_{\text{eff,ep}} = \frac{N_{\text{ep}}}{1 + (\bar{m} - 1)\,\bar{\rho}}$ (mit mittlerer Parallelität $\bar{m}$ und paarweiser Korrelation $\bar{\rho}$).
- **Minima:** `1d`: ≥ 150 gesamt / ≥ 10 je Outer-Fold; `4h/8h`: ≥ 300 / ≥ 25; `1h`: ≥ 500 / ≥ 40; `15m/30m`: ≥ 800 / ≥ 60.
- **Live-Aktivität:** ≥ **12 ausgeführte Episoden/Jahr** nach Portfolio-Caps.
- **Breadth & Konzentration:** ≥ 60% aktive Assets, Median-$E[R] > 0$, Leave-One-Out-$E[R] > 0$ für jedes Asset; kein Einzelasset > 35% (Crypto) bzw. > 15% (US) des Gesamtgewinns; kein Einzeljahr > 40% des Gewinns.

### 5.2 Fitness-Funktion (bei 1,5× Kosten, inkl. Plateau & Worst-Fold-CVaR)

$$J(g) = 0{,}5 \cdot \operatorname{Median}_{g' \in \mathcal{N}(g)} SR_\alpha(g') \;+\; 0{,}5 \cdot \operatorname{CVaR}_{40\%, f}\!\big(\widetilde{SR}_{\alpha,f}(g)\big) \;-\; \lambda_f \cdot N_{\text{Filter}}$$

- `SR_α`: Annualisiertes Sharpe der täglichen Netto-Portfolio-Renditen abzüglich `r_f` (IRX) und `β_train × Pool_EW_Return` bei **1,5× Kosten**.
- `N(g)`: Genom plus ±1-Rasternachbarn (Plateau ist direkt Teil der Fitness!).
- `SR̃_f = SR_f · n_f / (n_f + 30)`: Shrinkage gegen Mini-Fold-Ausreißer.
- `CVaR 40%`: Mittel der schlechtesten 40% (aufgerundet) von 8 inneren chronologischen Folds.
- `λ_f = sqrt(2(1 - ρ̂) / T_Jahre) · E_max(m)` (~0,20 bei 14 J., ~0,29 bei 6,5 J., ~0,38 bei 3,75 J.).

### 5.3 Evolution & Champion-Gates
- **16 MAP-Elites-Zellen** (`8 Familien × 2 Horizont-Klassen`), Budget **≤ 1.000 eindeutige Genome** je Lauf/Fold, deterministischer Seed aus `sha256(run_id, genome_hash)`.
- **Immutable Trial Ledger** speichert **alle** (auch gescheiterte) Genome inkl. täglicher Nettorendite-Zeitreihe für den Max-Statistik-Bootstrap.
- **6 Champion-Gates:**
  - **G1:** Äußere verkettete Nested-OOS-Kurve `SR_α > 0`, ≥ 3/4 Folds positiv (Crypto: ≥ 2/3).
  - **G2:** Max-Statistik-Bootstrap (White Reality Check / Romano-Wolf, Block 20 Tage, `B = 5.000`) `p < 0.05` über alle Trials des Laufs.
  - **G3:** Circular-Signal-Shift-Placebo (`1.000` Shifts, synchron über alle Assets, Exits neu simuliert) `> 95%-Quantil`.
  - **G4:** `E[R] > 0` bei `2×` Kosten inkl. Carry-Stress.
  - **G5:** PBO (CSCV, `S = 16`) `≤ 0.20`.
  - **G6:** Replikation Grad B (`SR_α` > 10%-Quantil der Bootstrap-Erwartung, reines Veto).
  - *(DSR wird als Diagnostik für `N_cluster` und `N_total` berichtet, nicht als hartes Gate.)*
- **Stufen:** **Stufe A** (alle Gates → Forward-Paper), **Stufe B** (G1/G3/G4/G6 + G2 `p < 0.20` → Beobachtung), **Stufe C** (verworfen & dokumentiert).
