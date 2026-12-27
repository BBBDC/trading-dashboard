# CRO-Audit: Hyperliquid Lab v1

**Urteil:** Der Holm-PASS von H1 gilt statistisch, aber nur **vorläufig**. Belegt ist ein Querschnitts-Signal aus Preis und Funding auf Binance, kein Preis-Alpha und keine Hyperliquid-Strategie. H2 und H3 sind geschlossen, live bleibt es bei 0 €.

**Prüfumfang:** Grundlage sind nur Bericht und JSONs. Engine-Code und Rohdaten habe ich nicht gesehen, einen Bug kann ich also nicht ausschließen.

## 1. H1: Ist die Funding-Einnahme echt?

**Vorzeichen: plausibel.** `−z(Fund7)` kauft niedriges und shortet hohes Funding. Da Funding persistent ist, muss eine Einnahme herauskommen.

**Höhe: verdächtig.** 36,45 % p.a. sind rund 10 bp pro Tag auf das gesamte Brutto-Notional, also etwa das 3,3-Fache des Binance-Basissatzes (1 bp/8h). Das geht praktisch nur über Extremwerte.

**`p_gross` belegt weniger, als der Bericht nahelegt:**
- `sr_gross_of_trade_costs` ist nur vor Handelskosten gerechnet, **Funding ist enthalten**.
- `null_sr_gross_mean ≈ 0` heißt: Die Null ist unverzerrt, das Ranking trägt Information.
- **Gegen Datenfehler schützt der p-Wert nicht.** H1 sortiert nach Funding und lädt Ausreißer systematisch auf, die Null nicht.

**Zerlegung (Näherung bei konstanter Vola, Handelskosten ca. 11 % p.a.):**

| Szenario | Netto p.a. | SR |
|---|---:|---:|
| Wie berichtet | 62,5 % | 0,99 |
| Halbe Funding-Einnahme | 44,3 % | 0,70 |
| Ohne Funding | 26,1 % | 0,41 |
| Ohne Funding, 2× Kosten | ca. 15 % | ca. 0,24 |

Der reine Preisanteil hat vor Kosten SR ≈ 0,59 und liegt damit **unter** dem Null-p95 von 0,67. Grob geschätzt ist p ≈ 0,07: **Ohne Funding wäre H1 vermutlich durchgefallen.**

**Zeitliche Konzentration:**
- **2025 und 2026 liefern rund 77 % des Gesamtgewinns.** Das 70-%-Gate prüft nur Einzeljahre und sieht das nicht.
- Von 2020 bis 2024 bleiben etwa 21 % p.a. bei vermutlich ähnlicher Vola.
- 2022 und 2023 verlieren zusammen 68 Prozentpunkte.

**Replizierbarkeit auf Hyperliquid: unbewiesen.** Extremes Funding ist börsenspezifisch, und Hyperliquid listet deutlich weniger Coins. Ob ALPACA, HIFI, BNX und AIA dort zum fraglichen Zeitpunkt handelbar waren, muss geprüft werden.

## 2. SOL, XRP, NEAR, MANA: nicht automatisch konservativ

- **Die Strafe ist fast irrelevant:** 200 bp auf eine von vielen Positionen, viermal in sechs Jahren.
- **Das Problem ist der Zwangsausstieg zum letzten Kurs.** Lief der Markt in der Lücke gegen die Position, wurde ein Verlust gelöscht. Die Richtung des Fehlers ist offen.
- **„1-Tages-Lücke“ ist nicht belegt.** SOL und XRP haben laut Coverage-JSON je **5 aktive Tage weniger** als BTC (1.846 statt 1.851).
- **Börsenweite Wartung passt schlecht:** Sie hätte alle gehaltenen Coins getroffen. Eher sind es symbolspezifische Datenlücken, die auch Mom30 und das Top-30-Ranking verfälschen können.

## 3. H2 und H3: geschlossen

- **H2 FAIL bestätigt.** Der Test ist aber schwach: Das Null-p95 liegt bei β = +0,14, erst rund 14 Prozentpunkte Vorteil wären aufgefallen. Richtig ist „nicht nachgewiesen“, nicht „klar verworfen“.
- **H3 FAIL bestätigt.** Fünf Trades, null Shorts, null BTC/ETH-Fälle: praktisch nicht testbar. `p_raw = 0,0082` ist nicht zitierfähig.
- Kein Rettungsversuch mit gelockerten Schwellen auf denselben Daten.

## 4. Auflagen vor dem Shadow-Start

1. **Funding-Nachweis:** Die 20 größten Funding-Beiträge gegen die Rohdaten nachrechnen. Zu prüfen sind Vorzeichen, Duplikate, wechselnde Intervalle (1h/4h/8h) und ob ein Einstieg um 00:00 UTC fälschlich das 00:00-Funding kassiert.
2. **Konzentration:** Funding und Preis-PnL getrennt nach Jahr, Bein und Coin ausweisen, dazu Top-10-Anteil und Preis-only-p-Wert. Reine Diagnose, kein neuer Test.
3. **Lücken:** Alle 13 Events mit Datum, Dauer, Gewicht und Kurs danach listen. Falsche Delistings reparieren, **einmal** mit gleichem Seed neu rechnen und beide Ergebnisse veröffentlichen.
4. **Hyperliquid-Abdeckung:** Welcher Anteil von Gewicht und Funding-Einnahme entfiel auf Coins, die dort damals handelbar waren?

**Vorab fixierte Folgen:** Liegt H1 nach einer Korrektur über `p = 0,0167`, ist der PASS weg. Liegt die Funding-Abdeckung aus Punkt 4 unter 50 %, bleibt H1 ein Binance-Befund, und die Arena läuft nur als Diagnose.

## 5. Shadow-Arena: ja, nach Erfüllung der Auflagen

- **Zwei Bücher, gleiche Regel:** (A) Binance-Replik, (B) Hyperliquid-nativ mit eigenem Universum, Funding und Orderbuch-Slippage. Die Differenz ist die eigentliche Messgröße.
- **Nur konstante Skalierung:** Faktor 0,24 ergibt etwa 15 % Vola, 15 % p.a. und historisch rund 20 % Drawdown. Dynamisches Vol-Targeting wäre eine neue Strategie.
- **Getrennt vom eingefrorenen Tracker v2.0,** mit eigenem Freeze-Hash.
- **Abbruch,** wenn Buch B nach 6 Monaten weniger als 50 % der Funding-Einnahme von A erzielt oder der skalierte Drawdown 25 % übersteigt. **Alarm,** wenn drei Coins über 50 % des PnL liefern.
- **Erwartung:** Selbst bei wahrem SR 1 braucht ein Signifikanznachweis etwa 3 bis 4 Jahre. 6 bis 12 Monate prüfen Umsetzbarkeit, nicht Alpha.

## 6. Fahrplan für den Nutzer

| Baustein | Rolle | Realität |
|---|---|---|
| `WMA233_8h` | Passt am besten zum BTC/ETH-Wunsch | SR 1,02, aber nur 89 Trades auf bereits gesehenen Daten |
| `F01_1D` | Diversifizierter Trend auf 5 Majors | BTC/ETH allein nur +2,8 % p.a. |
| `H1` | Altcoin-Forschung | Für BTC/ETH ungeeignet (−0,06 % p.a.) |

1. **Jetzt:** Auflagen 1 bis 4 abarbeiten, Tracker v2.0 unverändert weiterlaufen lassen.
2. **Danach:** H1-Arena starten, monatlich berichten, keine Parameter anfassen.
3. **Nach 6 Monaten:** Funding-Vergleich A gegen B, dann Abbruch oder Fortsetzung.
4. **Echtgeld für H1:** frühestens nach 12 Monaten und nur mit neuem Audit.

## CRO SIGN-OFF

- 🟢 **Stage 0, H2, H3:** freigegeben und geschlossen.
- 🟡 **H1:** „Holm-PASS, Datenintegrität offen“. Shadow-Start **gesperrt** bis zur Erfüllung der Auflagen.
- 🔴 **Live-Kapital aus diesem Lab:** 0 €.
- 🟢 **Commit:** erlaubt, nur Dateien aus `strategy_evo_lab/`, nach diesen Textkorrekturen:
  1. Die Jahreswerte sind **annualisiert**: 2020 brachte real etwa +10 % in 123 Tagen, nicht +29,5 %.
  2. „Gross“ als „vor Handelskosten, **inklusive Funding**“ kennzeichnen.
  3. Den 77-%-Anteil von 2025/26 und den Preis-only-SR von ca. 0,41 aufnehmen.
  4. „Konservativ bestraft“ und „1-Tages-Lücke“ streichen.
  5. Bei H2 „klar verworfen“ durch „nicht nachgewiesen“ ersetzen.
