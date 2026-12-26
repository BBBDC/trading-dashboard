# Abschluss-Audit Runde 2

**Basis:** nur der Berichtstext, weder Code noch Rohdaten. "Fehlerfrei umgesetzt" kann ich nicht bestätigen, denn vier Leg-Zerlegungen sind rechnerisch unmöglich. SR-Fehler sind mit SE ≈ 1/√Jahre genähert.

## 0. Blocker: Leg-Attribution

Alpha ist bei gleichem Benchmark und gleicher Stichprobe additiv. Haben beide Legs dasselbe Vorzeichen, muss es auch das Gesamtergebnis haben, und |SR_gesamt| ≥ min(|SR_L|, |SR_S|). Verletzt in:

| Fall | Long | Short | Gesamt |
|---|---:|---:|---:|
| F01 W2 (30 Coins) | -0,202 | -0,513 | **-0,109** |
| P2 `P4_2023` | -0,021 | -0,114 | **+0,219** |
| P2 `L3_2017_18` | +0,547 | +0,226 | **+0,145** |
| 20J `HEDGED_WEAKNESS` Rep | -0,294 | -0,201 | **-0,159** |

Mögliche Ursachen sind eine nicht zugeordnete Hedge-PnL, abweichende Skalierung oder nur aktive Tage. Bis zur Klärung ist **jede Short-Leg-Aussage in P1 und P2 unbelegt**. Nötig ist ein Unit-Test: Long + Short + Hedge − Kosten = Portfolio-PnL, täglich.

## 1. Labor-Reife: brauchbarer Falsifikator, kein Entdecker

- **0/60 ist schwächer, als es aussieht.** 98,3 % der Läufe enden als `NO_CHAMPION`. Geprüft wurde fast nur der Selektor, kaum die nachgelagerten Gates. Die 4,9 % sind die einseitige Grenze (zweiseitig 6,0 %) und setzen unabhängige Läufe voraus.
- **Der Null-Floor in G1 ist wirkungslos.** `empirical_null_oos_sr_p95 = 0,0` entsteht offenbar, weil `NO_CHAMPION` als 0 zählt. Nötig ist die Nullverteilung bedingt auf einen vorhandenen Champion.
- **Trennschärfe von Stage A ist nicht gezeigt.** 1/8 bei SR 2 gegen 0/60 unter Null ergibt Fisher p ≈ 0,12.
- **Der Engpass bei SR 2 liegt hinter der Selektion.** Der Median-OOS beträgt +1,66, trotzdem besteht nur 1 von 8 Läufen. Es fehlt eine Tabelle, welches Gate wie viele Läufe verwirft.
- **Teils ist das Physik.** Selbst ein einzelner vorab fixierter Test (5 % einseitig, 80 % Power) braucht bei 5 Jahren SR ≈ 1,1. Für SR 0,5 braucht er rund 25 Jahre.

**Folge:** `NO_CHAMPION` heißt "nicht nachgewiesen", nicht "kein Edge". Gates nicht lockern, sondern Evolution auf kleinen Panels einstellen und wenige vorregistrierte Hypothesen auf breiten, langen Daten testen.

## 2. P1: F01 historisch real, aktuell unbewiesen; F03 streichen

- **p = 0,0033 ist überbewertet.** Es ist das Minimum bei 300 Shifts (1/301), und das weggebrochene F03 erreicht denselben Wert. Der Test widerlegt beliebiges Timing, belegt aber keine Profitabilität.
- **Ehrlichere Zahl für F01:** t ≈ 2,0 über 9 Jahre, einseitig p ≈ 0,02. Rund 89 % der R-Summe stammen aus 2018–2022.
- **Der Decay ist wahrscheinlich, aber nicht gesichert.** W1 gegen W2 ergibt z ≈ 1,9. W2 allein hat ein 95-%-Intervall von etwa -1,1 bis +0,9.
- **"Majors funktionieren, Alts nicht" ist nicht belegt.** Die +0,547 haben t ≈ 1,1 und stammen von den Coins, auf denen F01 entwickelt wurde. Der Holdout ab 2023 ist zudem kontaminiert.
- **Das Universum ist nicht survivorship-frei.** Die Legacy-Coins sind gefallen, aber rückblickend gewählt. Totalausfälle wie LUNA oder FTT fehlen.
- **Shorts 2018/19** waren bei vielen Alts kaum per Perp handelbar. Funding weist der Bericht nicht aus.
- **Das 1d+4h-Ensemble bringt nichts:** 0,986 gegen 0,961, in W2 sogar schlechter (0,426 gegen 0,547). 4h streichen.

**Schluss:** F01 zeigt einen plausiblen historischen Trendeffekt. Ein Edge nach 2022 ist auf neuen Coins nicht nachgewiesen. F03 (t ≈ 1,0, W2 negativ, MaxDD 30 %) ist erledigt.

## 3. P2: plausible Hypothese, kein nachgewiesenes Signal

**Dagegen spricht:**
- MaxStat-p = 0,50: Der beste von 12 Specs ist so gut wie der typische beste Zufallsspec.
- Zone 1 hat t ≈ 1,3, Nested OOS t ≈ 0,75, die Replikation t ≈ 1,4. Nichts davon ist signifikant.
- Nested OOS hängt an 2020. Die übrigen drei Folds liegen im Mittel bei -0,41, und der Lookback springt zwischen 60, 120 und 180.
- Das 20-Jahres-Panel stützt es nicht: Nested -0,318, Replikation +0,031, Short-Leg in Zone 1 -0,006. Bei 37 Aktien ist das allerdings ein schwacher Gegenbeweis.

**Das Rank-Placebo (p = 0,005) ist vermutlich verzerrt.** Sein p95 liegt bei etwa 0, die Nullverteilung ist also deutlich negativ zentriert. Zufallsränge erzeugen wohl viel mehr Turnover und damit Kosten als 180-Tage-Momentum. Es braucht ein turnover-gleiches Placebo.

**Hauptrisiko ist Hindsight-Selektion.** Gezielt aufgenommene "gefallene Large Caps" begünstigen genau das Short-Leg. Das ersetzt keine Point-in-Time-Mitgliedschaft.

**Status:** weder A noch B. Dafür fehlen:
1. Bereinigte Leg-Attribution.
2. Point-in-Time-Universum (500+ Titel nach damaligem Dollarvolumen, inklusive Delisting-Returns, 20–25 Jahre).
3. **Ein** eingefrorener Spec (180/10/21/0,2) ohne Grid. Bei wahrem SR 0,45 über 25 Jahre liegt die Power bei etwa 73 %.
4. Regression auf Marktfaktoren plus UMD: Bleibt Alpha, oder ist es die bekannte Momentum-Prämie?
5. Klärung, ob die 5,42 % p.a. Cash-Zinsen enthalten, sowie titelspezifische Borrow-Kosten.

Die Replikation 2024–2026 ist gesehen und damit verbraucht.

## 4. P3: Streichung richtig, Begründung präzisieren

`NO_CHAMPION` allein falsifiziert wegen der geringen Power nichts. Stärker ist die Kostenrechnung. Aus 1x und 2x linear auf 0x extrapoliert:

| Familie | Brutto-E[R] |
|---|---:|
| F13 | ≈ -0,02 |
| F09 | ≈ -0,006 |
| F05, F07 | ≈ -0,01 |
| F03 | ≈ -0,01 |
| F01 | ≈ -0,03 |
| F06 | ≈ +0,06 |

Außer bei F06 fehlt schon der **Brutto-Edge**. Bessere Ausführung rettet das nicht. F06 verdient nur long (+0,094 gegen -0,121 short) und hat SR_α -0,13, also eher Beta als Alpha. Sein Placebo-p von 0,044 übersteht zehn Vergleiche nicht. Die OOS-Zahl -1,84 stammt aus einem Halbjahr (SE ≈ 1,4) und beweist wenig.

**Endgültig streichen:**
- alle getesteten 30m-Familien auf US-Large-Caps, inklusive F09, F13 und F06
- `F03_1D` und F01 4h samt Ensemble
- `SECTOR_NEUTRAL_REV` und `HEDGED_WEAKNESS_SHORT` als eigene Strategien
- weitere Evolution auf 5 Coins oder 33 Aktien

Der Geltungsbereich bleibt: diese Regeln, diese Titel, 30m. **Den Holdout versiegelt lassen**, es gibt keinen Kandidaten, der ihn rechtfertigt.

## 5. Empfehlung

**Kein Echtgeld. Zwei eingefrorene Paper-Sleeves, keine Evolution.**

| Sleeve | Spezifikation | Rolle |
|---|---|---|
| A | `F01_1D` auf BTC/ETH/BNB/XRP/SOL | Primärhypothese |
| A-Kontrolle | identisch auf den 30 Coins | prüft Majors gegen Alts prospektiv |
| B | `SECTOR_NEUTRAL_MOM` 180/10/21/0,2 | explorativ, erst nach Leg-Fix |

**Regeln:**
- Gleiches Risiko je Sleeve, keine Optimierung der Gewichte, keine Parameteränderung.
- Funding, Borrow, Slippage und Signalabweichung zum Backtest täglich protokollieren.
- Abbruch bei Drawdown über dem 1,5-Fachen des historischen MaxDD des Sleeves oder bei nicht erklärbarer Signalabweichung.
- **Zwölf Monate Paper beweisen keinen Edge** (SE des SR ≈ 1,0). Sie prüfen nur Umsetzbarkeit und Kosten.

**Reihenfolge:**
1. Leg-Attribution reparieren und die P1- und P2-Tabellen neu erzeugen.
2. `strategy_evo_lab/` committen. Laut Git-Status bei Sitzungsbeginn ist es untracked, damit ist das "Einfrieren" nicht nachweisbar. Genome, Universen und Abbruchregeln per Commit-Hash vorregistrieren.
3. Sleeve A und Kontrolle starten, B nach bestandenem Leg-Test.
4. Bedingte Nullverteilung und Gate-Verwerfungstabelle ergänzen.
5. Einziges neues Forschungsprojekt: der Point-in-Time-Test für Sleeve B. Ohne solche Daten bleibt B explorativ, und weitere Backtests darauf lohnen nicht.

**Endurteil:** Runde 2 hat viel Unbrauchbares glaubwürdig aussortiert, aber **keine Strategie validiert**. F01 ist der beste Shadow-Kandidat, Sektor-Momentum die beste offene Forschungsfrage.
