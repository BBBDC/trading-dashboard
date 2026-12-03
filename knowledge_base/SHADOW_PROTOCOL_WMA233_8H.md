# Shadow-Paper-Protokoll: `CRYPTO_8h | BL_WMA233_Trend`

**Status:** Aktiv im prospektiven Shadow-Betrieb (`SHADOW_PAPER`)  
**Datum:** 2026-12-03  
**Basis-Commits:** `fd28749dc` (Data Lake & Holdout `GO=True`), `0d3b08048` (5-Punkte-Robustheitspaket)

---

## 1. Eingefrorene Strategie- & Risiko-Regeln (keine Parameter-Änderungen!)
- **Universum:** `BTCUSDT`, `ETHUSDT`, `BNBUSDT`, `XRPUSDT`, `SOLUSDT` (Binance Spot `8h`, UTC-Abschluss `00:00`, `08:00`, `16:00 UTC`).
- **Signal:** Schlusskurs `Close(t)` kreuzt `WMA(233)` auf einer abgeschlossenen `8h`-Kerze (`LONG` bei Kreuzung nach oben, `SHORT` bei Kreuzung nach unten).
- **Portfolio-Richtungs-Cap:** Maximal **`2` gleichgerichtete Positionen (`≤ 2 R` Netto-Richtungsrisiko)** gleichzeitig über das 5-Coin-Universum.
- **Exit- & Reibungsmodell (`backtest_parity_sl_first_v2`):**
  - Initial-Stop-Loss: `2,0 × ATR(14)` (konservativ **SL vor TP** innerhalb jeder `8h`-Kerze).
  - `TP1 = +1,5 R` (50 % realisieren, Rest auf Break-Even + `2,0 × ATR(14)` Trailing), `TP2 = +3,0 R`.
  - **Kosten:** `20 bp` Round-Turn (`0,0020`) + **`1 bp` (`0,0001`) je gehaltener `8h`-Kerze** auf `SHORT`-Positionen (Perpetual-Funding-Abzug).

---

## 2. Verbindliche Abbruch- & Freigabe-Regeln
- **Automatischer Kill-Switch (in [shadow_wma233_8h.py](file:///home/admin/trading/backtest_audit/shadow_wma233_8h.py)):**  
  Keine neuen `WMA233_8H_*`-Einstiege mehr, sobald einer der beiden Fälle eintritt:
  1. Beobachteter Schattenbuch-Max-Drawdown dieser Strategie **`> 17,0 R`** (`~1,5×` Holdout-DD), **oder**
  2. Nach **`≥ 50` abgeschlossenen Shadow-Trades** liegt `E[R] < 0,0`.
- **Pilot-Freigabe-Kriterium (nicht automatisch, erst nach manuellem Review):**
  - **`≥ 6` Monate** prospektive Laufzeit **oder `≥ 60` abgeschlossene Shadow-Trades** mit **`E[R] ≥ +0,10`** nach vollen Kosten + Short-Funding und **ohne** Kill-Switch-Verletzung.

---

## 3. Automatisierung
- Ausführung jeweils kurz nach den `8h`-UTC-Kerzenschlüssen (`00:05`, `08:05`, `16:05 UTC`) über `.venv/bin/python /home/admin/trading/backtest_audit/shadow_wma233_8h.py`.
- Log: `/home/admin/trading/shadow_wma233_8h.log`.
