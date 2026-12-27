# CRO-Audit: RSI-Divergenz-Simulation v2.1

**Urteil: Kein Echtgeld. Der Simulationskern ist sauber, die Signifikanzrechnung nicht.** Die Entries zeigen praktisch keine messbare Vorhersagekraft. 3D/1W ist eine ungeprüfte Hypothese, kein Edge.

**Prüfumfang:** Ich habe nur Report und Backtest-Code aus deiner Nachricht geprüft und nichts ausgeführt. `rsi_divergence_engine.py` und die Testdatei lagen mir nicht vor.

## 1. Methodik und Code

### Korrekt
- **Entry:** Der Open von `confirm_idx+1` mit ATR aus `confirm_idx` ist kausal.
- **Exits:** Gap-Check, SL vor TP und Trail/BE ab `k+1` sind korrekt und eher pessimistisch.
- **Accounting:** Teilverkäufe, Gap-Verluste über 1R und Kosten beider Seiten stimmen.
- **Überlappung:** `e_idx <= last_exit_idx` ist korrekt.
- **`END_OF_DATA`:** Mark-to-Market ist richtig, denn Weglassen würde lange Gewinner entfernen. Alle offenen Trades hängen aber am selben Schlusskurs.

### Mängel

| Schwere | Befund | Folge |
|---|---|---|
| **Hoch** | **IS/OOS-Leck zwischen Timeframes:** Das 1h-IS läuft bis 07.11.2026, das 1D-/3D-OOS beginnt im September 2025. | Die Siegerwahl nutzt Marktphasen, die anderswo als OOS gelten. |
| **Hoch** | **i.i.d.-Statistik** trotz korrelierter Assets und Timeframes | KIs zu eng, p- und q-Werte zu klein |
| **Hoch** | **Kurzes OOS:** 1h ca. 50 Tage, 4h ca. 66 Tage, 1W ca. 48 Wochen | Im Kern wird ein einziges Regime getestet. Bei 1W ist `MAX_HOLD=60` im OOS unerreichbar. |
| **Hoch** | **Detektor ungeprüft**, er läuft über die ganze Serie | Nutzt er spätere Pivots oder verschiebt sich der 3D-Anker, entsteht Lookahead. |
| Mittel | Kein Purging an der Split-Grenze | IS-Trades laufen ins OOS hinein. |
| Mittel | Finanzierung, Leihe, Funding und Stop-Slippage fehlen | 51 % der OOS-Trades sind Shorts, Spot-Crypto ist so nicht shortbar. |
| Mittel | Heutige Watchlist als Universum | Survivorship-Bias |
| Mittel | `FX & Futures` ist der Default für alles Unklassifizierte | Die Gruppe ist eventuell ein Mischtopf. |
| Mittel | „0 Ausfälle“ beweist wenig: Teilserien zählen als OK, Feeds mit Provider-Fallback verschwinden aus der Statistik, der Cache läuft nie ab. | Vollständigkeit ist nicht belegt. |
| Niedrig | `trend_aligned` ist bei fehlendem Wert `True` | Fehlende Daten werden verdeckt. |
| Niedrig | MaxDD summiert parallele 1R-Trades | 221R ist kein Portfolio-Drawdown. |

**STRUCT-Clamp:** Er ist kausal. Über 3,5 ATR liegt der Stop aber innerhalb der Struktur und ist kein Struktur-Stop mehr.

**FX-Kosten:** 8 bps je Seite sind für liquide Majors und Futures deutlich zu hoch. Bei 2 bps sinken die Kosten von 0,217R auf ca. 0,054R, und FX dreht von -0,117R auf ca. **+0,046R**. Das bleibt statistisch null. Der Gesamtschnitt stiege nur von -0,064R auf ca. **-0,034R**.

## 2. Einordnung der Ergebnisse

### Die Entries verhalten sich wie ein Münzwurf

| Ereignis (OOS, aufgelöste Trades) | Random Walk | ATR15 | STRUCT |
|---|---:|---:|---:|
| +1R vor -1R | 50,0 % | **50,4 %** | **49,7 %** |
| +2R vor -1R | 33,3 % | **33,6 %** | **31,9 %** |

Selbst **ohne Kosten** hat der IS-Gewinner nur +0,033R bei t ≈ 1,1. Die Kosten machen aus „kein Edge“ also einen Verlust, sie verdecken keinen starken Edge.

### Warum Pure Trail vorne liegt
`PURE_TRAIL` und `TP1_1R_BE_TRAIL` haben identische Stop-Pfade, daher auch identische Exit-Gründe. Der einzige Unterschied ist der halbe Verkauf bei +1R.

- Im Random Walk ist der Rest nach +1R im Mittel genau 1R wert, der Teilverkauf also neutral.
- Hier war er ca. **1,07R** (ATR15) bzw. **1,09 bis 1,10R** (STRUCT) wert.
- Der Trail lässt den rechten Rand offen, `FIXED_2R` und TP2 kappen ihn. Der Teilverkauf hebt die Trefferquote von 38 % auf 50 %, aber nicht den Erwartungswert.

Der Vorteil ist plausibel und in IS und OOS gleichgerichtet, beträgt gegenüber TP1+Trail aber nur ca. 0,02R. `PURE_TRAIL` ist die am wenigsten schlechte Variante.

### 0/14 netto positiv
**Ja, das ist ein klares Urteil gegen blindes Nachhandeln.** Es sind aber nicht 14 unabhängige Beweise, sondern ein Signalsatz mit 14 Exits. „OOS signifikant negativ“ ist ebenfalls nicht robust: Verdreifacht Korrelation die Varianz, fällt t von -2,2 auf ca. -1,3. Die Beweislast liegt aber bei der Strategie.

### 3D und 1W: interessant, nicht belastbar

| | 3D | 1W |
|---|---:|---:|
| Net-R | +0,149 | +0,237 |
| t / p (i.i.d.) | 1,5 / 0,13 | 1,65 / 0,10 |
| Unabhängige Haltefenster (bei ca. 10 Bars) | ca. 11 bis 16 | **ca. 5** |
| t mit Cluster-Korrektur (Annahme ρ = 0,1) | ca. 0,9 | ca. 1,0 |

- **Kosten erklären nur einen Teil:** Vom Abstand zu 1h sind es bei 3D ca. 48 %, bei 1W ca. 39 %. Der Rest ist Brutto-R und kann Regime oder Zufall sein.
- **1D widerspricht der Strukturthese:** Niedrige Kosten, n=801, fast derselbe Zeitraum wie 3D, trotzdem brutto **-0,033R**.
- **Keine doppelte Bestätigung:** 3D, 1W und beide Exit-Varianten teilen Assets und Marktphase.
- **Finanzierung fehlt:** Bei gehebelten Longs mit 6 % p.a. kostet das grob 0,09 bis 0,13R (3D) bzw. 0,18R (1W). Das wäre der Großteil des Vorteils.
- **Die IS-Werte für 3D/1W fehlen im Report.** Das ist die wichtigste fehlende Zahl.

### Untergruppen
- **`HID_BULL`:** Der q-Wert gilt nur netto. Brutto sind es -0,060R bei t ≈ -1,0. Umdrehen hilft nicht, denn die Kosten von 0,098R sind größer. Schon eine Varianzverdopplung durch Korrelation kippt die Signifikanz.
- **Bear vs. Bull:** Brutto +0,095R gegen -0,031R, i.i.d. t ≈ 2,1, bei doppelter Varianz ca. 1,5. Das passt eher zur Marktrichtung im OOS als zu einem Divergenz-Effekt. Nur `REG_BEAR` ist netto positiv (+0,013R), also faktisch null.
- **`STARK` vs. `STANDARD`:** +0,033R, t ≈ 0,55. Der Score trennt nicht nachweisbar.
- **`trend_aligned`:** +0,066R, t ≈ 1,1. Plausibel, aber unbewiesen und selbst dann netto negativ.

### Unit-Tests
7/7 OK ist notwendig, aber kein Beleg für einen Edge, die Kausalität des Detektors oder die Statistik.

## 3. Handlungsempfehlung

**Nur als visuelles Kontext-Werkzeug nutzen.** Eine Divergenz sollte weder einen Trade auslösen noch die Position vergrößern. 1h-Alarme würde ich abschalten und 1h bis 1D nicht weiter optimieren. Für 3D/1W lohnt genau **ein** vorab festgelegter Abschlusstest:

1. **IS-Werte für 3D/1W ausgeben.** Sind sie nicht positiv, ist das Projekt beendet.
2. **Prefix-Test des Detektors:** Signale auf `bars[:t]` müssen mit denen der vollen Serie bis `t` identisch sein, ebenso die 3D-Kerzengrenzen.
3. **Hypothese einfrieren:** 3D+1W gemeinsam, `ATR15__PURE_TRAIL_2ATR`, alle Typen. `trend_aligned` nur als einzige Nebenhypothese.
4. **Unverbrauchte Daten:** Aktien, FX und Futures aus Tagesdaten **vor Juli 2017**, möglichst mit delisteten Titeln. Der Zeitraum ab September 2025 ist verbraucht, Crypto ab 2023 laut Projektnotiz ebenfalls.
5. **Gemeinsamer Kalender-Split** für alle Timeframes, mit Purging über die maximale Haltedauer.
6. **Placebo:** 1.000 Läufe mit Zufallsentries, gleich in Asset, Timeframe, Richtung und Zeitraum, bei identischen Exits.
7. **Cluster-robuste Statistik:** Block-Bootstrap über ganze Kalenderblöcke mit allen Assets, Blocklänge mindestens eine typische Haltedauer.
8. **Reale Kosten** je Instrument, inklusive Finanzierung und Stop-Slippage.

**Stichprobe:** Für +0,15R auf 3D (80 % Power) braucht ihr ca. 870 unabhängige Trades, mit Cluster-Effekt eher **2.200**. Bei ca. 200 pro Jahr geht das nur über tiefe Historie.

### Freigabe nur, wenn alles erfüllt ist
- Die Untergrenze des cluster-robusten 95%-KI liegt netto über 0.
- Das Signal schlägt das Placebo mit p < 0,01.
- Das Ergebnis bleibt bei doppelten Kosten positiv.
- Es ist in den meisten Teilperioden positiv und hängt nicht an einer Assetklasse.
- Danach folgen mindestens 12 Monate Paper-Trading als Prüfung der Umsetzung, nicht als Edge-Beweis.

Scheitert ein Punkt, wird verworfen und nicht nachoptimiert. Ich rechne eher mit einem Scheitern, denn Trefferquoten so nah am Random Walk sprechen gegen einen verborgenen Edge.
