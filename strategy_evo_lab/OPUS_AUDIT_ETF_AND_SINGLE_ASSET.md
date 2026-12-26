# Entscheidungs-Audit: ETF-Ersatz für Sleeve B und asset-spezifische Strategien

**Stand:** 2026-12-26

**Grundlage:** eure Angaben, Standardformeln und Literaturwissen. Ich habe in dieser Sitzung weder Repo-Dateien gelesen noch Backtests gerechnet. Mit **[A]** markierte Werte sind Annahmen und vor Gebrauch an euren Daten zu messen.

## 1. Urteile

| Teilidee | Urteil |
|---|---|
| ETFs als **Ersatz** für Sleeve B | **HARD NO-GO** (anderer Faktor) |
| Long/Short nur mit 11 Sektor-ETFs | **HARD NO-GO** als Sleeve |
| Rotation mit ~30 ETFs über mehrere Anlageklassen, Long-Only + Cash | **CONDITIONAL GO**, ein prä-registrierter Test |
| Sleeve B vereinfacht: Gewinneraktien long, **Sektor-ETFs short** | **CONDITIONAL GO**, beste Antwort auf Frage A |
| Eigene Parameter pro Ticker | **HARD NO-GO** |
| 40 Zellen aus Asset × Zeitskala | **HARD NO-GO** |
| BTC `30m`/`2h`, Aktien `2h`/`4h` | **HARD NO-GO** |
| `2d`/`3d`/`1w` als eigene Strategien | **HARD NO-GO** |
| Gemeinsames Regelwerk, 3 Horizonte auf Tagesdaten | **CONDITIONAL GO** |
| Mega-Cap-Core mit Vol-Control | **GO** als Risikosteuerung, nicht als Alpha |
| BTC-Funding/Basis-Carry | **CONDITIONAL GO**, aussichtsreichste BTC-Idee |
| Test, ob „Asset-DNA“ überhaupt existiert | **GO** als Diagnose |

Der gefrorene Tracker bleibt unberührt. Alles Neue bekommt einen eigenen Hash und Anker.

## 2. Statistische Grundlage

`SE(SR) ≈ √((1 + SR²/2) / T)`, mit T in **Jahren**.

| Historie | SE(SR) | nötige wahre SR für 80 % Power (einseitig 5 %) |
|---|---|---|
| 2 Jahre (ein Fold) | 0.71 | 1.76 |
| 5 Jahre | 0.45 | 1.11 |
| 10 Jahre | 0.32 | 0.79 |
| 20 Jahre | 0.22 | 0.56 |

- **Feinere Bars helfen nicht.** Die Präzision der SR hängt an der Kalenderzeit, nicht an der Zahl der Bars.
- **Breite senkt nicht den Standardfehler.** Sie erhöht die erwartbare SR und nur dadurch die Power.
- **Auch Sleeve B ist nicht bewiesen.** `SR_α = 0.46` ergibt bei 10 Jahren t ≈ 1.5, vor Korrektur für Mehrfachtests. Für 80 % Power bräuchte es rund 29 Jahre. Der Shadow-Tracker prüft Umsetzung und Abbruchkriterien, er liefert auf absehbare Zeit keinen Alpha-Beweis.

## 3. Frage A: ETFs statt 143 Aktien

### 3.1 Es ist ein anderer Faktor
Sleeve B entfernt die Sektorkomponente und handelt den Rest. Ein Sektor-ETF enthält genau die entfernte Komponente, die Aktienunterschiede sind darin weggemittelt.

- **11 Sektor-ETFs:** reine Inter-Sektor-Rotation.
- **Industry-ETFs** (`SMH`, `XBI`, `KRE`): feinere Rotation, aber stark überlappend mit den Sektoren.
- **Länder, Anleihen, Gold:** Cross-Asset-Momentum. Hier entsteht die meiste echte Zusatzbreite.

ETF-Rotation kann Sleeve B also ergänzen, aber nicht ersetzen. Die bisherigen Ergebnisse sind nicht übertragbar.

### 3.2 Breitenverlust
Skaliert von `SR_α = 0.46`, effektive Breite **[A]**:

| Universum | N | N_eff [A] | SR bei gleichem IC | SR bei doppeltem IC |
|---|---|---|---|---|
| Sleeve B | 143 | ~50 | 0.46 | – |
| ~35 ETFs | 35 | ~10 | 0.21 | 0.41 |
| 11 Sektoren | 11 | ~5 | 0.15 | 0.29 |

Ein höherer IC auf Industrieebene ist möglich, denn Industrie-Momentum ist dokumentiert (Moskowitz/Grinblatt 1999). Selbst bei doppeltem IC bräuchten 11 Sektoren aber rund 73 Jahre für 80 % Power.

**Regime-Lotto:** `XLE` machte 2022 rund +64 %. Mit 1/3 Gewicht im Long-Leg sind das etwa 21 Prozentpunkte. Bei SR 0.2 und 12 % Vola **[A]** beträgt der erwartete Ertrag über zehn Jahre zusammen etwa 24 Prozentpunkte. Eine einzige Position entscheidet damit fast den ganzen Backtest.

### 3.3 Praxisvorteile, mit Korrekturen
Richtig sind wenige Positionen, enge Spreads und günstige Leihe bei den großen SPDRs. Nicht haltbar ist:

- **„Kein Survivorship-Bias“:** Themen-ETFs werden laufend geschlossen. Wer heute `SMH` oder `GDX` auswählt, wählt Überlebende.
- **„Keine Einzelaktienrisiken“:** `XLK`, `XLC`, `XLY` und `XLE` hängen stark an wenigen Schwergewichten.
- **„Shorts immer billig“:** `XRT`, `KRE` und `XBI` können in Stressphasen teuer werden.
- **„11 Sektoren über 20 Jahre“:** `XLRE` gibt es erst seit 2015, `XLC` seit 2018. Dazu kommen die GICS-Umstellungen 2018 und 2023.
- **Zugang:** EU-Privatanleger können US-ETFs wegen fehlender PRIIPs-Dokumente meist nicht direkt kaufen. Falls das zutrifft, vorab UCITS-Alternativen und Short-Möglichkeiten klären.

### 3.4 Empfehlung A1: Sleeve B mit ETF-Hedge
**Long die Top 20 % je Sektor, Short der passende Sektor-ETF.** Das erhält den Intra-Sektor-Faktor auf der Long-Seite. Es ersetzt etwa 29 Aktien-Shorts durch höchstens 11 liquide ETF-Shorts.

- **Zuerst zerlegen:** Wie viel Alpha von Sleeve B stammt aus dem Long-Leg gegen den Sektor, wie viel aus dem Short-Leg?
- **Abbruch:** Kommt der Großteil aus den Shorts, ist die Variante tot.
- **Status:** neue Hypothese auf bereits gesehenen Daten, daher höchstens Shadow.

### 3.5 Empfehlung A2: ein ETF-Rotationstest

| Element | Festlegung |
|---|---|
| Hypothese | Netto-α > 0 gegen SPY **und** Equal-Weight-Basket desselben Universums |
| Universum | ~30 ETFs nach fester Regel: ungehebelt, ein ETF je Exposure, Aufnahme erst nach 252 Tagen Historie und Median-Umsatz ≥ 20 Mio. USD/Tag; geschlossene ETFs einbeziehen |
| Signal | 180/10 aus Sleeve B, Rendite geteilt durch Vola, **kein Tuning** |
| Portfolio | Top 20 %, inverse Vola, monatlich; bei negativem Excess-Momentum T-Bills |
| Zeitraum | 2007–2026, Ausführung frühestens t+1 |
| Kosten je Seite | SPDR 2 bp, Industry 5 bp, Stress 10 bp |
| Leihe (nur L/S) | 0.5 % p.a., Stress 3 % |
| Sekundär, ohne Auswahlrecht | L/S-Version, nur 11 Sektoren, 252/21-Signal |

**Bestanden nur, wenn alles zutrifft:**
- Permutationstest p < 0.05 mit mindestens 1.000 Permutationen. Das entspricht etwa `SR_α ≥ 0.37`.
- α > 0 in beiden Hälften, ohne das beste Jahr und ohne den besten ETF.
- SR höher als Korrelation × SR des bestehenden Portfolios, sonst kein Zusatznutzen.

Bei einer wahren `SR_α` von 0.30 liegt die Power nur bei etwa 38 %. Der Test kann die Idee gut verwerfen, aber kaum beweisen. Realistischer Nutzen sind kleinere Drawdowns, nicht hohes Alpha.

## 4. Frage B: Asset-spezifische Strategien

### 4.1 Hindsight-Bias
Angenommen, 500 Aktien haben **kein** Alpha und 30 % idiosynkratische Vola. Wer nach zehn Jahren die besten 1 % auswählt, sieht im Mittel:

- `SR_α = 2.67 / √10 ≈ 0.84` aus reinem Zufall
- etwa 25 Prozentpunkte logarithmische Mehrrendite pro Jahr

`NVDA`, `MU` und `BTC` sind im Rückblick solche Gewinner. Jede überwiegend investierte Regel sieht darauf gut aus.

**Pflichtprüfung:** `r_Strategie = α + β · r_Asset + ε`, dazu zeitlich verschobene Positionen als Placebo. Ist α ≈ 0, war es verdünntes Buy-and-Hold. Auch α > 0 ist nicht ganz sauber, weil rückblickend gewählte Gewinner oft besonders glatte Trends hatten.

**Steuerbeispiel** (20 % p.a., 26.375 % Steuer): Buy-and-Hold liefert nach Steuern rund 17.0 % p.a., jährliche Realisierung rund 14.7 %. Aktives Handeln startet hier mit etwa 2.3 Prozentpunkten Rückstand.

### 4.2 Stichprobe
Korrektur: Rund 1.200 `3d`-Bars in zehn Jahren gelten nur für 24/7-Märkte. US-Aktien haben etwa 840. Trades bei einem Trendzyklus von ~40 Bars **[A]**:

| Aktie, 10 Jahre | Bars | Trades | 95 %-Intervall der Trefferquote |
|---|---|---|---|
| `1d` | 2.520 | ~63 | ±12 pp |
| `3d` | 840 | ~21 | ±21 pp |
| `1w` | 520 | ~13 | ±27 pp |

**Ist Regel X speziell für `MU` besser als für `NVDA`?** Das ist ein Interaktionseffekt mit SE ≈ 0.40 **[A]**. Nachweisbar wäre erst ein Unterschied von etwa 1.1 SR-Punkten. Für realistische 0.2 bräuchte es über 300 Jahre Daten.

### 4.3 Multiple Testing
Die 40 Zellen sind nicht unabhängig, effektiv vielleicht 12 **[A]**. Das rettet den Ansatz nicht:

| Effektive Tests | beste SR aus reinem Zufall (10 J.) | P(mind. ein Fehlalarm bei 5 %) |
|---|---|---|
| 12 | ~0.51 | 46 % |
| 40 | ~0.68 | 87 % |
| 4.000 (mit Familien und Parametern) | ~1.14 | ~100 % |

Bonferroni über 40 Zellen verlangt p < 0.00125. Eure 60 Nullläufe erreichen bestenfalls p = 1/61 ≈ 0.016. Nötig wären mindestens 799.

### 4.4 Zeitskalen sind verkleidete Lookbacks
- **Korrelation:** Für Momentum-Signale gilt bei Random Walk `ρ ≈ √(L₁/L₂)`. 20 gegen 60 Tage ergibt 0.58; gemeinsame Long-Neigung erhöht das. Über 0.80 ist vor allem bei gleichem Kalender-Lookback zu erwarten, also messen statt voraussetzen.
- **Kaum Diversifikation:** Der SR-Multiplikator ist `√(k / (1+(k−1)ρ))`. Drei Horizonte mit ρ = 0.6 bringen 1.17, zehn Zeitskalen mit ρ = 0.7 ebenfalls 1.17.
- **Versteckter Parameter:** `3d` hat 3 mögliche Startphasen, `1w` hat 5 (Aktien) oder 7 (BTC). Ergebnisse, die nur in einer Phase funktionieren, sind Rauschen.
- **RTH-Artefakte:** 390 Minuten ergeben bei `2h` 120/120/120/30, bei `4h` 240/150. Sauber wären 65, 130 oder 195 Minuten. Das Overnight-Problem bleibt: Stops greifen in Gaps nicht. Den Varianzanteil je Aktie messen, „50 %+“ gilt nicht pauschal.
- **Kosten auf BTC:** Ein 40-Bar-Zyklus bedeutet auf `30m` rund 438 Roundtrips pro Jahr. Bei 14 bp je Roundtrip **[A]** sind das etwa 61 % p.a., auf `1d` nur 1.3 %.
- **`2h` für BTC** liegt zwischen den verworfenen `1h` und `4h`. Ein Test wäre Nachfischen.

### 4.5 Echte Struktur oder Curve-Fitting

| Echt | Folge für das Design |
|---|---|
| BTC: 24/7, Funding, Liquidationen | eigene **Datenquelle**, nicht eigener RSI |
| `MU`: Speicherzyklus | nur wenige Zyklen in 10 Jahren, statistisch kaum prüfbar |
| `NVDA`: hohe Vola, Earnings-Gaps | Vol-Skalierung, Gap-Limit |
| `AAPL`/`MSFT`/`GOOGL`: niedrigere Vola, Rückkäufe | nicht systematisch shorten |

Der Halving-Zyklus hat in euren Daten **zwei** Ereignisse (2020, 2024) und ist damit nicht testbar.

**Wie viel Eigenständigkeit erlauben die Daten?** Streuen wahre SRs zwischen Assets um 0.15 **[A]** und beträgt der Messfehler 0.32, verdient das Einzelergebnis nur etwa 18 % Gewicht, der gemeinsame Mittelwert 82 %. „RSI(13) < 28 nur für Apple“ ignoriert das vollständig.

### 4.6 Saubere Wege
1. **Gemeinsamer Trend-Blend:** Tagesdaten, feste Lookbacks (z. B. 20/60/180), gleich gewichtet, Vol-Targeting, identische Regeln für alle. Das deckt den Wunsch nach `3d` und `1w` ab. Der Crypto-Holdout ab 2023 ist kontaminiert, daher zählt nur prospektive Evidenz.
2. **Mega-Cap-Core:** Long-Only mit Vol-Control, offen als Beta-Wette deklariert. Für einen fairen Backtest nicht die heutigen Namen nehmen, sondern z. B. die Top 10 nach **damaligem** Dollarvolumen, inklusive delisteter Titel.
3. **BTC-Carry:** Long Spot, Short Perp. Bei einer wahren SR um 1.0 genügen etwa 6 Jahre für 80 % Power, Funding-Daten gibt es seit 2019. Pflicht sind Rendite über T-Bills, Kosten beider Beine und Stresstests für Börsenausfall, Liquidation und Funding-Umkehr. Die SR unterschätzt diese Tail-Risiken. Perp-Zugang vorab klären.

## 5. Nächste Experimente

1. **Leg-Zerlegung von Sleeve B**, dann die Variante mit Sektor-ETF-Hedge.
2. **Asset-DNA-Test auf allen 143 Aktien:** Parameter je Aktie in Hälfte 1 bestimmen. In Hälfte 2 prüfen, ob die eigenen Parameter besser sind als die gepoolten und die fremder Aktien. Das beantwortet die Nutzerfrage mit weit mehr Power als fünf Ticker. Ohne Vorteil ist das Thema dauerhaft geschlossen.
3. **ETF-Rotation** nach 3.5.
4. **BTC-Carry** nach 4.6.

Alle vier vorab registrieren, je ein primärer Endpunkt, Holm-Korrektur über alle konfirmatorischen Tests. Keine Nachbesserung nach Sichtung der Ergebnisse.

## 6. Kurzfassung für den Nutzer

> **ETFs:** Sie können die 143 Aktien nicht ersetzen, weil die Strategie von Unterschieden *innerhalb* der Sektoren lebt und ein ETF genau diese wegmittelt. ETFs können aber die vielen Aktien-Shorts ersetzen; das prüfen wir zuerst. Eine separate ETF-Rotation ist einen einzigen, streng festgelegten Test wert.
>
> **Eigene Strategien je Aktie und Zeitskala:** Davon raten wir klar ab. Pro Aktie gäbe es auf `3d` oder `1w` oft nur 13 bis 21 Trades, und bei 40 Kombinationen sieht fast sicher eine zufällig gut aus. Außerdem kennen wir die Gewinner der letzten zehn Jahre bereits. Sinnvoll sind ein gemeinsames einfaches Regelwerk mit mehreren Horizonten, ein risikogesteuerter Long-Only-Core und für BTC die Funding-Daten.

**Zur Ablage:** Laut Git-Status existiert bereits `strategy_evo_lab/OPUS_AUDIT_ETF_AND_SINGLE_ASSET.md` (untracked). Ich kenne den Inhalt nicht, bitte vor dem Überschreiben prüfen.
