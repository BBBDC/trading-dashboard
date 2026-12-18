# Pre-Registration Amendment #4: Scope-Update, R2-Falsifikation & Event-Studien C-K1 / R1

**Datum:** 2026-12-06  
**Status:** Eingefroren vor den IS-Falsifikationsprüfungen (R2) und Effekt-Tests (C-K1, R1) sowie vor Öffnung von R2-Val.

---

## 1. Explizite Scope-Dokumentation
Statt erzwungenem Curve-Fitting auf zwei gescheiterten Modellen (`CEX_1h` Val-Kollaps `PF 0.49`, `G2_1d` Post-Publication-Decay `PF 0.84` in Val-2) dokumentieren wir transparent:
- **US Kurz-TF (`<= 1h`):** Nach 9 falsifizierten Hypothesen (`ORAX, FFX, CEX_US, K1–K4`, plus 36 Einzelindikatoren in `us_parquet_single_indicator_is_val.json`) als strukturell leer dokumentiert.
- **Untersuchte neue Effekt-Träger:**
  - `R2` (US `1d` Monatsende-Rebalancing `SPY vs TLT` mit `RPI`-Indikator)
  - `C-K1` (Crypto `1h` `ALT/BTC` Intraday-Reversion-Event-Studie)
  - `R1` (Crypto `4h/1d` `ALT/BTC` Residual-Rotation `RTI`)
- **Hinweis zur Formelpräzisierung:** In `R2` skaliert der `RPI`-Indikator im Code als `(MTD_SPY − MTD_TLT) / (Std60(r_SPY − r_TLT) · √Tage_MTD)` am Close von `t_end−5` (mit `w = clip(−RPI, −1, +1)` auf `(SPY − TLT)/2`, Entry `Open[t_end−4]`, Exit `Close[t_end]`, Primärkosten `2× = 20 bp` pro Bein).

---

## 2. Eingefrorene IS-Falsifikationsprüfungen (vor Val)

### R2 IS-Prüfungen (2007-03 .. 2018-12, `audit_cache`)
1. **Datenbereinigung prüfen:** SPY-Close am `2008-01-02` und Konsistenz von `o` und `c` verifizieren.
2. **Offset-Profil-Placebo mit festem 16-Tage-Lookback (`k = 0..15` Handelstage vor Monatsende):** Verwerfen, wenn `β(Monatsende, k=5)` nicht über dem **90. Perzentil** der Nicht-Monatsende-Offsets liegt (sonst generische 3-Wochen-Spread-Umkehr).
3. **Zerlegung nach Beinen:** `SPY` und `TLT` getrennt auf `−RPI` regressieren.
4. **Val-Gates (nach Bestand der IS-Prüfungen):**
   - `Val-1 (2019–2022)`: Verwerfen bei `β ≤ 0` oder Netto-Mittelwert bei `2×` Kosten `≤ 0`.
   - `Val-2 (2023–2024H1)`: Verwerfen bei `β < 0` mit `HAC-t ≤ −1.0`.
   - **Holdout-Freigabe (`2024-07+`):** Gepoolt `IS+Val` (208 Monate) `HAC-t ≥ 3.0` (Harvey/Liu/Zhu) UND `β(Val-1 ∪ Val-2) > 0`. `2022` separat als Stresstest berichtet.

### C-K1 Event-Studie (Crypto `1h`, IS `2018-01 .. 2021-06`)
- Signal `z_t = Δ_6h log(ALT/BTC) / σ_6h` (kausal 720h), Schwelle `|z| ≥ 2.0`, Position `−sign(z)` zum `Open(t+1)`, Horizonte `{1, 3, 6, 12, 24}h`, 6h Cooldown, Datum-/Timestamp-Clusterung, Zerlegung BTC-Bein vs. Alt-Bein, Leave-XRP-out & Leave-SOL-out.
- **Pass-Gate:** Brutto-Reversion `≥ 50 bp` UND Netto bei `40 bp` `> 0` mit `t_cl ≥ 2.0` in `≥ 3/4` Paaren und `≥ 3/4` Jahren.

### R1-RTI Residual-Diagnose (Crypto `4h / 1d`, IS `2018-01 .. 2021-06`)
- Gepooltes VR über die 4 Ratios mit Stationary-Block-Bootstrap (`block=5` bei `1d`, `30` bei `4h`), inkl. `1d q=5`, Leave-XRP-out, Leave-SOL-out.
- **Beta-neutraler Gegentest:** VR auf den kausalen Residuen `ε = r_ALT − β̂_90 · r_BTC`. Verschwindet `VR > 1` dort, ist `R1` ein gehebelter BTC-Trend und wird sofort verworfen.
