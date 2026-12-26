# Audit Runde 1

Grundlage ist nur der Bericht. Code, Rohdaten und Unit-Tests habe ich nicht geprüft.

**Kernbefund:** „F01 Donchian, 3/3 OOS“ ist falsch. In `crypto_1d_v2` wählten alle drei Outer Folds **F03**, nie F01. Der nested OOS-Wert von +0,704 stützt die Suchprozedur und F03, nicht den Champion.

## 1. Validität des Labors

**Das Gesamturteil hält: viermal STAGE_C ist richtig.** Mehrere Einzel-Gates trennen aber schlecht:

| Gate | Befund | Folge |
|---|---|---|
| G1 | 1h besteht mit SR_α +0,019 | Schwelle praktisch wirkungslos; Champion-Identität ungeprüft |
| G3 | 4/4 bestanden, auch US mit negativem SR_α bei 1,5x Kosten | Schlägt nur ein kostenbelastetes Placebo; Selektion offenbar nicht mitsimuliert |
| G5 | Bester PBO (0,010) beim Verlierer 1h | Misst Rangstabilität, nicht Profitabilität |
| G6 | Einziger Pass: US mit SR_α **-0,112** | Relativer Floor (-0,524) belohnt schwache Champions |
| DSR | 1d 0,0015 trotz G2-p 0,44; 4h höher trotz kleinerem SR | Einheiten und Trial-Varianz prüfen |

**Kalibrierung**
- 0/8 Falsch-Positive begrenzen die Fehlerrate nur auf **≤ 31 %** (95 %, einseitig).
- 4/4 bei OOS-SR ≈ 7 belegt keine Power im relevanten Bereich von 0,5 bis 1,5.

**Anti-Overfitting:** Im Ergebnis wirksam, getragen vor allem von G2.

**Anti-Starvation:** Funktioniert. Es gibt 47 bis 384 Episoden pro Jahr, und die Crypto-Champions haben keine Filter. Die Evolution war damit aber faktisch eine Parametersuche über wenige Familien.

**Selektorfehler:** US krönt einen Champion mit negativem SR_α, 1h einen nicht zulässigen. Bei 1h hat F07 zudem die höhere Fitness (+0,534 gegen -0,071). Das ist zu klären. Korrekt wäre in beiden Fällen `NO_CHAMPION`.

## 2. Crypto 1d und 4h

### 1d: plausible Hypothese, kein nachgewiesener Edge

**Dafür**
- Das Plateau (+1,118) liegt nahe am Peak (+1,187).
- 2x Kosten werden verkraftet (+0,482R).
- Long und Short sind in beiden Zeiträumen positiv.

**Dagegen**
- F01 schlug als Gen-0-Baseline das Placebo **nicht** (p = 0,18 / 0,31). Der SR_α stieg erst durch Optimierung von +0,245 auf +1,187.
- F01 und F03 liegen im Archiv nur 0,08 SR auseinander, bei einem Standardfehler um 0,45. Die Championwahl ist statistisch ein Münzwurf.
- G2 mit p = 0,44 ist kein knapper Fehlschlag: In 44 % der Nullwelten ist der beste Trial mindestens so gut.
- 2023–2026 ist bereits gesehen. SR_α +0,590 ergibt selbst ohne diesen Abzug nur t ≈ 1,1 bis 1,2.

F03 hat die konsistentere Beweiskette: Gen-0-Placebo bestanden, 3/3 Folds gewählt und positiv. Allerdings ist C1 mit +0,013R fast null, der Short-Beitrag ist schwach, und eine Replikation 2023+ fehlt im Bericht.

### 4h: schwächer als 1d
- Der Fold-SR fällt monoton: +1,748 → +0,697 → -0,184. Der einzige Fold mit der Champion-Zelle (F01 SWING) ist der negative.
- Replikation: SR_α +0,267, Short -0,041R, MaxDD 27,4 %. Das ist von null nicht unterscheidbar.
- PBO 0,238 und G2-p 0,53 fallen ebenfalls durch.

### Statistische Grenze bei 5 Jahren
Näherung: SE(SR) ≈ 1/√T, also rund 0,45.

| Frage | Erforderlich |
|---|---|
| Ein präregistrierter Test, 5 % einseitig | beobachteter SR ≥ 0,74 |
| Derselbe Test mit 80 % Power | wahrer SR ≥ 1,11 |
| 361 unabhängige Trials (Bonferroni) | beobachteter SR ≥ 1,6 |
| Wahrer SR 0,6 mit 80 % Power | **rund 17 Jahre** |

Die Trials sind korreliert, 1,6 ist daher eine Obergrenze. Mehr Trades helfen kaum: 4h hat viermal so viele wie 1d, aber dieselben fünf Jahre und Marktregime.

**Entscheidung**
- **Keine Stufe B**, weder für 1d noch für 4h. Der G6-Abstand bei 1d (0,590 gegen 0,608) ist klein, aber ein nachträglich verschobener Floor wäre Snooping.
- Zulässig ist ein **Shadow-Log ohne Kapital und ohne Stufenstatus**: F01 1d und F03 1d, Parameter eingefroren.
- Ein Jahr Forward hat SE ≈ 1,0. Es prüft Ausführung und grobes Versagen, bestätigt aber keinen Edge.
- Abbruchregel vorab festlegen: kumuliertes R unter dem 5-%-Quantil der Bootstrap-Pfade bei angenommenem SR_α = 0,6.

## 3. Crypto 1h und US 1d

### Crypto 1h: verwerfen
- Der Champion ist nicht zulässig, G2-p beträgt 1,0.
- E[R] fällt von +0,030 auf **-0,010** bei 2x Kosten.
- Die Replikation ist negativ (SR_α -0,307, MaxDD 30,4 %), Fold C3 liegt bei -1,707.
- Der Bruttoeffekt ist zu klein für den Umschlag. Weitere Optimierung an diesen Daten lohnt nicht.

### US 1d: kein Alpha
- Champion-SR_α ist -0,038, nested OOS -0,226, PBO 0,472. F06 wurde in **keinem** der vier Folds gewählt.
- **Long:** +0,061R bei negativem SR_α der Gesamtstrategie spricht für Marktdrift statt Timing. Für den Nachweis fehlt ein separates Long-SR_α. Falls die 30 Aktien aus heutiger Sicht gewählt wurden, kommt Survivorship-Bias hinzu.
- **Short:** In allen gezeigten Baselines und Archivzellen negativ. Symmetrische Daily-Shorts kämpfen gegen Aktienprämie und Erholungsbewegungen. Das widerlegt diese Short-Konstruktion, nicht jede Short-Strategie.
- **Tech/Non-Tech:** „Beide Long positiv“ ist nicht belegt. +0,017 und +0,012 müssen Gesamtwerte sein, denn das Long-Mittel liegt bei +0,061. Der Unterschied ist vernachlässigbar.

## 4. Prioritäten für Runde 2

### P0: Labor reparieren, vor jedem neuen Lauf
1. **Kalibrierung:** 200 Null-Läufe plus je 50 Läufe mit wahrem SR 0,5 / 0,75 / 1,0 / 1,5 / 2,0. Bei den gemessenen rund 15 s pro Lauf sind das knapp 2 Stunden Colab.
2. **Champion-Identität:** Die Familie muss in mindestens 2/3 der Outer Folds gewählt worden sein. Sonst gilt nur die Prozedur als geprüft.
3. **`NO_CHAMPION`**, wenn die Zelle unzulässig oder das Plateau-SR_α ≤ 0 ist.
4. **G1:** Schwelle aus dem 95-%-Quantil der Null-Läufe ableiten, nicht aus Runde 1.
5. **G3:** Selektion in jedem Placebo wiederholen, sonst nur als Diagnose führen.
6. **G6:** Zusätzlich SR_α > 0 verlangen. Den Floor nur für künftige, ungesehene Daten neu definieren.
7. **G2 nicht lockern.** Power entsteht durch weniger Trials und mehr Breite.

Alle Runde-1-Urteile bleiben bestehen.

### P1: Crypto-Breitentest
F01 1d und F03 1d **unverändert** auf 20 bis 30 bisher ungenutzte Coins anwenden, mit Point-in-Time-Universum inklusive Delistings und ohne Evolution. Das ist die schnellste zusätzliche Evidenz. Wegen des gemeinsamen Marktfaktors und des bekannten Zeitraums ist sie nicht voll unabhängig.

**1d+4h-Portfolio:** Nur als ein einziges präregistriertes Ensemble mit gleichem Risikogewicht. Beide Zeitebenen handeln weitgehend denselben Trend. Zuerst die Korrelation der Tagesrenditen messen; auf den vorhandenen Daten bleibt das Ergebnis deskriptiv.

### P2: `F12_HEDGED_WEAKNESS`
Der beste neue Forschungsansatz, weil er die Drift neutralisiert, an der die Daily-Shorts scheitern, und echte Querschnittsbreite nutzt. Voraussetzungen: mindestens 200 Aktien Point-in-Time, delistete Titel, Leihkosten und Sektor-Hedge.

### P3: `F13_INTRADAY_SHORT_US`
Erst nach F12 und nur auf **einer** vorab gewählten Zeitebene (Vorschlag: 30m). Pflicht sind SIP-Daten, Spread- und Slippage-Modell, Short-Verfügbarkeit, SSR-Regel und Schließung zum Handelsende. Crypto 1h zeigt, wie schnell Kosten kleine Effekte aufzehren.

### Streichen
- Crypto 1h
- symmetrische US-Daily-Shorts
- `us_4h`: Die 6,5-Stunden-Session erzeugt ungleiche Bars.

**Fazit:** Runde 1 liefert keinen handelbaren Kandidaten. Sie liefert eine prüfenswerte Hypothese, Crypto-Trend auf Tagesbasis, und klare Defekte in den Gates G1, G3 und G6.
