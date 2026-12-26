# Urteil vorab

| Idee | Urteil |
|---|---|
| Entwickeln → testen → in die Zukunft verifizieren, **einmalig** | **GO** |
| Dasselbe als selbstlernende Schleife | **HARD NO-GO** |
| Transfer `1h → 4h → 1D` als Entwicklungsweg | **HARD NO-GO** |
| Transfer `1D → 4h/1w` | Nur als Diagnose, nie als Filter |

**Grundregel: Risiko darf automatisch gelernt werden, Rendite nicht.** Der Volatilitätsschätzfehler liegt nach 60 Tagen bei etwa `1/√(2·60) ≈ 9 %`. Der Sharpe-Schätzfehler liegt nach einem Jahr noch bei etwa 1,0. Feinere Bars verbessern nur die Volatilitätsschätzung, denn für die Rendite zählt die Kalenderzeit.

---

# TEIL 1: Eigenständiges Lernen

### 1. Die historische „Zukunft“
Der erste Test ist unverzerrt, sofern die Periode wirklich ungesehen war. Sobald das Ergebnis die nächste Variante beeinflusst, wird der Holdout zum Trainingsset.

**Beispiel:** Der Agent testet k unabhängige, wertlose Regeln auf 4 Jahren OOS (`SE = 0,5`). Er lernt nur das Vorzeichen, dreht Verlierer um und kombiniert alles. Die Schein-Sharpe beträgt etwa `0,8·√k·SE`:

| k | Nur die beste Regel wählen | Adaptiv kombinieren |
|---|---|---|
| 10 | 0,77 | **1,26** |
| 25 | 0,98 | **2,0** |
| 100 | 1,25 | **4,0** |

- Die wahre Sharpe ist überall 0. Schon **ein Bit Rückmeldung pro Test** genügt.
- Bloße Auswahl verzerrt mit `√(2 ln k)`, adaptive Rückkopplung mit bis zu `√k`.
- Reusable-Holdout-Verfahren (Thresholdout) verlangsamen das, brauchen aber viel mehr Daten, als wir haben.
- Euer Krypto-Holdout ab 2023 ist bereits kontaminiert und taugt nur noch zur Falsifikation.

### 2. Die echte Zukunft
Benötigte Zeit bei einseitig 5 % und 80 % Power: `T ≈ 6,2 / SR²`

| Wahre SR | Jahre |
|---|---|
| 0,5 | 25 |
| 1,0 | 6,2 |
| 1,5 | 2,7 |
| 2,0 | 1,5 |

**Warum Live-Retuning scheitert:**
- **Variantenwahl:** Bei Korrelation 0,7 und echtem SR-Vorteil von 0,3 wählt man nach 6 Monaten nur mit etwa **61 %** die bessere Variante.
- **Scheingewinner:** Der beste von 10 unabhängigen wertlosen Kandidaten zeigt nach 6 Monaten im Mittel eine SR von etwa **2,2**.
- **Bayes:** Streuen wahre Sharpes mit 0,3 um den Prior, verdienen 6 Monate Live-Daten etwa **4 %** Gewicht, ein Jahr etwa 8 %.

**Korrektur an eurer Formulierung:** Man schaltet nicht zwangsläufig „genau am Peak“ um. Bei unabhängigen Renditen fällt der Scheingewinner einfach auf seinen wahren Mittelwert zurück, und man zahlt Wechselkosten. Aktiv schädlich wird es, wenn Strategierenditen zusätzlich mean-reverten.

Shadow-Paper beweist in 3–6 Monaten also keinen Edge. Es deckt aber schnell **Umsetzungsfehler** auf: Slippage, Datenverzug, Look-ahead, falsche Kosten.

### 3. Was sauber funktioniert
- **GO: Risikosteuerung.** Vol-Target und Kovarianzgewichtung mit fixierten Formeln und Obergrenzen.
- **CONDITIONAL GO: Walk-Forward-Refit.** Nur in einer winzigen, fixierten Modellklasse, höchstens jährlich und mit starker Schrumpfung. Getestet wird die gesamte Refit-Prozedur als *eine* Strategie.
- **CONDITIONAL GO: Bayesian-Gewichtung.** Prior ist Gleich- oder Risikogewichtung, die Lernrate folgt aus der Formel oben.
- **GO: Burn-Once-Pipeline.** Idee → Ledger mit Hash → ein Test → Shadow Arena oder Archiv. Jede Nachbesserung ist eine neue Hypothese und erhöht die Testzahl.

**Kill-Switches** begrenzen Verluste und fangen Defekte ab, sie beweisen keinen toten Edge. Selbst bei wahrer SR 0,7 endet etwa jedes vierte Jahr negativ.

**Fazit:** Für Privatkapital schlägt Einfrieren plus Risikosteuerung das autonome Lernen fast immer. Automatisieren solltet ihr Ideensuche, Buchführung und Überwachung, nicht die Freigabe.

---

# TEIL 2: Zeitskalen-Transfer

### Definition A: gleiche Bar-Anzahl
20 Bars sind auf `1h` 20 Stunden und auf `1D` 20 Tage. Das ist **eine andere ökonomische Hypothese**, kein Transfer.

Illustration für Krypto (55 % Jahresvolatilität, 0,2 % Roundtrip, ein Trade je 20 Bars):

| | `1h` | `4h` | `1D` |
|---|---|---|---|
| Kosten / Bar-Volatilität | 34 % | 17 % | 7 % |
| Kosten pro Jahr | **88 %** | 22 % | 3,7 % |

- **`1h → 1D`:** Ihr selektiert dort, wo Rauschen und Kosten dominieren, und übertragt dann das Artefakt. 24-mal mehr Bars liefern nicht mehr Evidenz über die Rendite.
- **`1D → 4h/1w`:** Ein harter Filter verwirft echte, horizontspezifische Effekte. Hat jeder Test 50 % Power, bestehen bei zwei unabhängigen Hürden nur 25 % der echten Strategien. `1w` ist bei Trend plausibler als `4h`.
- **Besserer Robustheitstest:** Nachbarparameter auf demselben Zeitrahmen (z. B. 10 bis 40 Tage) und andere Assets.

### Definition B: gleicher Kalenderhorizont
Das Signal ist fast identisch, also ist ein Bestehen **keine zweite Bestätigung**. Nützlich ist es nur, um Glück beim Rebalance-Zeitpunkt zu prüfen, etwa mit Tagesschluss um 00, 08 und 16 UTC.

**Execution-Timing:** `SR-Gewinn ≈ Trades/Jahr × Ersparnis / Volatilität`. Bei 18 Trades, 5 bp und 15 % Volatilität sind das etwa **0,06**.
- **`F01_1D`:** Kein Intraday-Entry-Modell. Limits verpassen bei Breakouts bevorzugt die Gewinner.
- **Sleeve B:** Auktion oder liquide Handelszeit nutzen, sonst nichts.

### Krypto vs. US-Aktien
- **US-Aktien:** 17,5 Stunden ohne regulären Handel, dazu Earnings nach Börsenschluss und Auktionen. Eine `1h`-Regel kann das Gap weder handeln noch per Stop begrenzen. `1h ↔ 1D` ist ein Strukturbruch.
- **Krypto:** Die Zeitachse ist kontinuierlich, der Transfer also formal sauberer. Gebühren, Funding-Zeitpunkte und Liquidationen dominieren `1h` trotzdem.

### Ampel

| Variante | Urteil |
|---|---|
| Autonomes Lernen mit OOS-Rückkopplung | 🔴 **HARD NO-GO** |
| Live-Retuning nach wenigen Monaten | 🔴 **HARD NO-GO** |
| Burn-Once + Shadow Arena + Kill-Switches | 🟢 **GO** |
| Vol-Target / Kovarianzgewichtung | 🟢 **GO** |
| Drawdown-Drosselung | 🟡 **CONDITIONAL GO**, als Verlustgrenze, nicht als Renditequelle |
| Langsames Bayesian-Weighting | 🟡 **CONDITIONAL GO** |
| `1h → 4h → 1D` | 🔴 **HARD NO-GO** |
| `1D → 4h/1w` als harter Filter | 🔴 **HARD NO-GO** |
| `1D → 4h/1w` als Diagnose | 🟡 **CONDITIONAL GO**, ohne Einfluss auf die Entscheidung |
| `1D`-Signal mit `1h/4h`-Entry | 🔴 **NO-GO** als Alpha-Quelle, 🟡 nur zur Kostensenkung |

---

# TEIL 3: Pre-Registration Experiment 1

**Kritischer Punkt:** Falls das 145er-Panel aus heutiger Sicht ausgewählt wurde, enthält A1 einen **einseitigen Survivorship-Bias**. Die Long-Seite besteht dann aus Überlebenden, die ETF-Seite nicht. Der Primär-Endpunkt misst deshalb gegen das eigene Panel.

`W` = Gewinner, `L` = Verlierer, `U` = alle Panel-Aktien des Sektors gleichgewichtet, `E` = Sektor-ETF

1. **Signal:** Sleeve-B-Regel unverändert aus Commit `776ffb750`, keine Parametersuche.
2. **Daten:** `us_panel_1d_sip`, Warm-up 2016, Auswertung ab dem ersten Rebalance 2017 bis zum fixierten letzten Datentag.
3. **Zerlegung:** `W−L = (W−U) + (U−L)` und `A1 = W−E = (W−U) + (U−E)`. `U−E` zeigt Panel-Bias und Gewichtungseffekt.
4. **Gewichtung:** dollarneutral je Sektor, Sektorgewichte wie Sleeve B.
5. **ETFs:** TECH→XLK, CONS_DISC→XLY, CONS_STAPLES→XLP, FINANCIALS→XLF, HEALTHCARE→XLV, INDUSTRIALS→XLI.
6. **Kombisektoren:** XLE/XLB und XLU/XLRE, fix nach Anzahl der Panel-Aktien je Teilsektor, vor der Renditeberechnung festgelegt.
7. **COMM_MEDIA:** XLC ab dem ersten Rebalance ab 2018-07-01. Davor XLK/XLY nach alter GICS-Zuordnung: Internet, Games und Telekom→XLK, Medien und Netflix→XLY.
8. **Ausführung:** Signal Schluss t, Handel Schluss t+1, in allen Armen gleich.
9. **Kosten:** Aktien 5 bp und ETFs 2 bp je Seite. Leihe p. a.: ETFs 0,5 %, Aktien 1 %. Stresstest mit doppelten Kosten.
10. **Primär-Endpunkt (genau einer):** annualisiertes α von `W−U` abzüglich **aller A1-Kosten**, Tagesregression auf die SPY-Überschussrendite, Newey-West mit 21 Lags, einseitig `H1: α > 0`.
11. **Sekundär, ohne Freigabewirkung:** alle Beine einzeln, Kalenderjahre, `W−U` ab 2007 im 37er-Panel (braucht keine ETFs).
12. **Technischer Stopp vor Ergebnissicht:** Identitäten aus Punkt 3 brutto über 1 bp/Tag verletzt oder über 0,5 % fehlende ETF-Tage.
13. **Tot:** α ≤ 0. Kein A2, keine Parameterrettung.
14. **Nicht belegt:** α > 0, aber Holm verfehlt. Archivieren.
15. **Bestanden:** Holm erfüllt **und** A1 netto > 0 **und** α > 0 bei doppelten Kosten **und** α > 0 beim Weglassen jedes einzelnen Sektors.
16. **Folge bei Bestehen:** nur Shadow Arena, **kein Kapital**, denn 2016–2026 ist durch die Audits bereits gesehen.
17. **Holm über 4 Experimente:** FWER 5 %, Schwellen 1,25 / 1,67 / 2,5 / 5 %. Abgebrochene Experimente zählen als `p = 1`.
18. **Reihenfolge:** Bei `p ≤ 1,25 %` steht der Holm-Entscheid sofort. Darüber bleibt er bis nach Exp 4 offen, bei `p > 5 %` ist er sofort verfehlt.

**Power:** Bei knapp 10 Jahren braucht es an der strengsten Schwelle eine beobachtete IR von etwa **0,71**. Eine wahre IR von 0,5 würde nur in etwa **25 %** der Fälle erkannt. „Nicht belegt“ heißt also nicht „widerlegt“.

### Vor dem ersten Lauf
1. Pre-Registration und die zwei noch untracked `OPUS_AUDIT_*.md` committen.
2. Für Exp 2–4 je **eine Zeile Primär-Endpunkt** mitcommitten. Sonst beeinflusst Ergebnis 1 deren Design und Holm schützt nicht mehr.
3. Prüfen, ob Sleeve B in `776ffb750` eindeutig definiert ist und wie das Panel ausgewählt wurde. Ich hatte hier keinen Dateizugriff und habe beides nicht verifiziert.

**Urteil Experiment 1: 🟢 GO**, sobald diese drei Punkte erledigt sind und der Nutzer zustimmt.
