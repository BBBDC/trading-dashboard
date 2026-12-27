# Pre-Registration: Hyperliquid Lab v1 (`m = 3`, Holm-Bonferroni FWER = 5 %)

**Stand:** 2026-12-27 (Rev. 2 — alle Pflicht-Präzisierungen P0–P3 aus [OPUS_AUDIT_HL_STAGE0_AND_PREREG.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_HL_STAGE0_AND_PREREG.md) wörtlich übernommen)  
**Basis-Commit (eingefrorener Shadow-Paper Tracker v2.0):** `776ffb750a54` (`freeze_hash = d780c0b78c9c0fda`)  
**Roadmap-Audit:** [OPUS_AUDIT_HYPERLIQUID_ROADMAP.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_HYPERLIQUID_ROADMAP.md)  
**Festgeschriebene Ausschlussliste:** [hl_stage1_exclusions.json](file:///home/admin/trading/strategy_evo_lab/hl_stage1_exclusions.json) (`673` reine Krypto-USDT-M-Perps inkl. ~168 delisteter/SETTLING Verträge; `255` TradFi/Aktien/Rohstoffe/Indizes/Stablecoins/FX/Non-ASCII ausgeschlossen)  
**Domain-Sicherheitshinweis:** Offizielle Hyperliquid-Domain/API ist `hyperliquid.xyz` / `app.hyperliquid.xyz` / `api.hyperliquid.xyz`. `hyperliquid.app` ist **nicht verifiziert** — dort keinerlei Wallet verbinden!

> **Firewall & Unveränderlichkeits-Regeln:**
> 1. Keines der 9 eingefrorenen `CORE_SOURCE_FILES` des laufenden Shadow-Paper Trackers v2.0 wird verändert.
> 2. Diese Pre-Registration, `hl_stage1_exclusions.json`, der Stage-0-Bericht (`H-B`), der **Stage-1-Runner** sowie die **synthetischen Unit-Tests** werden **vor dem ersten Lauf auf echten Renditen von H1, H2 oder H3** in Git committet.
> 3. **Harte Budget-Disziplin:** Genau `m = 3` Hypothesen, jeweils **eine** Parametrisierung, **ein** Lauf, **keine** Nachbesserung. Scheitern alle 3 (`0/3`), endet die aktive Suche auf diesen Daten. Eine v2 ist erst nach ≥ 12 Monaten neuer Live-Daten oder mit einer neuen Datenklasse zulässig (dann mit FWER `2,5 %`).
> 4. **Umgang mit bereits gesehener Preishistorie:** Neue Derivate-Features machen historische BTC/ETH-Preise nicht „frisch“. Ein Holm-PASS verleiht daher höchstens den Status **„Shadow-Kandidat“** (0 € Live-Kapital vor ≥ 6 Monaten Forward + ≥ 30 geschlossenen Trades).

---

## P0. Globale Testfamilie, Gates & Funding-Konvention

- **Familiengröße:** `m = 3` konfirmatorische Primär-Endpunkte (`p_H1`, `p_H2`, `p_H3`), jeweils **einseitig**.
- **Family-Wise Error Rate (FWER):** `5,0 %` nach Holm-Bonferroni (`p_(1) ≤ 0,0167`, `p_(2) ≤ 0,0250`, `p_(3) ≤ 0,0500`).
- **Deterministischer Seed:** **`20261227`**; **`10.000`** Ziehungen je Hypothese (Colab `@njit` / exakt vektorisiert).
- **Vor-Holm-Gates:** Alle Pflicht-Gates werden **vor** Holm geprüft; jedes verfehlte Gate setzt `p = 1,0` (bleibt in `m = 3`).
- **`2×`-Kosten-Gates (jeweils `2×` Fees + `2×` Slippage):**
  - `H1`: `Net_Sharpe(2×) > 0` (und nicht `> 70 %` des Gesamtertrags aus einem einzelnen Kalenderjahr).
  - `H2`: clustergleichgewichtetes Flush-Mittel `(2×) > 0` (sowie `1× > 0` und `≥ 40` Flush-Cluster).
  - `H3`: `ΔSharpe(2×) > 0` (sowie `≥ 20` gedrosselte Trades).
- **Funding-Buchung (einheitlich für H1, H2, H3):** Alle tatsächlichen Funding-Events unabhängig vom Abrechnungsintervall (`8h`/`4h`/`1h`), Zeitstempel auf **volle Minuten gerundet**. Eine Position zahlt/erhält Events im halboffenen Intervall **`(Entry, Exit]`** (Long zahlt bei `rate > 0`, Short erhält bei `rate > 0`). Fehlende erwartete Events (Lücken in einem `8h`-Raster vor 2024 bzw. wenn `0` Events in einem vollen 24h-Tag während gehaltener Position vorliegen): **`1 bp / 8h` zulasten der Position**.
- **Runner & Tests vor Renditeblick:** Runner-Code und synthetische Unit-Tests werden vor dem ersten Lauf auf echten Renditen committet; Unit-Tests laufen ausschließlich auf synthetischen Daten.

---

## P1. Hypothese H1 (`H-D`, Priorität 1): Cross-Sectional Momentum-minus-Funding Perp-Factor

- **Universum (Zero Survivorship Bias):** Vollständiges Binance-Vision-S3-Listing gemäß [hl_stage1_exclusions.json](file:///home/admin/trading/strategy_evo_lab/hl_stage1_exclusions.json) (`673` reine Krypto-USDT-M-Perps, aktiv + delistet/`SETTLING`; alle 274 `TRADIFI_PERPETUAL`s, Stablecoins, FX, Indizes, Edelmetalle & Non-ASCII ausgeschlossen).
- **Zulassung & Start:**
  - Ein Kontrakt ist am Signaltag `t` zulässig, wenn er **`≥ 61` gültige Tageskerzen** mit **vollständigem 7-Tage-Funding** aufweist (benötigt für 60-Tage-Beta, 30d-Momentum und 7d-Funding).
  - Ranking wöchentlich nach nachlaufendem 30-Tage-USDT-Quote-Volume (Top `30` zulässige Perps).
  - **Signal:** sonntags `Close[t]`. **Handel:** montags `Close[t+1]` (`buy-and-hold`-Drift zwischen den Rebalances).
  - **Startdatum:** erster Sonntag **`≥ 2020-04-01`** mit **`≥ 30`** zulässigen Perps. Ende: `2026-12-25`.
- **Historienende / Delisting:**
  - Historienende eines Kontrakts ist der **erste Tag mit Volumen `0` oder Datenlücke**; danach gilt ein etwaig später wieder erscheinendes Symbol als neuer Kontrakt (Zähler `≥ 61` startet neu).
  - Eine gehaltene Position in einem endenden Kontrakt wird zum letzten gültigen `Close` liquidiert abzüglich **`200 bp` nachteilig** (für Long **und** Short nachteilig!). Der Erlös bleibt bis zum nächsten Rebalance in **Cash** (`0 %`).
- **Signal & Gleichstände:**
  - `ret_30d[i] = C[t]/C[t-30] - 1`, `cum_fund_7d[i]` = Summe aller Funding-Events in `(t-7d, t]`.
  - Querschnitts-z-Scores über die `30` berechtigten Perps mit **`ddof = 0`**; bei `std = 0` gilt `z = 0`; Winsorisierung auf `[-3,0, +3,0]`.
  - **`Score[i] = z_cs(ret_30d[i]) − z_cs(cum_fund_7d[i])`**.
  - Gleichstände beim Sortieren werden **alphabetisch** nach Symbol aufgelöst.
- **Portfolio & Beta-Neutralisierung:**
  - Top-Quintil (`6` Perps) Long, Bottom-Quintil (`6` Perps) Short (jeweils gleichgewichtet innerhalb der Seite).
  - Kausale 60-Tage-Rolling-BTC-Betas `β_L` (Long-Seite) und `β_S` (Short-Seite).
  - **`w_L = β_S / (β_L + β_S)`**, **`w_S = 1 − w_L`**, danach auf `[0,20, 0,80]` geclipt. Falls `β_L ≤ 0` oder `β_S ≤ 0`: Fallback `w_L = w_S = 0,50`. Gesamt-Brutto `= 1,0×`.
- **Kosten & Funding:** Hyperliquid Taker **`4,5 bp`/Seite** + **`0,01 × Daily_ATR20/C`** Slippage (`2×` Stress doppelt) + exaktes Funding auf gedrifteten Positionen.
- **Nullmodell (`10.000` Ziehungen, Seed `20261227`) & Primär-Endpunkt (`p_H1`):**
  - Je **4-Wochen-Block** wird **eine** Zufallspermutation `π` über alle im Block zulässigen Coins gezogen.
  - Am Rebalance `t` erhält Coin `i` den Score von `π(i)`, falls `π(i)` an `t` zulässig ist. Übrige Scores gehen an übrige zulässige Coins nach einem **je Block einmal gezogenen Zufallsrang** (minimiert künstliche Blockgrenzen-/Umsatz-Artefakte!).
  - Betas, Gewichte, Handelskosten, Delisting-Strafen und Funding werden **je Ziehung vollständig neu berechnet**.
  - **`p_H1 = max(p_netto, p_vor_Handelskosten)`**, beide **inklusive Funding** (einseitig: `SR_obs` gegen `10.000` Null-`SR`s, `p = (1 + #{SR_null >= SR_obs}) / 10001`). Null-Turnover wird explizit berichtet.

---

## P2. Hypothese H2 (`H-C2`): Liquidation-Flush Contrarian Long (OI in Kontrakten!)

- **Universum:** Point-in-Time **Top-20** nach identischer H1-Volumenregel und -Kalender, zusätzlich **`≥ 181` gültige Metrics-Tage** erforderlich (`2021-12-01..2026-12-25`, Auswertung ab erstem Tag mit berechtigtem Universum nach 180d Warm-up).
- **OI-Definition (strikt in Kontrakten!):**
  - Ausschließlich **`sum_open_interest`** (Kontrakte), **NIEMALS** `sum_open_interest_value` (USD).
  - Der Tages-OI-Wert `t` muss aus dem Zeitfenster **`23:00–23:50 UTC`** stammen (letzter 5m-Snapshot darin), **sonst kein Event** (Lücken werden protokolliert).
  - `oi_chg_24h[t] = OI[t]/OI[t-1] - 1`; `ret_24h[t] = C[t]/C[t-1] - 1`; `σ_30d[t]` = kausale Std der 30 Vortagesrenditen `[t-30..t-1]`.
- **Crash-Basis-Pool & Sperrregel (label-unabhängig!):**
  - Crash-Event: `ret_24h[t] < -2,0 × σ_30d[t]` (und gültiger OI-Wert an `t` und `t-1` sowie `≥ 180` Vortages-`oi_chg_24h`).
  - **Jedes Crash-Event sperrt den Coin für `t+1 .. t+3`, unabhängig vom Flush-Label!**
  - **Flush-Label:** `1`, wenn `oi_chg_24h[t] ≤ trailing_180d_p05(oi_chg_24h)` (berechnet über `[t-180 .. t-1]`), sonst `0`.
- **Ausführung & Kosten:** Signal `Close[t]` → Long Entry `Open[t+1]`, Exit `Open[t+4]` (`72h`). Hyperliquid Taker `4,5 bp`/Seite + `0,01 × Daily_ATR20/C` Slippage + exaktes Funding in `(Entry, Exit]` (`1×` und `2×` Stress).
- **Cluster-Einheit & Primär-Endpunkt (`p_H2`):**
  - Alle Crash-Events (Flush & Non-Flush) werden über alle Coins nach Kalendertag geclustert (Abstand **`≤ 3` Tage** zusammengefasst = 1 Cluster `c`).
  - **Einheit ist der Cluster `c`:**
    - `D_c` = Anteil der Flush-Events im Cluster `c` (`∈ [0, 1]`).
    - `Y_c` = mittlere Nettorendite aller Crash-Events im Cluster `c`.
    - **Schichten:** Terzile des **Cluster-Medians von `z = ret_24h / σ_30d`**.
  - **Flush-Cluster-Gate (vor Renditesicht):** Ein Flush-Cluster enthält mindestens `1` Flush-Event. **`< 40` Flush-Cluster → `p_H2 = 1,0`** (bleibt in `m = 3`).
  - **Absolutes Rendite-Gate:** Clustergleichgewichtetes Mittel der Flush-Events muss bei **`1×` UND `2×` Kosten `> 0`** sein (sonst `p_H2 = 1,0`).
  - **Teststatistik:** OLS-Steigung `β_D` von `Y_c` auf `D_c` mit **Schicht-Fixed-Effects** (`Y_c = α_s(c) + β_D · D_c + ε_c`).
  - **Nullmodell (`10.000` Ziehungen, Seed `20261227`):** `D_c` wird **`10.000`-mal innerhalb jeder Schicht über die Cluster permutiert**. `p_H2 = (1 + #{β_null >= β_obs}) / 10001`.
- **Pflicht-Diagnosen (sekundär):** `z`-Balance Flush vs. Non-Flush je Schicht, Retail-/Top-Trader-Ratio & Taker-Flow am Flush-Tag, `BTC+ETH` separat.

---

## P3. Hypothese H3 (`H-C1`): Positioning-Filtered `F01_1D` Risiko-Overlay

- **Universum & Zeitraum:** Eingefrorenes `FROZEN_F01_1D` auf den 5 Majors (`BTCUSDT, ETHUSDT, BNBUSDT, XRPUSDT, SOLUSDT`), Auswertung ab **`2023-01-01`** bis **`2026-12-25`** (`~3,98` Jahre; `2021-12-01..2022-12-31` liefert volle `365 + 30` Tage Warm-up für `oi_chg_30d` und das 365-Tage-Perzentil). `BTC+ETH` zusätzlich separat berichtet.
- **OI- & Funding-Regel:**
  - OI-Regel exakt wie in P2 (`sum_open_interest` in Kontrakten aus `23:00–23:50 UTC`). Bei fehlendem OI-Wert gilt **`1,0×`** (keine Drosselung).
  - `fund_7d[t]` = Mittel der Funding-Events in `(t-7d, t]`.
  - `oi_chg_30d[t] = OI[t]/OI[t-30] - 1`.
  - Kausale Perzentile über `[t-365 .. t-1]`: `p90_f`, `p10_f`, `p90_oi`.
  - Positionsgröße am Entry (`Open[t+1]`) wird auf **`0,5×`** halbiert (sonst `1,0×`), wenn:
    - **Long:** `fund_7d[t] > p90_f` **UND** `oi_chg_30d[t] > p90_oi`
    - **Short:** `fund_7d[t] < p10_f` **UND** `oi_chg_30d[t] > p90_oi`
- **Vor-Holm-Gate:** **`< 20` gedrosselte Trades** → `p_H3 = 1,0` (bleibt in `m = 3`).
- **Kosten & Funding:** Hyperliquid Taker `4,5 bp`/Seite + `0,01 × Daily_ATR20/C` Slippage + `5 bp` Stop-Extra + exaktes Funding in `(Entry, Exit]` (`1×` und `2×` Stress).
- **Nullmodell (`10.000` Ziehungen, Seed `20261227`) & Primär-Endpunkt (`p_H3`):**
  - `ΔSharpe = Net_Sharpe_ann(F01 + Overlay) − Net_Sharpe_ann(F01_base)`.
  - **Trade-Sequenz-Circular-Shift:** Alle ausgeführten Trades werden **je Seite (Long und Short getrennt) chronologisch über alle Coins geordnet** (Gleichstand: alphabetisch nach Symbol). Der binäre Drossel-Vektor (`0,5×` vs. `1,0×`) wird **`10.000`-mal zirkulär auf der Trade-Sequenz verschoben** — mit **unabhängigen** Zufalls-Offsets für Long und Short (`δ_L ∈ [1, N_L − 1]`, `δ_S ∈ [1, N_S − 1]`). Dies erhält exakt die Zahl gedrosselter Trades je Seite und deren zeitliche Clusterung (bis auf die Nahtstelle).
  - `p_H3 = (1 + #{ΔSR_null >= ΔSR_obs}) / 10001` (und `ΔSharpe(2×) > 0` als Pflicht-Gate).
- **Hinweis:** Die frühere Behauptung „mittlere Exposure exakt erhalten“ ist gestrichen (erhalten bleibt die **exakte Zahl gedrosselter Trades je Seite**!).
