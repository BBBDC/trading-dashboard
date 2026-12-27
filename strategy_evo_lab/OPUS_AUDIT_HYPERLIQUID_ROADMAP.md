# CRO-Entscheid: Hyperliquid Lab v1

**GO für genau eine vorab registrierte Runde mit m = 3 (H-D, H-C2, H-C1).** H-B läuft vorab als Realitäts-Check ohne Alpha-Anspruch, H-A und H-E werden geschlossen. Der Hyperliquid-Dry-Run mit F01 kann parallel beginnen.

Ich konnte hier keine Dateien öffnen und stütze mich auf eure Zahlen.

### Vorab: drei Befunde
1. **WMA233 8h ist kein sauberer Überlebender.** Die Studie meldet 0 Gate-Passer in IS+Val, der Beleg stammt also aus dem Holdout. Damit wurde der Holdout zur Selektion benutzt. Zudem sind 247 Trades auf 5 korrelierten Majors nicht unabhängig: Bei r ≈ 0,7 und voller Überlappung schrumpft t = 3,22 auf etwa 1,65. **Status: Beobachtung, nicht Kandidat.**
2. **F01 ist der beste Kandidat, aber nicht bewiesen.** SR_α 0,547 entspricht bei ca. 8,5 Jahren t ≈ 1,6. Die Altcoin-Kontrolle hilft, teilt aber dasselbe Marktregime.
3. **Domain prüfen.** Die mir bekannte offizielle Domain ist `hyperliquid.xyz` (App: `app.hyperliquid.xyz`). `hyperliquid.app` kann ich nicht bestätigen. **Dort keine Wallet verbinden, bis das geklärt ist.**

## 1. „Suchen, bis etwas herauskommt“
Kaputt ist das Ergebnis nicht garantiert, aber **wertlos als Beleg**: Bei unbegrenzter Suche findet man auch ohne jeden Edge sicher einen „Gewinner“.

| Unabhängige Versuche ohne Edge | Erwarteter bester Sharpe (SE 0,35) |
|---|---|
| 20 | ca. 0,65 |
| 100 | ca. 0,88 |
| 1.000 | ca. 1,13 |

**Budget:**
- m = 3, Holm mit 5 % FWER, je eine Parametrisierung und ein Lauf.
- Regeln, Kosten, Nullmodell und Code-Hash werden vor dem ersten Renditeblick committet.
- Fehlschläge werden nicht nachgebessert. Bugfixes nur dokumentiert und ergebnisunabhängig.
- **Stopp:** Bei 0 von 3 endet die Suche. Eine v2 gibt es erst nach 12 Monaten neuer Daten oder mit einer neuen Datenklasse, dann mit 2,5 % FWER.

## 2. BTC/ETH oder breites Universum
- **Korrektur:** SE(SR) hängt an der Zeit, nicht an N. Breite erhöht nur den *erreichbaren* Sharpe.
- **Direktional hilft Breite kaum:** BTC+ETH ergeben N_eff ≈ 1,08, 5 Majors (r ≈ 0,7) ≈ 1,3 und 30 Perps (r ≈ 0,6) ≈ 1,6.
- **Marktneutral hilft Breite wirklich**, weil der gemeinsame Krypto-Faktor weitgehend entfällt.

**Lösung:** Trend- und Flush-Signale werden auf dem breiten Universum validiert und auf BTC/ETH gehandelt. Gegenüber 5 Majors kostet das grob 10 % Sharpe. BTC/ETH wird immer separat berichtet, aber nie separat optimiert. H-D funktioniert nur mit 20–30 Perps.

## 3. Ampel

| Richtung | Urteil | Grund |
|---|---|---|
| **H-A** Indikatoren | **HARD NO-GO** | RSI-Divergenzen sind nicht widerlegt, aber auf diesen Daten nicht mehr sauber belegbar. |
| **H-B** Realitäts-Check | **GO als Stufe 0** | Gleiche Preise, also kein neuer Beleg. Darf verwerfen, nicht bestätigen. |
| **H-C1** Trend-Filter | **CONDITIONAL GO** | Nur als Risiko-Overlay. Teststärke schwach. |
| **H-C2** Liquidation-Flush | **GO** | Neue Information mit klarem Mechanismus (Zwangsverkäufe). |
| **H-D** Cross-Sectional | **GO, Priorität 1** | Einzige Richtung mit echter Breite. |
| **H-E** Funding-Dislocation | **HARD NO-GO** | Latenzwettbewerb gegen Profis. Nur für Kostenmessung nutzen. |

## 4. Plan für den Executor

**Stufe 0: Daten und H-B**
- HL-Candles vor Mai 2023 auf echtes Volumen prüfen, da das Funding erst am 12.05.2023 beginnt.
- Das Candle-Limit der HL-API prüfen (meines Wissens die letzten 5.000 je Intervall). 1d und 8h passen, 1h reicht dann nur ca. 208 Tage zurück.
- F01 und WMA233 unverändert mit HL-Funding, 4,5 bp Taker und Slippage rechnen. Das HL-Basis-Funding von 0,01 %/8h kostet Longs rund **11 % p. a.** auf das Nominal. Klärt, ob F01 das bereits enthält.
- Bei Korrelation über 0,7 gelten beide als **eine** Position mit einem Risikobudget. Selbst bei ρ = 0,8 und gleichem Sharpe bringt die Kombination nur ca. 5 %.

**Stufe 1: die drei Tests**

| | Feste Regel | Primär-Endpunkt | Nullmodell |
|---|---|---|---|
| **H1 (H-D)** | Top 30 Perps point-in-time inkl. delisteter; Score = z(30d-Momentum) − z(7d-Funding); wöchentlich; oberes gegen unteres Quintil; beta-neutral | Netto-Sharpe > 0 | Score-Pfade blockweise zwischen Coins permutiert |
| **H2 (H-C2)** | Long nach 24h-Rendite < −2σ **und** OI-Änderung im untersten 5-%-Perzentil (180d); Haltedauer 72h | Netto-Mehrertrag gegenüber gleich großen Kursstürzen **ohne** OI-Abbau; absolut ebenfalls > 0 | Gematchte Stürze, nach Kalendertag geclustert |
| **H3 (H-C1)** | F01 eingefroren; halbe Größe, wenn Funding **und** OI in Positionsrichtung über dem 90. Perzentil (365d) liegen | ΔSharpe gegenüber F01 | Zeitverschobenes Overlay mit gleicher mittlerer Exposure |

**Pflichtregeln:**
- OI in **Kontrakten** messen, nicht in USD, sonst misst man den Kurssturz doppelt.
- Metrics mindestens ein Intervall verzögern und Datenlücken dokumentieren.
- Bei H2 zuerst die Ereignis-Cluster zählen. Unter 40 gilt der Test als nicht bestanden, bleibt aber in m.
- Retail/Top-Trader-Ratio und Taker-Flow sind nur sekundär.
- **10.000 statt 1.000 Ziehungen**, weil 1.000 an der 1,67-%-Schwelle zu grob sind. Colab liefert Rechenleistung, keine zusätzliche Evidenz.
- Stresstest mit doppelten Kosten.

**Teststärke:** Für 80 % Power an der strengsten Holm-Schwelle braucht H1 einen wahren Sharpe von ca. 1,2 und H3 ein ΔSharpe von ca. 0,6 (bei ρ = 0,9). 0 oder 1 Treffer ist daher das wahrscheinlichste Ergebnis.

**Umgang mit gesehenen Preisen:** Neue Features machen alte Preise nicht frisch. Ein Bestehen ergibt höchstens den Status **„Shadow-Kandidat“**.

**Nicht mehr anfassen:** Indikator-Kombis, 1h/4h-OHLCV, F03/F05/F06/F07/F11, Einzelwert-Tuning, Always-On-Carry und Parameteränderungen an F01 oder WMA233.

## 5. Gates vor echtem Geld
1. **Statistik:** Einzige Kandidaten sind F01 nach bestandener Stufe 0 oder ein Holm-Passer. Danach folgen mindestens 6 Monate Forward **und** 30 geschlossene Trades. Abbruch unter dem 5-%-Quantil der Bootstrap-Erwartung. Bei 6 Monaten ist SE(SR) ≈ 1,4, der Forward kann also widerlegen, aber nicht beweisen.
2. **Technik:** Erst Testnet für die Orderlogik, dann Mainnet-Dry-Run für Preise und Slippage. Testnet-Fills sagen nichts über echte Liquidität.
3. **Schlüssel:** Eigenes Subkonto mit begrenztem Kapital und eigener Agent-Wallet je Prozess. Auch ohne Withdraw-Recht kann ein gestohlener Key das Konto leerhandeln.
4. **Reconciliation:** Position, Fills, Funding und Gebühren laufend gegen Shadow und Börse abgleichen. Bei unerklärter Abweichung keine neuen Orders. Orders idempotent, Neustart mitten in der Order getestet.
5. **Harte Limits:** Isolated Margin, maximal 1x Brutto-Exposure, reduce-only Stops auf der Börse, Tagesverlust-Stopp 2 %, Kill-Switch bei 10 % Drawdown mit manueller Freigabe. Ein Dead-Man-Switch darf die Schutz-Stops nicht mitlöschen. Start nur mit Kapital, dessen Totalverlust tragbar ist, Skalierung frühestens nach 12 Monaten.

## Klartext für den Nutzer
- **Gelernt:** Klassische Indikatoren inklusive RSI-Divergenzen zeigen in euren Tests keinen belastbaren Edge. Übrig bleibt langsamer Trend auf Tagesbasis, plausibel, aber unbewiesen.
- **Noch offen:** Positionierungsdaten und marktneutrales Long/Short. Genau das testet v1.
- **Nicht versprechbar:** dass eine Strategie herauskommt. Scheitert v1, bleibt F01 im Shadow, und es wird nicht weitergesucht.

**Nächster Schritt:** Stufe 0 ausführen und parallel die Präregistrierung für H1–H3 schreiben. Legt sie mir **vor** dem ersten Renditeblick zum Audit vor.
