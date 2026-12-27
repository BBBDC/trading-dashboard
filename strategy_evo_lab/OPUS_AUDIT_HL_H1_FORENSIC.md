# FINAL CRO RULING: H1 (Mom − Funding), 2026-12-27

*Grundlage ist der JSON-Auszug aus deiner Nachricht. Code und Rohdaten habe ich dafür nicht selbst geprüft.*

## 1. Befund

**Bestätigt:** H1 ist auf Binance statistisch signifikant und kein Funding-Datenbug. Die Reproduktion ist exakt, `p_H1 = 0,0012` nach Reparatur (Holm m=3: 0,0036), `SR_2x = 0,86`. Der Stage-1-PASS bleibt stehen.

**Grenzen des PASS:**
- Der Test belegt die Ranking-Information im Backtest, nicht die Handelbarkeit. MaxDD ist 61 %, 2022 und 2023 sind negativ, und rund 77 % des Nettogewinns stammen aus 2025–26.
- Preis-Momentum allein ist nicht signifikant (`p_net = 0,079`).
- Funding ist hier Risikoprämie, kein Gratis-Carry. An den 20 stärksten Funding-Tagen stehen +33,6 Pp Funding gegen −27,2 Pp Preisverlust.

**Hyperliquid: Regel verfehlt (21,5 % < 50 %).**
- 2025–26 kamen nur **3,35 %** des Nettogewinns von HL-Coins: 11,4 Pp, davon 27,1 Pp Funding. Ohne Funding war der HL-Teil also negativ.
- Keiner der Top-10-Funding-Coins 2025–26 wurde auf HL gefunden.
- Korrekte Formulierung: **Übertragbarkeit nicht belegt, Vorab-Regel verfehlt.** Ein eigenes Ranking im HL-Universum wurde nie getestet.

## 2. Konsequenzen

**H1-Akte: geschlossen. Keine Shadow-Arena, auch nicht diagnostisch.**
- Bei SR ≈ 1 braucht t ≈ 2 rund 4 Jahre. Einige Monate Shadow entscheiden nichts und laden zu Rettungsvarianten ein.
- Eine HL-Version wäre eine **neue, vorab registrierte Hypothese** mit HL-Preisen und HL-Funding. 2023–2026 ist dafür verbraucht, es zählen nur Forward-Daten.

**Fokus: HL-Adapter, freigegeben für Testnet und Dry-Run.** Er liefert Infrastruktur, keinen Edge-Nachweis für `F01_1D`.
1. **Dry-Run** mit Mainnet-Marktdaten (nur lesend) für Signale, Funding und Slippage. **Testnet** nur für die Ordermechanik, denn Preise und Liquidität sind dort nicht repräsentativ.
2. **Endpunkte fest whitelisten:** `api.hyperliquid.xyz` (nur lesend) und `api.hyperliquid-testnet.xyz` (Orders). Das Testnet hat eine eigene Domain.
3. **Kein Mainnet-Key im System.** Auf dem Testnet nur ein separates Agent-Wallet.
4. **Pflicht:** idempotente Order-IDs, Positionsabgleich, Reduce-only-Exits, Kill-Switch, korrekte Größen- und Preisrundung, stündliches Funding.
5. **`F01_1D`:** Signalparität Binance gegen HL täglich loggen.
6. **`WMA233_8h`:** nur Beobachtung, keine Orders, keine Beförderung.

**Gate:** 30 Tage ohne ungeklärte Positionsabweichung, jede Signalabweichung erklärt, Slippage gegen das Modell ausgewertet. Mainnet-Kapital braucht danach ein eigenes Ruling.

## 3. Vorbehalte und Korrekturen

- **Delistings:** Es sind **6** echte plus AIA, nicht 7. AIA ist im JSON als `FALSE_DELISTING_DATA_GAP` markiert, wird aber als Delisting behandelt. Das schönt den Short um etwa 2,3 Pp und ist nicht entscheidend.
- **BNX:** Eine 21-Tage-Lücke (Februar 2023) wurde überbrückt. Meines Wissens fiel sie mit einer Token-Umstellung zusammen. Preisskala prüfen und dokumentieren, ohne neuen p-Wert-Lauf.
- **Gewichtsdrift ohne Cap:** AKE 50,4 %, ALPACA 34,7 %, LIGHT −29,3 %. Real wäre das ein Verstoß gegen jedes Positionslimit.
- **LIGHT-Short, 2025-12-31:** −20,7 Pp an einem Tag, also rund +240 % Kursanstieg. Der Backtest hält durch und verbucht am Folgetag +15,5 Pp. Real droht vorher die Liquidation.
- **ALPACA:** 27,1 Pp aus 2 Haltetagen direkt vor dem Delisting. Ein Exit mit −200 bp ist dort nicht glaubwürdig.
- **Slippage `0,01×ATR`:** Für Squeezes zu optimistisch, weil Markttiefe und Ordergröße fehlen. Die Durchschnittskosten kippen H1 aber nicht (`SR_2x` besteht). Kritisch sind die Exits in wenigen Coins.
- **LAB:** 5,0 Pp Handelskosten in 98 Tagen, sonst meist 0,4–1,1 Pp. Ursache klären.
- **HL-Delisting-Caveat:** Kippt das Urteil nicht. Für 50 % fehlen 53,7 Pp Funding. Dafür müssten LAB, PIPPIN, RIVER, MYX **und** ENSO durchgehend auf HL handelbar gewesen sein. Prüft trotzdem das Feld `isDelisted`: Meines Wissens führt die API delistete Perps mit, dann wäre der Caveat falsch formuliert.
- **Funding-Parität:** Die Spanne ist 0,40–**1,07** (BERA), nicht 1,06. Das sind 10 Extremtage, kein allgemeiner Paritätsnachweis.
- **`top20_weeks`:** Fehlt nicht, steht als `top20_coin_weeks_pos_funding` im JSON. Es fehlt nur das negative Gegenstück.

## Urteil

**H1: statistischer PASS auf Binance, Deployment ABGELEHNT, Akte GESCHLOSSEN.**
**HL-Adapter (Testnet/Dry-Run) für `F01_1D`: FREIGEGEBEN. Mainnet-Kapital: GESPERRT.**
