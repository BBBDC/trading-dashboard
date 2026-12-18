# Pre-Registration Amendment #2 (Phase 0 Freeze vor Phase 1 & Val)

**Datum:** 2026-12-06  
**Gültig ab:** Sofort vor jedem weiteren IS-Check, Val-Lauf oder Holdout-Öffnung.

---

## 1. Bereinigung der Gate- & Testregeln

1. **Gate 1 für Mean-Reversion mit Katastrophen-Stop (`G2`, `K4`):**
   - Da ein weiter Katastrophen-Stop (`max(3.5*ATR14, 4%)`) den Nenner `R` vergrößert, wird Gate 1 für Mean-Reversion definiert als:
     **Netto-Rendite pro Trade `>= 3 × Base-Roundtrip-Kosten` (`>= 30 bp` bei US) bei `2×` Kosten (`20 bp`) UND `PF >= 1.15`**.
2. **`CEX_CRYPTO_1h` (Primär-TF `1h`; `2h` nur als Sensitivität):**
   - `2h` darf nicht als Kandidat in Val gewählt werden (würde Post-Hoc-TF-Selektion darstellen und `N` halbieren).
   - **Val-Gate für `CEX_1h`:** Da IS `t_cl = 2.08` (`N = 432`), muss Val (`2021-07 .. 2022-12`) **mindestens IS-Qualität (`Val E[R] >= +0.140R`)** erreichen, damit kombiniert `IS+Val` `t_cl >= 2.5` erzielt.
   - **IS-Pflichtchecks vor Val:** Fairer Donchian-Vergleich (`+0.05R` Vorsprung nötig), LOYO `E[R] > 0` & kein Jahr `> 40%`, aktive Positions-Überlappung mit `STRAT_01`.
3. **Crypto Groß-TF: `TPQ` verworfen, `TPQ-O` als Post-IS-Hypothese:**
   - `TPQ` (mit frühen `MOM_DECAY`/`SEMIVAR_WARN`-Exits) ist falsifiziert.
   - `DONCH20_55_8h` ist kein eigenständiger Kandidat, sondern `STRAT_01`-Verwandter.
   - **`TPQ-O` (Overlay):** Fester Kern = `Donchian 20/55 8h` (`D20_EXIT` + `3.5*ATR` Trail), `TPQ` dient ausschließlich als kausaler **Entry-Filter + Vol-Sizing** (ohne vorzeitige Exits). Muss im IS den reinen `Donchian 20/55` risikobereinigt (Sharpe / MaxDD bei gleicher Exposure) sowie ein **haltedauer-gematchtes Placebo** schlagen und gegen `STRAT_01` auf Restkorrelation geprüft werden.
4. **US Kurz-TF: Letzte Hypothese `K4` (`Late-Session Exhaustion Entry`):**
   - Setup aus `K1`/`G2` (`Stock > EMA100 & SPY > EMA100`, `RSI2 < 15` oder `IBS < 0.20`), berechnet bis `15:30 NY` aus `us_15m` -> Entry zum `15:45 NY Open` (kausal 15 Min vor Schluss!).
   - Muss: (a) `K1_ABL_1D_OPEN` (`+0.037R`) um **mindestens `+0.05R`** schlagen (`>= +0.087R`) UND (b) **1.000-Seed zufällige `15:45 NY` Entries im selben Regime** (p95) schlagen, um Signal-Alpha von reiner Overnight-Prämie zu trennen. Scheitert `K4`, bleibt der Bucket US Kurz-TF ehrlich leer.
5. **US Groß-TF (`G2` vs `LEI`):**
   - `G2` (`IBS < 0.20 & RSI2 < 15`, `SPY > SMA200 & ETF > SMA200`, 6 Index-ETFs) ist **Kandidat 1**.
   - **`LEI` (`Liquidity Exhaustion Index`)** = feste Gleichgewichtung (ohne getunte Gewichte) aus z-normiertem `1 - IBS`, `(100 - RSI2)/100` und `5d-Tief-Abstand in ATR` -> geht nur als Kandidat in Val, wenn `LEI` im IS (`2007–2018`) den reinen `G2` klar schlägt; sonst bleibt der sparsamere `G2` der Primärkandidat.
6. **Crypto Asset-Holdout:**
   - Für den blinden Asset-Holdout von `CEX_1h` (und ggf. `TPQ-O`) liegen bereits **20 unberührte Binance-Spot-Paare (`1h` / `8h`)** lokal in `knowledge_base/backtest_cache/binance_*` bereit (kein externer Download nötig; bleiben bis Phase 3 strikt gesperrt).
