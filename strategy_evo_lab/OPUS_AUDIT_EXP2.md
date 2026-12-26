# CRO-Review Exp 2: FAIL, Thema operativ geschlossen

**Prüfbasis:** nur die JSON und deine Angaben. Code und Pre-Registration habe ich hier nicht gesehen, Implementierungspunkte sind daher als offen markiert.

## 1. Exp 1: endgültig FAIL
- Deine Holm-Logik stimmt. Wegen `p_2 = 0,611` erreicht Exp 1 höchstens Rang 3 (Schwelle 0,025), und 0,0366 liegt darüber. **Das Urteil steht schon jetzt fest.**
- Maßgeblich ist die Drift-Version, weil sie die korrekte Implementierung ist. 0,0207 gehört nur als Fußnote ins Protokoll.
- 37er-Split: `U-L` ist in beiden Hälften brutto leicht negativ, die Short-Seite trägt also nichts bei. `W-U` ist ohne t-Werte kein Beleg.
- **Hürden für Exp 3/4:** kleinerer p-Wert ≤ 0,0125, größerer ≤ 0,0167.

## 2. Exp 2: Was hält
- **Die JSON ist rechnerisch konsistent:** t- und p-Werte, Parametersummen (136/31) und Permutationsmittel passen.
- **Die Selektionsillusion ist klar:** +0,274 SR in-sample werden zu −0,014 out-of-sample.
- **Das Urteil ist robust:** Für `p < 0,05` müsste ein Bug den Spread um etwa +1,5 % p.a. verschieben.

## 3. Schwächen
1. **Der Endpunkt ist nicht risikogleich (wichtigster Punkt).** Die implizite Portfolio-Vola beträgt 2,9 % (Own) gegen 4,7 % (Pool), im 20-Jahres-Test 4,7 % gegen 6,4 %.
   - Im Primärtest hat Own sogar die **höhere** Portfolio-SR (0,24 vs. 0,20). Das kann reine Parameter-Diversifikation sein und ist kein DNA-Beleg, muss aber in den Bericht.
2. **`t = −3,58` nicht überverkaufen.** Bei gleicher Vola schrumpfen −2,8 % auf etwa −1,4 % p.a.
   - Rund 70 % des Rückstands (−1,97 von −2,79 Pp.) entstehen durch den schlechteren Parametermix (Fremd minus Pool), nur −0,82 Pp. durch die Ticker-Zuordnung.
   - Es belegt also nicht, dass DNA schadet.
3. **Die 20-Jahres-Kontrolle ist keine unabhängige Replikation.** Ihr H2 (2016–2026) deckt praktisch den gesamten Primärzeitraum ab, vermutlich mit überlappenden Aktien.
4. **`frac_own_beats_pool = 0,36` führt in die Irre.** 34 Aktien wählten den Pool-Parameter und sind Gleichstände. Ohne sie steht es 49:53, also Münzwurf. Auch der Median von 0,0 ist ein Artefakt dieser Ties.
5. **Der Complete-History-Filter erzeugt Survivorship.** Er nutzt Zukunftswissen und begünstigt tendenziell Long-only-Trend, also den Pool-Sieger. Das Label sagt 145, gerechnet wurden 136: Falls nicht vorregistriert, als Abweichung dokumentieren.
6. **Begrenzte Power:** Die einseitige 95-%-Obergrenze liegt bei etwa +1,1 % p.a., mehr als die gesamte Pool-Rendite (0,93 %).
7. **Close-Donchian** ist legitim und trifft beide Arme. Offenbar nutzt das Grid aber nur Schlusskurse: High, Low und Volumen wurden als Signal **nicht** getestet.

**Im Code zu bestätigen:** Donchian-Kanal ohne aktuellen Tag, Ausführung ab t+1, verzögerte Vola-Schätzung mit Hebel-Cap, Kosten je Arm (Own wählt oft umschlagstärkere Parameter).

## 4. Permutation: der sauberste DNA-Test
- **10 Jahre:** Own schlägt Fremd um 0,32 Pp. p.a., `p = 0,116`. Nicht signifikant, aber auch nicht null.
- **20 Jahre:** Das Vorzeichen kippt, `p = 0,955`. Kein stabiler Effekt.
- Der mittlere Rang 5,9 statt 6,5 ist kein Gegenbeweis: Long-only-Parameter sind generell besser, das hat nichts mit dem Ticker zu tun.

## 5. Spotlight
- **Kein H1-Sieger war auch H2-Sieger:** 0 von 5 im Primärtest, 0 von 4 im 20-Jahres-Test.
- **Die „DNA“ hängt am Zeitfenster:** Bei NVDA, GOOGL, AAPL und MSFT wählt der 20-Jahres-Test jeweils einen anderen Parameter als der 10-Jahres-Test.
- NVDA und MSFT haben Delta 0, weil Own = Pool. Sie liefern im Primärtest keine Information.
- AAPL (+0,61) ist ein Einzelwert mit SR-Standardfehler um 0,4 und im 20-Jahres-Test exakt 0. Daraus folgt keine Ausnahme.
- MU fehlt im 20-Jahres-Spotlight. Bitte begründen.

## 6. Ist das Thema geschlossen?
**Operativ ja, „sauber empirisch widerlegt“ nein.** Zulässige Formulierung:

> „Die Auswahl des besten von 12 schlusskursbasierten Parametern je Aktie nach H1-Sharpe zeigt out-of-sample keinen nachweisbaren Vorteil gegenüber einem gepoolten Parameter. Der scheinbare In-Sample-Gewinn verschwindet vollständig.“

Nicht abgedeckt sind Partial Pooling, rollierendes Re-Tuning, High/Low-/Volumensignale und Intraday. Das ist **kein** Freibrief für Exp 2b: Neues nur mit eigener Hypothese, neuer Registrierung und unberührten Daten.

**Auflagen:**
1. Kein ticker-spezifisches Parameter-Tuning im Live-System, auch nicht für die fünf Spotlight-Titel. Bestehende Ticker-Overrides dieser Art auf gepoolte Parameter zurücksetzen.
2. Vola-Differenz, Tie-Korrektur und 145→136 im Bericht nachtragen. `p_2` bleibt unverändert.
3. **Der Pool-Sieger ist keine Handelsfreigabe.** `TSMOM_LO_120` fällt im Primärtest von 0,45 auf 0,05 SR, und ein Buy-and-Hold-Vergleich fehlt.

**Weiter mit Exp 3.** Den risikogleichen Vergleich dort vor dem ersten Lauf festschreiben, falls er noch nicht in der Registrierung steht.
