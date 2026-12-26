# CRO-Review Experiment 3: ETF-Rotation

**Urteil: FAIL bestätigt, Akte schließen.** `p_3 = 0,2108` scheitert an jeder Holm-Stufe, unabhängig von Exp. 1, 2 und 4. Kein Shadow-Paper, kein Kapital, kein Re-Tuning. Die Holm-Familie bleibt bei m = 4.

*Grundlage ist nur die JSON, den Code habe ich hier nicht geprüft. α, β, Sharpe, ρ-Schwelle, Permutations-p und Jahresrenditen sind untereinander konsistent.*

## Korrektur: Auch der Drawdown-Schutz ist kein Verdienst
| | Excess p.a. | MaxDD | Excess/MaxDD |
|---|---|---|---|
| Rotation | 3,95 % | 26,4 % | **0,150** |
| Equal-Weight | ~7,4 % | 42,1 % | 0,176 |
| SPY | ~10,5 % | 55,2 % | **0,190** |

- Die Rotation ist auch pro Einheit Drawdown die schlechteste der drei.
- Ein statischer Mix aus ~42 % SPY und 58 % T-Bills hätte nach meiner Überschlagsrechnung denselben MaxDD, bei ~4,4 % Excess und ~8 % statt 11,5 % Vola.
- „Drawdown-Dämpfer“ darf daher nicht als positiver Befund in die Doku. Es ist teuer erkaufte Risikoreduktion.

## Einordnung der Statistik
- **Geringe Power:** Der NW-Standardfehler von α beträgt ~2,1 % p.a., das 95-%-KI etwa −3,2 % bis +4,9 %. Mit 80 % Power nachweisbar wären erst ~5 % p.a. Korrekt ist also „kein Alpha nachgewiesen“, nicht „Alpha widerlegt“.
- **Hälften-Check:** Das Gate ist gerissen, belegt aber keinen Momentum-Zerfall. Die Differenz von ~4,1 pp hat nur t ≈ 1,0. Der Excess der Strategie blieb fast gleich (~4,2 % → ~3,6 %), während β von 0,21 auf 0,41 und der SPY-Excess von ~8 % auf ~13 % stiegen.
- **Best-Year-Gate nur formal bestanden:** Ohne 2025 fällt α vs. SPY von 0,81 % auf 0,14 % (t = 0,06).
- **`incremental_sr_gt_rho_spy` ist redundant:** `SR > ρ·SR_SPY` ist algebraisch dasselbe wie α > 0 und zählt nicht als eigenes bestandenes Gate.
- **Sekundärvarianten:** Das beste t ist 1,12 (L/S vs. EW), bei nur 0,6 % Excess. Die 11 Sektoren liegen mit Sharpe 0,47 unter ihrem eigenen EW (0,53).

## Technische Hinweise
1. **Cash 2,1 %:** Eure Erklärung ist plausibel. Cash entsteht nur, wenn selbst Titel der Top 20 % (~6 von 32) negatives Excess-Momentum haben. Der absolute Filter ist damit fast wirkungslos, und das niedrige β stammt aus der Rotation in Bonds, Gold usw. Dazu passt die Sektor-Variante mit 6,4 % Cash und β = 0,60. Bitte den Anteil SHY/TLT/GLD separat ausweisen, denn `avg_cash_frac` unterschätzt die Defensivquote.
2. **Umsatz 10,3×:** Das sind ~86 % pro Rebalance. Zweiseitig gezählt (~43 % Tausch) ist das plausibel, einseitig wäre es für ein 180-Tage-Signal verdächtig hoch. Definition dokumentieren.
3. **Kosten:** Der Stress kostet 0,76 pp p.a., also ~7,4 bp zusätzlich je Umsatzeinheit. Der Break-even gegen SPY liegt bei nur ~10,5 bp.
4. **Permutations-Null:** Falls Ränge monatlich unabhängig gezogen werden, hat die Null deutlich mehr Umsatz und Kosten als die Strategie. Das drückt ihren Mittelwert (−0,46 % vs. SPY) und macht p eher zu **klein**. Das FAIL gilt dann erst recht.
5. **Best-ETF-Test:** Ohne XLK **steigt** α (0,81 → 0,90 %). XLK war also nicht der kritische Alpha-Träger. Prüfen, ob nach Strategiebeitrag oder nach Einzelrendite gewählt wurde und was die Präregistrierung verlangt.
6. **Survivorship:** Die Liste überlebender ETFs schönt die Ergebnisse eher, rettet hier also nichts.
7. **Provenienz:** Der Paritätscheck `< 1e-12` und der Permutations-Seed fehlen in der JSON, der SHA ist gekürzt. Laut Git-Status zu Sitzungsbeginn waren Skript und Ergebnis noch nicht committet.

## Auflagen
1. Skript, JSON und Audit unverändert als **Negativbefund** committen, Paritätsnachweis, Seed und vollen Hash als Addendum.
2. Punkte 2, 4 und 5 am Code klären und dokumentieren. Kein neuer Lauf mit Selektionsrecht, das Urteil ändert sich dadurch nicht.
3. Keine Rettungsvarianten (anderer Lookback, anderes Universum, Vol-Targeting) auf 2007–2026. Diese Daten sind für diese Hypothese verbraucht.
4. Wer weniger Drawdown will, senkt die SPY-Quote. Das ist eine Allokationsentscheidung, keine Strategie.

**Schlusssatz fürs Protokoll:** *„Exp. 3 zeigt kein nachweisbares Selektions-Alpha. Die Drawdown-Reduktion ist durch niedrigeres Marktexposure erklärbar und nach Überschlagsrechnung mit SPY/T-Bills günstiger replizierbar. Hypothese verworfen, keine Allokation.“*
