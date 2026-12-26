# Opus-Audit zu CONCEPT_V1.md

**Prüfbasis:** V1 sowie Downloader, Aggregator, Engines, Download-Logs, Manifeste und Audit-Reports im Repo.

**Nicht geprüft:** Parquet-Inhalte und Alpaca-Doku, weil Python-Abfragen und Webzugriff nicht freigegeben waren. Betroffene Aussagen sind mit **[ungeprüft]** markiert, Modellrechnungen mit **[Rechnung]**.

---

## 1. Executive Verdict und Blocker (P0)

**Verdict: NO-GO für V1, GO für eine V2 nach Behebung der P0-Punkte.** Isolation, Kausalitätsprotokoll, grobe Raster und Trial-Ledger sind gut. Der statistische Kern trägt aber nicht: Was V1 „Out-of-Sample“ nennt, ist In-Sample, und der „Sealed Vault“ ist bereits geöffnet.

| # | Blocker | Beleg | Fix |
|---|---|---|---|
| **P0-1** | **Die WFA ist keine WFA.** Das Genom hat feste Parameter, und die Fitness nutzt alle Folds. Die Evolution optimiert also direkt auf die „OOS“-Folds. | §5.2 | Nested Walk-Forward der *gesamten Suche* (§6.3) |
| **P0-2** | **Zone 2 und 3 sind verbraucht.** | siehe unten | Neue Holdout-Klassen, Forward als einziges blindes Gate |
| **P0-3** | **Der Zufallsvergleich muss ein hartes Gate sein.** RSI14 bestand 2006–2019 das Gate mit E[R] 0,1907. Zufällige Longs erzielten 0,1843, also rund 97 % davon. | `sp500_rsi14_longterm_report.json` | Placebo und Alpha statt E[R] > 0 |
| **P0-4** | **IEX-Highs/Lows sind keine Markt-Highs/Lows.** Stops, die real ausgelöst hätten, fehlen im Backtest. Das verzerrt *optimistisch*. | COST 06/2025: 1.691 von ca. 7.800 Minuten | SIP-Daten oder Intraday-Sperre für dünne Titel |
| **P0-5** | **Der US-Warmup ist unmöglich.** Die Daten beginnen Ende Juli 2020 (AAPL: 1.593 Bars im Juli). Bis Oktober sind das ca. 46 Tage, eine SMA200 braucht bis etwa Mai 2021. | Manifest | Daily-Historie ab 2006 nutzen |
| **P0-6** | **Archiv und Budget passen nicht zusammen.** 22 Pool-TF-Paare × 10 × 3 × 3 ergeben ca. 1.980 Zellen bei 1.500–7.500 Evaluationen. Das ist Zufallssuche mit 1–4 Ziehungen je Zelle. | §5.3 | 16 Zellen je Lauf |
| **P0-7** | **Das Labor wird selbst nie geprüft.** Niemand weiß, wie oft es auf Rauschen „Champions“ liefert. | fehlt | Negativ- und Positivkontrollen vor dem ersten echten Lauf |

**Zu P0-2, bereits geöffnete Fenster:**
- **Crypto 2023+:** mehrfach geöffnet (WMA233, B4_VSA, Crypto-Trend).
- **US 1d 2024–2026:** für die 37 S&P-Titel geöffnet (`"status": "OPENED"`).
- **Aktien 1d 2022–2026 und 4h 2024-06 bis 2026-11:** mit 10 Strategien geöffnet. Darunter sind Donchian, BB-Squeeze und Keltner-Breakout, also F01 und F03.
- **SPY/TLT 2024-07 bis 2026-10:** geöffnet.
- **Noch ungeöffnet:** nur US-Einzelaktien *intraday* ab 2024-07. Das Marktregime ist aber auch dort bekannt.

**Realistische Erwartung:** Drei frühere Studien im Repo (72 + 36 + 28 Tests) ergaben **0 Gate-Passer**. Im 1h-Korb der 37 Aktien lag das beste E[R] bei +0,028 (t = 0,6). Null Champions ist in vielen Läufen ein korrektes Ergebnis.

---

## 2. Reward-Hacking, Anti-Starvation und Fitness (Frage 1)

### 2.1 Schlupflöcher in der Fitness

1. **Der schlechteste Fold ist unsichtbar.** Bei 5 Folds ist Q25 genau der zweitschlechteste Wert. Ein Fold mit Sharpe −3 kostet nichts.
2. **Trade-Splitting.** Kurzes `max_hold` plus sofortiger Wiedereinstieg macht aus einer Position fünf Trades. Das erfüllt das Trade-Minimum ohne zusätzliche Information.
3. **Klumpen-Trades.** 30 Aktien mit Signal am selben Tag zählen als 30 Trades, sind statistisch aber fast eine Beobachtung.
4. **Die Komplexitätsstrafe ist im Archiv wirkungslos.** `Complexity_Bucket` ist eine Zellachse. Innerhalb einer Zelle haben alle Genome dieselbe Filterzahl, die Strafe ändert dort keine Rangfolge.
5. **0,15 Sharpe je Filter ist zu wenig. [Rechnung]** Bei 15 Filtervarianten und Korrelation 0,8 zum Elternteil bringt reines Rauschen im Maximum etwa +0,57 Sharpe (US, 3,75 Jahre) bzw. +0,43 (Crypto, 6,5 Jahre).
6. **ODER-Klausel bei der Breadth.** „≥ 55 % positiv ODER Trimmed > 0“ lässt immer den leichteren Weg offen. Bei 5 korrelierten Coins heißt 55 % nur 3 von 5 und misst vor allem Beta.
7. **Drift statt Signal.** `LONG_ONLY` auf heutigen Gewinnern erhält Sharpe geschenkt.
8. **Sharpe bei wenigen Trades.** Flache Tage drücken die Volatilität, und Folds mit 2–3 Trades liefern Extremwerte.
9. **Notional-Cap.** Bei engen Stops greift der 1,0×-Cap ständig. „1R“ ist dann nicht mehr 1R, und R-Metriken weichen von der Equity ab.
10. **Offene Trades am Fold-Ende.** `custom_lab/engine.py:83` und `:224` verwerfen sie stillschweigend. `backtest_audit/engine.py:396` macht es richtig (Mark-to-Market).
11. **Freiheitsgrade.** „4–6“ stimmt nicht. Entry (2–3), zwei Filter mit Schwelle (4), SL, Exit-Typ, Exit-Parameter, Max-Hold und Richtung ergeben ca. 11–12.
12. **Reflexionsschleife.** Gemini und Opus lesen Telemetrie und schlagen Neues vor. Damit fließt Zone-2-Wissen zurück. Außerdem kennen beide Modelle die Marktgeschichte aus dem Training.

### 2.2 Anti-Starvation: Die V1-Minima lösen das Problem nicht

- **Falsche Skalierung:** 60 Trades/Jahr auf 1d sind 12 je Coin, aber nur 2 je Aktie.
- **Unerfüllbar auf 1w:** 25 Trades/Jahr mit 5 Coins erzwingt Overtrading.
- **Falscher Zählpunkt:** Portfolio-Caps (z. B. max. 3 Tech) verwerfen Signale später. Gezählt werden müssen *ausgeführte* Trades.
- **Filter werden nicht gegen Zufall geprüft.** Ein Filter, der 70 % der Trades streicht, sieht oft nur durch Ausdünnung besser aus.

**Wichtigster Zusatz gegen Überfilterung ist der Random-Thinning-Test.** Behält ein Filter den Anteil q der Eltern-Trades, werden 1.000-mal zufällig ebenso viele Trades behalten (blockweise nach Tagen). Der Filter überlebt nur, wenn er das 95-%-Quantil dieser Zufallsfilter schlägt.

---

## 3. Firewall, WFA vs. CPCV und Multiple Testing (Fragen 2 und 6)

### 3.1 Frage 2: 3,75 Jahre reichen nicht

Für `1d`/`1w` enthält das Fenster genau einen Bärenmarkt, und die Warmup-Lücke verkürzt es weiter. CPCV allein hilft nicht, denn es erzeugt mehr Pfade, aber keine neuen Regime.

**Lösung im Haus:** `audit_cache/sp500_1d/` enthält dividendenbereinigte Yahoo-Tagesdaten ab 2006 für die S&P-Titel, `audit_cache/` dasselbe für ETFs. Damit kommen 2008, 2011, 2015/16, 2018 und 2020 hinzu.

| Setup | Evolution (nested) | Replikation (Grad B, gesehen) | Konfirmation |
|---|---|---|---|
| US 1d | 2007–2019 | 2020–2026 | Forward |
| US 30m/1h | 2020-10 bis 2024-06 | – | 2024-07 bis 2026-12 *einmalig*, dann Forward |
| Crypto 1h–1d | 2018 bis 2022 | 2023–2026 | Forward |
| 1w | keine Evolution | nur Baselines und Kontext | – |

CPCV/CSCV ist sinnvoll als *Diagnose* der Überanpassung (PBO), nicht als Ersatz für das Nested-Design.

### 3.2 Die Holdouts haben kaum Power [Rechnung]

- Der Standardfehler der Jahres-Sharpe über 1,4 Jahre beträgt ca. 0,85.
- Eine Strategie mit wahrer Sharpe 1,0 besteht einen 5-%-Test nur in etwa **32 %** der Fälle.
- Für 80 % Power wären bei Sharpe 1,0 rund 6 Jahre nötig, bei 1,5 etwa 2,7 Jahre.

Zone 2/3 und Forward dürfen deshalb nur als **Veto gegen Verschlechterung** dienen, nicht als Beweis. Scheitern ist kein Beweis gegen die Strategie, Bestehen kaum einer dafür.

### 3.3 Frage 6: N_eff

**Benötigte Jahres-Sharpe für DSR ≥ 0,95 [Rechnung, normalverteilt, V = 1/T]:**

| Historie | N_eff = 50 | N_eff = 200 | N = 4.500 |
|---|---|---|---|
| US 3,75 J. | 2,02 | 2,28 | 2,74 |
| Crypto 6,5 J. | 1,54 | 1,73 | 2,08 |
| US 1d 14 J. | 1,05 | 1,18 | 1,42 |

Längere Historie hilft hier mehr als jede N_eff-Feinheit.

**Empfehlung:** N_eff nicht zum Entscheidungskriterium machen.
1. **Primär:** Max-Statistik-Bootstrap (White Reality Check bzw. Romano-Wolf) über die gespeicherte Matrix *aller* Trial-Tagesrenditen. Er berücksichtigt die Korrelation der Mutationen direkt.
2. **Sekundär:** DSR als Sensitivität mit N_eff aus Clustering und mit N_total.
3. **Global:** Suche auf Null-Daten wiederholen. Nur das erfasst auch die Adaptivität der Evolution.

**Weitere Statistikfehler in V1:**
- BH-FDR nur auf Champions ist ungültig, weil die Selektion vorher stattfand.
- Ein Bootstrap mit p < 0,05 auf dem ausgewählten Sieger ignoriert die Auswahl.
- Der DSR braucht die Varianz der Sharpes über *alle* Trials. Loggt man nur brauchbare, wird er zu lasch.
- DSR, t, Bootstrap und FDR als UND-Kette testen viermal fast dasselbe und kosten nur Power.
- Der Plateau-Test erkennt Parameter-Spikes, aber keine Anpassung an die Periode. Nachbarn zählen als Trials.
- Zone 2 „nach jeder Evolutionsrunde“ wird nach wenigen Runden zu Trainingsdaten.

---

## 4. Daten, Timeframes, Kosten und Short-Modell (Frage 3)

### 4.1 IEX-Dichte: niedrig und mit Strukturbruch

Anteil vorhandener Minuten (Obergrenze, da eventuelle Bars außerhalb der RTH mitzählen):

| Titel | 06/2024 | 06/2025 | 06/2026 |
|---|---|---|---|
| COST | 25 % | 22 % | 65 % |
| GS | 40 % | 27 % | 74 % |
| LIN | 38 % | 30 % | 73 % |
| LLY | 40 % | 40 % | 82 % |

- **RVOL ist betroffen:** Der Sprung 2026 verändert die Verteilung zwischen den Zonen. „Relativ“ allein schützt davor nicht.
- **`Open[t+1]`** ist der erste IEX-Trade und kann Minuten nach Bar-Beginn liegen.
- **Empfehlung [ungeprüft]:** Nach meiner Kenntnis liefert Alpaca im Gratisplan historische `feed=sip`-Bars (älter als 15 Minuten) ab etwa 2016. Ein einzelner Testabruf klärt das. Falls ja, löst es P0-4 und bringt vier Jahre Intraday-Historie. **Das ist der wichtigste Einzelschritt vor V2.**

### 4.2 Frage 3: `us_4h`

Die Blocklänge ist das kleinere Problem (√-Effekt ca. 7 %). Schwerer wiegen das **Overnight-Gap**, das nur in der True Range von Block 1 steckt, und die U-förmige Intraday-Volatilität.

- **Blöcke:** 2 × 195 Minuten, also **09:30–12:45 und 12:45–16:00**. Sie sind exakt gleich lang und aus 15m-Bars baubar.
- **ATR:** Stops und Normierung über die *Tages*-ATR oder slot-getrennt.
- **Early Close:** ein einzelner, markierter Block.
- **Einordnung:** `us_4h` ist faktisch „2 Bars pro Tag“ und kein Gegenstück zu Crypto 4h.

**V1 übersieht denselben Fehler in `us_1h`:** 11.130 Bars auf 1.596 Tage sind 7 Bars pro Tag. Die letzte (15:30–16:00) dauert nur 30 Minuten. ATR, RVOL und Donchian sind dadurch periodisch verzerrt.

### 4.3 Weitere Datenprobleme

- **Zeitstempel sind Bar-Öffnungszeiten.** Die Tagesbar trägt 00:00 NY. Ein naiver HTF-Join auf `t` ist **Lookahead**. Pflicht ist ein Join auf `t_close`.
- **Early Closes:** `is_us_rth` (`alpaca_1m_downloader.py:80`) kennt keine Halbtage. Bei SPY sprechen die Bar-Zahlen gegen nennenswerte Verunreinigung, der Filter bleibt trotzdem falsch.
- **Künftige Splits:** Bereits geladene Monate werden übersprungen (`:286`). Nach einem neuen Split mischt der Lake alte und neue Preisbasis.
- **Spin-offs [ungeprüft]:** `adjustment=split` dürfte sie nicht bereinigen. Verdächtig sind GE (2023-01, 2024-04), PFE (2020-11) und HON (2025-10). Ein Schein-Gap von etwa −20 % wäre ein geschenkter Short-Gewinn.
- **Fehlende Tage:** JPM und 15 weitere Titel haben 1.594 statt 1.596 Tage. Die Ursache ist zu klären.
- **Lebender Lake:** Aggregate werden überschrieben. Ohne eingefrorenen Snapshot gibt es keine Reproduzierbarkeit.

### 4.4 Das Kosten-Gate widerspricht „alle Timeframes“ [Rechnung]

Annahmen: BTC-Tagesvolatilität 3 %, US-RTH-Volatilität 1,3 %, ATR ≈ 1,6 σ.

| TF | ATR ca. | nötiger SL (8 × RT) | zulässige SL-Stufen |
|---|---|---|---|
| Crypto 5m | 0,28 % | 1,37 % | **keine** |
| Crypto 15m | 0,49 % | 1,44 % | 3,0 / 4,0 |
| Crypto 1h | 0,98 % | 1,59 % | ab 2,0 |
| US 5m | 0,24 % | 0,64 % | 3,0 / 4,0 |

Das Gate ist richtig, das SL-Raster nicht. **Lösung: Signal-TF und Risiko-Horizont trennen.** Stops werden in Tages-ATR definiert. So sind 15m/30m-Signale mit mehrstündiger Haltedauer testbar, ohne an Kosten zu scheitern.

### 4.5 Kosten und Shorts

- **Funding hat das falsche Vorzeichen.** Bei positivem Funding *zahlen Longs an Shorts*. V1 belastet Shorts und lässt offen, ob Perp-Longs zahlen.
- **Spot und Perp sind vermischt:** Spot-Kurse mit Perp-Gebühren. V2 muss sich auf ein Instrument festlegen und dessen Verfügbarkeit beim eigenen Broker klären.
- **V1 ist billiger als frühere Audits:** 16 statt 20 bps RT. Ergebnisse wären nicht vergleichbar.
- **Slippage hängt an der Signal-TF.** Dieselbe Order kostet auf 1d mehr als auf 5m. Richtig ist eine TF-unabhängige Tages-ATR.
- **2 % p.a. Dividenden pauschal ist falsch.** Dividenden fallen am Ex-Tag an und unterscheiden sich stark (PFE deutlich höher, AMZN null).
- **Sharpe ohne risikofreien Zins** überzeichnet 2023–2024.

### 4.6 Engine

- §3.2 widerspricht sich beim TP: `max(Open, TP)` und `TP` stehen nebeneinander. Es gilt **exakt `TP`**, und nur wenn der Kurs das Limit um mindestens 1 Tick durchhandelt.
- Es fehlt: **Der Stop ist schon auf der Entry-Bar aktiv.**
- SL und TP in derselben Bar: mit 1m/5m-Daten auflösen, sonst SL. Anteil mehrdeutiger Bars berichten.
- Trailing-Stop jenseits des Close: `custom_lab/engine.py:162` ignoriert ihn. Richtig ist Exit zum nächsten Open.
- `opus_portfolio_incubator.py` ist long-only (`_close_trade`, Zeile 284). Die Short-Logik braucht eigene Tests.

---

## 5. Pools, Familien und Short-Asymmetrie (Fragen 4 und 5)

### 5.1 Frage 4: Ein US-Pool, aber mit Asset-Folds

**Ein gemeinsamer Pool mit 30 Aktien**, sektorgleich gewichtet. Getrennte Pools verdoppeln die Trials und erlauben Tech-Beta als „Edge“. Generalisierung erzwingt man über Asset-Folds und getrennte *Berichte* für Tech und Non-Tech.

- **Pool C:** die saubere 18er-Liste aus V1.
- **Asset-Reserve, nie in der Evolution:** `BAC, WMT, PG, DIS, PEP, CRWD, PLTR`. In der Daily-Studie sind sie teils gesehen, also nur Grad B.
- **Survivorship:** Beide Richtungen zu testen behebt das nicht. Es macht Longs zu gut *und* Shorts zu schlecht, weil Absteiger fehlen.
- **Fix:** Universum nach Dollar-Volumen *zum Startzeitpunkt* wählen und Absteiger wie INTC, PYPL oder BA nachladen.

### 5.2 Frage 5: Familien

| Familie | Urteil |
|---|---|
| F01 Donchian | Behalten, Referenz der Trendklasse |
| F02 EMA-Cross, F08 Supertrend | Redundant zu F01. F02 als Baseline, F08 nur als Exit |
| F07 ROC-Thrust | Trendklasse, behalten als TSMOM-Variante |
| F03 Squeeze | Behalten |
| F04 RSI, F05 Z-Score | Fast identisch, zu einer Familie zusammenlegen |
| F06 Pullback | Behalten, der Trendteil zählt als eingebauter Filter |
| F09 Opening Range | Nur US. Crypto hat keine Eröffnung. Frühere ORB-Tests waren nach Kosten zu schwach |
| F10 Relative Stärke | Braucht eine Panel-Engine und passt nicht ins Einzel-Asset-Genom. Phase 2 |

**Shorts sind kein gespiegelter Long:** Aktien haben positive Drift, Abwärtsbewegungen sind schneller, Bear-Rallys heftig. Mean-Reversion-Shorts gegen einen Aufwärtstrend sind am fragilsten.

**Fehlende orthogonale Familien:**
- **F11 FAILED_BREAKOUT:** Ausbruch über das N-Bar-Hoch, danach Schluss zurück im Kanal. Short-tauglich und nicht trendredundant.
- **F12 HEDGED_WEAKNESS:** Short der relativ schwächsten Titel, beta-neutral gegen SPY bzw. BTC. Misst Short-Alpha statt Marktrichtung (Panel-Engine).
- **F13 INTRADAY_SHORT (US):** Short nur innerhalb der RTH, flat zum Schluss. Vermeidet Overnight-Drift, Borrow und Dividenden.
- **Später: Funding/Basis.** Die einzige echte Nicht-OHLCV-Information, aber nur mit Vorregistrierung vor dem Download.

---

## 6. Spezifikation für CONCEPT_V2.md

### 6.1 Daten
1. SIP-Testabruf. Bei Erfolg den Lake als *neuen* Snapshot unter `strategy_evo_lab/data/` aufbauen.
2. Ohne SIP: US-TF < 1h nur für Titel mit **≥ 90 % Minutenabdeckung in jedem Quartal**.
3. Rohpreise, Splits, Dividenden und Spin-offs getrennt speichern. Signale auf bereinigten Kursen, Dividenden als Cashflow am Ex-Tag.
4. Jede Bar trägt `t_open`, `t_close`, `n_min`, `is_stub`. HTF-Join: `t_close_HTF <= t_close_Signal`.
5. `us_1h`: Stub 15:30–16:00 mit 14:30–15:30 zu einer 90-Minuten-Bar verschmelzen und slot-normieren. `us_4h`: 2 × 195 Minuten.
6. Gap-Alarm: jede Tageslücke > 15 % gegen Corporate Actions und Earnings prüfen.
7. SHA-256-Manifest. Zone-2/3-Daten liegen **physisch nicht** im Evolutions-Bundle, denn ein Code-Lock reicht nicht.

### 6.2 Genom
- **Maximal 6 gesuchte Parameter:** 2 Entry, 1 SL, 1 Exit, 0–2 Filter mit *festem* Schwellenwert.
- **Fest statt gesucht:** `max_hold` je TF und die Indikatorlänge der ATR.
- **SL:** {0,5; 0,75; 1,0; 1,5; 2,0} × Tages-ATR(20), Untergrenze 8 × RT-Kosten.
- **Richtung:** nicht gesucht. Immer `LONG_SHORT` rechnen und beide Seiten getrennt berichten. Einseitigkeit nur per Vorregistrierung.
- **Familien Runde 1:** F01, F03, F05 (mit F04), F06, F07, F11, dazu F09 und F13 nur für US.
- **TFs Runde 1:** Crypto 1h/4h/1d, US 30m/1h/1d. Danach 15m, 8h und `us_4h`. 5m erst nach SIP und bestandenem Kosten-Gate, 1m nur zur Intrabar-Auflösung.

### 6.3 Nested Walk-Forward
Für jeden äußeren Fold läuft die **komplette Evolution neu** auf dem Training. Der Champion wird einmal auf dem Testfold gemessen.
- **Crypto:** Training ab 2018, Test 2020, 2021, 2022.
- **US 1d:** Training ab 2007, Test 2013–14, 2015–16, 2017–18, 2019.
- **US intraday:** Training ab 2020-10, Test 2022H2, 2023H1, 2023H2, 2024H1.
- **Purge:** `max_hold` + 1 Bar. **Embargo:** 5 Handelstage.

**Nur die verkettete äußere Kurve darf „OOS“ heißen.** Der finale Champion entsteht danach aus einem Lauf über die ganze Zone.

### 6.4 Zulässigkeit statt `-inf`
Unzulässige Genome werden nach der Größe ihrer Verletzung gerankt. Alle Bedingungen gelten mit UND:

- **Episode:** Gleichgerichtete Trades eines Assets mit < 3 Bars Abstand zählen als einer.
- **Effektive Episoden:** `N_eff_ep = N_ep / (1 + (m̄ − 1) · ρ̄)`, mit m̄ = mittlere Zahl gleichzeitiger Episoden und ρ̄ = deren mittlere Korrelation.

| TF | N_eff_ep in Zone 1 | je äußerem Testfold |
|---|---|---|
| 1d | ≥ 150 | ≥ 10 |
| 4h/8h | ≥ 300 | ≥ 25 |
| 1h | ≥ 500 | ≥ 40 |
| 15m/30m | ≥ 800 | ≥ 60 |

- **Live-Aktivität:** ausgeführte Episoden nach Portfolio-Caps **≥ 12 pro Jahr**. Bei Poisson-Ankünften ist P(90 Tage ohne Trade) dann ≤ 5 %.
- **Filter-Durchlass:** je Filter ≥ 40 %, zusammen ≥ 25 % der ungefilterten Episoden.
- **Breadth:** ≥ 60 % der Assets handeln, Median-E[R] > 0, Leave-one-out-E[R] > 0 für jedes Asset. Kein Asset > 35 % (Crypto) bzw. > 15 % (US) des Gewinns.
- **Konzentration:** kein Jahr > 40 % des Gewinns.

### 6.5 Fitness

$$J(g) = 0{,}5\cdot \text{Median}_{g' \in \mathcal{N}(g)} SR_\alpha(g') \;+\; 0{,}5\cdot \text{CVaR}_{40\%,f}\big(\widetilde{SR}_{\alpha,f}(g)\big) \;-\; \lambda_f \cdot N_{\text{Filter}}$$

- `SR_α`: Sharpe der täglichen Netto-Renditen abzüglich Zins und Beta × Benchmark, bei **1,5× Kosten**. Benchmark ist der gleichgewichtete Pool, β wird nur im Training geschätzt.
- `N(g)`: Genom plus alle ±1-Rasternachbarn. Das Plateau wird damit Teil der Fitness.
- `SR̃_f = SR_f · n_f / (n_f + 30)`: schrumpft Folds mit wenigen Episoden.
- `CVaR 40 %`: Mittel der schlechtesten 40 % von 8 inneren Folds (aufgerundet, also 4). Der schlechteste Fold zählt immer.
- `λ_f = sqrt(2(1 − ρ̂) / T_Jahre) · E_max(m)`, mit m = Zahl der Filter im Menü. Bei m = 5 und ρ̂ = 0,8 ergibt das ca. 0,38 (3,75 J.), 0,29 (6,5 J.) und 0,20 (14 J.).
- Kein Aktivitätsbonus oberhalb der Minima.

### 6.6 Evolution
- **Zellen:** 8 Familien × 2 Haltedauer-Klassen = 16.
- **Budget:** maximal 1.000 *eindeutige* Genome je Lauf und Fold, vorab fixiert. Nachbarn zählen mit.
- **Filter-Add** nur mit bestandenem Random-Thinning-Test (95-%-Quantil, 1.000 Ziehungen).
- **Ledger:** speichert auch gescheiterte Genome und die Tagesrendite jedes Trials. Frühere Tests aus dem Repo kommen als Vorbelastung hinein.
- **LLM-Regel:** Gemini und Opus sehen nur Zone-1-Telemetrie. Neue Familien erhöhen den Trial-Zähler und starten einen neuen, vorregistrierten Lauf.

### 6.7 Champion-Gates

| Gate | Schwelle |
|---|---|
| G1 Äußere OOS-Kurve | SR_α > 0, mindestens 3 von 4 Folds positiv (Crypto: 2 von 3) |
| G2 Max-Statistik-Bootstrap | p < 0,05 über alle Trials des Laufs, Block 20 Tage, B = 5.000; Holm über alle Läufe |
| G3 Placebo | > 95-%-Quantil von 1.000 zirkulären Signal-Shifts, *gleicher* Shift für alle Assets, Exits neu simuliert |
| G4 Kosten | E[R] > 0 bei 2× Kosten inkl. Funding-Stress |
| G5 PBO (CSCV, S = 16) | ≤ 0,20 |
| G6 Replikation Grad B | SR_α über dem 10-%-Quantil der Bootstrap-Erwartung (reines Veto) |

**DSR wird berichtet, aber nicht als Gate genutzt:**

$$DSR = \Phi\!\left(\frac{(SR - SR_0)\sqrt{T-1}}{\sqrt{1-\gamma_3 SR + \frac{\gamma_4-1}{4}SR^2}}\right),\quad SR_0 = \sqrt{V}\left[(1-\gamma)\,\Phi^{-1}\!\Big(1-\tfrac{1}{N}\Big)+\gamma\,\Phi^{-1}\!\Big(1-\tfrac{1}{Ne}\Big)\right]$$

SR ist hier *nicht* annualisiert, V = max(empirische Trial-Varianz, 1/T), γ ≈ 0,5772. Ausgewiesen wird er für N = Clusterzahl und N = N_total.

**Ergebnisstufen, damit das Labor nutzbar bleibt:**
- **Stufe A:** alle Gates bestanden. Forward-Paper mit eingefrorenem Hash.
- **Stufe B:** G1, G3, G4 und G6 bestanden, G2 mit p < 0,20. Nur Beobachtung im Paper-Modus, kein Kapital.
- **Stufe C:** verworfen und dokumentiert.

**Forward-Abbruch:** kumulierte Rendite unter dem 5-%-Quantil des Bootstrap-Pfads oder Trade-Rate unter 50 % der Erwartung über 6 Monate.

### 6.8 Kosten

| Posten | Crypto (Perp angenommen) | US |
|---|---|---|
| Gebühr je Seite | 5 bps | 1,5 bps |
| Slippage je Seite | 3 bps + 0,01 × Tages-ATR/C | 2 bps + 0,01 × Tages-ATR/C |
| Aufschlag bei Stop-Fills | +5 bps | +3 bps |
| Carry Basis | Long zahlt 1 bp/8h, Short erhält 0 | Short 1 % p.a. Borrow plus echte Dividende |
| Carry Stress | Long 3 bp/8h, Short *zahlt* 1 bp/8h | Short 3 % p.a. plus Dividende |

Zusätzlich gibt es einen Vergleichslauf mit 20 bps RT für die Anschlussfähigkeit an alte Audits.

### 6.9 Kalibrierung des Labors (vor jedem echten Lauf)
- **Negativkontrolle:** 100 komplette Suchläufe auf Null-Daten (blockpermutierte Renditen, Korrelation zwischen Assets erhalten). Stufe-A-Quote **≤ 5 %**.
- **Positivkontrolle:** künstlich eingebauter Edge mit Sharpe 1,5 bei 14 Jahren Historie. Entdeckungsrate **≥ 50 %**, sonst sind die Gates zu streng.
- **Engine-Parität:** zweite, einfache Referenz-Engine, identische Trade-Liste auf einem Golden Set.

### 6.10 Compute und Determinismus
- **V1 irrt beim RAM:** 4,8 Mio. Bars × 6 Spalten × 8 Byte sind ca. 230 MB. Das passt auf den Pi mit ca. 2,9 GB verfügbar.
- Numba zuerst auf dem Pi messen. Der Faktor „10×–100×“ für Colab ist unbelegt, Gratis-Instanzen haben meist nur wenige Kerne.
- `fastmath=False`, Rechnung in float64, float32 nur für den Transport.
- Seed je Genom aus `hash(run_id, genome_hash)`, nie aus globalem RNG oder Worker-Reihenfolge.
- ARM und x86 sind nicht bitgleich. Gefordert sind identische Trade-Listen und Metriken innerhalb 1e-9.
- Checkpoint je Generation, da Colab-Sitzungen abbrechen können.

### 6.11 Zusätzliche Pflichttests
`test_htf_join_uses_close_time`, `test_stop_active_on_entry_bar`, `test_open_trades_marked_at_fold_end`, `test_reentry_counts_as_one_episode`, `test_funding_sign_long_pays`, `test_dividend_debited_on_short_exdate`, `test_split_rebase_consistency`, `test_bundle_contains_no_holdout_rows`, `test_same_result_1_vs_4_workers`

---

## Reihenfolge der Umsetzung

1. SIP-Testabruf und Datenprüfung (Gaps, Spin-offs, fehlende Tage).
2. V2 mit Holdout-Register und fixiertem Trial-Budget einfrieren.
3. Engine, Pflichttests und Referenz-Engine.
4. Kalibrierung mit Null-Daten und künstlichem Edge.
5. Baselines ohne Evolution. **Schlägt keine Familie das Placebo, wird die Evolution nicht gestartet.**
6. Erster Lauf auf **US 1d (2007–2019)**, weil dort die meiste Power liegt. Danach Crypto 4h/1d, zuletzt Intraday.

## Kurzantworten auf die 6 Fragen

1. **Fitness:** Ja, mehrere Schlupflöcher. Am schwersten wiegen Pseudo-OOS, unsichtbarer schlechtester Fold, Trade-Splitting und wirkungslose Komplexitätsstrafe.
2. **US-WFA:** 3,75 Jahre reichen nicht. Für 1d ab 2006 vorhandene Daten nutzen, nested statt nur CPCV, 1w nicht evolvieren.
3. **`us_4h`:** 2 × 195 Minuten und Tages-ATR. `us_1h` hat ebenfalls einen Stub-Fehler.
4. **Pools:** Ein US-Pool, sektorgleich gewichtet, mit Asset-Reserve und getrenntem Tech/Non-Tech-Bericht.
5. **Familien:** F02/F08 und F04/F05 sind redundant, F10 braucht eine Panel-Engine. Ergänzen: Failed Breakout, beta-neutrale Schwäche, US-Intraday-Short.
6. **N_eff:** Nicht als Gate schätzen. Max-Statistik-Bootstrap über alle Trials, DSR nur als Sensitivität, Null-Läufe als Gesamtkontrolle.
