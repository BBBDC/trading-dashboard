## CRO Final Sign-Off Check: Exp 1-4

**Prüfbasis:** nur der eingefügte Bericht. Ich habe hier keinen Dateizugriff; Audits, JSONs, Code und `freeze_hash` sind nicht gegengeprüft.

**1. Holm-Bonferroni: korrekt.**
- Reihenfolge und Schwellen stimmen. Exp 4 besteht, bei Exp 1 stoppt das Verfahren (`0,036645 > 0,0167`), damit scheitern Exp 3 und 2 automatisch.
- Holm-adjustierte p-Werte: `0,0011 / 0,1099 / 0,4216 / 0,6113`.
- Die Drift-Korrektur ist nicht entscheidungsrelevant: Auch `0,020722` wäre gescheitert.
- `t = 1,79`, die Permutations-p-Werte (`k/1001`), `49/102` und die `113 %` sind mit den Berichtszahlen vereinbar.

**2. Auflagen: im Ton ehrlich, Vollständigkeit nicht bestätigt.**
Die Kernvorbehalte sind klar benannt. Ob alle Auflagen unverfälscht übernommen sind, kann ich ohne die vier Audit-Texte nicht bescheinigen. Zu korrigieren:
- **Exp 1, Endpunkt:** `p_1` testet `W−U` minus A1-Kosten, nicht `W−E`. Richtig wäre: „`W−E` war kein Primär-Endpunkt, und auch der Primär-Endpunkt ist gescheitert.“
- **Exp 1, Shorts:** „bestätigte“ ist zu stark. `p = 0,079` heißt „nicht nachgewiesen“, nicht „widerlegt“.
- **Exp 1, Kosten:** „halbiert die Handelskosten“ ist im Bericht nicht belegt. Zahl ergänzen oder streichen.
- **Exp 2:** „reine Parameter-Diversifikation“ ist eine Deutung. `p = 0,116` belegt nur fehlenden Nachweis.
- **Exp 4:** „`−0,7 % p.a.` unter T-Bills“ ist doppelt verneint; richtig: „`0,7 % p.a.` unter“. In der Monitor-Regel fehlen die Handelskosten.
- **Fazit:** „einzige aktive Live-Beobachtung“ auf `strategy_evo_lab` begrenzen, denn die Git-Historie nennt auch Pilot-Pausen (INTC/45C/AMT). Zeitskalen-Transfer und OOS-Schleifen als Befunde außerhalb von Exp 1-4 kennzeichnen.

**3. 🟡 CRO SIGN-OFF: MIT AUFLAGEN ERTEILT**
- **Freigegeben:** Holm-Auswertung und alle vier Kapitalurteile, also **0 € live** und keine Nachoptimierung auf diesen Daten.
- **Vor der Archivierung:** Textkorrekturen umsetzen, Addenda gegen `OPUS_AUDIT_EXP1..4.md` abgleichen und alles committen. Laut Git-Status zu Sitzungsbeginn waren Skripte, Ergebnisse, Tests und Audits noch untracked.
- `OPUS_FINAL_SIGNOFF_EXP1_TO_4.md` existierte da bereits. Die Datei darf nicht mehr bescheinigen als dieses Votum.
