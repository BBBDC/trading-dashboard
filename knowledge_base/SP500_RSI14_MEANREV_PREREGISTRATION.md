# Pre-Registration: `SP500_37_1d | LongOnly | BL_RSI14_MeanRev` (20-Jahres-Prüfung)

**Status:** Pre-Registration vor Download & Auswertung der `2006–2019`-Historie  
**Datum:** 2026-12-03  
**Auslöser:** Explorativer Befund auf Alpaca `2020–2023` (`219` Trades, `PF=1,446`, `E[R]=+0,244`, `t_cl=+2,21`).

---

## 1. Saubere Zeitraum-Trennung (Anti-Kontamination)
Da das Fenster `2020-08` bis `2023-12` bereits bekannt ist, wird strikt getrennt:
- **`IS+Val` (100 % ungesehen, 14 Jahre):** `2006-01-01` bis `2019-12-31` (inkl. Finanzkrise 2008, Euro-Krise 2011, Korrektur 2018).
- **Exploratives Fenster (zur Referenz separat berichtet):** `2020-01-01` bis `2023-12-31`.
- **Holdout (gesperrt bis Gate-Erfüllung in `IS+Val`):** `2024-01-01` bis `2026-12-31`.

---

## 2. Eingefrorene Regel & Universum
- **Universum:** Die `37` diversifizierten S&P-500-Large-Caps (`SP500_37` aus [run_sp500_diversified_study.py](file:///home/admin/trading/backtest_audit/run_sp500_diversified_study.py)) auf `1d` (Yahoo Finance `adjclose`-skaliert, `O/H/L` konsistent mit `adjclose/close`-Faktor angepasst).
- **Signal (`BL_RSI14_MeanRev LongOnly`):** `RSI(14)` dreht am `Close(t)` von `< 30,0` auf `>= 30,0` (`RSI14[t-1] < 30` und `RSI14[t] >= 30`). Einstieg zum `Open(t+1)`.
- **Exit & Kosten:** `SL = 2,0 × ATR(14)` (konservativ **SL vor TP**), `TP1 = +1,5 R` (50 % + Break-Even + `2,0 × ATR(14)` Trailing), `TP2 = +3,0 R`; `10 bp` Round-Turn (`20 bp` `2×`-Stresstest).

---

## 3. Go-Kriterien in `IS+Val` (`2006–2019`) für Öffnung des Holdouts (`2024–2026`)
1. `Trades >= 200`
2. `PF >= 1,25`, `E[R] >= +0,12` bei `1×` (`10 bp`) und `E[R] > 0` bei `2×` (`20 bp`)
3. `t_clustered >= 2,00` (`p < 0,025`) und Stationary Block-Bootstrap `p < 0,05`
4. **Übertreffen der naiven Long-Only-Baseline** (gleich häufige zufällige Long-Einstiege mit identischem Exit, um reines Aktienmarkt-Beta auszuschließen) + `NoTop5%_E[R] > 0`.
5. **Survivorship-Bias-Vorbehalt:** Da `SP500_37` aus heutigen Large-Caps besteht, wird ein möglicher Survivorship-Bias explizit im Bericht ausgewiesen.
