# CRO-/Security-/Execution-Audit: `hl_f01_adapter.py`

**Prüfbasis:** Statische Prüfung des eingefügten Quellcodes plus Test- und Smoke-Output. Ich habe nichts ausgeführt. **Nicht eingesehen:** `OPUS_AUDIT_HL_H1_FORENSIC.md`, `OPUS_AUDIT_HYPERLIQUID_ROADMAP.md`, `engine.py`, `config.py`, Testquellcode. Maßstab sind daher die Anforderungen aus deiner Checkliste, nicht der Wortlaut der Dokumente. Aussagen zum HL-Protokoll stammen aus meinem Wissen über das offizielle Python-SDK und sind auf Testnet zu verifizieren.

**Aussagekraft des Smoke-Tests:** `days_processed_now: 0`. Die Phasen 1–4 und `fundingHistory` liefen noch nie gegen echte HL-Daten.

## Ergebnis je Prüfpunkt

| # | Prüfpunkt | Ergebnis |
|---|---|---|
| 1 | Mainnet-Lock | Weitgehend erfüllt; Lücken bei Redirects und Env-Filter (P1-7) |
| 2 | Rundung / Wire-Format | **Erfüllt** |
| 3 | cloid + WAL | **Nicht erfüllt** (P1-2, P1-3) |
| 4 | reduceOnly / 1x / Halt | reduceOnly erfüllt; Leverage und Stop-Absicherung lückenhaft (P1-4, P1-5) |
| 5 | Risk-Limits | Im Dry-Run vorhanden; Folgefehler nach Sperren (P0-1), Bypass (P1-8) |
| 6 | Anti-Lookahead / Funding | **Erfüllt**; Replay-Parität fehlerhaft (P0-1) |
| 7 | Parität / L2 / Gate | **Nicht erfüllt** (P0-2, P0-3, P1-9) |
| 8 | Signatur / Live-Wiring | **Nicht erfüllt** (P1-1, P1-6) |

---

## P0: Blocker vor Commit/Cronjob

### P0-1: Replay-Parität erzeugt nach jeder Sperre einen falschen Reconcile-Halt
**Ort:** `_step_hl_dryrun_one_day`, Phase 4

Die Engine wird immer ungebremst ab `anchor_day` simuliert. Übersprungen wird der Vergleich nur **am Sperrtag selbst**.

- Tag D: Der Entry wird durch Daily-Loss-Block, Halt, vollständigen Gross-Cap oder Min-Notional unterdrückt. Die Engine steigt ein.
- Tag D+1: Die Sperre ist weg, der Vergleich läuft. Engine = long, Dry-Run = flat, also `ENGINE_PARITY_MISMATCH`.
- Folge: `reconcile_halted=True` und `unexplained_position_deviations += 1`. Dieser Zähler wird nie zurückgesetzt, das Gate ist bis zum Re-Init tot.
- Nach `unlock-kill-switch` wiederholt sich das, solange die Engine eine im Halt eröffnete Position hält. Der Unlock ist damit faktisch unbrauchbar.

**Fix:** Divergenz pro Coin persistieren und erst wieder vergleichen, wenn beide Seiten flat sind.

```python
# Phase 2: JEDES durch Halt/Block/Cap/max_conc/Min-Notional unterdrückte Signal
diverged.add(coin)          # persistiert als state["parity_diverged_coins"]

# Phase 4: täglich ausführen, auch im Halt
if coin in diverged:
    if ref_open_dir == 0 and live_open_dir == 0:
        diverged.discard(coin)
    continue
```

**Pflichttests:** Block → Entry unterdrückt → Folgetag ohne Fehlalarm; DD-Halt → Unlock → kein Re-Halt.

### P0-2: Das 30-Tage-Gate zählt ungeprüfte Tage als „clean“
**Ort:** `_step_hl_dryrun_one_day`, `get_adapter_status`, `sync_dry_run`

- `consecutive_clean_reconcile_days` steigt auch bei `SKIPPED_GUARD_OR_CAP`. Ein per DD-Kill-Switch gestoppter Adapter sammelt so 30 „saubere“ Tage.
- `gate_passed` prüft weder `halted` noch `reconcile_halted` noch `mode`. `REPLAY_BACKDATED`-Tage zählen mit.
- `BINANCE_CACHE_MISSING_OR_STALE` gilt nicht als unexplained. Das Gate kann **ohne einen einzigen gültigen Binance-Vergleich** bestehen.
- Läuft der Cron vor dem Binance-Sync, wird der Stale-Status per Dedup-Key **endgültig** gespeichert und nie nachgeholt.
- Tage mit `model_fallback`-Funding zählen als clean.

**Fix:** Den Zähler erst in `sync_dry_run` **nach** der Signalparität fortschreiben. Clean ist ein Tag nur, wenn alles gilt:
- Engine-Check für alle nicht divergierten Coins ausgeführt, kein Halt
- 5/5 Binance-Vergleiche vorhanden
- kein Funding-Fallback bei offenen Positionen
- `mode == "PROSPECTIVE_DRY_RUN"`

Stale-Zeilen nicht final deduplizieren, sondern nachholen. `gate_passed` zusätzlich an `not halted and not reconcile_halted` binden.

### P0-3: `EXPLAINED_VENUE_PRICE_BOUNDARY` ist eine Tautologie
**Ort:** `check_binance_hl_signal_parity`

Sei a = HL-Close − HL-Schwelle und b = BN-Close − BN-Schwelle. Liegen die Venues auf verschiedenen Seiten, haben a und b entgegengesetzte Vorzeichen (oder einer ist 0). Dann gilt:

|a| + |b| = |a − b| ≤ |ΔClose| + |ΔSchwelle| = `spread_bps`

`min(|a|,|b|) <= spread_bps + 5` ist also **immer wahr**, sobald `hl_side != bn_side`. Auch ein um 20 % falscher HL-Close würde als „erklärt“ gelten. `UNEXPLAINED` entsteht nur noch, wenn die Rohschwellen übereinstimmen.

**Fix:** Absolute, vorab registrierte Obergrenzen für `close_diff_bps` und die Schwellendifferenz; darüber immer `UNEXPLAINED`. Startvorschlag: 25 bzw. 50 bps (Smoke-Werte beim Close: 2,8–6,5 bps). Eine große Close-Differenz auch bei gleichem Signal (`MATCH`) flaggen.
**Pflichttest:** 5 % Preisfehler mit Signalflip muss `UNEXPLAINED` ergeben.

---

## P1: Vor Testnet-Live-Orders

### P1-1: Signaturformat: `v` ist ein String
`"v": str(int(signed.v))` weicht vom SDK ab, das einen **Integer** (27/28) sendet. Die Orders dürften bereits an der Deserialisierung scheitern.
**Fix:** `"v": int(signed.v)`.

**Übereinstimmend mit dem SDK:** Msgpack-Key-Reihenfolge (`type/orders/grouping`, `a,b,p,s,r,t,c`, Trigger-Felder), Nonce als 8 Byte Big-Endian, `0x00` ohne Vault, Domain/chainId 1337, `r`/`s` als ungepolsterter Hex.
**Pflichttest:** Golden-Vector gegen das offizielle SDK. Kein aufgeführter Test deckt eine echte Signatur ab.

### P1-2: WAL verhindert Duplikate nicht zuverlässig
**Ort:** `_submit_order_idempotent`

- **`REJECTED`/`CANCELLED` fallen bis zum erneuten Dispatch durch**, ohne vorher `PENDING_SEND` zu schreiben. Rejected → Retry gefüllt → Crash vor dem Update → WAL sagt weiter `REJECTED` → **dritter Versand, doppelte Position möglich**.
- **Race:** `get()` und `record_pending()` sind nicht atomar, und der Rückgabewert von `record_pending()` wird ignoriert. Zwei Prozesse können beide senden.
- **Fail-open:** `_reconcile_cloid_on_exchange` schluckt alle Exceptions. „API nicht erreichbar“ sieht aus wie „Order existiert nicht“, und bei neuem oder verlorenem WAL wird gesendet.

**Fix:** Atomares `claim(cloid)` mit `created`-Flag; Retry nur mit neuer `seq` und neuem WAL-Eintrag; dreiwertiges Ergebnis `FOUND / NOT_FOUND / UNKNOWN`, wobei `UNKNOWN` nie sendet. Zusätzlich das Verzeichnis nach dem Rename fsyncen.

### P1-3: Orderstatus wird falsch interpretiert
- Jeder Status außer `filled`/`*cancel*` wird `OPEN_RESTING`, **auch `rejected` und `triggered`**. Ein abgelehnter Stop gilt dann als aktiv.
- `filled` ignoriert `totalSz`; IOC-Teilfills gelten als voll.
- Exits haben kein `seq`: Nach einem Teilfill wird der Rest an diesem Tag nie geschlossen.

**Fix:** Explizite Statustabelle, Unbekanntes führt zum Halt. Gefüllte Menge speichern, Rest-Exit mit `seq+1`.

### P1-4: Positionen können ohne wirksamen Stop bleiben
- **SL-Limitpreis = Triggerpreis:** Das SDK-Beispiel setzt `p` deutlich jenseits des Triggers. Wirkt `p` als Limit, füllt der Stop bei einem Gap nicht. **Fix:** `p` etwa 10 % aggressiver als `triggerPx`, regelkonform gerundet; auf Testnet verifizieren.
- **SL in `PENDING_SEND`** endet in `needs_manual_check` ohne Eskalation. **Fix:** begrenzter Retry mit neuer `seq` (reduceOnly begrenzt den Schaden), sonst Position schließen und Alarm.
- **Entry und SL sind nicht atomar.** Ein Crash dazwischen lässt die Position nackt. **Fix:** Grouping `normalTpsl` oder Recovery, die als Erstes fehlende Stops setzt.
- **`_is_protective_order` ist zu weit:** Take-Profits und Reduce-Only-Limits zählen als Stop. **Fix:** Für `MISSING_PROTECTIVE_REDUCE_ONLY_STOP` SL-Typ, Seite, Größe und Triggerpreis prüfen.

### P1-5: Executor-Guards sind fail-open
- Die Antwort von `ensure_isolated_1x_leverage` wird ignoriert. Bei `status: "err"` folgt der Entry trotzdem, eventuell cross oder mit höherem Hebel.
- `halted`, `reconcile_halted` und `daily_loss_blocked` haben Default `False` und kommen vom Aufrufer.
- `weight` und `size` sind unabhängig, der Gross-Cap prüft nur `weight`. **NaN passiert den Vergleich.**

**Fix:** Leverage-Antwort zwingend `ok`; Guards aus `state.json` lesen; Gewicht aus `size * px / Equity` selbst berechnen; nicht-endliche und negative Werte ablehnen.

### P1-6: `sync_testnet` ist nicht verdrahtet und beschädigt den Dry-Run-State
- `--execute-live-testnet` sendet **keine einzige Order**. Entry, SL, Exit und `cancel_non_protective_orders` werden nirgends aufgerufen; `TESTNET_LIVE_CONNECTED` ist irreführend.
- Mainnet-Dry-Run-Positionen werden mit dem leeren Testnet-Konto verglichen. **Die erste Dry-Run-Position in einem auf Testnet gelisteten Coin löst einen falschen Halt aus** und verdirbt das Gate. Das gilt auch für `reconcile --check-testnet`.
- **Lost Update:** Der State wird ohne Lock gelesen und nach Netzwerkaufrufen zurückgeschrieben. Ein paralleler `sync-dry-run` wird überschrieben.
- **Deadlock-Falle:** `OrderIntentStore` nutzt denselben `flock`. Ein Aufruf aus einem bereits gelockten Block blockiert sich selbst.

**Fix:** Eigener `testnet_state.json` mit eigenem Lock, eigenen Positionen und Zählern. **Bis dahin beide Befehle nicht ausführen, auch nicht per Cron.**

### P1-7: Lücken in der Security-Firewall
- `requests.post` **folgt Redirects**; die Allowlist prüft nur die Ausgangs-URL. Das Risiko ist begrenzt (Signaturen mit `source="b"` sind für Testnet), der Hard-Lock gilt aber nicht auf Transportebene. **Fix:** `allow_redirects=False` und jeden Status ≠ 200 ablehnen (`raise_for_status` wirft bei 3xx nicht).
- Der Env-Filter übersieht z. B. `HL_SECRET_KEY`, `HL_AGENT_PRIVATE_KEY`, `HYPERLIQUID_API_SECRET`, `MAINNET_HL_KEY`. **Fix:** Logik umkehren: jede HL-/Hyperliquid-Variable mit KEY/SECRET/SEED/MNEMONIC/PK verbieten, außer `HL_TESTNET_AGENT_PRIVATE_KEY`.
- Prüfen, dass die Agent-Adresse ≠ Account-Adresse ist, damit kein Master-Key verwendet wird.

### P1-8: Kill-Switch umgehbar, Abweichungen ohne Halt
- `init --overwrite` löscht einen Halt **ohne `--confirm` und `--reason`** und archiviert auch das WAL. **Fix:** Bei aktivem Halt oder offenen Intents verweigern bzw. dieselben Pflichtangaben wie beim Unlock verlangen.
- `UNEXPLAINED_SIGNAL_MISMATCH` erhöht nur einen Zähler. Nach Prüfpunkt 5 muss er neue Entries stoppen.
- `reconcile_with_shadow_paper` meldet `MATCH` bei ungleichen Tagen (Smoke: 20261226 vs. 20261227). **Fix:** `DAY_MISALIGNED` ausweisen.

### P1-9: L2-Audit misst Trades zum falschen Zeitpunkt
Entries zum Open von Tag D werden erst nach Tagesschluss verarbeitet. `TRADE_ACTUAL` misst das Orderbuch also **mindestens 24 h zu spät**.
**Fix:** Kurz nach 00:00 UTC die aus dem letzten Close anstehenden Entries und Exits proben. Das 2-%-Tageslimit wird ebenfalls nur am Tagesende geprüft; für Testnet ist ein Intraday-Monitor nötig.

---

## P2: Hinweise

- **Cron-Zeit:** Nicht direkt um 00:00 UTC starten, sondern ab ca. 00:10 und **nach** dem Binance-Shadow-Sync. Sonst drohen nicht finale Kerzen und ein fehlendes 24:00-Funding.
- **Funding:** 20 von 24 Stunden werden unskaliert akzeptiert. 24 verlangen oder die Lücke protokollieren. An Stop-Tagen wird das volle Tagesfunding gebucht, bei Shorts eventuell als zu hohe Gutschrift.
- **Offline-Modus:** Fehlende Metadaten fallen still auf `sz_decimals=5` zurück. Bei XRP (real 0) wird der Stop dadurch auf eine Dezimalstelle gerundet. Besser abbrechen und Offline nie in den Produktions-State schreiben.
- **Crash-Konsistenz:** Logs werden vor dem State geschrieben. Nach einem Crash dazwischen fehlen Paritätszähler, auch `unexplained`. Zähler aus dem Log ableiten; abgerissene JSONL-Zeilen behandeln.
- **L2-Fehler:** Eine Exception bricht den Sync vor Shadow-Reconcile und Staleness-Prüfung ab. Pro Coin abfangen. `book_exhausted` und Maximalwerte ins Gate aufnehmen, nicht nur Mittelwerte.
- **Replay-Parität** vergleicht nur die Richtung. Entry-Preis, Stop und Exit-Tag ergänzen.
- **Dry-Run-Client:** `sync_dry_run` akzeptiert auch die Testnet-Info-URL. Auf `MAINNET_INFO_URL` festlegen.
- **CLI:** `--dry-run-orders` ist wirkungslos. Als exklusive Gruppe mit `--execute-live-testnet` definieren.
- **Nonce:** Streng monoton vergeben. **Action-Allowlist:** nur `order`, `cancel`, `updateLeverage`.
- **cloid:** Umgebung und Init-Epoche aufnehmen, sonst werden nach Re-Init alte Orders desselben Tages adoptiert.
- **Halt-Cancel:** Unbekannte Coins werden als „protective“ gezählt; Trigger-Entries ohne reduceOnly bleiben stehen.
- **Gross-Limit:** Gilt nur beim Entry auf Basis des Einstiegsgewichts, nicht mark-to-market.

---

## Auflagen

**Vor Commit und `sync-dry-run`-Cron:**
1. P0-1 bis P0-3 mit den Pflichttests beheben.
2. Volle Suite grün (56/56 plus neue Tests), Freeze-Hash unverändert `d780c0b78c9c0fda...`.
3. Online-Replay mit zurückdatiertem Anchor in **separatem `--state-dir`**, das mindestens einen Entry, einen Exit und echtes Funding durchläuft.
4. Danach den Produktions-State neu initialisieren; der 30-Tage-Zähler beginnt bei 0.

**Vor Testnet-Live-Orders:** alle P1-Punkte plus erneutes Audit der Order-Orchestrierung.

**Mainnet-Kapital:** bleibt **LOCKED**. Auch ein bestandenes Gate ersetzt kein neues Ruling.

## Verdikt: **BEDINGT FREIGEGEBEN (nach P0-Fixes)**

Die Freigabe gilt **ausschließlich** für den Mainnet-Read-Only-Dry-Run. Im geprüften Code habe ich keinen direkten Pfad zu Mainnet-Orders gefunden. Die Testnet-Order-Ausführung ist **nicht freigegeben**.
