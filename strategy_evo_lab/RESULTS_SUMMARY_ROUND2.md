# Strategy Evolution Lab v2.0 – Vollständiger Runde-2-Ergebnisbericht (P0 + P1 + P2 + P3)

## 1. P0 – Gate-/Selektor-Fixes & Tiefen-Kalibrierung (Google Colab + Numba)
- **Umgesetzte P0-Fixes (12/12 Unit-Tests bestanden):** `NO_CHAMPION` bei unzulässigem oder negativem Plateau; Champion-Identitätsprüfung (`>= 2/3` Outer Folds) + Null-p95-Floor in G1; G3 bei 1,5x Kosten explizit als Fixed-Genome-Diagnose; G6 verlangt `SR_α > 0`; getrennte `long_sr_alpha` & `short_sr_alpha`; DSR mit voller & getrimmter (5-95%) Trial-Varianz + `1/sqrt(T)`.
- **Negativkontrolle (`n=60` korrelierte Null-Läufe):** `STAGE_A = 0/60` (**0,0 %**, 95-%-Clopper-Pearson-Obergrenze **≤ 4,9 %**!), `STAGE_A+B = 0.0%`, `NO_CHAMPION = 98.3%`, `empirical_null_oos_sr_p95 = 0.0`.
- **Power-Kurve (5 Coins, 5 Jahre `CRYPTO_SWING 1d`):**
| Ziel-Stufe | Drift σ | Läufe | Median OOS SR_α | Stage-A-Rate | Beobachtung |
|---|---:|---:|---:|---:|---|
| SR_0.5 | 0.055 | 8 | +0.000 | 0.0% | meist NO_CHAMPION |
| SR_1.0 | 0.085 | 8 | +0.000 | 0.0% | Z1 SR [1.04], G2-p [0.214] |
| SR_1.5 | 0.12 | 8 | +0.000 | 0.0% | Z1 SR [1.96, 1.26, 1.26, 1.56], G2-p [0.003, 0.118, 0.113, 0.016] |
| SR_2.0 | 0.16 | 8 | +1.664 | 12.5% | Z1 SR [1.15, 2.84, 2.18, 2.05], G2-p [0.231, 0.001, 0.001, 0.001] |

## 2. P1 – Crypto-Breitentest auf 30 bisher ungenutzten Coins (0 Evolution, gefrorene Runde-1-Genome)
- **Universum (30 Coins, strikt disjunkt zu BTC/ETH/BNB/XRP/SOL):** 20 gefallene/ältere Legacy-Coins (`LTC, ADA, TRX, XLM, ETC, NEO, IOTA, QTUM, VET, ONT, ZIL, ZEC, DASH, BAT, BCH, ALGO, ATOM, FIL, ICP, EOS`) + 10 Cycle-Majors (`LINK, DOGE, DOT, AVAX, UNI, AAVE, NEAR, SAND, MANA, CRV`).

### F01_DONCHIAN_1D_FROZEN
| Fenster | SR_α 1x | Long SR_α | Short SR_α | E[R] 1x | E[R] 2x | MaxDD | Trades | Coins+ | Legacy Med E[R] | Cycle Med E[R] |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| W1_2018_2022 | +1.184 | +0.966 | +0.600 | +0.396 | +0.340 | 11.6% | 541 | 23/30 (77%) | +0.078 | +0.175 |
| W2_2023_2026 | -0.109 | -0.202 | -0.513 | +0.056 | -0.044 | 17.8% | 493 | 13/30 (43%) | -0.132 | +0.024 |
| FULL_2018_2026 | +0.671 | +0.532 | +0.094 | +0.231 | +0.155 | 17.8% | 1034 | 18/30 (60%) | +0.099 | +0.198 |
- **Exaktes 300-Shift-Placebo (Full 2018–2026, ohne Selektion):** Real `SR_α=+0.671` vs. p95 `+0.068` -> **`p=0.0033`**

### F03_VOL_SQUEEZE_1D_FROZEN
| Fenster | SR_α 1x | Long SR_α | Short SR_α | E[R] 1x | E[R] 2x | MaxDD | Trades | Coins+ | Legacy Med E[R] | Cycle Med E[R] |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| W1_2018_2022 | +0.874 | +0.633 | +0.448 | +0.210 | +0.145 | 12.4% | 619 | 18/30 (60%) | +0.112 | -0.008 |
| W2_2023_2026 | -0.348 | -0.904 | +0.070 | -0.004 | -0.100 | 30.1% | 539 | 11/30 (37%) | -0.118 | +0.015 |
| FULL_2018_2026 | +0.350 | +0.005 | +0.283 | +0.111 | +0.033 | 30.1% | 1158 | 17/30 (57%) | +0.019 | +0.067 |
- **Exaktes 300-Shift-Placebo (Full 2018–2026, ohne Selektion):** Real `SR_α=+0.350` vs. p95 `-0.226` -> **`p=0.0033`**

### 1d + 4h Equal-Risk-Ensemble & Korrelation (5 Majors, deskriptiv)
| Fenster | Corr(1d, 4h) | F01 1d SR_α | F01 4h SR_α | EqRisk 1d+4h SR_α | MaxDD | Corr(F01,F03) | F03 1d SR_α |
|---|---:|---:|---:|---:|---:|---:|---:|
| W1_2018_2022 | +0.694 | +1.261 | +1.315 | +1.400 | 8.1% | +0.317 | +0.598 |
| W2_2023_2026 | +0.567 | +0.547 | +0.206 | +0.426 | 11.2% | +0.348 | -0.687 |
| FULL_2018_2026 | +0.639 | +0.961 | +0.824 | +0.986 | 11.5% | +0.329 | -0.027 |

## 3. P2 – Cross-Sectional Panel Engine & `F12_HEDGED_WEAKNESS` (inkl. 1% / 3% Short Borrow & Sektor-Hedge)

### broad_sip_120_panel (145 Aktien, 20160104–20261202)
- **Champion:** `{'mode': 'SECTOR_NEUTRAL_MOM', 'lookback': 180, 'skip_days': 10, 'rebal_days': 21, 'quantile': 0.2}`
- **Zone 1:** `SR_α(1x)=+0.460`, `1.5x=+0.406`, `2x(+3% Borrow)=+0.296` | Long-Leg Alpha `-0.053` | **Short-Leg Alpha `+0.394`** | Beta `-0.065` | Turnover `7.19x/J.` | MaxDD `15.7%`
- **Statistik (Z1):** MaxStat-p=`0.5022` (12 Specs), PBO=`0.344`, Rank-Permutations-Placebo **`p=0.0050`** (p95 `-0.001`)
- **Nested OOS:** `SR_α=+0.374` (`2/4` pos, MaxDD `17.0%`)
  - `P1_2020`: `SECTOR_NEUTRAL_MOM (lb=120, reb=10)` -> OOS `SR_α=+1.630` (Long `+1.183` / Short `+1.079`)
  - `P2_2021`: `SECTOR_NEUTRAL_MOM (lb=60, reb=10)` -> OOS `SR_α=-1.068` (Long `-1.156` / Short `+0.786`)
  - `P3_2022`: `SECTOR_NEUTRAL_MOM (lb=60, reb=10)` -> OOS `SR_α=-0.377` (Long `+0.123` / Short `-0.336`)
  - `P4_2023`: `SECTOR_NEUTRAL_MOM (lb=180, reb=21)` -> OOS `SR_α=+0.219` (Long `-0.021` / Short `-0.114`)
- **Replikation:** `SR_α=+0.835`, Long-Leg `+0.527`, **Short-Leg `+0.618`**, Beta `-0.128`, MaxDD `8.0%`, AnnNetRet `+5.42%`
- **Alle 3 Modi (Top je Modus, Z1 1x / 2x / Rep):**
  - `SECTOR_NEUTRAL_MOM` (lb=180, skip=10, reb=21, q=0.2): Z1 `1x=+0.460` / `2x=+0.296` (L `-0.053`, S `+0.394`) | Rep `1x=+0.835` (L `+0.527`, S `+0.618`)
  - `HEDGED_WEAKNESS_SHORT` (lb=120, skip=10, reb=21, q=0.2): Z1 `1x=+0.310` / `2x=+0.131` (L `-0.326`, S `+0.340`) | Rep `1x=+0.351` (L `+0.585`, S `+0.304`)
  - `SECTOR_NEUTRAL_REV` (lb=20, skip=0, reb=10, q=0.2): Z1 `1x=-0.896` / `2x=-1.319` (L `-0.658`, S `+0.058`) | Rep `1x=-0.960` (L `-0.494`, S `-0.705`)

### longterm_20y_panel (37 Aktien, 20060103–20261202)
- **Champion:** `{'mode': 'SECTOR_NEUTRAL_MOM', 'lookback': 180, 'skip_days': 10, 'rebal_days': 21, 'quantile': 0.2}`
- **Zone 1:** `SR_α(1x)=+0.164`, `1.5x=+0.112`, `2x(+3% Borrow)=+0.005` | Long-Leg Alpha `+0.197` | **Short-Leg Alpha `-0.006`** | Beta `-0.021` | Turnover `7.54x/J.` | MaxDD `31.6%`
- **Statistik (Z1):** MaxStat-p=`0.9434` (12 Specs), PBO=`0.606`, Rank-Permutations-Placebo **`p=0.0746`** (p95 `+0.233`)
- **Nested OOS:** `SR_α=-0.318` (`2/4` pos, MaxDD `19.6%`)
  - `L1_2013_14`: `SECTOR_NEUTRAL_MOM (lb=180, reb=21)` -> OOS `SR_α=-1.345` (Long `-0.575` / Short `-1.212`)
  - `L2_2015_16`: `SECTOR_NEUTRAL_MOM (lb=180, reb=21)` -> OOS `SR_α=+0.268` (Long `+0.469` / Short `+0.051`)
  - `L3_2017_18`: `SECTOR_NEUTRAL_MOM (lb=180, reb=21)` -> OOS `SR_α=+0.145` (Long `+0.547` / Short `+0.226`)
  - `L4_2019`: `SECTOR_NEUTRAL_MOM (lb=180, reb=21)` -> OOS `SR_α=-0.446` (Long `-0.366` / Short `-0.715`)
- **Replikation:** `SR_α=+0.031`, Long-Leg `-0.020`, **Short-Leg `+0.163`**, Beta `+0.027`, MaxDD `28.4%`, AnnNetRet `+0.88%`
- **Alle 3 Modi (Top je Modus, Z1 1x / 2x / Rep):**
  - `SECTOR_NEUTRAL_MOM` (lb=180, skip=10, reb=21, q=0.2): Z1 `1x=+0.164` / `2x=+0.005` (L `+0.197`, S `-0.006`) | Rep `1x=+0.031` (L `-0.020`, S `+0.163`)
  - `HEDGED_WEAKNESS_SHORT` (lb=180, skip=10, reb=21, q=0.2): Z1 `1x=+0.079` / `2x=-0.100` (L `+0.073`, S `-0.040`) | Rep `1x=-0.159` (L `-0.294`, S `-0.201`)
  - `SECTOR_NEUTRAL_REV` (lb=20, skip=0, reb=10, q=0.2): Z1 `1x=-0.077` / `2x=-0.403` (L `-0.014`, S `+0.005`) | Rep `1x=-0.427` (L `+0.171`, S `-0.692`)

## 4. P3 – US Consolidated SIP `30m` Intraday & `F13_INTRADAY_SHORT_US` (mit SEC Rule 201 SSR & EOD-Flat, Grad-A-Holdout `2024-07..2026-12` VERSIEGELT)
- **Datenbasis:** 33/33 US-Aktien (US-30 + `INTC, BA, PYPL`) über Alpaca `feed=sip`, `adjustment=all`, ~22.580 RTH-Bars pro Aktie (>99,9 % Vollständigkeit).
- **Gen-0 Baselines (Zone 1 `2020-10..2024-06`, Top 6 + F09 + F13):**
| Familie | Horizont | SR_α 1x | E[R] 1x | E[R] 2x | Trades | Long E[R] | Short E[R] | Placebo p | Beat? |
|---|---|---:|---:|---:|---:|---:|---:|---:|:---:|
| F06_TREND_PULLBACK | SWING_HOLD | -0.130 | +0.002 | -0.057 | 3466 | +0.094 | -0.121 | 0.0438 | False |
| F03_VOL_SQUEEZE_BREAK | SWING_HOLD | -1.306 | -0.079 | -0.147 | 2077 | -0.001 | -0.164 | 0.4980 | False |
| F07_TSMOM_THRUST | SWING_HOLD | -1.319 | -0.053 | -0.098 | 1603 | +0.018 | -0.160 | 0.8367 | False |
| F07_TSMOM_THRUST | SHORT_HOLD | -1.946 | -0.045 | -0.082 | 2320 | -0.015 | -0.091 | 0.6295 | False |
| F01_DONCHIAN_BREAKOUT | SWING_HOLD | -2.001 | -0.085 | -0.144 | 3519 | -0.026 | -0.152 | 0.9522 | False |
| F05_MEAN_REV_ZSCORE_RSI | SWING_HOLD | -2.207 | -0.055 | -0.104 | 7148 | -0.019 | -0.087 | 0.4024 | False |
| F13_INTRADAY_SHORT_US | SWING_HOLD | -3.295 | -0.068 | -0.115 | 3956 | +0.000 | -0.068 | 0.7928 | False |
| F13_INTRADAY_SHORT_US | SHORT_HOLD | -3.482 | -0.067 | -0.115 | 3958 | +0.000 | -0.067 | 0.6733 | False |
| F09_OPENING_RANGE_US | SWING_HOLD | -4.664 | -0.052 | -0.098 | 8694 | -0.048 | -0.055 | 0.6175 | False |
| F09_OPENING_RANGE_US | SHORT_HOLD | -4.700 | -0.052 | -0.098 | 8711 | -0.048 | -0.056 | 0.2749 | False |
- **Nested-WFA Evolution (`us_30m_sip_v2`):** Stage = **`NO_CHAMPION`** (`No feasible genome with plateau_median_sr > 0.0 in Zone 1`) | Concat Nested OOS `SR_α = -1.840` (3/4 Outer Folds sauber `NO_CHAMPION`, 1 Fold `UI4_2024H1` F06 fiel OOS auf `-1,840`).
- **Top 3 Archivzellen (Zone 1, 1,5x Kosten — alle unzulässig oder negativ):**
  - `F07_TSMOM_THRUST / SHORT_HOLD`: feas=`False` viol=`0.534` SR1.5x=`-1.254` plat=`-1.430` ep/yr=`278.8` (L `+0.000` / S `-0.039`)
  - `F06_TREND_PULLBACK / SWING_HOLD`: feas=`False` viol=`1.855` SR1.5x=`-0.662` plat=`-0.662` ep/yr=`787.6` (L `+0.048` / S `-0.108`)
  - `F03_VOL_SQUEEZE_BREAK / SWING_HOLD`: feas=`False` viol=`2.184` SR1.5x=`-2.015` plat=`-2.015` ep/yr=`989.8` (L `+0.029` / S `-0.162`)
