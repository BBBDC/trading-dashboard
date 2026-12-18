# Pre-Registration Amendment #5: R2 Holdout-Freigabe, R1-Re-Registrierung & C-K1 Abschluss

**Datum:** 2026-12-06  
**Status:** Eingefroren vor den R2-Vorchecks, der einmaligen Öffnung des R2-Holdouts (`2024-07 .. 2026-10`) und dem R1-Asset-Holdout (`12 Coins, 2018–2022`).

---

## 1. Abschluss `C-K1` (`1h ALT/BTC` `|z| >= 2.0` Event-Studie, IS `2018-01 .. 2021-06`)
- **Ergebnis:** `1.948 Events`, bestes Horizon `h = 3h` mit `+15.84 bps` brutto (`t_cl = +2.57`), aber nach `40 bp` 2-Bein-Kosten **`-24.16 bps` (`t_cl = -3.92`)** — selbst bei `|z| >= 3.0` nur `+9.51 bps` brutto.
- **Urteil:** **FALSIFIZIERT.** Pass-Gate (`>= 50 bp` brutto, `> 0` bei `40 bp`) deutlich verfehlt; kein Regelwerk gebaut.

---

## 2. `R1_RESID` (`ALT/BTC` Beta-neutrale Rotation): Formales IS-Scheitern & Asset-Holdout-Neuregistrierung
- **Formales IS-Urteil (`2018-01 .. 2021-06`):**
  - `R1_1d` (`95 Trades, PF 2.881, E[R] +0.846`) verfehlt **Gate 4**:
    1. Jahreskonzentration `2021H1 = 54.1% > 40%` (`R1_4h` ebenso `54.4% > 40%`).
    2. `Trimmed E[R] (1d) = +0.389R < Placebo p95 (+0.474R)` (bei 400 Seeds statt 1.000 Seeds).
  - Zudem lag die Regel (Skalierung durch `1+β`, `10% p.a.` Borrow, `3×/4× Vol` Stop/Trail, `|RTI| >= 0.50`) nicht als Vorregistrierung vor Amendment #4 vor.
- **Saubere Neuregistrierung (`R1_RESID_1D_V2`):**
  - Die exakte Regel (`L = 20d`, `win_beta = 90d`, `|RTI_RESID| >= 0.50`, `SL = max(3*Vol_1d, 4%)`, `Trail = max(4*Vol_1d, 5%)`, `40 bp` 2-Bein-RT + `10% p.a.` Borrow) wird **unverändert** eingefroren.
  - **Konfirmatorischer Test:** Nur auf den **12 unberührten Binance-Altcoins** in `knowledge_base/backtest_cache/binance_*_1d.json` (`AAVE, AVAX, BAT, BCH, CRV, DOT, KSM, LINK, LTC, NEAR, TRX, ZEC`) im Zeitraum **`2018-01-01 .. 2022-12-31`** (`2023+` bleibt ausgeschlossen!).
  - **Harte Pass-Gates:**
    - `N >= 120`, `E[R] > 1.000-Seed Fair Placebo p95`, `Trimmed E[R] >= Placebo Trimmed p95`, `2× Kosten (80 bp) E[R] > 0`, `MaxYr <= 40%`, `MaxAsset <= 40%`, `t_cl >= 2.5`.
  - **Survivorship-Hinweis:** Alle 12 Cache-Coins existieren noch (delistete Coins wie LUNA/FTT fehlen im Cache). Ergebnisse werden entsprechend als Obergrenze unter Survivorship-Vorbehalt deklariert.

---

## 3. `R2` (`SPY vs. TLT` Monatsende-Rebalancing + `RPI`): Vorchecks & Holdout Go-Kriterien
- **Vorchecks vor Öffnung des Holdouts (auf `IS+Val 2007-03 .. 2024-06`):**
  1. **Newey-West-Lag:** `lag = 3` war von Beginn an fix codiert (kein Lag-Tuning); Sensitivität `lag = 0..5` wird offengelegt.
  2. **Dividendenbereinigung:** Ex-Dividenden-Tage von `SPY` & `TLT` in `audit_cache` prüfen, um identische Total-Return-Adjustierung von `o` und `c` zu belegen.
  3. **Korrigiertes Mid-Month Placebo:** Mit festem 16-Tage-Lookback (`k = 5` vs `k != 5`).
- **Eingefrorene Go-Kriterien für einmaligen Blind-Holdout (`2024-07-01 .. 2026-10-30`, 28 vollständige Monate):**
  - *(November 2026 entfällt, da Daten am 20.11.2026 enden und `t_end` fehlt.)*
  - **Primär-Gate (beide nötig):** `HO-β > 0` **UND** `HO Netto-Mittelwert bei 2× Kosten (20 bp pro Bein) > 0`.
  - **Sekundär-Gate:** Gepoolt `IS+Val+HO` (`236 Monate`) `t_hac >= 3.0` (`lag = 3`). Besteht Primär, aber scheitert Sekundär -> Status `"schwach bestätigt, nur Paper-Trading"`.
  - **Nur Bericht (kein Gate):** `HO-t`, Alpha vs `SPY+TLT`, `4×` Kosten, `MaxDD`, Jahreswerte.
