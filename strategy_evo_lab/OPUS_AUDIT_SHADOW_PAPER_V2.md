**Verdict: NO-GO für `init`.** Die Handelslogik ist sauber, aber die Betriebsschicht hat noch vier Blocker. Da der Freeze-Hash den Code abdeckt, erzwingt jeder spätere Fix ein Re-Init, also müssen sie vorher behoben werden.

Grundlage ist nur der eingefügte Code. Ich habe keine Tests ausgeführt und `engine.py`, `config.py` und `.gitignore` nicht gesehen.

## 1. Status

| Punkt | Urteil |
|---|---|
| P0-1 Closed-Bar-Cache | gelöst |
| P0-2 3-Phasen-Schritt | gelöst |
| P0-3 Unvollständige Tage | US gelöst, **Crypto nur teilweise** |
| P0-4 Getrennter US-Cache | gelöst |
| P0-5 Liquidation | gelöst |
| P0-6 Freeze | **unvollständig** |
| P0-7 Parität | **teilweise** |
| P1 Funding, Anchor, 16:30 ET, Open-Exit, NaN | gelöst |
| P1 Staleness, Crash-Sicherheit | **nicht gelöst** |

## 2. Blocker

**B1: `init` blockiert sich vermutlich selbst.** `_state_file_lock` legt `strategy_evo_lab/shadow_paper_runtime/.shadow_paper.lock` an, bevor `git status --porcelain strategy_evo_lab/` läuft. Ohne passenden Ignore-Eintrag ist der Baum damit immer dirty. Die Tests umgehen das per Mock oder `allow_dirty_dev`.
- **Fix:** `shadow_paper_runtime/`, `data/` und `__pycache__/` in `.gitignore` aufnehmen und mit `git check-ignore -v` prüfen. `--allow-dirty-dev` ist kein zulässiger Ausweg.

**B2: Staleness misst das Falsche.**
- **Fehlalarm:** Scheitern alle Alpaca-Chunks einmalig (Netz, 403, 429), ist das Panel leer und Sleeve B wird sofort dauerhaft gehalted, trotz registrierter 5-Tage-Toleranz.
- **Stiller Stillstand:** Fällt ein US-Symbol dauerhaft aus (z. B. durch Übernahme), wird kein Tag mehr gebucht. Der Feed bleibt aber frisch, also greift kein Halt. Dasselbe gilt, wenn ein Crypto-Symbol ganz fehlt.
- **Fix:** Ein leerer Feed erzeugt nur eine Warnung. Der Halt hängt am Alter von `last_processed_day`, geprüft **nach** der Verarbeitung, für alle Sleeves. Zusätzlich eine Delisting-Regel vorregistrieren, am einfachsten: „Sleeve endet, Auswertung bis zum letzten vollständigen Tag“.

**B3: Der Freeze-Hash hat Lücken.** `config.py`, `data_loader.py`, `p1_crypto_breadth.py` und `sip_downloader.py` fehlen. `asdict()` erfasst Kostenparameter, nicht die Formeln in `exit_slip_frac`, `carry_cost_frac` oder `roundtrip_min_frac`.
- **Fix:** Dateien ergänzen und bei fehlender Datei eine Exception werfen statt `"MISSING"` zu hashen.

**B4: Die Commit-Reihenfolge hebelt die Deduplizierung aus.** `state.json` wird vor den Logs geschrieben. Nach einem Crash dazwischen gilt der Tag als verarbeitet, und seine Log- und Trade-Zeilen fehlen dauerhaft. Test 13 prüft nur die Hilfsfunktion, nicht diesen Ablauf.
- **Fix:** Erst Logs, dann State. Dazu ein Test mit simuliertem Crash zwischen beiden Schritten.

## Ebenfalls vor `init` beheben

- **P0-3 Crypto:** Die Schnittmenge überspringt interne Lücken. Fehlt Tag *d* bei einem Symbol, *d+1* aber nicht, geht *d* samt SL und Funding verloren. Am ersten fehlenden Kalendertag stoppen, wie bei US.
- **P0-7 CTRL:** Phase 4 verlangt `max_conc >= len(sym_ctx)`. Bei CTRL ist das 12 gegen 29, die Prüfung läuft dort **nie**. `signal_deviations: 0` täuscht eine Kontrolle vor. Entweder einen Portfolio-Replay mit Slot-Limit bauen oder `NOT_CHECKED` ausgeben. Für Majors muss `DEFAULT_MAX_CONCURRENT_POS_CRYPTO >= 5` gelten.
- **P0-7 Test:** `test_sleeve_a_step_parity_vs_engine` übergibt kein `anchor_day`, Phase 4 läuft dort also nicht und `parity_mismatches == 0` ist trivial. Der direkte Trade-Vergleich mit der Engine bleibt gültig. `anchor_day` übergeben und zusätzlich einen absichtlichen Mismatch testen.

## Live-Smoke-Test

Der US-Live-Pfad ist in keinem der 13 Shadow-Tests abgedeckt. `end_iso` liegt meist in der Zukunft. Ohne Echtzeit-SIP-Berechtigung kann Alpaca das mit 403 ablehnen, was über B2 sofort zum Dauer-Halt führt.

Deshalb vor dem echten `init` mit Wegwerf-State außerhalb des Repos:

```bash
.venv/bin/python -m strategy_evo_lab.shadow_paper init \
  --state-dir /tmp/shadow_smoke --anchor-day 20261217 --allow-dirty-dev
.venv/bin/python -m strategy_evo_lab.shadow_paper update --state-dir /tmp/shadow_smoke
```

Erwartet: `universe_failed = 0`, `universe_complete = true`, kein Halt und in allen drei Sleeves mehr als 0 verarbeitete Tage.

## 3. Finales Verdict

**NO-GO**, weil `init` am eigenen Lockfile scheitern kann, ein einzelner API-Ausfall Sleeve B dauerhaft beendet, der Freeze die Kostenformeln nicht abdeckt und ein Crash Log-Einträge verliert.

Ein Git-Commit als Zwischenstand ist unbedenklich, sobald `.gitignore` stimmt. **GO für `init`**, sobald B1 bis B4 und die drei Zusatzpunkte behoben sind, die Tests grün laufen und der Smoke-Test besteht. Eine weitere Prüfung der Strategielogik ist dafür nicht nötig.
