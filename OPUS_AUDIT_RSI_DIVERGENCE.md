# Audit: Multi-Asset RSI-Divergenz-Scanner

**Verdikt: BEDINGT FREIGEGEBEN (nach P0-Fixes).** Cronjob und `--send-alerts` bleiben bis dahin aus.

- **Tragfähig:** Der Detektor-Kern (RSI, Pivots, Ungleichungen, Bestätigung) ist korrekt.
- **Nicht tragfähig:** „0 % Repaint“ gilt nur für den Detektor auf fixen Bars. Yahoo-Closed-Bar-Logik und Aggregation verletzen die Garantie. Der Telegram-Dispatch kann Alerts verlieren und später dauerhaft wiederholen.

**Prüfumfang:** nur statische Prüfung des eingefügten Codes und Outputs. Ich habe nichts ausgeführt und nicht gegen TradingView (TV) abgeglichen. Nicht vorgelegt wurden `db_store`, `fetch_real_ohlcv_cache`, `telegram_bot`, `dashboard/index.html` und die Testquellen.

---

## P0: Blocker

### P0-1: US-`4h` repaintet nach Börsenschluss
In `fetch_yahoo_closed_raw` prüfen beide 1h-Zweige effektiv nur `now < t + 3600`. Beispiel Winter, Cron-Lauf 21:05 UTC:
- Die Kerze 20:30–21:00 gilt noch als offen und wird verworfen.
- `aggregate_yahoo_deterministic` setzt wegen `now >= reg_end` trotzdem `day_closed=True`.
- Der zweite 4h-Bar wird **ohne die letzte halbe Stunde** als geschlossen ausgegeben und ändert sich um 21:35.

Ein so „bestätigter“ Pivot kann wieder verschwinden.

### P0-2: Aggregation schließt Buckets mit veralteten Quelldaten
Die Bucket-Schließung wird gegen `now_ts` geprüft, nicht gegen den Datenstand.
- **`3D`:** Der 1D-Cache lebt 4 h. Wird er um 20:35 UTC geschrieben, fehlt um 00:05 UTC der letzte US-Handelstag. Der Bucket wird trotzdem ausgegeben und später korrigiert.
- **`4h`/`8h`:** Derselbe Fehler tritt bei jedem `stale_cache` nach einem Yahoo-Fehler auf.
- **FX `3D` im Sommer:** Falls Yahoo Tageskerzen auf 00:00 London stempelt (= 23:00 UTC am Vortag), landen sie im falschen Bucket und werden nachgetragen.

### P0-3: Yahoo-Kerzen gelten vor Datenfinalität als geschlossen
- Verzögerte Feeds (Xetra typischerweise ca. 15 min) sind um `:05` noch unvollständig.
- Xetra-`1D` wird ab 17:30 akzeptiert, also vor dem Ergebnis der Schlussauktion, und dann bis zu 4 h gecacht.
- Der Closing-Snapshot liegt bei US-Werten **genau** 1800 s nach der letzten Kerze. `< 1800` greift daher nicht. Nur der Flat/Zero-Volume-Filter schützt, bei Volumen > 0 entsteht ein Zusatzbar.
- Yahoo liefert für den laufenden Tag teils eine **doppelte 1D-Zeile**. Ohne Dedup je lokalem Datum zählt sie als zweite Bestätigungskerze.

**Gemeinsamer Fix für P0-1 bis P0-3:**
```python
GRACE = 1200  # Yahoo
# Fetch, 1h Cash-Equity (fetched_at im Cache speichern):
if same_session_date and t >= reg_end: continue          # Snapshot verwerfen
bar_end = min(t + 3600, reg_end) if same_session_date else t + 3600
if now_ts < bar_end + GRACE: continue
# 1D: now_ts >= reg_end + GRACE, reg_end muss zum selben lokalen Datum gehören,
#     genau 1 Bar je lokalem Datum
# Aggregation:
as_of = min(now_ts, fetched_at) - GRACE                  # ersetzt now_ts überall
```
- `3D` über das **lokale Handelsdatum** (`date.toordinal() // 3`, Offset passend zur Epoche) bilden, nicht über `t // 259200`.
- Im Legacy-Pfad die Datei-`mtime` als `fetched_at` verwenden.
- `5,35 * * * *` kann bleiben: EU-Bars kommen dann um `:35`, US-Bars um `:05`.

### P0-4: Fehlgeschlagener Versand bedeutet endgültigen Verlust
`seen_ids.add()` erfolgt vor dem Senden. Gibt `sender()` `False` zurück (429, Timeout), wird der Event trotzdem als gesehen gespeichert. Der 1h-Puffer wird ebenso geleert. Auch eine leere Empfängerliste nach einem Config-Fehler verbraucht alle Events.

**Fix:**
- Persistente Outbox je `(event_id, chat_id)`, vor dem Versand geschrieben.
- Zustellung erst nach Erfolg quittieren und nach jeder Nachricht speichern.
- 429 mit `retry_after` behandeln, höchstens ca. 1 Nachricht/s je Chat.
- Bei leerer Empfängerliste abbrechen, ohne den State zu ändern.

### P0-5: `seen_event_ids` wird alphabetisch gekürzt
`sorted(seen_ids)[-2500:]` entfernt zuerst `binance:…`, unabhängig vom Alter. Ab 2500 IDs werden neue Binance-Events sofort wieder vergessen und bei jedem Lauf erneut gesendet, solange sie frisch sind. Bei `1D` sind das bis zu ca. 144 Wiederholungen, bei `1W` ca. 1000.

**Fix:** `{event_id: first_seen_ts}` speichern und nach Alter kürzen (z. B. 120 Tage).

### P0-6: Fehlender oder defekter State löst eine Alert-Flut aus
Ohne State würden sofort **57 Einzel-Alerts** gesendet (73 frische minus 16 × `1h`).

**Fix:** Bei fehlendem oder unlesbarem State automatisch seeden, die defekte Datei sichern und eine Admin-Warnung senden.

### P0-7: Die Verifikation belegt die Bear-Seite nicht
`_pick()` stoppt nicht nach einem Treffer. Ablauf: 2 × `REG_BULL STARK` (AVGO, AMD), kein `HID_BULL STARK`, dann füllt „irgendein `HID_BULL`“ alle 12 Restplätze. Es fehlen Bear-Typen, `1h` und native Binance-Feeds.

**Fix:** `_pick(pred, limit=1)` mit `return` nach Erreichen des Limits.

**Abnahme:** mindestens 3 Beispiele je Typ, alle 6 TFs, mindestens 3 native Binance-Feeds, manuell gegen TV geprüft.

---

## P1: Wichtig

### Signalqualität

1. **ETH `1D` HID_BEAR (RSI 29,21 → 50,47) ist Rauschen.** Ein Swing-**Hoch** mit RSI 29 ist kein Momentum-Hoch. Der Docht kommt vom High, der RSI vom tiefen Close derselben Abverkaufskerze. Trotzdem ergibt die Formel bei gedeckeltem Preisterm Score 82, mit Trendbonus 92.
   - `HID_BEAR`: `r1 >= 40`; `HID_BULL`: `r1 <= 60`.
   - Pivot verwerfen, wenn der RSI mehr als 5 Punkte vom lokalen RSI-Extrem in `p-2 .. p+1` abweicht.

2. **NVDA:**

| TF | RSI | Urteil |
|---|---|---|
| `4h` | 47,97 → 57,48 | valide |
| `1D` | 42,87 → 46,23 | grenzwertig, nur Dashboard |

   Für Pushes `r2 >= 50` (`HID_BEAR`) bzw. `r2 <= 50` (`HID_BULL`) verlangen. Beide Funde haben dasselbe P2-Hoch (145,93) und gehören als TF-Konfluenz in eine Nachricht.

3. **„Trendfolge“ ohne Trend.** Bei `r2 <= 42` und Δ ≥ 4 kann `STANDARD` nur aus `trend_ok=False` folgen. Das trifft **6 der 12** `HID_BULL`-Samples: 7DZ, IFX, JNJ, BTAL, S&P 500, SPY. Der S&P erhält dennoch Score 96. Ohne `trend_ok`: Score auf 60 deckeln, kein Push.

4. **`STARK` ist für Hidden kaum erreichbar.** RSI ≤ 42 bei Close über EMA50 ist fast widersprüchlich. Das Selector-Verhalten zeigt: **0 `HID_BULL STARK`** unter 186 Funden. „Nur STARK“ schaltet diesen Typ also praktisch ab. Vorschlag: `r2 <= 50` (Bear `>= 50`), Δ ≥ 5, `trend_ok`.

5. **Score und Stufe widersprechen sich** (`STANDARD` 96, `STARK` 65). Die Stufe aus Score plus Pflichtkriterien ableiten.

6. **RSI nach P2 ist ungeprüft.** In `p2+1 .. p2+2` kann der RSI die Divergenz bereits aufheben. Bei `REG_BULL` dort `rsi >= r1` verlangen, übrige Typen analog.

7. **Sichtlinie:** Die Schulter-Ausnahme ist vertretbar, aber unbegrenzt. Bei kurzem Abstand kann die Linie deutlich durch die Nachbarkerze laufen. Schulter-Toleranz auf 0,25 ATR begrenzen. Der RSI-Check auf allen Zwischenbars ist richtig.

8. **Rumpfkerzen:** EU-Sessions ergeben 4+4+1 bzw. 8+1 Stundenkerzen. Bei Sample #12 (SPX.DE `4h`) liegen **P1 und P2** auf der 30-Minuten-Kerze ab 17:00 MEZ. Pivots auf Bars unter 50 % der Solldauer verbieten.

### Duplikate und Universum

9. **S&P/SPY:** `underlying_group` einführen (Index/ETF/Future, US-Aktie/EUR-Listing). Ein Alert je Gruppe, TF und Richtung, wenn P2 höchstens einen Bar auseinanderliegt.
10. **DAIEUR ausschließen:** Das Paar bildet im Kern EUR/USD plus Peg-Rauschen ab. Eine explizite Stablecoin-Liste verwenden, keine ATR-%-Schwelle, da diese auch echtes FX träfe.
11. **`event_id` ohne `p1_ts`:** Wechselt der beste Anker, entsteht sonst ein Doppel-Alert. Besser: `feed|tf|type|p2_ts`.

### TV-Parität und Daten

12. **Falsches Chart-Label:** `TRADEGATE:*` nutzt `.DE`-Daten (Xetra), `.P` nutzt Binance-Spot, `CME:BTC1!` nutzt BTCUSDT. Dochte und RSI weichen ab. Im Alert den tatsächlichen Feed nennen.
13. **FX/Futures `4h`/`8h`:** UTC-Buckets entsprechen nicht dem TV-Sessionstart (17:00/18:00 New York). Umstellen oder als abweichend kennzeichnen.
14. **Aktien `3D`:** Epoch-Buckets enthalten 1 bis 3 Handelstage. AVGO-P1 (Fr, 06.11.) ist eine reine Tageskerze. Gegen TV prüfen, bis dahin keine Parität behaupten.
15. **Session-Chunks per Index:** Eine fehlende 1h-Kerze verschiebt den Resttag. Nach `(lokale Zeit − Sessionstart) // 4h` gruppieren.
16. **Cache-Inkonsistenz:** Der Fetch behält Flat-Bars bei 24h-Assets, der Cache-Read entfernt sie immer. Überall `strip_flat_zero_vol=not is_24h`.
17. **Yahoo `1wk`:** Heute fällt `period1` zufällig auf einen Montag. Das Sample belegt daher keine stabile Wochenausrichtung. Auf Montag abrunden und den Wochentag testen.
18. **Warmup:** RSI, ATR und EMA sind rechnerisch in Ordnung. P1 ist aber ab Index 19 erlaubt, mit ca. 69 % Seed-Restgewicht. Bei abgeschnittener Historie P1 erst ab ca. Index 84 zulassen. `1d`-Lookback auf ca. 1500 Tage erhöhen, da `3D` nur ca. 150 Bars hat.

### Betrieb

19. **„Sofort“ stimmt nicht:** TTLs verzögern `1D`/`3D` um bis zu 4 h und `1W` um bis zu 12 h. Den Cache beim nächsten erwarteten Kerzenschluss plus Grace ungültig machen.
20. **Verdeckte Ausfälle:** `stale_cache` und zu kurze Reihen zählen als `ok`, Feed-Exceptions werden verschluckt. „Frisch“ misst Bars statt Uhrzeit. Fehlende Feeds namentlich loggen und Alerts bei veraltetem letzten Bar sperren.
21. **SVG-Kollision:** Der Dateiname enthält kein P2. Ältere Events überschreiben den Chart des neueren. `p2_ts` ergänzen und alte Dateien aufräumen.
22. **Präferenzen:** Eine defekte Datei setzt alle auf Default, der nächste Toggle überschreibt sie. Zudem erhalten nur `admin_chat_ids` Alerts. `/div` muss das anderen Nutzern anzeigen.
23. **Parallelläufe:** Einen globalen `flock` um den gesamten Lauf legen.

### Erwartetes Alert-Volumen

„Frisch“ umfasst drei Bar-Generationen (Alter 0–2), der Dauerbetrieb liegt also bei etwa einem Drittel je Kerzenschluss:

| TF | Frisch | ca. je Kerzenschluss | ca. je Tag |
|---|---|---|---|
| `4h` | 3 | 1 | 2–6 |
| `8h` | 8 | 2,7 | 5–8 |
| `1D` | 18 | 6 | 6 |
| `3D` | 10 | 3,3 | 1 |
| `1W` | 18 | 6 | 1 (gebündelt montags) |

Das ergibt grob **15–22 Einzel-Alerts pro Tag**, geschätzt aus nur einem Feiertags-Snapshot. Einzel-Alerts bleiben damit nach den Filtern praktikabel. Ab 10 neuen Alerts je Lauf den Rest bündeln.

---

## P2: Feinschliff

- **Zeitzone:** `MEZ` ist hart codiert und im Sommer falsch. Fix: `{"CET": "MEZ", "CEST": "MESZ"}[dt_de.tzname()]`, auch im Bündel-Titel.
- **Wochendatum:** EU-`1W` zeigt den Sonntag (IFX 22.11.2026), weil UTC statt Börsenzeit formatiert wird.
- **Alert-Text:** „Aktuell“ in „Letzter Schlusskurs“ ändern, P1/P2 als Kerzen-**Öffnung** kennzeichnen, TV-Link ergänzen.
- **Anker-Wahl:** Der Score bevorzugt große, weite Abstände. Bei ähnlichem Score den näheren P1 wählen.
- **Binance-Fallback:** Nur bei ungültigem Symbol auf Yahoo wechseln, nicht bei Timeout. Danach `provider` korrekt setzen.
- **RSI-Sonderfall:** Bei komplett flacher Reihe liefert der Code 50, TV nach meiner Kenntnis 100. Praktisch irrelevant.
- **SVG/XSS:** Der Renderer ist sauber, Freitexte sind escaped. Offen bleibt, ob `dashboard/index.html` JSON-Felder per `innerHTML` einfügt. SVGs atomar schreiben.

---

## Freigabekriterien

1. P0-1 bis P0-7 sind behoben.
2. **Replay-Test:** Läufe im 30-Minuten-Takt über mindestens 5 Handelstage mit aufgezeichneten Yahoo-Rohantworten. Kein ausgegebener Bar ändert sich später. Pflichtfälle: US-Schluss +5 min, Xetra-Schluss +5 min, 00:05 UTC mit altem 1D-Cache, Yahoo-Ausfall, Halbtag, DST-Wechsel.
3. **Dispatch-Tests:** 429, Absturz mitten im Versand, defekter State, leere Empfänger, mehr als 2500 IDs.
4. Das neue Verifikations-Sample ist gegen TV geprüft.
5. Danach `--seed-alerts`, ein `--dry-run` und erst dann den Cronjob aktivieren.

**Endverdikt: BEDINGT FREIGEGEBEN (nach P0-Fixes).** Bis zum bestandenen Replay-Test den Hinweis „0 % Repaint“ aus Alerts und Charts entfernen.
