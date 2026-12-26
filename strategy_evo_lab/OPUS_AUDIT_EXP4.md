# CRO-Urteil Experiment 4: BTC Funding-Carry

**Statistik: PASS. Kapitalfreigabe: ABGELEHNT, 0 € live.**

Grundlage ist nur das JSON. Skript und `PRE_REGISTRATION_EXP1_TO_4.md` konnte ich in dieser Sitzung nicht öffnen.

## 1. Der Holm-PASS gilt, beantwortet aber die falsche Frage
`p_4 = 0,00028 < 0,0125` wird nicht nachträglich umgedeutet. Verworfen ist aber nur „mittlerer Excess 2019-2026 ≤ 0“. Ein heute existierender Edge ist damit nicht belegt.

- **Konzentration:** 2020/21 liefern rund **113 %** des kumulierten Excess. Ohne diese Jahre bleiben ca. **-0,5 % p.a.**, für 2022-2026 ca. **-0,7 % p.a.**
- **SR 3,43 ist Scheinpräzision:** Bei 7,3 Jahren entspräche das einem iid-t von ca. 9,3, Newey-West liefert 3,45. Autokorrelationsbereinigt liegt die SR bei ca. **1,3**.
- **Auch t = 3,45 ist zu optimistisch:** 21 Tage Lag erfassen keine mehrjährigen Regime. Auf Basis der 7 Jahreswerte 2020-2026 ergibt sich t ≈ 1,15, **p ≈ 0,15** (post hoc, kleines n, nur Diagnose).

## 2. Regime-Zerfall: Befund ja, Ursache unbewiesen
- 2022 war praktisch null (-0,07 %), und T-Bills zahlten dort 1,98 %, nicht 3,8-5,0 %. Klar negativ sind 2023, 2025 und 2026.
- Die Verdrängung durch Ethena und ETF/CME-Desks ist plausibel, hier aber nicht getestet. 2024 brachte trotz beider ca. 12,4 % Funding auf das Notional.
- 2026 brachte das Notional ca. **3,5 %**, der 50/50-Break-even lag bei ca. **7,8 %**. Das ist kein knappes Verfehlen.

## 3. Gegenparteirisiko: der eigentliche K.-o.-Punkt
- Die Stichprobe enthält keinen Börsenausfall. Null Ereignisse in 7,3 Jahren schließen auf 95 %-Niveau nur Ausfallraten über ca. **41 % p.a.** aus. Die Daten sagen zum Haupttail also fast nichts.
- Binance ist zudem eine ex post überlebende Börse. Wer FTX gewählt hätte, hätte ein anderes JSON.
- Der Haircut ist als glatter Abzug modelliert, real ist es ein Sprung bis -100 % des dort liegenden Kapitals. Mittelwert und p-Wert sinken, Vol und Drawdown bleiben geschönt (1,4 % MaxDD bei 2 % Haircut).
- Seit 2022 ist die Prämie schon **vor** jedem Haircut negativ.

## 4. Margin-Modellierung: Kritik berechtigt, rettet das Ergebnis nicht
Überschlag aus den Jahreswerten, Excess p.a. vor Gegenpartei-Haircut:

| Variante | 2022-2026 | 2025-2026 |
|---|---|---|
| 50/50, unverzinst (getestet) | -0,7 % | -1,9 % |
| 50/50, Margin zum vollen T-Bill-Satz | +1,3 % | +0,1 % |
| 1× Coin-M, gleiches Funding unterstellt | +2,6 % | +0,3 % |

- **Verzinstes Collateral:** Behebt einen echten Strukturnachteil, bringt aber Emittenten-, Depeg- und Collateral-Haircut-Risiko. Am 10.10.2025 brach USDe auf Binance massiv ein, also genau dann, wenn Margin gebraucht wird.
- **1× Coin-M:** Verdoppelt das Funding pro Kapital und beseitigt die Liquidation nach oben weitgehend. Dafür liegen 100 % als BTC-Collateral an der Börse; Spot in Eigenverwahrung entfällt. ADL kann den Short schließen und nacktes BTC-Long hinterlassen. Coin-M-Funding ist eine eigene Zeitreihe und muss separat geprüft werden.
- **Einstieg nur bei Funding > T-Bill + Puffer:** Ökonomisch die richtige Logik, aber bei 0,5× Notional muss **0,5 × Funding** die Hürde schlagen. Mit 2 % Ausfallprämie sind das heute ca. **11,8 % p.a.**, mehr als Binances Basissatz von 0,01 %/8h (ca. 10,95 %). Bei 1× Coin-M wären es ca. 5,9 %.
- **Tail:** Der Filter senkt die Expositionszeit nur, wenn das Kapital außerhalb der Phasen wirklich abgezogen wird. Investiert wäre man gerade in überhebelten Märkten.
- **Warnsignal:** Der getestete 7d-Filter ist schlechter als Always-On (2,48 % vs. 2,85 %), die Kosten steigen von 0,15 % auf 0,83 % p.a.

## 5. Vor dem Archivieren prüfen
1. **`IRX` ist ein Bankdiskontsatz.** 5,04 % für 2023 sieht unkonvertiert aus. Dann ist die Hürde um ca. 0,1-0,2 pp zu niedrig, die Strategie also noch etwas schlechter.
2. **Label:** `primary_always_on_1x` widerspricht 0,5× Notional. Bitte klarstellen.
3. **Margin-Rebalancing:** Unterstellen die 72 Umschichtungen jederzeit sofortige Transfers? In Stressphasen ist das nicht garantiert. `min_intraday_liq_headroom` von 27 % ist kein üppiges Polster.

## 6. Entscheidung
1. **Protokollieren als:** „H0 verworfen; historische Prämie belegt, aktueller Edge nicht belegt, nicht deploybar.“
2. **Kein Live-Kapital, auch kein Pilot.** T-Bills zahlten 2026 mehr, ohne Börsenrisiko.
3. **Keine Rettungsvarianten auf diesen Daten.** Coin-M, verzinste Margin und T-Bill-Schwelle sind jetzt Post-hoc-Hypothesen. Ein Backtest darauf ist explorativ und erbt den PASS nicht.
4. **Zulässig ist ein passiver Funding-Monitor.** Wer weitermachen will, registriert **eine** Variante neu, mit fixer Schwelle inkl. Ausfallprämie, hartem Kapitallimit pro Börse und reiner Forward-Auswertung.

**Fazit:** Experiment 4 misst sauber eine Prämie, die 2020/21 verdient wurde. Heute würden wir unbesichertes Börsenrisiko tragen und dafür weniger als den risikofreien Zins bekommen.
