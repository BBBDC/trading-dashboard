# Round-2 Sign-Off: `hl_f01_adapter.py` v1.1

**Grundlage:** statische Prüfung des eingereichten Quelltexts und der Ausgaben. Ich habe nichts selbst ausgeführt. Der Testcode lag nicht vor, "61 Tests OK" ist also nur als Ergebnis belegt, nicht inhaltlich geprüft.

## 1. P0-Befunde

| ID | Status | Befund |
|---|---|---|
| P0-1 | **Gelöst** | Jeder unterdrückte gültige Einstieg (Halt, Tagesstopp, Max-Positionen, Gross, Mindestgröße) landet persistent in `parity_diverged_coins`. Entfernt wird ein Coin erst, wenn Engine und Adapter beide flat sind. `unlock` löscht die Menge nicht. |
| P0-2 | **Gelöst, eine Restlücke (G-1)** | Modus, Halts, Engine-Parität, vollständige Signalparität und 24/24-Funding werden nach der Paritätsprüfung ausgewertet. Stale-Tage werden erneut geprüft, der Zähler bleibt dabei auf 0 (fail-closed). |
| P0-3 | **Gelöst, eine Restlücke (G-2)** | Die Caps (25/50 bps) sind absolut und nicht tautologisch. Eine große Close-Abweichung führt auch bei gleichem Signal zum Halt. |

**Vor jeder Auswertung des 30-Tage-Gates zu beheben (P1):**
- **G-1:** Ein Tag kann als sauber zählen, obwohl Coins divergiert und damit ungeprüft sind. Sind alle divergiert, meldet der Code sogar `CHECKED_ENGINE_REPLAY` bei null Prüfungen. Nötig: `engine_parity_checked_count == 5` und keine divergierten Coins.
- **G-2:** Ein NaN-Close ergibt `close_diff_bps = NaN`. `NaN > 25` ist falsch, bei gleichen Signalen folgt `MATCH`. Nötig: nicht-endliche Werte als `UNEXPLAINED` behandeln.
- **G-3:** Nach einem Ausfall zählen bis zu 10 nachgeholte Tage pro Lauf als sauber. Das L2-Kriterium (30 Audit-Tage) begrenzt dies nur teilweise. Nötig: nur zeitnah verarbeitete Tage zählen.

Diese Lücken blockieren den Dry-Run nicht: Das Gate gibt kein Kapital frei, und G-1 ist aus `daily_log.jsonl` rückwirkend prüfbar.

## 2. P1-Befunde

| Thema | Status | Rest |
|---|---|---|
| `v: int` | **Gelöst** | Abgleich mit einem Referenzvektor des offiziellen SDK fehlt als Nachweis. |
| Atomares `claim()`, Tri-State | **Gelöst** | Kein blinder Doppelversand; Folgeproblem siehe T-2. |
| Status-Mapping | **Gelöst** | `scheduledCancel` fehlt, fällt aber sicher auf `UNKNOWN_HALT`. |
| SL-Puffer, Stop-Abdeckung | **Weitgehend gelöst** | Triggerpreis wird nicht geprüft; fehlende Felder `side`/`sz` werden akzeptiert. |
| Leverage/Gross/NaN | **Gelöst** | `current_gross` und `equity_usd` kommen weiterhin vom Aufrufer. |
| Testnet-Isolation | **Weitgehend gelöst** | State und Lock sind getrennt, `order_intents.json` nicht: `init --overwrite` archiviert auch das Testnet-WAL. |
| Redirects, HTTP 200, Env-Filter | **Weitgehend gelöst** | `HL_PRIVATEKEY`, `HL_APIKEY` oder `HLKEY` passieren den Filter. Kein Mainnet-Orderpfad, daher P2. |
| `--overwrite`-Schutz | **Gelöst** | Ohne Halt oder aktives WAL ist ein Reset ohne Begründung möglich (P2). |
| `UNEXPLAINED`-Halt, `DAY_MISALIGNED` | **Gelöst** | `DIFF_LOGGED` fließt nicht ins Gate ein (P2). |

Eine Regression gegenüber den P0/P1-Vorgaben habe ich nicht gefunden.

## 3. Replay und Produktions-Init

- **Konsistent:** 46 Tage × 5 Coins = 230 Prüfungen. `net_ret` aller fünf gezeigten Closes ist aus Preisen, Gebühren und Carry nachrechenbar. Größen und SL-Rundung der Stichprobe sind plausibel.
- **Gate korrekt gesperrt:** `REPLAY_BACKDATED` ergibt 0 saubere Tage.
- **Begrenzte Aussagekraft:**
  - `shadow_reconcile=MATCH` vergleicht flat mit flat.
  - Die gezeigten Closes sind ausschließlich `TIME_STOP`.
  - Halt-, Divergenz- und Funding-Fallback-Pfade wurden im Replay nicht ausgelöst.
  - Die L2-Werte stammen von einem einzigen Tag.
- **+5,66 % sind kein Edge-Nachweis**, sondern ein Funktionstest auf 10 Trades.
- **Produktions-Init:** `PROSPECTIVE_DRY_RUN`, Anker 20261227 und 0 verarbeitete Tage sind belegt. Die Ausgabe bricht danach ab. `days_tracked=0` folgt aus dem Code, ist aber nicht sichtbar; bitte mit `status` bestätigen.
- **Offen:** Die Warnung `missing symbols: ['XRPUSDT']` im Testlauf ist zu klären. Stammt sie nicht aus einer Test-Fixture, droht unvollständige Parität.

## 4. Cronjob `25 2 * * *` (Europe/Berlin)

- **Zeit bestätigt:** 01:25 UTC im Winter, 00:25 UTC im Sommer. Korrektur: Im Sommer sind es **genau** 25 Minuten nach UTC-Close, nicht mehr als 25.
- **Reihenfolge nicht garantiert:** Fünf Minuten Abstand zu `shadow_paper.py` sind keine Abhängigkeit. Läuft es länger, fällt der Gate-Zähler auf 0. Am 28.03.2027 existiert 02:20–02:25 lokal nicht; je nach Cron-Implementierung starten beide Jobs gleichzeitig oder gar nicht. Empfehlung: Jobs verketten.
- **Aufruf:** wegen relativer Imports als `python -m strategy_evo_lab.hl_f01_adapter sync-dry-run` aus dem Repo-Root, mit Log-Umleitung.
- **Alarmierung fehlt:** Der Exit-Code ist auch bei Halt 0. `halted`, `reconcile_halted`, `pending_parity_days` und `l2_errors` müssen überwacht werden.
- **Zeitplan:** Erster gezählter Tag ist 20261228 (Lauf am 29.12.). Das Gate ist frühestens mit dem Lauf am **27.01.2027** erreichbar.

## 5. Offen vor automatisierter Testnet-Ausführung

**P1:**
- **T-1 Ausführungszeitpunkt:** Der Dry-Run bucht Einstiege rückwirkend zum 00:00-UTC-Open, nachdem der Tag geschlossen ist. Live braucht es einen Planer ab letztem Close sowie die Messung der Abweichung zum Open. Die heutigen L2-Proben messen das nicht.
- **T-2 Ungeschützte Position:** Scheitert die Vorabprüfung eines SL, bleibt der Intent `PENDING_SEND` und wird unter diesem `cloid` nie gesendet. Nötig: geregelter `seq+1`-Pfad oder Notausstieg.
- **T-3 Teilfüllungen:** Die Recovery nutzt `origSz` oder nur den ersten Fill. Fills müssen je `cloid` summiert und der SL daran bemessen werden.
- **T-4 Stop-Prüfung:** Triggerpreis gegen `hl_sl_price` prüfen, fehlende Felder ablehnen.
- **T-5 Risikowerte:** Equity und Gross aus `clearinghouseState` ableiten; 2-%- und 10-%-Grenzen untertägig überwachen.
- **T-6 Halt und WAL:** `UNKNOWN_HALT` muss Einstiege global sperren. Testnet braucht ein eigenes WAL und einen eigenen Unlock-Pfad.

**P2:**
- Candle-Cache atomar schreiben.
- `trust_env=False` für HTTP setzen.
- Env-Filter verschärfen.
- Schwellenwerte auch bei `MATCH` loggen.
- Obergrenze für `EXPLAINED`-Abweichungen vorab registrieren.
- Gleichtägig eröffnete und geschlossene Trades in die Engine-Parität aufnehmen.

## 6. Verdikt

| Bereich | Entscheidung |
|---|---|
| **Mainnet Read-Only Dry-Run + Daily Cronjob (`25 2 * * *`)** | **FREIGEGEBEN** |
| **Automated Testnet Order Execution** | **ABGELEHNT / GATED** bis T-1 bis T-6 behoben sind und ein separates Orchestrierungs-Sign-Off vorliegt |
| **Mainnet-Kapital** | **GESPERRT** |

**Auflage:** `gate_30d_passed=true` ist erst nach Behebung von G-1 bis G-3 als Nachweis zulässig und hebt die Kapitalsperre auch dann nicht auf. Die Paritäts-Caps dürfen während des Laufs nicht gelockert werden.
