# CRO-Review Experiment 1: bestanden mit Vorbehalt, keine Promotion

**Prüfumfang:** Ich habe nur das JSON geprüft, weder Skript noch Pre-Registration-Text. Was nur der Code belegt, ist unten als offen markiert.

## 1. Technik und Methodik

**Aus dem JSON nachgerechnet, in Ordnung:**
- **Identitäten:** `W-L = W-U + U-L` und `W-E = W-U + U-E` gehen auf, ebenso die Kalenderjahre (2.493 Tage, gewichtet 2,73 %).
- **Kosten:** Rückgerechnet ca. 5 bp je Umsatz, 50 bp Leihe auf Aktien und ca. 25 bp auf ETFs. 2× verdoppelt alles.
- **XLC:** Die Zahl aktiver ETF-Tage passt zu einem Einstieg am 02.07.2018, also kausal (Annahme: SPY zählt mit).
- **`Open[t+1]`:** Kein Hinweis auf ein Timing-Artefakt.

**Mängel und offene Punkte:**
1. **Drift (wichtigster Punkt):** Ein ETF-Umsatz von 0,062 p.a. ist für echtes monatliches Rebalancing zu niedrig. Mit dem Neutralitätsfehler von 1e-16 deutet das auf konstante Gewichte hin, also implizites, unbezahltes Tages-Rebalancing.
   - Bis `p = 0,025` bleiben nur **ca. 11 bp α p.a.** Puffer. Rund 25 % höhere Kosten verbrauchen ihn.
2. **Newey-West:** `t_NW = 2,04` liegt über dem einfachen t aus IR·√T (ca. 1,93, `p ≈ 0,027`). NW macht das Ergebnis hier also stärker. Es gilt der registrierte Wert, aber er ist fragil. Die Lag-Zahl 21 steht nicht im JSON.
3. **Bias-Isolation nur teilweise:** `U-E` fängt den Niveau-Bias des Panels ab. Nachträglich ausgewählte Dauergewinner können auch `W-U` aufblähen.
4. **Total Return:** Aktien und ETFs müssen gleich dividendenbereinigt sein, sonst ist `U-E` und damit A1 verzerrt. `W-U` ist davon nicht betroffen.
5. **Provenienz:** Laut Git-Status zu Sitzungsbeginn waren Skript und Ergebnis nicht committet. Im JSON fehlen Code-/Daten-Hash, Panelgröße, NW-Lags und Kostenparameter.

## 2. Inhaltliche Bewertung

**`W-U` (primär): positiv, aber schwach belegt**
- **Kein unabhängiger Test:** `W-U` korreliert brutto mit ca. **0,92** mit dem bereits bekannten Sleeve B. Die Pre-Registration schützt die Zerlegung, nicht die frühere Auswahl von Sleeve B.
- **Konzentration:** 2020 liefert ca. 40 % des Gesamtertrags, 2020 und 2026 zusammen ca. 63 %. Ohne 2020 bleiben ca. 1,8 % p.a., ohne beide ca. 1,3 %. 2021–2023 war mit ca. −0,9 % p.a. negativ.
- **Leave-One-Sector-Out:** 9/9 positiv ist ein schwacher Test, weil sich die Stichproben stark überlappen. Ohne COMM_MEDIA ist `p = 0,0503`.
- **20-Jahres-Panel:** Netto nur +0,81 % (`t = 0,83`). Das ist keine Replikation, wegen des kleinen, anderen Panels aber auch keine Widerlegung.

**A1 (`W-E`): SR 0,855 nicht als Erwartungswert verwenden**
- Gut ein Viertel des Nettoertrags (1,01 von 3,75 Prozentpunkten) stammt aus `U-E`, also nicht aus dem Signal.
- Setzt man den `U-E`-Ertrag auf null, bleibt **SR ≈ 0,62**, gegenüber 0,51 für Sleeve B. Dieser Vorsprung ist nicht auf Signifikanz getestet.
- `U-E` korreliert mit `W-U` ca. −0,34. Ein Teil der niedrigen Volatilität ist also ein Size-/Gewichtungseffekt und kann kippen.

**Short-Bein (`U-L`): trägt seine Kosten nicht verlässlich**
- Brutto ist es nicht wertlos (α +2,51 %, `p = 0,027`), netto reicht es nicht (`p = 0,079`). Im 20-Jahres-Panel ist es null.
- Zulässig ist: „Der Netto-Beitrag ist nicht belegt.“ Nicht zulässig ist: „Alles Alpha liegt im Long-Bein.“ Der Unterschied der Beine wurde nicht getestet.
- **Korrektur:** `t = 1,41` gehört zum α von +1,84 %, nicht zur Rendite von +1,52 %.

## 3. Zwischenurteil

**Status: `PENDING_HOLM`.** Alle Nicht-Holm-Gates sind laut JSON bestanden, vorbehaltlich der Drift-Prüfung.

**Holm:** `p_1 = 0,0207` verfehlt 0,0125 und 0,0167. Exp 1 besteht nur, wenn **mindestens zwei** der drei übrigen Experimente kleinere p-Werte haben und die Schwellen 0,0125 bzw. 0,0167 einhalten. Sonst ist Exp 1 nicht signifikant.

**Vor Exp 2 erledigen:**
1. Skript, JSON und Audit unverändert committen, mit Code- und Daten-Hash.
2. Drift, Total Return und NW-Lags im Code prüfen. Bei einem Bug die Korrektur als Abweichung dokumentieren und **beide** p-Werte berichten.
3. Keine neuen Varianten von Exp 1. Den Split 2007–2016 / 2017–2026 des 37er-Panels nur deskriptiv nachreichen.

**Für einen späteren Shadow-Kandidaten A1:**
- **Planwert:** `W-U` netto 1–2 % p.a., SR ca. 0,2–0,45 (meine Risikoannahme, keine Schätzung aus dem Test).
- **Messung:** W, U, L und E getrennt loggen. Erfolg an `W-U` messen, nicht an `W-E`.
- **Universum:** Vorab einfrieren, Änderungen nur point-in-time, Delistings einrechnen.
- **Umsetzung:** Echte Drift, reale Leihsätze und Dividenden auf ETF-Shorts verbuchen.
- **Parallelbetrieb:** A1 läuft neben dem eingefrorenen Sleeve-B-Tracker und ersetzt ihn nicht.
- **Aussagekraft:** Selbst bei IR 0,61 braucht `t = 1,65` gut 7 Jahre. Der Shadow prüft also Umsetzung und Kosten, **nicht das Alpha**. Abbruchregeln vorab festlegen.

**Fazit:** Die Zerlegung ist nützlich, und der ETF-Hedge ist ein plausibler Ersatz für das teure Short-Bein. Ein eigenständiger Alpha-Nachweis ist das nicht. **Kein Kapital und kein Shadow-Start vor Abschluss von Exp 4.**
