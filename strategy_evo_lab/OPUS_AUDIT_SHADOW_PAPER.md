# Verdict: `CONDITIONAL GO nach Fix`

Kein `init`, bevor alle P0 behoben sind.

**Prüfumfang:** Mir liegt nur `shadow_paper.py` vor. `test_shadow_paper.py`, die Attribution im Backtest, `engine.py` und `p2_panel_hedged_weakness.py` fehlen im Paste, und ich habe hier keinen Dateizugriff. Das Audit ist rein statisch, „bit-for-bit“-Parität ist **nicht bestätigt**. Ohne Zeilennummern im Paste referenziere ich Funktionen.

## P0

**1. Unfertige Crypto-Bar wird eingefroren** (`load_crypto_1d_bars_for_shadow`)
`drop_duplicates("t_open")` behält die *alte* Zeile. Liefert `_fetch_binance_1d` die laufende Kerze mit, gilt ihr Teilstand am Folgetag als geschlossene Bar.
**Fix:** vor dem Cachen `fresh = fresh[fresh.t_open + 86400 <= now_ts]`, dann `sort_values("t_open", kind="stable").drop_duplicates("t_open", keep="last")`.

**2. Slot-Lookahead** (`_step_crypto_sleeve_one_day`, Symbol-Loop)
Ein Intraday-SL bei Symbol A gibt einen Slot frei, den ein alphabetisch späteres Symbol rückwirkend zum Open *desselben* Tages nutzt. Umgekehrt blockieren spätere Pending-Exits frühere Entries. Relevant vor allem für CTRL (12 Slots, 30 Coins).
**Fix:** drei Phasen über alle Symbole: Pending-Exits am Open, Entries am Open, dann SL/Funding/Mark. Same-Bar-Re-Entry wie in `engine.py` behandeln.

**3. Unvollständige Tage werden endgültig verbucht** (`update_shadow_paper`, beide Sleeves)
`avail_days` ist eine Vereinigungsmenge. Schlägt der Fetch eines Symbols fehl, rückt `last_processed_day` trotzdem vor: SL-Prüfung, Funding, `hold_bars` und Signal entfallen dauerhaft. In B liefert ein fehlgeschlagener 30er-Chunk PnL 0.
**Fix:** Tag nur bei vollständigem Universum verarbeiten, sonst `break`. Delistings über eine vorab registrierte Regel behandeln.

**4. US-Refresh korrumpiert die Historie** (`_refresh_us_panel_recent_bars`)
- `adjustment=all` wird nur auf 14 Tage angewandt. Nach einem Split liegen alte und neue Bars auf verschiedener Basis, was Momentum und ATR verfälscht.
- Lücken über 14 Tage bleiben offen.
- Der Forschungsdatensatz `PANEL_DATA_DIR` wird überschrieben.

**Fix:** pro Update mindestens 400 Kalendertage vollständig neu laden, in ein separates Live-Verzeichnis.

**5. Sleeve B bleibt bei `halted=True` hängen** (`_step_us_panel_sleeve_one_day`)
Der Rebalance-Block wird übersprungen, `w_cur` läuft unbegrenzt mit PnL und Borrow weiter.
**Fix:** bei `halted` und `np.any(w_cur)` am nächsten Open `w_target = 0` setzen, Kosten buchen, `weights = {}`.

**6. Freeze deckt den Code nicht ab**
- Laut Git-Status zu Sitzungsbeginn ist `strategy_evo_lab/` **untracked**. Der gespeicherte Commit enthält den Tracker also nicht.
- Nicht im Hash: Kostenwerte (nur Label), `DEFAULT_MIN_SL_COST_MULT`, Sektor-Mapping, `fee_side`, `base_slip`, ATR-Slip-Faktor 0.01, Mindestzahlen 12 und 4.

**Fix:** committen; `init` bei dirty/untracked verweigern; Werte und SHA-256 der relevanten Quelldateien hashen und bei jedem `update` prüfen.

**7. Der Paritäts-Kill-Switch ist keiner**
`simulate_asset` wird importiert, aber nie aufgerufen. Crypto prüft nur die Entry-Formel auf denselben Bars, B nur algebraische Identitäten. Fehler in Fills, Exits, Slots oder State bleiben unsichtbar.
**Fix:** täglicher Replay ab Anchor (flat gestartet, mit Warmup), Vergleich von Positionen, Trades und PnL unter Modell-Carry.

## P1

- **Funding:** Bei Pending-Exit am Open wird ein voller Tag zu viel belastet; Shorts erhalten ihn ggf. gutgeschrieben. Das Fenster erfasst zudem 00:00 statt 24:00.
  **Fix:** Exit am Open = 0; Fenster `(open, open+24h]` mit Toleranz für Zeitstempel-Jitter; `limit=1000` (10 schneidet 1h-/2h-Intervalle ab); Vollständigkeit prüfen.
- **Anchor nicht prospektiv** (`init_shadow_state`): Default ist gestern, der erste Entry liegt also am heutigen, bereits vergangenen Open.
  **Fix:** Anchor = heute; rückdatierte Anchors als `REPLAY` markieren.
- **US-Cutoff:** 21:00 UTC ist im Winter exakt der Börsenschluss.
  **Fix:** `ZoneInfo("America/New_York")`, frühestens 16:30 ET, robuster erst am Folgetag.
- **Staleness:** fehlt in B komplett; Crypto nutzt `max()` über Symbole und prüft bei leeren Daten nichts. Alpaca-Fehler werden verschluckt.
  **Fix:** älteste Bar je Sleeve prüfen, leere Daten als stale werten, Fehler loggen.
- **Crash-Idempotenz:** JSONL wird vor `state.json` geschrieben. Ein Absturz in B verwirft den Crypto-State, der Rerun dupliziert Logs.
  **Fix:** File-Lock, State pro Tag committen, Logs über `(sleeve, day, event, symbol)` deduplizieren. `--overwrite` muss alte Logs archivieren.
- **Exit-Slippage:** nutzt `daily_atr20[idx]` und `ci` für Fills am Open[idx], also Lookahead in den Kosten.
  **Fix:** ATR[idx-1] / `oi`, synchron zur Engine.
- **NaN:** `nan > limit` ist `False`, der Kill-Switch schweigt.
  **Fix:** `math.isfinite(day_pnl)` bzw. `day_net` erzwingen.

## Offene Paritätsprüfungen

- **Datenpfade:** Filtert `slice_by_time` auf `t_close`? Ist `daily_atr20` in `load_crypto_bars` gleich indiziert wie im Live-Pfad (ungeshiftet)? „Offline“ liest außerdem bevorzugt den Live-Cache.
- **Equity:** Der Tracker compoundiert täglich, und `w` skaliert mit `eq_prev` statt mit der Equity bei Entry. Zulässig, sofern `hist_max_dd` identisch berechnet wurde; sonst neu berechnen.
- **Sleeve B:** Konstante Gewichte bedeuten kostenloses tägliches Rebalancing und unterschätzten Turnover. Bei fehlender Bar geht der Gap-PnL verloren. Beides mit p2 abgleichen.
- **Universum:** Liefert `load_aligned_panel("sip_120")` wirklich alle 145 Symbole und die frischen Bars? Assertion ergänzen.
- **`max_hold_bars`:** steht im Hash; Gleichheit mit dem Backtest-Wert per Assertion sichern.
- **`max_days_per_run`:** gehört nicht in den Hash, da es nur die Stückelung steuert. Backlog aber ausgeben.

## Sauber (im gezeigten Code)

- **Crypto bei `halted=True`:** Offene Positionen laufen korrekt über SL, Signal- oder Time-Exit aus, nur Entries sind gesperrt.
- **Crypto-Signale:** Signal und SL-Distanz aus `idx-1`, Fill am Open[idx]; SL ist auf der Entry-Bar aktiv, Gap-Through korrekt.
- **`prev_mark`:** Tages-PnL teleskopiert exakt zum Trade-Return, inklusive Gaps und beider Fees.
- **Sleeve B:** Signal aus `t-1`, Overnight mit alten, Intraday mit neuen Gewichten; der 21-Tage-Zähler stimmt.
- **Leg-Attribution im Tracker:** algebraisch exakt additiv, auch bei Vorzeichenwechseln. `< 1e-12` belegt aber nur Additivität, nicht korrekte Signale. Die Backtest-Version habe ich nicht gesehen.
- **State:** Bei fehlerfreiem Lauf ist ein zweites `update` ohne neue Bars für die Equity ein No-op; der `state.json`-Replace ist atomar.

**Für das finale GO** brauche ich `test_shadow_paper.py`, `engine.py`, `p2_panel_hedged_weakness.py`, `_fetch_binance_1d` und `load_crypto_bars`. Pflichttests: Teilbar-Cache, Slot-Reihenfolge, fehlendes Symbol, Split im Refresh, Liquidation von B bei Halt, Crash zwischen Log und State.
