# Round-2 Sign-Off: RSI-Divergenz-Scanner v2.0

## Endverdikt: **FREIGEGEBEN** (Engine und Scanner, Empfängerkreis nur Admin-Chats)

Ich finde keinen offenen P0 und keinen P1, der den Go-Live blockiert. Zwei P1-Nachträge (N1, N2) sind vor einer Ausweitung über Admin-Chats hinaus zu schließen.

**Grenzen dieser Prüfung**
- Es war eine reine Code-Durchsicht. Tests, Live-Scan und Freeze-Hash habe ich nicht selbst ausgeführt, die Werte sind eure Angaben.
- Der Round-1-Bericht lag mir nicht vor. Die P0-Definitionen habe ich aus den Code-Kommentaren abgeleitet.
- `telegram_bot.py`, `dashboard/index.html`, `db_store.py` und `test_rsi_divergence.py` lagen nicht bei. **Die Verdrahtung selbst ist nicht geprüft.**

**Zwingend beim Go-Live:** `--seed-alerts` genau **einmal manuell** ausführen, der Cron läuft mit `--send-alerts`. Steht `--seed-alerts` in der Cron-Zeile, hat Seeding Vorrang und es wird **nie** ein Alert versendet. Beide Flags gehören in eine `argparse`-Mutually-Exclusive-Gruppe.

## 1. P0-Status

| P0 | Status | Befund |
|---|---|---|
| P0-1 Buckets auf altem Cache | geschlossen | `as_of = min(now, fetched_at) - GRACE` passt zur Finality-Regel beim Fetch. |
| P0-2 3D/Sommerzeit | geschlossen | Die Gruppierung läuft über das lokale Datum. Alle 3D-Daten in den Samples liegen im selben 3-Tage-Raster. |
| P0-3 Closing-Snapshot | geschlossen, Restlücke | Der Hauptpfad ist korrekt. Der Zusatzfilter `< 1800` greift aber nicht bei exakt 1800 s (15:30 → 16:00). Meist fängt der Flat/Zero-Volume-Filter das ab. Fix: `<= 1800`. |
| P0-4 Outbox/429 | geschlossen | Persistiert vor dem Versand, quittiert danach. Bei einem Crash droht höchstens eine Doppelnachricht. |
| P0-5 Seen-Pruning | geschlossen | 120 Tage liegen über der längsten Sichtbarkeit (1W: ca. 70 Tage). |
| P0-6 Auto-Seed | geschlossen, Restlücke | Ein gültiges, aber leeres `{}` gilt weder als fehlend noch als defekt und könnte eine Flut auslösen. Fehlendes `seen_events` als `corrupt` behandeln. |
| P0-7 Samples | geschlossen | 4/3/4/3, alle 6 TFs und 4 Binance-Feeds stimmen. |

## 2. Korrektur in `_check_post_p2_integrity`

**Die Korrektur ist fachlich richtig.** Bei `HID_BULL` gilt `r2 < r1`. Ein RSI-Anstieg über `r1` ist Trendwiederaufnahme, die alte Regel hätte also gerade die stärksten Bestätigungen verworfen. `HID_BEAR` ist korrekt gespiegelt.

- **Begriff:** `rk < r2` ist bei Hidden kein Kollaps, denn das tiefere RSI-Tief bleibt bestehen. Es bedeutet, dass das Momentum noch nicht gedreht hat. Als Qualitätsfilter ist das legitim.
- **Toleranz:** Hidden verwirft schon bei 0,1 Punkten Unterschreitung. Konsistent wäre `r2 - rsi_los_tol` bzw. `r2 + rsi_los_tol`.
- **Toter Code:** Alle vier Preisbedingungen können nie auslösen, weil die Pivot-Definition sie bis `confirm_idx` bereits garantiert. Wirksam ist nur der RSI-Teil.
- **Folge:** Ein Bruch von P2 **nach** der Bestätigung wird nirgends erkannt. Das Dashboard zeigt solche Signale bis zu 10 Kerzen ohne Hinweis. Empfehlung: Flag `invalidated`, dann auch kein Push.

## 3. P1-Nachträge (nicht blockierend)

Der Gruppen-Dedup entfernte in eurem Lauf nur 5 von 125 Events. Das begrenzt derzeit die Wirkung beider Punkte.

**N1: Der Dedup kann pushfähige Signale verdrängen.** Die Sortierung ignoriert `is_fresh_for_alert`. Ein `HID_BULL` gegen den Trend (Score 60, nie pushfähig) verdrängt ein pushfähiges `REG_BULL` mit Score 58, sogar im selben Feed. Fix als erstes Sortierkriterium:
```python
0 if e["is_fresh_for_alert"] else 1,
```

**N2: P1-9 wirkt nur innerhalb eines Laufs.** `NVD.DE` bestätigt nach Xetra-Schluss und wird gepusht. Abends bestätigt `NVDA` und wird bei höherem Rang unter anderer `event_id` erneut gepusht. Fix: gepushte Schlüssel `group|tf|direction|p2_ts` im State speichern und mit derselben 1,5-Bar-Toleranz prüfen.

## 4. Live-Ergebnis und Tests

- Die Summen sind konsistent (31 fresh, 120 nach Typ). Die Sample-Scores sind mit der Score-Formel vereinbar.
- Die gemeldeten Wegfälle (`DAIEUR`, ETH, NVDA 1D, `SPX.DE`) und der Verbleib von NVDA 4h passen zu den Gates.
- **„0 Fehler“ belegt keine gesunden Feeds.** Fetch-Fehler werden abgefangen und erscheinen nur in `coverage_by_tf`. Bitte dort `stale` und `missing_or_short` prüfen. Zu kurze Historien zählen fälschlich als `ok`.
- Für N1 und N2 fehlen in eurer Liste Regressionstests.

## 5. TV-Gegenprobe: Samples nur teilweise geeignet

| Samples | Eignung |
|---|---|
| 1, 3, 8, 14 | Geeignet, aber gegen `BINANCE:…` prüfen, nicht Coinbase/Kraken. |
| 7, 9, 10 | Geeignet (US-RTH). |
| 2, 5, 6, 12 | Testen die offene Frage der 3D-Ausrichtung bei Aktien. Nr. 6 gegen `XETR:7DZ`. |
| 11 | Gegen `NYMEX:BZ1!`, nicht `RUS:BR1!`. Abweichung durch Settlement möglich. |
| 4, 13 | **Ungeeignet.** Ihr nutzt UTC-Buckets, TV richtet 4h/8h bei Futures meines Wissens am Sessionstart (18:00 ET) aus. |

4h/8h-Signale auf `=F` und `=X` werden in TV daher voraussichtlich nicht deckungsgleich sein. Auch der TV-Link im Alert öffnet teils einen anderen Markt als den berechneten Feed. Ein Feld `tv_reference_symbol` löst beides für Link und Samples.

## 6. P2-Liste

1. Outbox ohne `created_ts`, Versuchszähler und Ablauf: Dauerfehler (403/400) werden endlos wiederholt, nach Ausfällen kommen veraltete Alerts.
2. Der `OVERFLOW`-Key nutzt nur Stunde und Anzahl. Bei noch offener Nachricht kann ein zweites Bündel still verloren gehen. Hash der Event-IDs verwenden.
3. `--no-refresh` meldet beliebig alten Cache als `cache` statt `stale_cache`. Nicht mit `--send-alerts` kombinieren.
4. `_local_rsi_extremum_ok` prüft nur `p-2..p+1`. Für ein symmetrisches Fenster `p + 3` verwenden.

## Reihenfolge

1. Coverage prüfen, dann einmalig `--seed-alerts`.
2. `--dry-run`: `new_single_count` sollte nahe 0 liegen.
3. Cron mit `--send-alerts` aktivieren.
4. Verdrahtung prüfen: `div_toggle_*`-Callbacks, HTML-Escaping und fehlendes `chart_svg` (nur 80 Charts bei 120 Events).
5. N1 und N2 fixen, danach TV-Gegenprobe und Replay-Test. Bis dahin bleibt `tv_parity_verified: False`.

Die Freigabe gilt für die **technische Korrektheit der Erkennung und Zustellung**. Sie ist kein Nachweis eines handelbaren Vorteils, auch `STARK` ist ein heuristischer, nicht validierter Score.
