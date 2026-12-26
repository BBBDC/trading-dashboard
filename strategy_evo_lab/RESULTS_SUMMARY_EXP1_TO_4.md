# Gesamtergebnis: Pre-Registered Experimente 1–4 (Holm-Bonferroni, FWER = 5 %)

**Stand:** 2026-12-26  
**Pre-Registration Commit:** `3b519adef` (`PRE_REGISTRATION_EXP1_TO_4.md`)  
**Eingefrorener Shadow-Paper Tracker v2.0:** Commit `776ffb750a54`, `freeze_hash = d780c0b78c9c0fda` (**vollständig unberührt**)

---

## 1. Finale Holm-Bonferroni-Tabelle (`m = 4`, einseitig, FWER = 5 %)

| Rang | Experiment | Primär-Endpunkt | Gemessener p-Wert | Holm-adj. p | Holm-Schwelle | Statistik (Holm) | Praxis- / Kapital-Urteil (Opus CRO) |
|---:|---|---|---:|---:|---:|---|---|
| **1** | **Exp 4: BTC Spot/Perp Carry** | `mean(r_carry − r_f) > 0` (NW 21) | **`0,000281`** | `0,0011` | `0,0125` | 🟢 **PASS** | 🔴 **ABGELEHNT (0 € live)** — 113 % des Excess aus 2020/21; 2022–2026 `0,7 % p.a.` *unter* risikofreien T-Bills + Börsenausfallrisiko |
| **2** | **Exp 1: Sleeve B + Sektor-ETF-Hedge (A1)** | `α(W−U − A1-Kosten)` vs. SPY (NW 21) | **`0,036645`** *(ohne Drift: `0,020722`)* | `0,1099` | `0,0167` | 🔴 **FAIL** | 🟡 **Nicht belegt / kein Kapital** — Drift-Korrektur senkte `t` auf `1,79` (auch `0,0207` wäre gescheitert); `W−E` war kein Primär-Endpunkt |
| **3** | **Exp 3: Multi-Asset ETF-Rotation (35 ETFs)** | `max(p_perm_SPY, p_perm_EW)` (1.000 Perm.) | **`0,210790`** | `0,4216` | `0,0250` | 🔴 **FAIL** | 🔴 **VERWORFEN** — Kein Selektions-Alpha (`+0,81 %`, `t = 0,39`); schlechteres Excess/MaxDD (`0,150`) als SPY (`0,190`) bzw. statischer 42/58 SPY/T-Bill-Mix |
| **4** | **Exp 2: Asset-DNA (136 US-Aktien)** | `mean(r_own − r_pool) > 0` in H2 (NW 21) | **`0,611287`** | `0,6113` | `0,0500` | 🔴 **FAIL** | 🔴 **OPERATIV GESCHLOSSEN** — In-Sample-Illusion `+0,274 SR` zerfällt out-of-sample zu `−0,014 SR`; 0/5 Spotlight-Aktien hielten ihren H1-Sieger |

---

## 2. Detailbefunde & Opus-Pflicht-Addenda je Experiment

### Experiment 1 — Sleeve-B-Leg-Zerlegung & Sektor-ETF-Hedge ([OPUS_AUDIT_EXP1.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_EXP1.md))
- **Skript & Ergebnis:** [exp1_sleeve_b_etf_hedge.py](file:///home/admin/trading/strategy_evo_lab/exp1_sleeve_b_etf_hedge.py), [exp1_sleeve_b_etf_hedge.json](file:///home/admin/trading/strategy_evo_lab/results/exp1_sleeve_b_etf_hedge.json)
- **Abweichung & Korrektur (Opus Audit #1):** Die Erstversion rechnete ohne Buy-and-Hold-Gewichtsdrift zwischen den monatlichen Rebalances (implizites kostenloses Tages-Rebalancing, `p_1 = 0,020722`). Nach Korrektur mit realistischem Drift stieg der ETF-Umsatz von `0,062` auf `0,307 p.a.`, und der maßgebliche Primär-Endpunkt sank auf `α = +2,53 % p.a.` (`t_NW = 1,7918`, **`p_1 = 0,036645`**). Beide p-Werte sind protokolliert.
- **Zerlegung (1× Kosten, drifted, 2017–2026):**
  - `W − U` netto (A1-Gesamtkosten `0,45 % p.a.` vs. Sleeve B `W−L`-Gesamtkosten `0,89 % p.a.`): `+2,46 % p.a.`, `SR = 0,518`, `α = +2,53 %`, `MaxDD = 9,84 %` (2× Stress: `+2,08 % α`; 9/9 Leave-One-Sector-Out positiv).
  - `W − E` netto (Variante A1, kein Primär-Endpunkt): `+3,48 % p.a.`, `SR = 0,776`, `α = +3,31 %` — davon stammen `~1,01 Pp.` aus `U − E` (Equal-Weight-Panel vs. Cap-Weight-ETF & potenzieller Panel-Bias, kein Signal-Alpha).
  - `U − L` (Short-Bein): netto nach Short-Kosten `p = 0,079` (ein Netto-Beitrag ist nicht nachgewiesen, nicht widerlegt); im 20-Jahres-37er-Panel in beiden Jahrzehnten brutto leicht negativ (`2007–2016: −0,14 %`, `2017–2026: −0,06 %`).
- **Provenienz:** Beide Seiten (Aktien & ETFs) nutzen identische Alpaca-SIP-`adjustment=all`-Total-Return-Daten (Splits + Dividenden); NW-Lags = `21`; 0 fehlende ETF-Tage; algebraische Brutto-Identitäten `< 1e-12`.

### Experiment 2 — Asset-DNA-Diagnosetest ([OPUS_AUDIT_EXP2.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_EXP2.md))
- **Skript & Ergebnis:** [exp2_asset_dna_diagnosis.py](file:///home/admin/trading/strategy_evo_lab/exp2_asset_dna_diagnosis.py), [exp2_asset_dna_diagnosis.json](file:///home/admin/trading/strategy_evo_lab/results/exp2_asset_dna_diagnosis.json)
- **Zulässige Schlussfolgerung (nach Opus):** *„Die Auswahl des besten von 12 schlusskursbasierten Parametern je Aktie nach H1-Sharpe zeigt out-of-sample keinen nachweisbaren Vorteil gegenüber einem gepoolten Parameter. Der scheinbare In-Sample-Gewinn (`+0,274 SR`) verschwindet vollständig (`−0,014 SR`).“*
- **Dokumentierte Opus-Addenda:**
  1. **Volatilitäts-Differenz:** Das `Own`-Portfolio hatte geringere Vola (`2,9 %` vs. `4,7 %` bei `Pool`), weshalb die `Own`-Portfolio-SR leicht höher lag (`0,24` vs. `0,20`) — dies kann Parameter-Diversifikation sein und belegt keinen Ticker-DNA-Vorteil (Fremd-Parameter-Permutation `p = 0,116` auf 10J = fehlender Nachweis, `p = 0,955` auf 20J).
  2. **Tie-Korrektur:** 34 von 136 Aktien wählten den Pool-Parameter (`TSMOM_LO_120`); ohne diese Gleichstände schlagen nur `49` von `102` Aktien (`48,0 %`, Münzwurf) den Pool-Parameter.
  3. **Panelgröße 145 → 136 & fehlendes `MU` im 20J-Check:** 9 Aktien aus dem 145er-SIP-Panel erfüllten den `≥ 90 %`-Vollständigkeitsfilter in beiden Hälften nicht (spätere IPOs/Delistings wie `ZM, DOCU, PTON, PINS, DOW` etc.); im lokalen 37er-`sp500_1d`-Cache (`2006–2026`) war `MU` historisch nicht enthalten.
  4. **Spotlight (`NVDA, MU, GOOGL, AAPL, MSFT`):** **0 von 5** hielten ihren H1-Sieger in H2 (und im 20J-Test **0 von 4**). `TSMOM_LO_120` ist ausdrücklich **keine** Handelsfreigabe (SR fiel in H2 von `0,45` auf `0,05`).

### Experiment 3 — Multi-Asset ETF-Rotation ([OPUS_AUDIT_EXP3.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_EXP3.md))
- **Skript & Ergebnis:** [exp3_etf_rotation.py](file:///home/admin/trading/strategy_evo_lab/exp3_etf_rotation.py), [exp3_etf_rotation.json](file:///home/admin/trading/strategy_evo_lab/results/exp3_etf_rotation.json)
- **Befund:** `p_3 = max(0,1828, 0,2108) = 0,2108` → **FAIL**. `α = +0,81 %` vs. SPY (`t = 0,39`), `+0,93 %` vs. EW (`t = 0,46`), bei 10 bp Stress `+0,05 %`. Hälften-Gate gescheitert (`2017–2026` negativ). Auch pro Einheit Drawdown schlechter (`Excess/MaxDD = 0,150`) als SPY (`0,190`) — ein statischer `42 % SPY / 58 % T-Bills`-Mix erreicht denselben MaxDD günstiger und mit höherer Rendite.
- **Dokumentierte Opus-Addenda:**
  - Umsatz `10,3× p.a.` ist **zweiseitig** gemessen (`sum(|w_new - w_cur|)` ≈ `43 %` einseitiger Tausch pro Monat).
  - Permutations-Seed = `10000` (1.000 Ziehungen), Vektor-Paritätsprüfung gegen reine Python-Referenz `< 1e-12` bestanden (`assert parity_err < 1e-12`). Da monatlich unabhängige Ziehungen höheren Umsatz als die echte Strategie erzeugen, drückt dies den Null-Mittelwert leicht nach unten — das **FAIL** gilt umso robuster.
  - `best_etf` (`XLK`) wurde nach Einzel-SR bestimmt; Ausschluss steigerte `α` sogar leicht (`0,81 % → 0,90 %`).
  - Cash-Quote lag nur bei `2,1 %`, weil in einem 35-ETF-Universum inkl. `SHY/TLT/GLD` die Top-20 % fast immer positives Excess-Momentum hatten (niedriges Beta `0,30` stammt aus Bond-/Gold-Rotation).

### Experiment 4 — BTC Spot/Perp Funding-Carry ([OPUS_AUDIT_EXP4.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_EXP4.md))
- **Skript & Ergebnis:** [exp4_btc_funding_carry.py](file:///home/admin/trading/strategy_evo_lab/exp4_btc_funding_carry.py), [exp4_btc_funding_carry.json](file:///home/admin/trading/strategy_evo_lab/results/exp4_btc_funding_carry.json)
- **Befund:** Statistisch **Holm-PASS** (`p_4 = 0,000281 ≤ 0,0125`, `Excess = +2,85 % p.a.` über T-Bills für `2019–2026`), aber **operativ abgelehnt (0 € live)**:
  - **Konzentration:** `2020/21` lieferten `113 %` des gesamten kumulierten Excess; **`2022–2026` lagen im Mittel `0,7 % p.a.` unter risikofreien US-T-Bills** (`2025: −1,60 %`, `2026: −2,14 %`).
  - **Gegenparteirisiko:** 0 Börsenausfälle in 7,3 Jahren schließen reale Tail-Risiken (FTX-Event) nicht aus; bereits vor jedem Haircut ist die Prämie seit 2022 negativ.
- **Dokumentierte Opus-Addenda:**
  - Bezeichnung `primary_always_on_1x` bezieht sich auf `1×`-Kostenstufe bei **`0,5×`-Notional** (50 % Spot / 50 % unverzinste USDT-Margin).
  - `IRX` ist ein Bankdiskontsatz (effektiver Geldmarktertrag liegt ca. `0,1–0,2 Pp.` höher — reale Hürde also noch minimal strenger).
  - Margin-Rebalancing (`72` Umschichtungen) setzt sofortige Transfers voraus; kleinster Intraday-Liquidationsabstand lag bei `27,3 %`.

---

## 3. Strategisches Gesamtfazit nach Runde 1, Runde 2 & Exp 1–4

1. **Der eingefrorene Prospective Shadow-Paper Tracker v2.0 bleibt innerhalb von `strategy_evo_lab` unsere einzige aktive Live-Beobachtung:**
   - **Sleeve A (`F01_DONCHIAN_1D`, 5 Krypto-Majors)** + **Kontrolle (29 Altcoins)** + **Sleeve B (`SECTOR_NEUTRAL_MOM`, 143 US-Aktien)** laufen unverändert täglich um 02:20 Uhr (`freeze_hash = d780c0b78c9c0fda`, `0 €` Kapital) und sammeln echte prospektive Daten.
2. **Dauerhaft sauber geschlossen (kein weiteres Optimieren auf diesen Datensätzen):**
   - Aus **Exp 1–4:** Ticker-spezifisches OHLCV-Parameter-Tuning („Asset-DNA“, Exp 2); Multi-Asset-ETF-Momentum-Rotation auf 2007–2026 (Exp 3); Always-On BTC Spot/Perp Carry bei aktuellem Zins-/Funding-Regime (Exp 4).
   - Aus **vorgelagerten Methodik-Audits** ([OPUS_AUDIT_SELF_LEARNING_AND_TF_TRANSFER.md](file:///home/admin/trading/strategy_evo_lab/OPUS_AUDIT_SELF_LEARNING_AND_TF_TRANSFER.md)): Zeitskalen-Transfer `1h → 4h → 1D` und selbstlernende OOS-Rückkopplungsschleifen.
3. **Konstruktive Erkenntnisse für die Zukunft (nur als neu prä-registrierte Forward-Ideen, 0 € live):**
   - Bei Sleeve B war ein Netto-Beitrag des Einzelaktien-Short-Beins (`U − L`) nicht nachgewiesen (`p = 0,079`); ein **Sektor-ETF-Hedge (`W − E`)** senkt die jährlichen Gesamtkosten von `0,89 %` auf `0,45 %`, war aber kein Primär-Endpunkt, und auch der Primär-Endpunkt (`W − U` minus A1-Kosten) ist nach Holm gescheitert (`p_1 = 0,0366`).
   - Für BTC Funding-Carry bleibt höchstens ein **passiver Funding-Monitor** sinnvoll (Signal erst prüfen, wenn `0,5 × Funding > T-Bill + Handelskosten + Ausfallprämie`).
