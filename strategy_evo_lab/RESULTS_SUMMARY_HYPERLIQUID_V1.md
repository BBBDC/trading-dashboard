# Ergebnisse: Hyperliquid Lab v1 (Stage 0 + Stage 1, Holm-Bonferroni `m = 3`, FWER = 5 %)

**Stand:** 2026-12-27  
**Pre-Registration Commit:** `646ea3e9a` ([PRE_REGISTRATION_HYPERLIQUID_V1.md](file:///home/admin/trading/strategy_evo_lab/PRE_REGISTRATION_HYPERLIQUID_V1.md), Rev. 2 inkl. aller Opus-Pflichtpunkte P0–P3)  
**Transport-Update-Commit:** `a87ac8623` (`hl_colab_runner.py` S3-XML-Listing + `aiohttp`, 0 Änderungen an `hl_stage1_engine.py`, Seeds oder Logik)  
**Eingefrorener Shadow-Paper Tracker v2.0:** Commit `776ffb750a54`, `freeze_hash = d780c0b78c9c0fda` (**unberührt**)  
**Sicherheitshinweis:** Offizielle Hyperliquid-Domain ist `hyperliquid.xyz` / `app.hyperliquid.xyz` / `api.hyperliquid.xyz`. `hyperliquid.app` ist **nicht verifiziert** — dort keinerlei Wallet verbinden!

---

## 1. Stage 0 (`H-B`): Hyperliquid Native Reality Check (`2023-06-19..2026-12-26`)

Vollständiger Bericht: [hl_stage0_reality_check.json](file:///home/admin/trading/strategy_evo_lab/results/hl_stage0_reality_check.json)  
*Hinweis gemäß Opus-Audit: Stage 0 ist ein Venue-/Kosten-Check auf bereits gesehenen Daten, kein eigenständiger Alpha-Beweis.*

- **Hyperliquid-API-Befund:** Native 1d/8h-Candles reichen bis `2023-01-01` (`< 5.000`-Bar-Limit); 1h-Candles sind auf die letzten `5.000` Bars begrenzt (~208 Tage). Das Funding stellte am **`2023-06-08 00:00Z`** von `8h` auf `1h` um (Coverage ab `2023-06-19`: **`99,99 %`** bei BTC).
- **Reales HL-Funding (p.a.):** BTC **`13,85 %`** (`13,98 %` im reinen 1h-Regime), ETH **`13,82 %`**, SOL **`11,83 %`**, XRP **`8,87 %`**, BNB **`3,75 %`** — über der pauschalen `config.py`-Annahme (`10,95 %`).
- **`F01_DONCHIAN_1D` (eingefroren, 5 Majors, Taker `4,5 bp` + Slip + exaktes HL-1h-Funding):**
  - `ann_net_ret = +10,09 %`, `SR = 1,163` (`2×: 1,033`), `MaxDD = 6,58 %`, `total_r = +71,12 R` (`parity_diff = 0,0`).
  - Long-Funding kostete **`1,457 % p.a.`** (vs. `0,606 %` flat `1bp/8h` in `config.py`), weil Long-Breakouts bevorzugt in überhitztem Funding laufen (~26 % p.a. implizit auf Long-Notional).
  - **BTC + ETH allein:** `ann_net_ret = +2,81 %`, `SR = 0,673` (`2×: 0,564`), `MaxDD = 4,59 %`, `total_r = +20,34 R` (~71 % der R auf 5 Majors stammen aus BNB/XRP/SOL!).
- **`BL_WMA233_Trend` (`8h`, eingefroren, Live-Cap `max_same_dir = 2`, Taker `4,5 bp` + exaktes HL-1h-Funding):**
  - 5 Majors (`cap=2`): `202` Trades, `PF = 1,279`, `total_r = +31,82 R`, `SR = 0,849`, `MaxDD = 11,40 %`. (Uncapped `5` ist laut Opus tabu.)
  - BTC + ETH allein: `89` Trades, `PF = 1,640`, `total_r = +27,77 R`, `SR = 1,017`, `MaxDD = 6,65 %`.
- **Korrelation `F01_1D` vs. `WMA233_8h` (Diagnose):** Täglich `ρ = 0,086` (`lag −3..+3`: max `0,086`), wöchentlich `0,105`, monatlich `−0,119` (`WMA` trade-vs-daily sum diff `3,9e-5`). Combo-SR ist wegen der unterschiedlichen Asset-Konzentration laut Opus **nicht** als Allokationsbeweis zitierfähig.

---

## 2. Stage 1 (`Hyperliquid Lab v1`): Holm-Bonferroni (`m = 3`, FWER = `5 %`, `10.000` Nullen, Seed `20261227`)

### Daten- & Zero-Survivorship-Protokoll ([hl_data_coverage.json](file:///home/admin/trading/strategy_evo_lab/results/hl_data_coverage.json))
- **672 reine Krypto-USDT-M-Perps** (`≥ 61` Tageskerzen) geladen aus `data.binance.vision` S3 (`38.541/38.541` Kline-Zips OK, `15.071/15.071` Funding-Zips OK, `309.395` aktive `daily/metrics`-Zips geparst, **`33.596`** ohne `23:00–23:50 UTC`-Snapshot protokolliert).
- **18 komplett delistete Ex-Krypto-Kontrakte** im PIT-Top-30-Buffer enthalten (`ANCUSDT, AUDIOUSDT, BTTUSDT, BZRXUSDT, COCOSUSDT, DODOUSDT, EOSUSDT, FRONTUSDT, HNTUSDT, KEEPUSDT, LENDUSDT, LUNAUSDT, MATICUSDT, RNDRUSDT, SRMUSDT, SXPUSDT, TOMOUSDT, YFIIUSDT`) + sämtliche `SETTLING`-Kontrakte (`FTTUSDT`, etc.).
- **Median Metrics-Coverage:** **`99,91 %`**; bei den 5 Majors **`83,85 %–84,13 %`** (`1.552–1.553` von `1.846–1.851` aktiven Tagen mit Snapshot im `23:00–23:50 UTC`-Fenster).

### Finale Holm-Bonferroni-Tabelle

| Rang | Hypothese | Kern-Kennzahl (`1×` / `2×`) | p-Wert | Holm-adj. p | Schwelle | Vor-Holm-Gates | Ergebnis |
|---:|---|---|---:|---:|---:|---|---|
| **1** | **H1 (`H-D`): Cross-Sectional `z(Mom30) − z(Fund7)` (Top-30 PIT)** | `SR_net = +0,992` (`2×: +0,817`), `SR_vor_HK_inkl_Funding = +1,166`, `MaxDD = 63,3 %` | **`0,001200`** | **`0,003600`** | `0,0167` | ✅ Alle bestanden | 🟡 **Holm-PASS, Datenintegrität offen** *(Shadow gesperrt bis Auflagen 1–4, 0 € live!)* |
| **2** | **H2 (`H-C2`): Liquidation-Flush Long (OI in Kontrakten)** | `41` Flush-Cluster, `β_D = −0,02318` (FE-OLS), Flush-EW `+1,14 %` (`2×: +0,85 %`) | **`0,600140`** | `1,000000` | `0,0250` | ✅ Alle bestanden | 🔴 **FAIL** |
| **3** | **H3 (`H-C1`): `F01_1D` Crowding-Overlay (`0,5×`)** | `5` gedrosselte Trades (`< 20`!), `ΔSR = +0,0389` (`2×: +0,0400`) | **`1,000000`** *(roh: `0,0082`)* | `1,000000` | `0,0500` | ❌ `< 20` gedrosselte Trades | 🔴 **FAIL** |

---

## 3. Detailbefunde & kritische Risikoprüfung (vor Opus Final Audit)

### H1 (`H-D`) — [hl_h1_cross_sectional.json](file:///home/admin/trading/strategy_evo_lab/results/hl_h1_cross_sectional.json)
- **Zeitraum:** `2020-08-31..2026-12-25` (`2.308` Tage, `327` wöchentliche Rebalances, `316` verschiedene Top-30-Coins, `13` Delisting-/Gap-Liquidationen: `AIAUSDT, ALPACAUSDT, BNXUSDT, COCOSUSDT, FTTUSDT, HIFIUSDT, LUNAUSDT, MANAUSDT, NEARUSDT, ONEUSDT, SOLUSDT, VANRYUSDT, XRPUSDT` — Ursache & Preisverlauf nach jeder Lücke müssen laut Opus-Auflage #3 im Einzelnen gegen Rohdaten geprüft werden; dass `SOLUSDT` und `XRPUSDT` im Coverage-JSON `5` aktive Tage weniger als BTC haben, spricht für symbolspezifische Lücken statt börsenweiter Wartung).
- **Performance (`1,0×` Brutto, beta-neutral):** `ann_net_ret = +62,51 %`, **`ann_vol = 63,03 %`**, **`MaxDD = 63,31 %`**, `β_BTC = −0,039`, `SR_α_BTC = 1,017`, `ann_turnover = 53,1× p.a.` (vs. Null-Mittel `66,0×`).
- **Extrem wichtiger Zerlegungsbefund:** **`ann_fund_cost = −36,45 %`** → **`+36,45 % p.a.` Netto-Funding-Einnahme!** Das bedeutet: Rund **`58 %`** der jährlichen Nettorendite (`36,45 / 62,51`) stammen aus dem Vereinnahmen extremer Funding-Differenzen (`~10 bp/Tag` auf das gesamte Brutto-Notional = `~3,3×` Binance-Basissatz!). **Ohne Funding** bleibt nach Handelskosten geschätzt nur **`+26,1 % p.a.` (`SR ≈ 0,41`, `2×: ≈ 0,24`)** — und vor Handelskosten `SR ≈ 0,59` (unter dem Null-`p95` von `0,67`!).
- **Long- vs. Short-Bein:** `long_leg_sr = 0,793`, `short_leg_sr = 0,360`; **`BTC + ETH`-Beitrag allein:** `−0,06 % p.a.` (H1 funktioniert ausschließlich über das **breite Altcoin-Perp-Universum**, nicht über BTC+ETH!).
- **Annualisierte Kalenderjahres-Renditen (Achtung: 2020 = 123 Tage ≈ +10 % real!):** `2020: +29,5 % p.a.`, `2021: +95,8 %`, **`2022: −23,5 %`**, **`2023: −44,8 %`**, `2024: +54,3 %`, **`2025: +177,9 %`**, **`2026: +127,5 %`** (`max_single_year_share = 45,0 % ≤ 70 %`, aber **`2025 + 2026` liefern zusammen ~`77 %` des Gesamtgewinns!**).
- **10.000-Ziehungen-Null (`4w`-Block-Permutation):** `null_sr_net_mean = −0,233` (`p95 = +0,442`, `p_net = 0,0007`), `null_sr_vor_HK_inkl_Funding_mean = +0,014` (`p95 = +0,672`, **`p_vor_HK_inkl_Funding = 0,0012`**) → `p_H1 = max(0,0007, 0,0012) = 0,0012`. *(Hinweis: `sr_gross_of_trade_costs` ist „vor Handelskosten, **inklusive Funding**“!)*
- **Offene Opus-CRO-Auflagen vor Start einer isolierten H1-Shadow-Arena (`0 €` live):**
  1. Top-20 Funding-Beiträge gegen Rohdaten nachrechnen (Vorzeichen, Duplikate, `1h/4h/8h`-Wechsel, `00:00`-UTC-Rand).
  2. Konzentration: Funding & Preis-PnL getrennt nach Jahr/Bein/Coin + Top-10-Anteil + Preis-only-p-Wert (reine Diagnose).
  3. Alle 13 Lücken/Delistings mit Datum, Dauer, Gewicht & Kurs danach prüfen; falsche Delistings reparieren, **einmal** mit Seed `20261227` neu rechnen und beide Ergebnisse berichten (über `p = 0,0167` entfällt der PASS!).
  4. Historische Hyperliquid-Handelbarkeit & Funding-Anteil (Abdeckung `< 50 %` ⇒ H1 bleibt reiner Binance-Befund).

### H2 (`H-C2`) — [hl_h2_liq_flush.json](file:///home/admin/trading/strategy_evo_lab/results/hl_h2_liq_flush.json)
- `511` Crash-Events (`135` Flush, `376` Non-Flush) in `103` Markt-Clustern (`41` Flush-Cluster ≥ 40 Gate).
- **Lehrstück gegen Schein-Signifikanz:** Naiv auf Event-Ebene sah Flush stark aus (`+2,38 %` vs. `−0,61 %`, BTC+ETH `+1,70 %` vs. `−1,73 %`) — **aber** Flushes häuften sich in den schwersten Crash-Clustern (`stratum_0`: `88` Flush-Events, `flush_mean_z = −3,48`). Nach korrekter Cluster- & Schicht-Fixed-Effects-Kontrolle kippt die Steigung sogar leicht negativ (`β_D = −0,0232`, `p_H2 = 0,6001`). **Nicht nachgewiesen** (Null-`p95` lag bei `β = +0,14`; geschlossen, kein Rettungsversuch auf diesen Daten).

### H3 (`H-C1`) — [hl_h3_f01_overlay.json](file:///home/admin/trading/strategy_evo_lab/results/hl_h3_f01_overlay.json)
- `189` ausgeführte `F01_1D`-Trades (`115` Long, `74` Short), `32` Einträge ohne gültiges OI (`1,0×` Default).
- **Nur `5` Trades** erfüllten beide Extrem-Bedingungen (`fund_7d > p90` **und** `oi_chg_30d > p90`; `0` Shorts!) → verfehlt hartes Gate `≥ 20` gedrosselte Trades → **`p_H3 = 1,0`**. Der rohe Permutationswert (`p_raw = 0,0082`, `ΔSR = +0,039`) basiert auf nur `5` Einzelfällen und darf **nicht** als Beweis verwendet werden.
