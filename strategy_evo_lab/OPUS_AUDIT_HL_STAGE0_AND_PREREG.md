# CRO-Audit Stufe 0 + Pre-Registration v1

**Urteil: `PRE-REG GO` nur mit den Pflicht-Präzisierungen P0–P3.** In der jetzigen Fassung nicht committen: Alle drei Nullmodelle sind fehlerhaft oder nicht eindeutig implementierbar. Die Hypothesen selbst können bleiben.

**Prüfumfang:** Geprüft habe ich nur den eingefügten Text und das JSON, nicht `hl_stage0_reality_check.py` oder `engine.py`.

## 1. Stufe 0: als Kosten- und Venue-Check akzeptiert, nicht als Edge-Beweis

**Die Arithmetik ist konsistent.** Zerlegung, R-Summen, Sharpes und Combo-SR gehen auf.

**Funding-Faktor 2,5×: eure Erklärung stimmt nur zur Hälfte.**
- Von +0,891 pp Mehrkosten stammen 0,851 pp (96 %) aus Longs und nur 0,040 pp aus Shorts.
- Das mittlere Long-Notional beträgt implizit 5,5 % (0,606 / 10,95). Longs zahlen damit effektiv **rund 26 % p.a.**, gegenüber 10,4 % im unbedingten Mittel der 5 Coins.

**Fehlende 1,73 %: Richtung stimmt, der Mechanismus ist genauer bestimmbar.**
- 27 Tage à 3 Abrechnungen plus 10 Tage à 24 ergeben 321. Mit den 30.909 XRP-Stunden sind das exakt 31.230.
- Das spricht für **8h-Settlement bis etwa 08.06.2023, danach stündlich**. Bitte per Histogramm der Zeitstempel-Abstände bestätigen.
- Das 5-Majors-Fenster ist nicht betroffen. Falls der Jahreswert als `mean × 8760` berechnet wurde, ist er bis zu 1,8 % zu hoch.
- 31.230 / 31.800 ergibt 98,21 %, nicht 98,27 %. Nenner oder Startzeit prüfen.

**Offene Haken:**
1. **ρ = 0,086 ist unbestätigt.** F01 hat 1.286 Tage, WMA 1.287; das kann auf verschobene Tageslabels hindeuten. Auch eine WMA-Buchung erst beim Exit würde ρ künstlich drücken. Pflicht: Lead/Lag-ρ (−3 bis +3 Tage), Wochen-ρ und Nachweis täglicher Mark-to-Market-Buchung. Bis dahin ist die Combo-SR von 1,366 nicht zitierfähig; ab ρ ≈ 0,5 verschwindet der Vorteil gegenüber F01 allein.
2. **`parity_diff = 0.0` existiert nur für F01.** Für WMA fehlt das Feld. Zudem beweist es nur konsistente Buchung, nicht korrekte Eingaben.
3. **Uncapped WMA ist tabu.** 23 zusätzliche Trades liefern rund 22R, also 41 % des Ertrags. Cap=2 bleibt.
4. **Gegenläufige Konzentration:** F01 verdient rund 71 % seiner R in BNB/XRP/SOL, WMA trägt sich dagegen stark über BTC+ETH. „Stabil“ ist das nicht.
5. **Signifikanz:** Näherungsweise t ≈ 2,2 (F01, 5 Majors), 1,3 (F01, BTC+ETH) und 1,6 (WMA cap=2), auf bereits gesehenen Daten und heutigen Überlebenden.
6. **Funding auf Entry-Notional** (laut Note) unterschätzt die Kosten laufender Gewinner-Longs.
7. **`gross_price_pnl` ist nicht brutto:** Rund 0,82 pp p.a. Slippage stecken bereits darin.

## 2. Pre-Registration: Befunde

| | Befund | Folge |
|---|---|---|
| **H1** | „Vollständige Pfade“ und „28-Tage-Blöcke“ widersprechen sich; bei wechselnder Top-30 ist die Permutation undefiniert | nicht implementierbar |
| **H1** | Blockgrenzen erhöhen den Null-Turnover; „exakte Kostenstruktur“ ist falsch | p zu klein |
| **H1** | `≥ 35` Kerzen, aber 60-Tage-Beta; im April 2020 vermutlich noch keine 30 Perps; Wochentag offen | Freiheitsgrade |
| **H2** | Terzile gelten je Event, Cluster mischen Terzile und Labels; Event-Permutation zerstört die Cluster-Korrelation | p zu klein |
| **H2** | „Keine laufende Position“ hängt vom Label ab | Permutation ungültig |
| **H3** | Die Maske wirkt nur am Entry; der Kalender-Shift erhält die Zahl gedrosselter Trades **nicht** | Null verzerrt |
| **H3** | `oi_chg_30d` braucht 30 Tage Vorlauf zusätzlich zu 365 | Start 01.12.2022 unmöglich |
| **H3** | Nur rund 1.400 verschiedene Offsets | 10.000 Ziehungen sind Scheinpräzision |

**Teststärke H3:** Bei etwa 12 gedrosselten Trades müssten diese im Mittel rund −1,1R liefern, um 1,67 % zu erreichen (grobe Schätzung, Trade-Streuung ≈ 2,5R). H3 ist fast nicht gewinnbar.

## 3. Pflicht-Präzisierungen (wörtlich übernehmen)

**P0 – Global**
- Alle Gates werden **vor** Holm geprüft; jedes verfehlte Gate setzt `p = 1,0`.
- 2×-Kosten-Gates: H1 `Net_Sharpe > 0`; H2 Flush-Mittel `> 0`; H3 `ΔSharpe > 0`.
- Seed `20261227`. Runner und Tests werden vor dem ersten Lauf auf echten Renditen committet; Tests laufen nur auf synthetischen Daten.
- Funding: alle tatsächlichen Events unabhängig vom Intervall (8h/4h/1h), Zeitstempel auf Minuten gerundet. Eine Position zahlt Events in `(Entry, Exit]`. Fehlende Events: 1 bp/8h zulasten der Position.

**P1 – H1**
- Zulassung ab `≥ 61` gültigen Tageskerzen mit vollständigem 7-Tage-Funding. Signal sonntags `Close[t]`, Handel montags `Close[t+1]`. Start: erster Sonntag ab 2020-04-01 mit `≥ 30` zulässigen Perps.
- Symbolliste aus dem vollständigen S3-Listing. Zusätzlich ausgeschlossen: Aktien-, Rohstoff- und sonstige TradFi-Perps. Die Ausschlussliste wird vor dem Lauf committet.
- Historienende ist der erste Tag mit Volumen 0 oder Datenlücke; danach gilt das Symbol als neuer Kontrakt. Die 200 bp wirken bei Long **und** Short nachteilig; der Erlös bleibt bis zum nächsten Rebalance in Cash.
- z-Scores mit `ddof=0`; bei Std = 0 gilt z = 0; Gleichstände alphabetisch. `w_L = β_S/(β_L+β_S)`, `w_S = 1−w_L`, danach Clip.
- **Null:** Je 4-Wochen-Block eine Zufallspermutation π über alle im Block zulässigen Coins. Am Rebalance t erhält Coin i den Score von π(i), falls π(i) zulässig ist. Übrige Scores gehen an übrige Coins nach einem je Block einmal gezogenen Zufallsrang. Betas, Gewichte, Kosten und Funding werden je Ziehung neu berechnet.
- **`p_H1 = max(p_netto, p_vor_Handelskosten)`**, beide inklusive Funding. Null-Turnover wird berichtet.

**P2 – H2**
- Universum: Top-20 nach H1-Volumenregel und -Kalender, mit `≥ 181` Metrics-Tagen. Der OI-Wert muss aus `23:00–23:50 UTC` stammen, sonst kein Event.
- Jedes Crash-Event sperrt den Coin für `t+1..t+3`, **unabhängig vom Flush-Label**.
- **Einheit ist der Cluster c:** `D_c` = Anteil der Flush-Events, `Y_c` = mittlere Nettorendite aller Crash-Events. Schichten = Terzile des Cluster-Medians von z.
- **Teststatistik (ersetzt die Event-Differenz):** OLS-Steigung von `Y_c` auf `D_c` mit Schicht-Fixed-Effects. `D_c` wird 10.000-mal **innerhalb der Schicht über Cluster** permutiert.
- Flush-Cluster = mindestens 1 Flush-Event; das Gate `< 40` bleibt. Das Flush-Mittel (1× und 2×) wird clustergleichgewichtet berechnet.
- Bericht: z-Balance Flush gegen Non-Flush je Schicht.

**P3 – H3**
- Auswertung ab **`2023-01-01`**. OI-Regel wie in H2; „≥ 1 Tag/Intervall“ streichen. Bei fehlendem OI gilt `1,0×`.
- **Null (ersetzt den Kalender-Shift):** Trades je Seite chronologisch über alle Coins ordnen (Gleichstand alphabetisch) und den Drossel-Vektor zirkulär auf der **Trade-Sequenz** verschieben. Offsets für Long und Short unabhängig, 10.000 Ziehungen. Das erhält die Zahl gedrosselter Trades je Seite exakt und ihre Clusterung bis auf die Nahtstelle.
- **Gate:** `< 20` gedrosselte Trades → `p_H3 = 1,0`.
- Die Behauptung „mittlere Exposure exakt erhalten“ streichen.

## 4. Freigabe

1. P0–P3 wörtlich einarbeiten, dann Pre-Registration, Stufe-0-Skript und JSON gemeinsam committen. Werden sie unverändert übernommen, ist kein weiteres Audit des Textes nötig.
2. Die ρ-Prüfung blockiert H1–H3 **nicht**, wohl aber jede Kombinations- oder Allokationsaussage zu F01 + WMA.
3. Event-Zahlen für H2 und H3 erst **nach** dem Commit zählen. Danach werden keine Schwellen mehr geändert.
