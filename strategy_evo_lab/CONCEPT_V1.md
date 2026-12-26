# Strategy Evolution Lab (`strategy_evo_lab`) – Konzept & Architektur v1.0

**Autor:** Gemini Neon (High) | **Basis:** Bestandsaufnahme `/home/admin/trading` (Gemini Helium) | **Nächster Schritt:** Kritisches Quantitative-Audit & Überarbeitung durch Claude Opus (High)

---

## 1. Leitprinzipien & Problemstellung

Ziel ist ein **vollständig isoliertes, reproduzierbares Strategie-Test- und Selbstverbesserungs-Labor** unter `/home/admin/trading/strategy_evo_lab/`, das:
1. **Viele unterschiedliche Trading-Strategie-Familien** realistisch, kausal und fehlerfrei testet – **Long & Short**, über **alle relevanten Timeframes** (`5m`, `15m`, `30m`, `1h`, `4h`, `8h`, `1d`, `1w`; optional `1m` als Colab-Sonderstudie).
2. Einen **selbstverbessernden Optimierungs-Loop** betreibt, der Strategien iterativ verfeinert, dabei aber **strukturell gegen die zwei größten Feinde geschützt ist**:
   - **Overfitting / Curve-Fitting** (Parameter-Spikes, Data-Snooping, Multiple-Testing-Illusion).
   - **Signal-Starvation / „Zu genaues Filtern“** (gestapelte Kriterien, die historisch 12 Zufallstreffer erzeugen, im Live-Betrieb aber praktisch keine Trades mehr ausspucken).
3. **Hybrid auf Raspberry Pi und Google Colab** läuft: schnelle Entwicklung, Daten-Checks, Daily/Swing-Tests und Orchestrierung lokal auf dem Pi; hochgranulare Intraday-Sweeps und Multi-Generationen-Evolution auf Google Colab (Multi-Core + Numba).
4. **Das produktive Trading-System im Repo niemals anfasst** (nur lesender Zugriff auf `knowledge_base/parquet_lake/`).

---

## 2. Fokussiertes, diversifiziertes Asset-Universum

Alle ausgewählten Symbole liegen bereits lokal als 1m- und voraggregierte Parquet-Daten in `/home/admin/trading/knowledge_base/parquet_lake/` vor (keine dünnen `.F`/`.DE`-Yahoo-Feeds, keine toten FX-Quellen).

### 2.1 Pool A – Crypto Large Caps (5 Assets, 24/7 Binance Spot, 2017–2026)
- `BTCUSDT`, `ETHUSDT`, `SOLUSDT`, `BNBUSDT`, `XRPUSDT`
- *Hinweis:* `SOLUSDT` startet 2020-08; alle anderen ab 2017/2018. Keine künstliche Rückfüllung, dynamische Teilnahme ab Verfügbarkeit + Warmup.

### 2.2 Pool B – US Big Tech & Semis (12 Assets, Alpaca IEX RTH, 2020–2026)
- `NVDA`, `AAPL`, `MSFT`, `AMZN`, `GOOGL`, `META`, `TSLA`, `AVGO`, `AMD`, `NFLX`, `ORCL`, `CRM`
- *(Optional erweiterbar um `CRWD`, `PLTR` – bewusst getrennt dokumentiert, um High-Beta-Survivorship-Einfluss messbar zu machen.)*

### 2.3 Pool C – US Branchen-Diversifikation (18 Assets, Alpaca IEX RTH, 2020–2026)
- **Financials (5):** `JPM`, `GS`, `BAC`, `V`, `MA`
- **Healthcare (4):** `LLY`, `UNH`, `JNJ`, `PFE`
- **Energy, Materials & Utilities (4):** `XOM`, `CVX`, `LIN`, `NEE`
- **Industrials (3):** `CAT`, `GE`, `HON`
- **Consumer Staples & Discretionary (2+4 -> 6, wir wählen 2 Kern-Staples + 2 Discretionary oder alle 6):** `COST`, `WMT`, `HD`, `KO`, `PG`, `DIS` *(ergibt 22 Diversifikations-Aktien – oder saubere 18 ohne Überschneidung: `JPM, GS, V, MA | LLY, UNH, JNJ, PFE | XOM, CVX, LIN, NEE | CAT, GE, HON | COST, HD, KO` – Entscheidung im Opus-Audit prüfen!)*

### 2.4 Pool D – Makro-Benchmarks & Regime-Referenz (4 ETFs)
- `SPY`, `QQQ`, `GLD`, `TLT` (Primär als **Benchmark**, **Regime-Referenz** und optional als eigener Makro-Basket; `DBC` wegen extremer IEX-Sparsamkeit explizit ausgeschlossen).

### 2.5 Datenqualitäts-Regeln & Survivorship-Transparenz
- **Survivorship-Bias-Offenlegung:** Die 30–34 US-Aktien sind heutige Large-Cap-Vertreter (kein Point-in-Time-S&P-500-Delisting-Feed). Gegenmaßnahme:
  1. Jede Strategie wird zusätzlich auf den **Makro-ETFs (`SPY, QQQ, GLD, TLT`)** und auf **beiden Richtungen (Long & Short)** validiert.
  2. **Asset-Breadth-Zwang:** Eine Strategie darf nicht von 1–2 Super-Gewinnern (`NVDA`, `SOLUSDT`) getragen werden – wir prüfen *Median-Expectancy über Assets*, *Trimmed-Mean (Top-2 Assets entfernt)* und *Mindest-Anteil profitabler Assets (≥ 55%)*.
- **Alpaca-IEX-Besonderheiten:**
  - Nur `is_rth = TRUE` (09:30–16:00 `America/New_York`).
  - Volumen-Filter ausschließlich **relativ** (`RVOL = V / RollingMedian(V)`), niemals absolute Stückzahlen.
  - Dividenden-Bereinigung fehlt bei Alpaca (`adjustment=split`): Auf `1d`/`1w` dokumentieren wir den Dividenden-Drift (besonders für Shorts auf High-Yield wie `XOM/CVX/PFE/KO`, wo Short-Returns ohne Dividendenabzug leicht zu optimistisch wären → konservativer **Dividenden-Carry-Puffer** für Equity-Shorts!).
- **Saubere Timeframe-Matrix (kein Index-Chunking!):**
  - **Crypto:** `5m`, `15m`, `30m`, `1h`, `4h`, `8h`, `1d`, `1w` (nativ aus `parquet_lake`, plus optional `1m` auf Colab).
  - **US Equities:** `5m`, `15m`, `30m`, `1h`, `1d`, `1w` (nativ RTH aus `parquet_lake`), plus sauber session-basiert aus `us_1m` (RTH) aggregiertes **`us_4h`** (Block 1: `09:30–13:00 NY`, Block 2: `13:00–16:00 NY`, also echte Halbtages-Session-Bars statt fehlerhaftem 4h-Index-Chunking!).
  - **Lücken- & Early-Close-Handling:** Timestamp-Delta-Prüfung verhindert, dass Indikatoren über Mehrtageslücken falsche Geschwindigkeiten annehmen; Intraday-Strategien erhalten optional einen EOD-Flat-Switch (für US RTH) gegen unkontrollierte Overnight-Gaps.

---

## 3. Strikte, realistische Backtest- & Portfolio-Engine

Aufbauend auf den Best Practices aus `opus_portfolio_incubator.py` und `backtest_audit/engine.py` – vollständig neu, vektorisiert/NumPy-basiert und optional Numba-beschleunigt:

### 3.1 Kausalitäts-Protokoll (Zero Lookahead)
- Alle Indikatoren auf Bar `t` verwenden ausschließlich `0..t`.
- **Entry & Signal-Exit:** Signal entsteht auf Close von Bar `t` → Ausführung strikt zu **`Open[t+1]`** (inkl. Slippage).
- **Pflicht-Unit-Test (`test_lookahead_poison`):** Verändern aller Bars `> t` darf weder Signal noch Parameterzustand an Bar `t` verändern.

### 3.2 Konservative Intrabar-Execution-Reihenfolge (Bar `t`)
1. **Pending Exit (Signal-Exit oder Time-Stop aus Bar `t-1`):** Ausführung zu `Open[t]` ± Slippage.
2. **Intrabar Stop-Loss (immer VOR Take-Profit geprüft!):**
   - Long: wenn `Low[t] <= SL` → Fill zu `min(Open[t], SL) - Slippage` (Gap-Through korrekt abgebildet!).
   - Short: wenn `High[t] >= SL` → Fill zu `max(Open[t], SL) + Slippage`.
3. **Intrabar Take-Profit (falls definiert):**
   - Long: `High[t] >= TP` → Fill zu `max(Open[t], TP) - Slippage` (bei Limit-TP konservativ `min(Open[t], TP)` bei Gap? Nein: bei positivem Gap über TP-Limit wäre Fill `max(Open[t], TP)`, konservativer ist `TP` ohne Gap-Bonus!).
   - Short: `Low[t] <= TP` → Fill zu `TP` (konservativ ohne Gap-Bonus).
   - **Keine doppelte 100%-Füllung** bei Teilverkäufen; im Evolutions-Kern primär saubere 1-Leg-Exits (oder exakt buchhalterisch getrennte 2-Leg-Exits ohne hartkodierte R-Werte!).
4. **Trailing-Stop-Update:** Nach Close von Bar `t` berechnet, **erst ab Bar `t+1` scharf**.

### 3.3 Realistisches Kosten-, Short- & Carry-Modell
Jede Trade-Abrechnung zieht exakt ab:

| Kostenart | Crypto (Perp/Spot-Proxy) | US Equities (Large Cap) | Stress-Test (2×) |
|---|---|---|---|
| **Commission / Fee (pro Seite)** | `5.0 bps` (`10 bps` RT) | `1.5 bps` (`3 bps` RT) | `2×` |
| **Base Slippage (pro Seite)** | `3.0 bps` + `0.02 × (ATR/C)` | `2.0 bps` + `0.02 × (ATR/C)` | `2×` |
| **Short-Borrow / Funding** | `1.0 bp` je 8h Haltedauer (~10,9% p.a. konservativ auf Shorts/Perps) | `1.0% p.a.` Borrow + `2.0% p.a.` Dividenden-Puffer auf Shorts (= `3.0% p.a.` prorata Kalendertage) | `2×` |

- **Kosten-Fragilitäts-Gate:** Strategien, deren medianer initialer SL-Abstand `< 8 × Roundtrip-Kosten` liegt, werden sofort verworfen (verhindert Mikro-Scalping-Scheingewinne auf `5m`/`1m`, die in der Realität von Spread/Fees aufgefressen werden).

### 3.4 Zwei-Stufen-Simulation: Fast-Screening → Echtes Portfolio-Accounting
1. **Stufe 1 (Evolution / Screening):** Pro Asset vektorisierte/JIT-kompilierte Simulation mit **Flat Risk = 1R** (Position Size = `Risk_Budget / Initial_SL_Dist`, gedeckelt auf max. `1.0×` Notional pro Position), aggregiert über den gesamten Basket mit **zeitlich gekoppelter Tages-/Bar-Equity-Kurve** (so werden korrelierte Gleichzeitigkeits-Drawdowns *schon während der Evolution* sichtbar!).
2. **Stufe 2 (Champion-Validierung):** Volle **Multi-Asset-Portfolio-Engine** mit gemeinsamem Kapital, max. gleichzeitig offenen Positionen (z. B. 8–12), Sektor-/Cluster-Caps (z. B. max. 3 Tech, max. 2 Crypto), Max-Gross-Leverage (`<= 2.0×`) und Cash-Reserve.

---

## 4. Strategien-Bibliothek & Modularer Genom-Aufbau (Anti-Starvation by Design!)

Statt unkontrollierter Regelbäume (Genetic Programming, die sich in 10 verschachtelte `AND`-Bedingungen verstricken) nutzen wir ein **streng begrenztes, modulares Strategie-Genom** mit **groben, diskreten Parameter-Rastern** (Coarse Grid):

### 4.1 Das Strategie-Genom (Maximal 4–6 Freiheitsgrade gesamt!)
Jedes Genom besteht aus genau 4 Slots:
1. **`entry_family` (1 Primärsignal aus 10 orthogonalen Familien)** – liefert Long (`+1`), Short (`-1`) oder Neutral (`0`):
   - `F01_DONCHIAN_BREAKOUT`: N-Bar Kanal-Ausbruch (Trend/Breakout)
   - `F02_EMA_CROSS_MOMENTUM`: Fast/Slow EMA-Cross mit Momentum-Bestätigung (Trendfolge)
   - `F03_KELTNER_SQUEEZE`: Volatilitäts-Kompression (BB inside Keltner / ATR-Ratio) + Ausbruch (Vol-Expansion)
   - `F04_RSI_EXTREME_REVERSION`: RSI(n)-Übertreibung + Rückkehr über Schwelle (Mean-Reversion)
   - `F05_ZSCORE_BAND_REVERSION`: Preis-Abweichung in ATR/StdDev vom EMA/SMA + Reversal-Kerze (Mean-Reversion)
   - `F06_PULLBACK_IN_TREND`: Übergeordneter Trend (Slow EMA) + kurzfristiger Pullback (RSI/N-Bar-Low) + Wiederaufnahme (Trend-Pullback)
   - `F07_ROC_MOMENTUM_THRUST`: Rate-of-Change / Volatilitäts-normierter Impuls (`(C - C[n]) / (ATR * sqrt(n)) > thresh`) (Momentum)
   - `F08_SUPERTREND_FLIP`: ATR-basierter Supertrend-Wechsel (Adaptive Trendfolge)
   - `F09_OPENING_RANGE_BREAK`: Session-Opening-Range-Breakout (Intraday `5m/15m/30m` US & UTC-Session Crypto)
   - `F10_CROSS_SECTIONAL_RELSTR`: Relative Stärke / Residual-Momentum vs. Basket-Benchmark (`BTC` für Crypto, `SPY` für US) (Relative Value / Cross-Sectional)
2. **`context_filters` (HART gedeckelt auf 0, 1 oder maximal 2 Filter!)**:
   - Pool einfacher, universeller Filter (jeweils mit max. 1 grobem Parameter):
     - `NONE` (0 Filter – explizit bevorzugt durch Komplexitätsbonus!)
     - `TREND_ALIGN` (Long nur über Slow-EMA, Short nur darunter; oder invers für MR)
     - `ADX_REGIME` (`ADX > thresh` für Trend oder `ADX < thresh` für MR)
     - `VOL_REGIME` (ATR-Perzentil im mittleren/hohen/niedrigen Band – verhindert Dead-Market oder Extreme-Crash-Entries)
     - `RVOL_CONFIRM` (`RVOL > thresh` – relative Volumenaktivität, IEX-kompatibel)
     - `HTF_TREND_SOFT` (Übergeordneter Trend-Bias aus dem nächsthöheren Timeframe – kausal an abgeschlossenen HTF-Bars!)
   - **Hard Rule:** Maximal `2` Filter erlaubt (`len(filters) <= 2`). Jeder aktive Filter kostet `complexity_penalty` im Fitness-Score!
3. **`exit_module` (1 klares Exit-Schema)**:
   - `sl_atr_mult` ∈ `{1.0, 1.5, 2.0, 2.5, 3.0, 4.0}` (grobes Raster!)
   - `exit_type` ∈:
     - `ATR_TRAIL`: Chandelier / ATR-Trailing-Stop (`trail_mult` ∈ `{1.5, 2.0, 2.5, 3.0, 4.0}`)
     - `FIXED_RR`: Festes Risk-Reward-Ziel (`rr` ∈ `{1.5, 2.0, 2.5, 3.0, 4.0}`)
     - `SIGNAL_EXIT`: Gegen-Signal oder schneller Exit-Kanal (z. B. Donchian `N/2` oder EMA-Return)
     - `HYBRID_TRAIL_TIME`: Trailing-Stop + fester Max-Hold-Time-Stop
   - `max_hold_bars` ∈ grobe Stufen je Timeframe (verhindert ewige Zombie-Positionen).
4. **`direction_mode`** ∈ `{LONG_SHORT, LONG_ONLY, SHORT_ONLY}`:
   - *Wichtig:* `LONG_SHORT` wird explizit als Primärmodus getestet; zusätzlich werden `LONG_ONLY` und `SHORT_ONLY` als eigene Nischen im MAP-Elites-Archiv geführt (und bei der Multiple-Testing-Korrektur voll mitgezählt, kein verstecktes Post-hoc-Picking!).

---

## 5. Der Selbstverbesserungs-Loop (Quality-Diversity MAP-Elites + Anti-Overfitting)

### 5.1 Zeitliche Firewall (Strikt 3-stufig, Purged & Embargoed)

| Zone | Crypto Zeitraum | US Equities Zeitraum | Zweck & Zugriffsregel |
|---|---|---|---|
| **Warmup** | 2017-08 – 2017-12 | 2020-07 – 2020-09 | Nur Indikator-Initialisierung |
| **Zone 1: Evolution / WFA-Zone** | 2018-01 – 2024-06 (6,5 J.) | 2020-10 – 2024-06 (3,75 J.) | **Rolling / Anchored Walk-Forward** mit 4–5 chronologischen Folds + Purge/Embargo (`max_hold` Bars). Einzige Zone, die der Evolutions-Loop sieht! |
| **Zone 2: Validation Gate** | 2024-07 – 2025-06 (1,0 J.) | 2024-07 – 2025-06 (1,0 J.) | **Nur nach Abschluss einer Evolutions-Runde** zur Selektion & Überprüfung der MAP-Elites-Champions. |
| **Zone 3: Sealed Holdout Vault** | 2025-07 – 2026-11 (1,4 J.) | 2025-07 – 2026-12 (1,4 J.) | **Versiegelt (per Code-Lock gesperrt)!** Wird erst nach vollständigem Design-Freeze einmalig geöffnet. |

### 5.2 Fitness-Funktion: Robustheit & Aktivität statt Spitzen-Sharpe

Ein Genom wird über alle Assets des jeweiligen Pools (z. B. alle 5 Cryptos oder alle 30 US-Aktien) gemeinsam bewertet. Der **Composite Fitness Score $J(g)$** kombiniert:

1. **Walk-Forward Out-of-Sample Kernleistung (über alle WFA-Folds $f=1..K$):**
   - Wir optimieren **nicht** den Gesamt-Sharpe, sondern den **konservativen Fold-Score**:
     $$S_{\text{wfa}} = 0.5 \cdot \text{Median}_f(\text{Sharpe}_f) + 0.5 \cdot Q_{25,f}(\text{Sharpe}_f)$$
     *(belohnt Konstanz über Bull-, Bear- und Seitwärtsphasen statt eines einzelnen Glücksjahres!)*
   - Kombiniert mit Net-Expectancy $E[R]$ und Drawdown-Dämpfung ($\text{Calmar}$-Term).
2. **Anti-Starvation- & Aktivitäts-Guard (Harte + Weiche Leitplanke):**
   - Mindestanzahl Trades im gesamten Basket pro Jahr (`min_trades_per_year_basket`), skaliert nach Timeframe:
     - `1w`: ≥ 25 Trades/Jahr (Basket) | `1d`: ≥ 60 | `4h/8h`: ≥ 120 | `1h`: ≥ 250 | `15m/30m`: ≥ 500 | `5m`: ≥ 1.000
   - **Mindest-Trades pro WFA-Fold** (z. B. ≥ 20% des Jahres-Minimums pro Fold) → Strategien, die ein ganzes Jahr „tot“ sind, fliegen raus.
   - **Soft-Penalty-Kurve:** Unterhalb des Zielbandes steiler Abzug; unterhalb von `0.5 × Minimum` harte Disqualifikation (`fitness = -inf`). Oberhalb des gesunden Bandes **Sättigung** (kein Anreiz zum sinnlosen Overtrading).
3. **Asset-Breadth- & Ausreißer-Schutz:**
   - Mindestens **60%** der Assets im Basket müssen Trades generieren; mindestens **55%** müssen positiv sein (oder `Trimmed Expectancy` ohne die 2 besten Assets muss `> 0` bleiben).
4. **Komplexitäts-Strafe (Occam's Razor):**
   - $\text{Penalty}_{\text{comp}} = \lambda_f \cdot N_{\text{filters}} + \lambda_p \cdot N_{\text{active\_params}}$ (z. B. `0.15` Sharpe-Äquivalent pro zusätzlichem Filter!).
   - **Konsequenz:** Ein Filter überlebt nur, wenn er die *Out-of-Sample WFA-Performance* deutlich stärker verbessert, als er Komplexitätsstrafe kostet – und ohne die Trade-Zahl zu ersticken!
5. **Reibungs-Robustheits-Term:**
   - Jede Top-Kandidaten-Bewertung prüft zusätzlich `1.5× Kosten`; starker Abfall bestraft die Fitness.

### 5.3 Evolutions-Mechanik: MAP-Elites + Simplifizierungs-Bias
- **Archiv-Zellen:** `(Pool × Timeframe × Strategy_Family × Direction_Mode × Complexity_Bucket [0, 1, 2 Filter])`.
- **Ablauf pro Generation (z. B. 15–30 Generationen, 100–250 Mutationen/Gen):**
  1. **Seed-Generation (Gen 0):** Alle 10 Familien × Standard-Defaults × 0 Filter (= saubere Baselines ohne Optimierung!).
  2. **Mutationen (70%):**
     - *Param-Step-Mutation (40%):* Bewegt 1 Parameter um ±1 Rasterstufe auf dem groben Grid.
     - *Exit-Mutation (20%):* Variiert SL/Trail/RR/Max-Hold um ±1 Stufe.
     - *Filter-Add (15%):* Fügt 1 Filter hinzu (nur falls `N_filters < 2`).
     - ***Filter-Drop / Simplification (25%):*** Entfernt gezielt 1 Filter oder reduziert Parameter-Bindung! *(Bewusster Gegen-Druck gegen Überkomplexität!)*
  3. **Modulares Crossover (20%):** Kombiniert Entry-Slot von Elternteil A mit Exit-Slot von Elternteil B (innerhalb derselben TF/Direction).
  4. **Random Immigrants (10%):** Neue zufällige Low-Complexity-Genome gegen lokale Optima.
- **Immutable Trial Ledger:** Jedes einzelne getestete Genom wird mit SHA-256-Config-Hash und Metriken geloggt (`N_trials_total`), sodass am Ende die echte Multiple-Testing-Last für **DSR** bekannt ist!

### 5.4 Post-Evolution Champion-Härtetest (vor Validation & Holdout)
Kein MAP-Elites-Gewinner gilt als „gut“, bevor er 5 automatische Härtetests besteht:
1. **Parameter-Plateau-Check ("Flat-Top"):** Alle ±1 Raster-Nachbarn jedes Parameters werden getestet → mindestens **70% der Nachbarn** müssen profitabel sein und im Schnitt ≥ **65%** der Champion-Performance halten.
2. **2×-Kosten-Stresstest:** Netto-Expectancy bei doppelten Gebühren/Slippage/Carry muss `> 0` sein.
3. **Statistische Signifikanz (Multiple-Testing-bereinigt):**
   - **Deflated Sharpe Ratio (DSR)** korrigiert für `N_trials_total`, Schiefe & Kurtosis (`DSR >= 0.95` Ziel).
   - **Clustered / Newey-West t-Statistik** auf Tages-Portfolio-Returns (berücksichtigt Autokorrelation & parallele Positionen).
   - **Stationary/Circular Block Bootstrap** (`B = 2.000`, `p < 0.05`) + **Benjamini-Hochberg FDR (`q < 0.05`)**.
4. **Null-Benchmark-Vergleich:**
   - Schlägt (risikoadjustiert) oder diversifiziert sinnvoll gegenüber **Buy & Hold** sowie **Random-Entry mit identischem Exit & Haltedauer** (beweist, dass das *Entry-Signal* und nicht nur ein glücklicher Markt-Drift/Exit wirkt!).
5. **Zone-2 Validation Gate (`2024-07` – `2025-06`):** Erst danach werden die besten, unkorrelierten Strategien zu einem Multi-Strategy-Portfolio kombiniert – und erst ganz am Ende einmalig gegen den **Zone-3 Sealed Holdout** geprüft.

---

## 6. Hybrid-Compute-Architektur: Raspberry Pi vs. Google Colab

| Aufgabe / Intensität | Ausführungsort | Begründung |
|---|---|---|
| Entwicklung, Unit-Tests, Lookahead-Poison-Tests, Daten-Checks | **Raspberry Pi** (4× Cortex-A72, 3,7 GB RAM) | Sofortige Iteration, direkter Zugriff auf `parquet_lake` |
| Baseline-Screen & Evolution auf `1d`, `1w`, `4h`, `8h` (Crypto + US) | **Raspberry Pi** (oder Colab bei >20k Trials) | ~500–8.000 Bars/Asset → in Sekunden bis wenigen Minuten in NumPy |
| Hochgranulare Intraday-Sweeps (`5m`, `15m`, `30m`, `1h`) & große Multi-Gen-Evolutionen | **Google Colab** (via `/home/admin/.local/bin/colab`) | 50k–500k Bars/Asset × 35 Assets × tausende Genome → Numba `@njit` + Multi-Core CPU (10×–100× schneller) |
| Optionale `1m`-Mikrostruktur-Studien | **Google Colab** | ~4,8M Bars/Crypto-Asset übersteigt Pi-RAM |
| Strategische Reflexion, Diagnose & Audit | **Gemini Neon (High) + Claude Opus (High)** | Strukturiertes Review von Telemetrie, Biases & neuen Hypothesen |

**Colab-Workflow (sicher & kostensparend):**
- Lokaler Exporter packt kompakte Float32/Int64 `.npz`- oder Parquet-Bundles + `strategy_evo_lab/`-Code.
- `colab_dispatcher.py` startet Session (`colab new -s evo-lab`), lädt Code & Daten hoch, führt den Lauf mit `numba`/`multiprocessing` aus, lädt kompakte Ergebnisse (JSON + Trade-Logs + Trial-Ledger) herunter und beendet die VM garantiert via `try/finally: colab stop -s evo-lab`.

---

## 7. Geplante Modul-Struktur (`/home/admin/trading/strategy_evo_lab/`)

```text
strategy_evo_lab/
├── CONCEPT_V1.md              # Dieses Konzept (wird nach Opus-Audit auf V2 finalisiert)
├── config.py                  # Universum, Timeframes, Kostenmodelle, Temporal Firewall (Date-Locks)
├── data_loader.py             # Sauberes Laden aus parquet_lake, us_4h RTH-Aggregator, Daten-Health-Checks
├── indicators.py              # Strikte O(N) kausale NumPy-Indikatoren (+ optional Numba)
├── engine.py                  # Kausale Bar-by-Bar-Engine (Long/Short, Gap-SL, Kosten/Carry) + Portfolio-Sim
├── strategies.py              # 10 orthogonale Strategie-Familien + 5 modulare Filter + 4 Exit-Typen
├── genome.py                  # Genom-Repräsentation, grobe Parameter-Raster, Mutations-/Simplifizierungs-Operatoren
├── metrics.py                 # WFA-Scoring, Anti-Starvation-Penalty, DSR, Clustered-t, Block-Bootstrap, BH-FDR, Plateau-Test
├── evolution.py               # MAP-Elites Qualitäts-Diversitäts-Loop + Immutable Trial Ledger
├── colab_dispatcher.py        # Automatischer Bundle/Upload/Run/Download/Stop Runner für Google Colab
├── run_lab.py                 # CLI-Entrypoint (Baseline-Screen, Evolution, Champion-Audit, Portfolio-Sim)
├── tests/
│   ├── test_causality.py      # Automatisierter Lookahead-Poison-Test & Intrabar-SL-vor-TP-Test
│   ├── test_costs_short.py    # Gebühren-, Slippage-, Short-Borrow-/Funding- & Gap-Tests
│   └── test_evolution.py      # Anti-Starvation-, Complexity-Cap- & Reproduzierbarkeits-Tests
└── results/                   # Deterministische Run-Artefakte (JSON, Trial-Ledger, Reports)
```

---

## 8. Offene Fragen gezielt für das Claude-Opus-Audit

1. **Fitness-Funktion & Overfitting-Vektoren:** Gibt es subtile Schlupflöcher in der vorgeschlagenen `WFA-Sharpe + Anti-Starvation + Complexity-Penalty`-Formel, die der Evolutions-Loop ausnutzen („reward hacken“) könnte?
2. **Walk-Forward-Design bei US-Aktien (nur 3,75 Jahre in Zone 1):** Reicht `2020-10 – 2024-06` für 4–5 WFA-Folds auf `1d`/`1w` (insbes. 2022 Bärenmarkt vs. 2021/2023/2024 Bullenmarkt), oder sollten wir für `1d`/`1w` einen anderen Split / Purged-K-Fold (CSCV/CPCV) erwägen?
3. **US-`us_4h`-Konstruktion & IEX-Sparsamkeit:** Ist eine 2-Block-RTH-Aggregation (`09:30–13:00` & `13:00–16:00`) sauber genug oder erzeugen ungleiche Blocklängen (3,5h vs. 3,0h) Verzerrungen bei ATR/Momentum-Indikatoren?
4. **Asset-Pool-Zusammensetzung:** Sollten die 12 Big Tech + 18 Diversified gemeinsam als 1 US-Pool (30 Aktien) oder getrennt (Tech vs. Non-Tech) evolviert werden, um Cross-Sector-Generalisierung zu erzwingen?
5. **Strategie-Familien & Short-Asymmetrie:** Welche der 10 Familien sind auf Crypto vs. US-Aktien (insbesondere auf der Short-Seite!) strukturell redundant oder zu fragil, und fehlt eine zentrale, orthogonale Short-/Regime-Familie?
6. **DSR & Effective Number of Trials:** Wie schätzen wir $N_{\text{eff}}$ sauber bei korrelierten Mutationen im MAP-Elites-Loop, damit DSR weder zu streng (alles tot) noch zu lasch (False Positives) ist?
