# Strategy Evolution Lab v2.0 – Vollständiger Ergebnisbericht (Runde 1)

## 1. Labor-Kalibrierung (Opus P0-7, Google Colab + Numba)
- Negativkontrolle (8 blockpermutierte korrelierte Null-Läufe): **Stage-A-Rate = 0.0%** (0/8 Falsch-Positive)
- Positivkontrolle (4 eingepflanzte Edge-Läufe): **Erkennungsrate = 100.0%** (4/4 STAGE_A, OOS SR_α = [7.3043, 7.1453, 7.0204, 7.6839])
- Laufzeit: 178.1s auf Google Colab (`numba=True`)

## 2. Gen-0 Baselines (0 Filter, vor Evolution) vs. Circular-Shift Placebo

### CRYPTO_SWING (1d)
| Familie | Horizont | SR_α (1x) | E[R] 1x | E[R] 2x | Trades | Long E[R] | Short E[R] | Placebo p | Beat? |
|---|---|---:|---:|---:|---:|---:|---:|---:|:---:|
| F03_VOL_SQUEEZE_BREAK | SHORT_HOLD | +0.598 | +0.299 | +0.204 | 131 | +0.316 | +0.281 | 0.0100 | True |
| F03_VOL_SQUEEZE_BREAK | SWING_HOLD | +0.580 | +0.294 | +0.191 | 131 | +0.285 | +0.303 | 0.0399 | True |
| F01_DONCHIAN_BREAKOUT | SHORT_HOLD | +0.245 | +0.107 | -0.012 | 311 | +0.108 | +0.104 | 0.1836 | False |
| F01_DONCHIAN_BREAKOUT | SWING_HOLD | +0.191 | +0.089 | -0.032 | 308 | +0.114 | +0.047 | 0.3134 | False |
| F06_TREND_PULLBACK | SWING_HOLD | -0.470 | -0.087 | -0.210 | 415 | -0.145 | -0.037 | 0.7904 | False |
| F06_TREND_PULLBACK | SHORT_HOLD | -0.587 | -0.104 | -0.223 | 420 | -0.122 | -0.090 | 0.8064 | False |

### CRYPTO_SWING (4h)
| Familie | Horizont | SR_α (1x) | E[R] 1x | E[R] 2x | Trades | Long E[R] | Short E[R] | Placebo p | Beat? |
|---|---|---:|---:|---:|---:|---:|---:|---:|:---:|
| F01_DONCHIAN_BREAKOUT | SHORT_HOLD | +0.781 | +0.080 | +0.003 | 1261 | +0.136 | +0.009 | 0.0020 | True |
| F01_DONCHIAN_BREAKOUT | SWING_HOLD | +0.722 | +0.114 | -0.003 | 969 | +0.160 | +0.055 | 0.0100 | True |
| F06_TREND_PULLBACK | SWING_HOLD | +0.465 | +0.074 | -0.019 | 1109 | +0.127 | +0.013 | 0.0180 | True |
| F03_VOL_SQUEEZE_BREAK | SWING_HOLD | +0.232 | +0.055 | -0.048 | 574 | +0.188 | -0.062 | 0.0898 | False |
| F03_VOL_SQUEEZE_BREAK | SHORT_HOLD | +0.186 | +0.036 | -0.023 | 665 | +0.101 | -0.019 | 0.0080 | True |
| F06_TREND_PULLBACK | SHORT_HOLD | -0.438 | -0.016 | -0.072 | 1651 | +0.008 | -0.039 | 0.0878 | False |

### CRYPTO_SWING (1h)
| Familie | Horizont | SR_α (1x) | E[R] 1x | E[R] 2x | Trades | Long E[R] | Short E[R] | Placebo p | Beat? |
|---|---|---:|---:|---:|---:|---:|---:|---:|:---:|
| F06_TREND_PULLBACK | SWING_HOLD | +0.018 | +0.004 | -0.057 | 3189 | +0.022 | -0.014 | 0.0033 | True |
| F01_DONCHIAN_BREAKOUT | SWING_HOLD | -0.073 | -0.001 | -0.064 | 2970 | +0.050 | -0.055 | 0.0199 | False |
| F03_VOL_SQUEEZE_BREAK | SWING_HOLD | -0.247 | -0.011 | -0.078 | 2108 | +0.022 | -0.040 | 0.0332 | False |
| F03_VOL_SQUEEZE_BREAK | SHORT_HOLD | -0.568 | -0.009 | -0.055 | 3206 | -0.015 | -0.004 | 0.0033 | False |
| F01_DONCHIAN_BREAKOUT | SHORT_HOLD | -0.666 | -0.014 | -0.062 | 4868 | -0.005 | -0.025 | 0.0033 | False |
| F07_TSMOM_THRUST | SWING_HOLD | -0.779 | -0.079 | -0.125 | 222 | -0.066 | -0.091 | 0.5681 | False |

### US_1D (1d)
| Familie | Horizont | SR_α (1x) | E[R] 1x | E[R] 2x | Trades | Long E[R] | Short E[R] | Placebo p | Beat? |
|---|---|---:|---:|---:|---:|---:|---:|---:|:---:|
| F03_VOL_SQUEEZE_BREAK | SHORT_HOLD | +0.030 | -0.011 | -0.075 | 1183 | +0.141 | -0.176 | 0.0199 | True |
| F03_VOL_SQUEEZE_BREAK | SWING_HOLD | -0.038 | -0.019 | -0.085 | 1179 | +0.137 | -0.189 | 0.0677 | False |
| F06_TREND_PULLBACK | SWING_HOLD | -0.185 | +0.020 | -0.059 | 3489 | +0.128 | -0.210 | 0.1713 | False |
| F06_TREND_PULLBACK | SHORT_HOLD | -0.200 | +0.011 | -0.074 | 3625 | +0.113 | -0.204 | 0.1833 | False |
| F07_TSMOM_THRUST | SWING_HOLD | -0.461 | -0.010 | -0.093 | 473 | +0.040 | -0.236 | 0.8845 | False |
| F07_TSMOM_THRUST | SHORT_HOLD | -0.532 | -0.046 | -0.138 | 485 | -0.007 | -0.228 | 0.9681 | False |

## 3. Nested Walk-Forward MAP-Elites Evolution & 6 Champion-Gates

### crypto_1d_v2 — `STAGE_C` (5 Assets, 1d, 44.4s auf google_colab)
- **Champion:** `F01_DONCHIAN_BREAKOUT` (SHORT_HOLD) | `p1=30.0, p2=0.25, SL=1.5xDailyATR, exit_mode=2, exit_param=1.0, filters=[]`
- **Zone 1 (1,5x Kosten):** Feasible=`True` ([]) | `SR_a=+1.187` | Plateau=`+1.118` | CVaR40=`+0.180` | `ep/yr=46.6` (`N_eff=161.7`)
- **Direction Breakdown (Z1):** All `n=249, E[R]=+0.534, PF=2.15` | Long `n=147, E[R]=+0.692` | Short `n=102, E[R]=+0.306`
- **G1 Nested OOS:** `True` | Concat `SR_a=+0.704` | MaxDD=`8.8%` | Folds=`3/3`
- **G2 Max-Stat Bootstrap:** `False` | `p=0.4429` (`N_trials=361`)
- **G3 Circular Placebo:** `True` | `p=0.0020` (Real `SR_a=+1.261` vs p95 `+0.546`)
- **G4 2x Cost+Carry Stress:** `True` | `E[R]@2x=+0.482`, `SR_a@2x=+1.052` | Bench20bp `E[R]=+0.595`
- **G5 PBO (CSCV S=16):** `True` | `PBO=0.104`
- **G6 Replication (GRADE_B_SEEN):** `False` | `SR_a=+0.590`, `E[R]=+0.425`, MaxDD=`6.3%`, Trades=`184` (Long `+0.546` / Short `+0.224`), Bootstrap-q10-Floor=`+0.608`
- **DSR Diagnostics:** `DSR(N_total)=0.0000`, `DSR(N_cluster)=0.0015`
- **Outer Folds Detail:**
  - `C1_2020`: `F03_VOL_SQUEEZE_BREAK` (SHORT_HOLD, filt=`[]`) -> OOS `SR_a=+0.181`, `E[R]=+0.013`, Trades=`67`
  - `C2_2021`: `F03_VOL_SQUEEZE_BREAK` (SWING_HOLD, filt=`[]`) -> OOS `SR_a=+1.042`, `E[R]=+0.237`, Trades=`69`
  - `C3_2022`: `F03_VOL_SQUEEZE_BREAK` (SHORT_HOLD, filt=`[]`) -> OOS `SR_a=+0.784`, `E[R]=+0.288`, Trades=`73`
- **Top 4 MAP-Elites Archive Cells (Zone 1):**
  - `F01_DONCHIAN_BREAKOUT / SHORT_HOLD`: feas=`True` fit=`+0.649` SR1.5x=`+1.187` plat=`+1.118` ep/yr=`46.6` filt=`[]` (L `+0.692` / S `+0.306`)
  - `F03_VOL_SQUEEZE_BREAK / SHORT_HOLD`: feas=`True` fit=`+0.476` SR1.5x=`+1.109` plat=`+1.028` ep/yr=`65.6` filt=`[]` (L `+0.474` / S `+0.077`)
  - `F01_DONCHIAN_BREAKOUT / SWING_HOLD`: feas=`False` fit=`+0.330` SR1.5x=`+0.748` plat=`+0.694` ep/yr=`43.2` filt=`[]` (L `+0.502` / S `+0.491`)
  - `F03_VOL_SQUEEZE_BREAK / SWING_HOLD`: feas=`False` fit=`+0.421` SR1.5x=`+1.099` plat=`+0.907` ep/yr=`59.6` filt=`[]` (L `+0.993` / S `+0.137`)

### crypto_4h_v2 — `STAGE_C` (5 Assets, 4h, 67.2s auf google_colab)
- **Champion:** `F01_DONCHIAN_BREAKOUT` (SWING_HOLD) | `p1=30.0, p2=0.0, SL=1.0xDailyATR, exit_mode=2, exit_param=1.0, filters=[]`
- **Zone 1 (1,5x Kosten):** Feasible=`True` ([]) | `SR_a=+1.020` | Plateau=`+0.966` | CVaR40=`+0.267` | `ep/yr=202.2` (`N_eff=511.0`)
- **Direction Breakdown (Z1):** All `n=1045, E[R]=+0.202, PF=1.40` | Long `n=548, E[R]=+0.303` | Short `n=497, E[R]=+0.091`
- **G1 Nested OOS:** `True` | Concat `SR_a=+0.732` | MaxDD=`13.8%` | Folds=`2/3`
- **G2 Max-Stat Bootstrap:** `False` | `p=0.5315` (`N_trials=450`)
- **G3 Circular Placebo:** `True` | `p=0.0020` (Real `SR_a=+1.318` vs p95 `+0.477`)
- **G4 2x Cost+Carry Stress:** `True` | `E[R]@2x=+0.137`, `SR_a@2x=+0.668` | Bench20bp `E[R]=+0.288`
- **G5 PBO (CSCV S=16):** `False` | `PBO=0.238`
- **G6 Replication (GRADE_B_SEEN):** `False` | `SR_a=+0.267`, `E[R]=+0.079`, MaxDD=`27.4%`, Trades=`990` (Long `+0.184` / Short `-0.041`), Bootstrap-q10-Floor=`+0.432`
- **DSR Diagnostics:** `DSR(N_total)=0.0000`, `DSR(N_cluster)=0.0904`
- **Outer Folds Detail:**
  - `C1_2020`: `F01_DONCHIAN_BREAKOUT` (SHORT_HOLD, filt=`[]`) -> OOS `SR_a=+1.748`, `E[R]=+0.190`, Trades=`238`
  - `C2_2021`: `F03_VOL_SQUEEZE_BREAK` (SWING_HOLD, filt=`[]`) -> OOS `SR_a=+0.697`, `E[R]=+0.053`, Trades=`275`
  - `C3_2022`: `F01_DONCHIAN_BREAKOUT` (SWING_HOLD, filt=`[]`) -> OOS `SR_a=-0.184`, `E[R]=-0.020`, Trades=`214`
- **Top 4 MAP-Elites Archive Cells (Zone 1):**
  - `F01_DONCHIAN_BREAKOUT / SWING_HOLD`: feas=`True` fit=`+0.617` SR1.5x=`+1.020` plat=`+0.966` ep/yr=`202.2` filt=`[]` (L `+0.303` / S `+0.091`)
  - `F01_DONCHIAN_BREAKOUT / SHORT_HOLD`: feas=`True` fit=`+0.482` SR1.5x=`+0.897` plat=`+0.785` ep/yr=`145.0` filt=`[]` (L `+0.129` / S `+0.044`)
  - `F06_TREND_PULLBACK / SWING_HOLD`: feas=`True` fit=`-0.334` SR1.5x=`+0.489` plat=`+0.379` ep/yr=`178.8` filt=`[]` (L `+0.098` / S `+0.009`)
  - `F03_VOL_SQUEEZE_BREAK / SWING_HOLD`: feas=`False` fit=`+0.234` SR1.5x=`+0.840` plat=`+0.788` ep/yr=`332.8` filt=`[]` (L `+0.114` / S `+0.016`)

### crypto_1h_v2 — `STAGE_C` (5 Assets, 1h, 76.72s auf google_colab)
- **Champion:** `F01_DONCHIAN_BREAKOUT` (SWING_HOLD) | `p1=80.0, p2=0.25, SL=1.0xDailyATR, exit_mode=1, exit_param=4.0, filters=[]`
- **Zone 1 (1,5x Kosten):** Feasible=`False` (['asset_conc=0.36>0.35', 'yr_conc=0.41>0.40']) | `SR_a=+0.360` | Plateau=`+0.173` | CVaR40=`-0.316` | `ep/yr=383.7` (`N_eff=959.2`)
- **Direction Breakdown (Z1):** All `n=2004, E[R]=+0.030, PF=1.08` | Long `n=1079, E[R]=+0.080` | Short `n=925, E[R]=-0.029`
- **G1 Nested OOS:** `True` | Concat `SR_a=+0.019` | MaxDD=`9.1%` | Folds=`2/3`
- **G2 Max-Stat Bootstrap:** `False` | `p=1.0000` (`N_trials=196`)
- **G3 Circular Placebo:** `True` | `p=0.0033` (Real `SR_a=+0.795` vs p95 `-0.083`)
- **G4 2x Cost+Carry Stress:** `False` | `E[R]@2x=-0.010`, `SR_a@2x=-0.187` | Bench20bp `E[R]=+0.085`
- **G5 PBO (CSCV S=16):** `True` | `PBO=0.010`
- **G6 Replication (GRADE_B_SEEN):** `False` | `SR_a=-0.307`, `E[R]=-0.006`, MaxDD=`30.4%`, Trades=`1791` (Long `+0.034` / Short `-0.053`), Bootstrap-q10-Floor=`-0.265`
- **DSR Diagnostics:** `DSR(N_total)=0.0000`, `DSR(N_cluster)=0.0000`
- **Outer Folds Detail:**
  - `C1_2020`: `F01_DONCHIAN_BREAKOUT` (SHORT_HOLD, filt=`[]`) -> OOS `SR_a=+0.538`, `E[R]=+0.025`, Trades=`468`
  - `C2_2021`: `F07_TSMOM_THRUST` (SHORT_HOLD, filt=`[]`) -> OOS `SR_a=+0.760`, `E[R]=+0.026`, Trades=`215`
  - `C3_2022`: `F07_TSMOM_THRUST` (SHORT_HOLD, filt=`[]`) -> OOS `SR_a=-1.707`, `E[R]=-0.054`, Trades=`263`
- **Top 4 MAP-Elites Archive Cells (Zone 1):**
  - `F01_DONCHIAN_BREAKOUT / SWING_HOLD`: feas=`False` fit=`-0.071` SR1.5x=`+0.360` plat=`+0.173` ep/yr=`383.7` filt=`[]` (L `+0.080` / S `-0.029`)
  - `F07_TSMOM_THRUST / SWING_HOLD`: feas=`False` fit=`+0.534` SR1.5x=`+0.834` plat=`+0.703` ep/yr=`185.0` filt=`[]` (L `+0.087` / S `+0.042`)
  - `F03_VOL_SQUEEZE_BREAK / SHORT_HOLD`: feas=`False` fit=`-0.763` SR1.5x=`-0.080` plat=`-0.471` ep/yr=`257.2` filt=`[]` (L `-0.014` / S `+0.020`)
  - `F06_TREND_PULLBACK / SWING_HOLD`: feas=`False` fit=`-0.571` SR1.5x=`+0.033` plat=`+0.033` ep/yr=`461.9` filt=`[]` (L `+0.013` / S `-0.005`)

### us_1d_v2 — `STAGE_C` (30 Assets, 1d, 267.27s auf google_colab)
- **Champion:** `F06_TREND_PULLBACK` (SHORT_HOLD) | `p1=200.0, p2=40.0, SL=1.5xDailyATR, exit_mode=2, exit_param=1.0, filters=['ADX_RANGE']`
- **Zone 1 (1,5x Kosten):** Feasible=`True` ([]) | `SR_a=-0.038` | Plateau=`-0.084` | CVaR40=`-0.604` | `ep/yr=203.5` (`N_eff=1499.4`)
- **Direction Breakdown (Z1):** All `n=3684, E[R]=+0.014, PF=1.05` | Long `n=2583, E[R]=+0.061` | Short `n=1101, E[R]=-0.098` | Tech=+0.017 vs Non-Tech=+0.012
- **G1 Nested OOS:** `False` | Concat `SR_a=-0.226` | MaxDD=`25.4%` | Folds=`2/4`
- **G2 Max-Stat Bootstrap:** `False` | `p=1.0000` (`N_trials=366`)
- **G3 Circular Placebo:** `True` | `p=0.0025` (Real `SR_a=+0.220` vs p95 `-0.118`)
- **G4 2x Cost+Carry Stress:** `False` | `E[R]@2x=-0.006`, `SR_a@2x=-0.309` | Bench20bp `E[R]=+0.008`
- **G5 PBO (CSCV S=16):** `False` | `PBO=0.472`
- **G6 Replication (GRADE_B_SEEN):** `True` | `SR_a=-0.112`, `E[R]=+0.029`, MaxDD=`22.0%`, Trades=`2073` (Long `+0.062` / Short `-0.062`), Bootstrap-q10-Floor=`-0.524`
- **DSR Diagnostics:** `DSR(N_total)=0.0002`, `DSR(N_cluster)=0.0182`
- **Outer Folds Detail:**
  - `F1_2013_14`: `F01_DONCHIAN_BREAKOUT` (SHORT_HOLD, filt=`['ADX_RANGE', 'TREND_ALIGN']`) -> OOS `SR_a=+0.535`, `E[R]=+0.026`, Trades=`157`
  - `F2_2015_16`: `F03_VOL_SQUEEZE_BREAK` (SWING_HOLD, filt=`[]`) -> OOS `SR_a=-0.688`, `E[R]=-0.168`, Trades=`123`
  - `F3_2017_18`: `F03_VOL_SQUEEZE_BREAK` (SHORT_HOLD, filt=`['TREND_ALIGN']`) -> OOS `SR_a=+0.323`, `E[R]=+0.185`, Trades=`115`
  - `F4_2019`: `F01_DONCHIAN_BREAKOUT` (SWING_HOLD, filt=`[]`) -> OOS `SR_a=-1.230`, `E[R]=-0.247`, Trades=`66`
- **Top 4 MAP-Elites Archive Cells (Zone 1):**
  - `F06_TREND_PULLBACK / SHORT_HOLD`: feas=`True` fit=`-0.752` SR1.5x=`-0.038` plat=`-0.084` ep/yr=`203.5` filt=`['ADX_RANGE']` (L `+0.061` / S `-0.098`)
  - `F06_TREND_PULLBACK / SWING_HOLD`: feas=`True` fit=`-1.016` SR1.5x=`-0.160` plat=`-0.173` ep/yr=`120.7` filt=`['ADX_RANGE']` (L `+0.110` / S `-0.165`)
  - `F07_TSMOM_THRUST / SWING_HOLD`: feas=`False` fit=`-0.226` SR1.5x=`+0.102` plat=`+0.058` ep/yr=`21.5` filt=`[]` (L `+0.255` / S `-0.320`)
  - `F07_TSMOM_THRUST / SHORT_HOLD`: feas=`False` fit=`-0.364` SR1.5x=`-0.021` plat=`-0.096` ep/yr=`24.1` filt=`[]` (L `+0.162` / S `-0.108`)
