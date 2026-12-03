# Pre-Registration: Einmalige Holdout-Prüfung Krypto-Trend (`2023–2026`)

**Status:** Eingefroren vor einmaliger Öffnung des Krypto-Holdouts  
**Datum:** 2026-12-03  
**Vorgänger:** [single_indicator_study_is_val.json](file:///home/admin/trading/knowledge_base/audit_cache/single_indicator_study_is_val.json) & [monte_carlo_bootstrap_is_val.json](file:///home/admin/trading/knowledge_base/audit_cache/monte_carlo_bootstrap_is_val.json)

---

## 1. Zu prüfende Hypothesen (exakt 2 Kandidaten)
Aus den 72 gepoolten Einzel-Indikator-Tests (`IS+Val`: `2018-01-01` bis `2022-12-31`) und der anschließenden Monte-Carlo-/Outlier-Prüfung werden ausschließlich die **2 robustesten Kandidaten** einmalig im versiegelten Holdout getestet:

1. **`CRYPTO_1d | BL_Donchian_20`** (`IS+Val`: `N=219`, `E[R]=+0,316`, `Boot_p=0,0030`, `NoTop5%_E[R]=+0,175`)
2. **`CRYPTO_8h | BL_WMA233_Trend`** (`IS+Val`: `N=231`, `E[R]=+0,239`, `Boot_p=0,0090`, `NoTop5%_E[R]=+0,113`)

---

## 2. Eingefrorene Parameter, Universum & Ausführung
- **Universum:** `BTCUSDT`, `ETHUSDT`, `BNBUSDT`, `XRPUSDT`, `SOLUSDT` (aus `knowledge_base/parquet_lake`, `is_complete = TRUE`).
- **Holdout-Zeitraum:** `2023-01-01 00:00:00 UTC` bis `2026-12-31 23:59:59 UTC` (aktuell bis `2026-11-28`).
- **Execution & Exit (identisch zu `IS+Val`):**
  - Signal am `Close(t)`, Einstieg zum `Open(t+1)`.
  - Initial-Stop-Loss: `2,0 × ATR(14)`; konservativ **SL vor TP** innerhalb jeder Kerze.
  - `TP1 = +1,5 R` (50 % realisieren, Rest auf Break-Even + `2,0 × ATR(14)` Trailing), `TP2 = +3,0 R`.
  - **Kosten:** `20 bp` Round-Turn (`1×`), Pflicht-Stresstest `40 bp` (`2×`).

---

## 3. Pflicht-Zerlegung & Beta-Bereinigung
Da `2023–2026` ein Krypto-Bullenmarkt war, wird zusätzlich ausgewiesen:
- **Long- vs. Short-Beitrag** (getrennt nach Richtung).
- **Naive Trend-Beta-Baseline:** Gleich häufige Long-Einstiege bei `Close > WMA233` (identisches Exit- & Kostenmodell), um reines Markt-Beta vom Signal-Timing zu trennen.

---

## 4. Go-Kriterien im Holdout
Ein Kandidat besteht den Holdout nur, wenn **alle** folgenden Bedingungen erfüllt sind:
1. `Trades >= 40`
2. `E[R] > 0` sowohl bei `1×` (`20 bp`) als auch bei `2×` (`40 bp`) Kosten und `PF >= 1,20`
3. `t_clustered >= 1,65` (`p < 0,05` einseitig) **oder** Stationary Block-Bootstrap `p < 0,05`
4. Beobachteter Max-Drawdown `<=` dem in `IS+Val` ermittelten Monte-Carlo-`p95`-Drawdown (`15,14 R` für `BL_Donchian_20`, `16,94 R` für `BL_WMA233_Trend`).
