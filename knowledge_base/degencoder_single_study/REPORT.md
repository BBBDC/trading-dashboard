# degencoder Einzel-Indikator Studie (Alle Assets × Timeframes 5m–1w)

- **Abgeschlossen:** `2026-12-31T10:51:40Z` (Laufzeit: `148.34s` auf `google_colab`, Numba: `True`)
- **Kausalitäts- & Paritäts-Selbsttest:** `causality=PASSED`, `parity=PASSED`
- **Abdeckung:** **278** eindeutige Assets · **1335** Asset×TF-Serien · **20,541,330** Kerzen (`5m` bis `1w`, ohne `1m`)
- **Einzel-Ergebnisse gesamt:** `56,070` (`Asset × TF × Indikator × Richtung`) · **Gepoolte Aggregate:** `9,324`
- **Split-Verteilung:** `{'CALENDAR_HOLDOUT': 781, 'CHRONO_70_30': 551, 'IS_ONLY': 3}`
- **Asset-Klassen:** `{'Commodity': 115, 'Crypto': 271, 'ETF_Index': 175, 'EU_Equity': 128, 'Forex': 81, 'US_Equity': 565}`
- **Quellen:** `{'audit_etf_1d': 11, 'audit_sp500_1d': 38, 'cache_binance': 140, 'cache_tv': 154, 'cache_yahoo': 607, 'crypto_breadth_1d': 30, 'parquet_crypto': 40, 'parquet_fx': 1, 'parquet_us': 180, 'sip_30m': 33, 'sip_panel_1d': 101}`

## 1. Multiple-Testing-Bilanz (Benjamini-Hochberg FDR, `q < 0.05`, `E[R] > 0`)

### Einzel-Tests (`Asset × TF × Indikator`, `IS trades ≥ 20`)
- **ALL:** `6 / 10464` positiv & FDR-signifikant
- **LONG:** `8 / 7766` positiv & FDR-signifikant
- **SHORT:** `2 / 8281` positiv & FDR-signifikant

### Gepoolte Tests (`IS trades ≥ 30`)
- `ALL_SERIES:ALL:CLASS_TF`: **5 / 659** positiv & FDR-signifikant
- `ALL_SERIES:ALL:GLOBAL_ALL`: **0 / 14** positiv & FDR-signifikant
- `ALL_SERIES:ALL:GLOBAL_TF`: **5 / 126** positiv & FDR-signifikant
- `ALL_SERIES:LONG:CLASS_TF`: **89 / 635** positiv & FDR-signifikant
- `ALL_SERIES:LONG:GLOBAL_ALL`: **0 / 14** positiv & FDR-signifikant
- `ALL_SERIES:LONG:GLOBAL_TF`: **36 / 126** positiv & FDR-signifikant
- `ALL_SERIES:SHORT:CLASS_TF`: **0 / 640** positiv & FDR-signifikant
- `ALL_SERIES:SHORT:GLOBAL_ALL`: **0 / 14** positiv & FDR-signifikant
- `ALL_SERIES:SHORT:GLOBAL_TF`: **0 / 126** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:ALL:CLASS_TF`: **3 / 442** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:ALL:GLOBAL_ALL`: **0 / 14** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:ALL:GLOBAL_TF`: **4 / 126** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:LONG:CLASS_TF`: **83 / 426** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:LONG:GLOBAL_ALL`: **0 / 14** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:LONG:GLOBAL_TF`: **35 / 126** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:SHORT:CLASS_TF`: **0 / 432** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:SHORT:GLOBAL_ALL`: **0 / 14** positiv & FDR-signifikant
- `CALENDAR_HOLDOUT_ONLY:SHORT:GLOBAL_TF`: **0 / 126** positiv & FDR-signifikant

## 2. Globales Ranking aller 14 Indikatoren (Alle Serien, Alle TFs, ALL L&S)

### IS+Val
| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DGC_VSA_NoSupply` | 163,260 | 41.3 | 0.93 | -0.049 | -0.119 | -7966.2 | 9425.5 | -6.54 | 1.0000 | 49.7 | +0.01 | 1.01 |
| `DGC_NoTradeZone` | 72,796 | 40.8 | 0.91 | -0.057 | -0.128 | -4130.1 | 4437.5 | -6.88 | 1.0000 | 48.8 | +0.01 | 1.05 |
| `DGC_AlignmentEnds` | 56,519 | 40.9 | 0.91 | -0.059 | -0.129 | -3335.2 | 3449.3 | -5.63 | 1.0000 | 48.5 | +0.01 | 1.06 |
| `DGC_VSA_Climax` | 158,978 | 40.6 | 0.90 | -0.066 | -0.139 | -10433.0 | 10679.3 | -10.99 | 1.0000 | 48.9 | +0.01 | 1.06 |
| `DGC_FVG` | 190,367 | 40.6 | 0.90 | -0.068 | -0.138 | -12928.9 | 13479.2 | -12.96 | 1.0000 | 49.6 | +0.01 | 1.03 |
| `COMP_RSIDiv` | 81,249 | 40.4 | 0.89 | -0.077 | -0.145 | -6234.0 | 6246.2 | -10.04 | 1.0000 | 50.1 | +0.00 | 1.01 |
| `DGC_OB_All` | 73,661 | 40.0 | 0.88 | -0.078 | -0.145 | -5723.1 | 5914.7 | -10.87 | 1.0000 | 51.3 | +0.01 | 0.94 |
| `COMP_GoldenPocket` | 163,660 | 40.1 | 0.88 | -0.084 | -0.158 | -13816.2 | 13833.8 | -18.56 | 1.0000 | 49.6 | -0.00 | 0.98 |
| `DGC_OB_GradeA_Sweep` | 13,262 | 39.1 | 0.86 | -0.096 | -0.165 | -1276.4 | 1314.0 | -6.92 | 1.0000 | 51.4 | -0.00 | 0.92 |
| `DGC_GoodBuySell` | 180,679 | 39.5 | 0.85 | -0.101 | -0.170 | -18251.6 | 18254.3 | -12.59 | 1.0000 | 49.6 | -0.02 | 0.97 |
| `DGC_GoodBuySell_ExNTZ` | 176,354 | 39.5 | 0.85 | -0.102 | -0.171 | -17916.4 | 17972.8 | -12.37 | 1.0000 | 49.6 | -0.03 | 0.97 |
| `DGC_ChaosBandBreak` | 87,456 | 39.1 | 0.85 | -0.103 | -0.175 | -9028.4 | 9029.3 | -8.96 | 1.0000 | 50.7 | -0.03 | 0.84 |
| `DGC_InstPocket` | 96,740 | 39.2 | 0.84 | -0.109 | -0.177 | -10577.9 | 10584.0 | -9.97 | 1.0000 | 49.7 | -0.03 | 0.95 |
| `DGC_BuySellArea` | 91,041 | 38.5 | 0.82 | -0.126 | -0.194 | -11464.0 | 11529.2 | -13.09 | 1.0000 | 50.8 | -0.04 | 0.90 |

### OOS / Holdout
| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DGC_AlignmentEnds` | 34,808 | 41.7 | 0.94 | -0.043 | -0.111 | -1512.7 | 1997.5 | -3.23 | 1.0000 | 48.8 | +0.02 | 1.10 |
| `DGC_NoTradeZone` | 44,674 | 41.3 | 0.93 | -0.050 | -0.118 | -2229.1 | 2629.7 | -4.46 | 1.0000 | 48.8 | +0.01 | 1.05 |
| `DGC_VSA_Climax` | 93,016 | 41.0 | 0.92 | -0.057 | -0.128 | -5291.0 | 6003.5 | -6.82 | 1.0000 | 48.5 | +0.03 | 1.09 |
| `DGC_VSA_NoSupply` | 97,954 | 40.5 | 0.90 | -0.069 | -0.136 | -6742.8 | 6752.6 | -6.67 | 1.0000 | 49.4 | -0.00 | 0.99 |
| `COMP_RSIDiv` | 49,476 | 40.5 | 0.89 | -0.076 | -0.143 | -3786.9 | 3873.8 | -6.91 | 1.0000 | 50.2 | +0.01 | 1.00 |
| `DGC_FVG` | 113,479 | 40.3 | 0.88 | -0.079 | -0.147 | -9014.2 | 9112.0 | -11.24 | 1.0000 | 49.5 | +0.01 | 1.02 |
| `DGC_InstPocket` | 57,283 | 40.3 | 0.87 | -0.086 | -0.152 | -4905.8 | 4916.6 | -4.99 | 1.0000 | 50.6 | -0.01 | 0.96 |
| `DGC_GoodBuySell` | 106,786 | 40.3 | 0.87 | -0.086 | -0.154 | -9190.2 | 9266.3 | -7.20 | 1.0000 | 50.2 | -0.01 | 0.98 |
| `DGC_GoodBuySell_ExNTZ` | 103,955 | 40.3 | 0.87 | -0.086 | -0.154 | -8954.3 | 9058.8 | -7.01 | 1.0000 | 50.2 | -0.01 | 0.98 |
| `DGC_BuySellArea` | 54,661 | 39.5 | 0.86 | -0.094 | -0.161 | -5150.4 | 5152.6 | -6.27 | 1.0000 | 51.5 | -0.02 | 0.91 |
| `COMP_GoldenPocket` | 97,425 | 40.0 | 0.86 | -0.095 | -0.167 | -9279.2 | 9283.1 | -15.40 | 1.0000 | 49.7 | -0.00 | 0.98 |
| `DGC_OB_GradeA_Sweep` | 8,529 | 39.2 | 0.86 | -0.097 | -0.162 | -827.2 | 858.2 | -5.35 | 1.0000 | 51.6 | -0.01 | 0.90 |
| `DGC_OB_All` | 45,180 | 39.0 | 0.85 | -0.103 | -0.169 | -4667.5 | 4727.7 | -9.70 | 1.0000 | 50.9 | -0.01 | 0.91 |
| `DGC_ChaosBandBreak` | 56,510 | 39.3 | 0.85 | -0.104 | -0.174 | -5888.4 | 5906.1 | -6.06 | 1.0000 | 52.1 | -0.01 | 0.86 |

## 3. Globales Ranking – Nur Kalender-Holdout-Serien (ALL L&S)

### IS+Val
| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DGC_VSA_NoSupply` | 125,188 | 41.7 | 0.94 | -0.042 | -0.113 | -5295.3 | 6757.7 | -4.68 | 1.0000 | 50.0 | +0.02 | 1.02 |
| `DGC_NoTradeZone` | 54,179 | 41.1 | 0.92 | -0.054 | -0.126 | -2954.4 | 3264.6 | -5.44 | 1.0000 | 48.7 | +0.01 | 1.05 |
| `DGC_AlignmentEnds` | 42,005 | 41.1 | 0.92 | -0.056 | -0.126 | -2340.7 | 2465.5 | -4.33 | 1.0000 | 48.5 | +0.00 | 1.05 |
| `DGC_FVG` | 147,424 | 40.8 | 0.90 | -0.065 | -0.134 | -9528.2 | 10080.0 | -10.30 | 1.0000 | 49.7 | +0.01 | 1.03 |
| `DGC_VSA_Climax` | 117,441 | 40.7 | 0.90 | -0.068 | -0.143 | -8027.9 | 8272.8 | -9.46 | 1.0000 | 49.0 | +0.01 | 1.05 |
| `COMP_RSIDiv` | 61,232 | 40.5 | 0.89 | -0.078 | -0.147 | -4791.2 | 4805.1 | -8.40 | 1.0000 | 50.3 | +0.00 | 1.02 |
| `DGC_OB_All` | 56,964 | 40.1 | 0.88 | -0.079 | -0.147 | -4496.4 | 4698.6 | -9.33 | 1.0000 | 51.5 | +0.01 | 0.95 |
| `COMP_GoldenPocket` | 125,538 | 40.1 | 0.87 | -0.088 | -0.161 | -11023.5 | 11035.8 | -16.12 | 1.0000 | 49.7 | -0.00 | 0.98 |
| `DGC_OB_GradeA_Sweep` | 9,918 | 39.1 | 0.85 | -0.102 | -0.172 | -1014.5 | 1043.1 | -6.17 | 1.0000 | 51.7 | -0.00 | 0.93 |
| `DGC_ChaosBandBreak` | 67,091 | 39.1 | 0.84 | -0.111 | -0.184 | -7463.7 | 7479.5 | -7.87 | 1.0000 | 50.6 | -0.04 | 0.85 |
| `DGC_GoodBuySell` | 139,864 | 39.2 | 0.84 | -0.113 | -0.183 | -15827.7 | 15839.1 | -11.74 | 1.0000 | 49.5 | -0.03 | 0.96 |
| `DGC_GoodBuySell_ExNTZ` | 136,592 | 39.2 | 0.83 | -0.114 | -0.183 | -15559.7 | 15616.8 | -11.55 | 1.0000 | 49.5 | -0.03 | 0.96 |
| `DGC_InstPocket` | 74,999 | 39.0 | 0.82 | -0.121 | -0.190 | -9097.7 | 9118.4 | -9.23 | 1.0000 | 49.6 | -0.04 | 0.95 |
| `DGC_BuySellArea` | 69,158 | 38.2 | 0.80 | -0.138 | -0.207 | -9540.4 | 9585.1 | -11.89 | 1.0000 | 50.8 | -0.05 | 0.90 |

### OOS / Holdout
| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DGC_AlignmentEnds` | 28,442 | 41.9 | 0.95 | -0.033 | -0.100 | -949.4 | 1448.3 | -2.28 | 1.0000 | 48.7 | +0.02 | 1.08 |
| `DGC_NoTradeZone` | 36,733 | 41.4 | 0.93 | -0.045 | -0.113 | -1662.8 | 2006.2 | -3.79 | 1.0000 | 48.8 | +0.01 | 1.04 |
| `DGC_VSA_Climax` | 75,112 | 41.0 | 0.92 | -0.056 | -0.127 | -4213.1 | 4936.6 | -6.00 | 1.0000 | 48.5 | +0.02 | 1.09 |
| `DGC_VSA_NoSupply` | 81,068 | 40.5 | 0.90 | -0.067 | -0.134 | -5439.8 | 5449.1 | -6.01 | 1.0000 | 49.5 | -0.00 | 0.99 |
| `DGC_FVG` | 95,072 | 40.3 | 0.89 | -0.079 | -0.146 | -7507.8 | 7603.7 | -10.33 | 1.0000 | 49.6 | +0.01 | 1.02 |
| `COMP_RSIDiv` | 40,739 | 40.4 | 0.88 | -0.081 | -0.147 | -3314.0 | 3398.5 | -6.66 | 1.0000 | 50.2 | +0.01 | 1.01 |
| `DGC_InstPocket` | 47,634 | 40.4 | 0.87 | -0.087 | -0.153 | -4130.8 | 4139.6 | -4.62 | 1.0000 | 50.6 | -0.01 | 0.96 |
| `DGC_GoodBuySell` | 89,071 | 40.3 | 0.87 | -0.089 | -0.156 | -7929.1 | 7995.4 | -6.81 | 1.0000 | 50.2 | -0.01 | 0.98 |
| `DGC_GoodBuySell_ExNTZ` | 86,712 | 40.3 | 0.87 | -0.090 | -0.157 | -7782.2 | 7887.5 | -6.70 | 1.0000 | 50.2 | -0.01 | 0.98 |
| `DGC_OB_GradeA_Sweep` | 6,991 | 39.6 | 0.87 | -0.090 | -0.154 | -632.1 | 652.5 | -4.55 | 1.0000 | 51.7 | -0.01 | 0.91 |
| `DGC_BuySellArea` | 44,762 | 39.6 | 0.86 | -0.095 | -0.162 | -4272.1 | 4281.3 | -5.87 | 1.0000 | 51.7 | -0.02 | 0.91 |
| `DGC_OB_All` | 37,524 | 39.2 | 0.85 | -0.101 | -0.166 | -3772.4 | 3857.8 | -8.35 | 1.0000 | 51.0 | -0.01 | 0.92 |
| `COMP_GoldenPocket` | 80,668 | 39.9 | 0.86 | -0.101 | -0.172 | -8139.0 | 8162.9 | -14.45 | 1.0000 | 49.7 | -0.00 | 0.98 |
| `DGC_ChaosBandBreak` | 47,453 | 39.3 | 0.84 | -0.108 | -0.178 | -5147.1 | 5163.8 | -5.72 | 1.0000 | 52.2 | -0.02 | 0.85 |

## 4. Long vs. Short Asymmetrie (IS+Val, Alle Serien, Alle TFs)

### Nur LONG
| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DGC_VSA_NoSupply` | 89,374 | 42.9 | 1.00 | +0.003 | -0.067 | +240.9 | 3319.1 | +0.24 | 1.0000 | 50.7 | +0.04 | 1.02 |
| `DGC_AlignmentEnds` | 43,707 | 42.6 | 0.99 | -0.005 | -0.074 | -224.4 | 1714.5 | -0.39 | 1.0000 | 49.4 | +0.03 | 1.07 |
| `DGC_FVG` | 144,792 | 42.4 | 0.98 | -0.012 | -0.081 | -1706.7 | 6093.5 | -1.10 | 1.0000 | 50.7 | +0.04 | 1.05 |
| `DGC_NoTradeZone` | 55,669 | 42.0 | 0.98 | -0.015 | -0.085 | -825.7 | 2409.8 | -1.18 | 1.0000 | 49.6 | +0.04 | 1.06 |
| `COMP_RSIDiv` | 45,165 | 42.2 | 0.97 | -0.018 | -0.087 | -822.4 | 1969.2 | -1.27 | 1.0000 | 51.1 | +0.03 | 1.02 |
| `DGC_OB_All` | 44,015 | 41.7 | 0.96 | -0.026 | -0.092 | -1126.5 | 2369.4 | -1.91 | 1.0000 | 52.3 | +0.05 | 0.95 |
| `COMP_GoldenPocket` | 134,735 | 42.0 | 0.96 | -0.028 | -0.103 | -3779.2 | 6798.1 | -2.47 | 1.0000 | 50.5 | +0.01 | 0.98 |
| `DGC_VSA_Climax` | 117,964 | 41.5 | 0.95 | -0.035 | -0.108 | -4092.7 | 5621.0 | -3.09 | 1.0000 | 49.7 | +0.04 | 1.08 |
| `DGC_GoodBuySell` | 92,981 | 41.6 | 0.94 | -0.038 | -0.108 | -3503.5 | 5208.2 | -2.43 | 1.0000 | 50.6 | +0.03 | 1.00 |
| `DGC_GoodBuySell_ExNTZ` | 87,426 | 41.5 | 0.94 | -0.039 | -0.109 | -3386.9 | 5014.8 | -2.42 | 1.0000 | 50.6 | +0.02 | 1.00 |
| `DGC_InstPocket` | 44,579 | 41.4 | 0.93 | -0.050 | -0.121 | -2210.9 | 3011.3 | -2.37 | 1.0000 | 50.9 | +0.04 | 0.98 |
| `DGC_OB_GradeA_Sweep` | 6,806 | 40.6 | 0.92 | -0.053 | -0.123 | -362.8 | 528.9 | -2.41 | 1.0000 | 52.6 | +0.04 | 0.94 |
| `DGC_ChaosBandBreak` | 49,605 | 40.5 | 0.91 | -0.058 | -0.129 | -2895.0 | 3135.6 | -3.08 | 1.0000 | 51.5 | +0.01 | 0.87 |
| `DGC_BuySellArea` | 43,235 | 40.3 | 0.89 | -0.074 | -0.145 | -3219.9 | 3689.3 | -4.14 | 1.0000 | 51.8 | +0.01 | 0.91 |

### Nur SHORT
| Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | ΣR | MaxDD(R) | t_cl | q_FDR | Hit 5% | Ret 5% | Asym 5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DGC_VSA_Climax` | 98,190 | 39.4 | 0.84 | -0.107 | -0.180 | -10517.5 | 10527.4 | -9.14 | 1.0000 | 47.8 | -0.03 | 1.03 |
| `DGC_NoTradeZone` | 55,883 | 39.3 | 0.84 | -0.109 | -0.179 | -6108.8 | 6113.1 | -8.43 | 1.0000 | 48.0 | -0.01 | 1.04 |
| `DGC_VSA_NoSupply` | 81,960 | 39.4 | 0.84 | -0.110 | -0.181 | -9003.0 | 9004.5 | -7.44 | 1.0000 | 48.8 | -0.01 | 0.99 |
| `DGC_AlignmentEnds` | 43,552 | 39.2 | 0.84 | -0.112 | -0.181 | -4888.4 | 4900.6 | -7.86 | 1.0000 | 47.7 | -0.02 | 1.05 |
| `DGC_FVG` | 140,754 | 39.0 | 0.82 | -0.121 | -0.191 | -17040.1 | 17044.1 | -10.65 | 1.0000 | 48.5 | -0.02 | 1.00 |
| `COMP_RSIDiv` | 49,160 | 38.9 | 0.82 | -0.121 | -0.189 | -5965.1 | 5966.1 | -10.27 | 1.0000 | 49.3 | -0.03 | 1.00 |
| `COMP_GoldenPocket` | 137,690 | 38.9 | 0.82 | -0.127 | -0.201 | -17461.8 | 17470.0 | -11.53 | 1.0000 | 48.8 | -0.01 | 0.99 |
| `DGC_OB_All` | 40,720 | 37.9 | 0.80 | -0.136 | -0.203 | -5555.4 | 5573.4 | -11.63 | 1.0000 | 50.2 | -0.04 | 0.92 |
| `DGC_OB_GradeA_Sweep` | 6,741 | 37.6 | 0.80 | -0.138 | -0.205 | -927.0 | 936.9 | -7.08 | 1.0000 | 50.4 | -0.04 | 0.91 |
| `DGC_ChaosBandBreak` | 48,779 | 38.0 | 0.80 | -0.141 | -0.213 | -6904.4 | 6961.9 | -9.08 | 1.0000 | 49.8 | -0.07 | 0.82 |
| `DGC_GoodBuySell` | 106,837 | 37.7 | 0.78 | -0.155 | -0.223 | -16607.4 | 16611.4 | -14.85 | 1.0000 | 48.7 | -0.07 | 0.95 |
| `DGC_GoodBuySell_ExNTZ` | 100,966 | 37.6 | 0.78 | -0.158 | -0.225 | -15901.7 | 15904.3 | -14.96 | 1.0000 | 48.7 | -0.07 | 0.95 |
| `DGC_InstPocket` | 52,955 | 37.4 | 0.77 | -0.162 | -0.227 | -8555.1 | 8560.9 | -13.67 | 1.0000 | 48.7 | -0.09 | 0.93 |
| `DGC_BuySellArea` | 48,917 | 36.7 | 0.75 | -0.174 | -0.240 | -8495.7 | 8503.1 | -15.46 | 1.0000 | 49.8 | -0.09 | 0.90 |

## 5. Gepoolte Gate-Passer (`trades ≥ 100`, `PF ≥ 1.25`, `E[R] ≥ 0.12`, `2× > 0`, `q_FDR < 0.05`)

| Scope | Klasse | TF | Richtung | Indikator | Trades | WR% | PF | E[R] 1× | E[R] 2× | t_cl | q_FDR |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_OB_All` | 206 | 68.4 | 3.21 | +0.727 | +0.716 | +6.42 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_InstPocket` | 147 | 64.6 | 2.80 | +0.652 | +0.640 | +4.38 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_GoodBuySell` | 125 | 66.4 | 2.87 | +0.640 | +0.632 | +4.09 | 0.0003 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_NoTradeZone` | 170 | 61.8 | 2.53 | +0.588 | +0.579 | +4.48 | 0.0001 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_VSA_NoSupply` | 515 | 62.1 | 2.48 | +0.571 | +0.559 | +8.78 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_NoTradeZone` | 412 | 61.4 | 2.45 | +0.565 | +0.552 | +7.87 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `3d` | `LONG` | `DGC_GoodBuySell_ExNTZ` | 153 | 63.4 | 2.54 | +0.563 | +0.552 | +5.09 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_FVG` | 637 | 61.2 | 2.42 | +0.561 | +0.549 | +8.01 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_AlignmentEnds` | 335 | 61.2 | 2.41 | +0.558 | +0.545 | +7.39 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `3d` | `LONG` | `DGC_AlignmentEnds` | 188 | 62.2 | 2.46 | +0.557 | +0.543 | +5.85 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `COMP_GoldenPocket` | 314 | 61.1 | 2.40 | +0.547 | +0.535 | +6.87 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_BuySellArea` | 115 | 60.0 | 2.35 | +0.546 | +0.537 | +4.16 | 0.0002 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `3d` | `LONG` | `DGC_GoodBuySell` | 175 | 62.3 | 2.44 | +0.537 | +0.526 | +4.94 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `1w` | `LONG` | `DGC_VSA_Climax` | 107 | 61.7 | 2.37 | +0.535 | +0.526 | +2.51 | 0.0334 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_GoodBuySell_ExNTZ` | 273 | 59.3 | 2.24 | +0.510 | +0.499 | +5.70 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_GoodBuySell` | 312 | 59.0 | 2.21 | +0.502 | +0.491 | +6.00 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_GoodBuySell_ExNTZ` | 106 | 61.3 | 2.23 | +0.483 | +0.474 | +3.24 | 0.0044 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_AlignmentEnds` | 131 | 59.5 | 2.19 | +0.481 | +0.471 | +3.76 | 0.0008 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `1w` | `LONG` | `DGC_VSA_NoSupply` | 202 | 58.4 | 2.14 | +0.477 | +0.459 | +4.09 | 0.0003 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_BuySellArea` | 173 | 57.8 | 2.11 | +0.475 | +0.465 | +3.57 | 0.0007 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `1w` | `LONG` | `COMP_GoldenPocket` | 122 | 59.0 | 2.16 | +0.472 | +0.460 | +3.97 | 0.0004 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `COMP_GoldenPocket` | 708 | 57.6 | 2.09 | +0.466 | +0.452 | +8.83 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `3d` | `LONG` | `DGC_AlignmentEnds` | 177 | 60.5 | 2.14 | +0.462 | +0.442 | +4.58 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `ALL` | `DGC_OB_All` | 268 | 58.2 | 2.06 | +0.457 | +0.446 | +4.68 | 0.0002 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_VSA_Climax` | 518 | 57.7 | 2.04 | +0.451 | +0.439 | +5.65 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `COMP_RSIDiv` | 126 | 57.1 | 2.03 | +0.448 | +0.437 | +3.66 | 0.0011 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `3d` | `LONG` | `DGC_NoTradeZone` | 231 | 58.0 | 2.03 | +0.433 | +0.419 | +5.13 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_VSA_NoSupply` | 1,081 | 56.2 | 1.94 | +0.419 | +0.406 | +8.08 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `ALL` | `DGC_VSA_NoSupply` | 597 | 55.9 | 1.92 | +0.412 | +0.401 | +6.73 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `3d` | `LONG` | `DGC_AlignmentEnds` | 1,086 | 56.1 | 1.89 | +0.397 | +0.381 | +9.18 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `1w` | `LONG` | `DGC_VSA_Climax` | 109 | 53.2 | 1.82 | +0.397 | +0.376 | +2.78 | 0.0179 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `1w` | `LONG` | `DGC_VSA_Climax` | 251 | 54.2 | 1.84 | +0.392 | +0.381 | +3.48 | 0.0021 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_GoodBuySell` | 573 | 56.2 | 1.88 | +0.391 | +0.379 | +4.97 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_VSA_NoSupply` | 931 | 55.0 | 1.85 | +0.388 | +0.373 | +8.06 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_OB_All` | 589 | 56.0 | 1.87 | +0.387 | +0.374 | +5.30 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_FVG` | 1,656 | 55.1 | 1.84 | +0.386 | +0.373 | +8.49 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_NoTradeZone` | 532 | 54.7 | 1.84 | +0.379 | +0.366 | +5.09 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `1w` | `LONG` | `DGC_NoTradeZone` | 103 | 56.3 | 1.85 | +0.378 | +0.361 | +2.57 | 0.0305 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `1w` | `LONG` | `DGC_VSA_NoSupply` | 199 | 54.3 | 1.80 | +0.377 | +0.364 | +3.31 | 0.0036 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `1w` | `LONG` | `DGC_FVG` | 279 | 55.9 | 1.83 | +0.376 | +0.364 | +4.07 | 0.0003 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `1w` | `LONG` | `DGC_FVG` | 334 | 54.8 | 1.81 | +0.375 | +0.358 | +4.03 | 0.0003 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `COMP_GoldenPocket` | 901 | 55.3 | 1.83 | +0.372 | +0.358 | +7.51 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_GoodBuySell_ExNTZ` | 499 | 55.3 | 1.80 | +0.362 | +0.350 | +4.66 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `3d` | `LONG` | `DGC_InstPocket` | 461 | 54.4 | 1.78 | +0.361 | +0.347 | +4.47 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `3d` | `LONG` | `DGC_NoTradeZone` | 1,322 | 54.5 | 1.78 | +0.360 | +0.344 | +8.45 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_ChaosBandBreak` | 232 | 55.6 | 1.78 | +0.358 | +0.346 | +2.58 | 0.0296 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_OB_All` | 509 | 52.7 | 1.74 | +0.354 | +0.342 | +5.03 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `3d` | `LONG` | `DGC_VSA_Climax` | 204 | 53.9 | 1.74 | +0.354 | +0.326 | +3.32 | 0.0035 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_AlignmentEnds` | 437 | 54.2 | 1.77 | +0.352 | +0.339 | +4.92 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `3d` | `LONG` | `COMP_RSIDiv` | 119 | 54.6 | 1.76 | +0.351 | +0.327 | +2.72 | 0.0213 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `COMP_RSIDiv` | 371 | 53.9 | 1.75 | +0.348 | +0.336 | +4.05 | 0.0001 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `DGC_FVG` | 1,040 | 53.1 | 1.72 | +0.345 | +0.330 | +7.15 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `1w` | `LONG` | `COMP_GoldenPocket` | 206 | 53.9 | 1.73 | +0.342 | +0.323 | +3.27 | 0.0041 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `3d` | `LONG` | `DGC_NoTradeZone` | 231 | 54.5 | 1.73 | +0.341 | +0.321 | +3.52 | 0.0019 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `1w` | `LONG` | `DGC_VSA_Climax` | 655 | 52.2 | 1.66 | +0.323 | +0.310 | +4.40 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `US_Equity` | `3d` | `LONG` | `COMP_RSIDiv` | 277 | 51.6 | 1.64 | +0.315 | +0.302 | +3.83 | 0.0006 |
| `CALENDAR_HOLDOUT_ONLY` | `EU_Equity` | `3d` | `LONG` | `COMP_GoldenPocket` | 347 | 53.9 | 1.67 | +0.315 | +0.300 | +4.39 | 0.0001 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `3d` | `LONG` | `DGC_VSA_Climax` | 1,526 | 51.3 | 1.61 | +0.300 | +0.284 | +6.80 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `ETF_Index` | `3d` | `LONG` | `DGC_FVG` | 579 | 51.5 | 1.60 | +0.299 | +0.276 | +4.54 | 0.0000 |
| `CALENDAR_HOLDOUT_ONLY` | `GLOBAL` | `3d` | `LONG` | `DGC_GoodBuySell` | 1,274 | 51.7 | 1.61 | +0.295 | +0.280 | +6.64 | 0.0000 |

## 6. Top 20 IS & OOS konsistent positive Einzel-Zellen (`ALL`, `IS ≥ 30`, `OOS ≥ 10`)

| Symbol | Klasse | TF | Split | Indikator | IS Tr. | IS PF | IS E[R] | IS 2× | q_FDR | OOS Tr. | OOS PF | OOS E[R] |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `ALI=F` | `Commodity` | `15m` | `CHRONO_70_30` | `DGC_ChaosBandBreak` | 37 | 10.09 | +1.898 | +1.801 | 0.0000 | 13 | 3.10 | +1.068 |
| `ACN` | `US_Equity` | `3d` | `CALENDAR_HOLDOUT` | `DGC_VSA_NoSupply` | 37 | 5.37 | +0.879 | +0.863 | 0.0000 | 16 | 1.18 | +0.094 |
| `LYX-USD` | `Crypto` | `1h` | `CHRONO_70_30` | `DGC_ChaosBandBreak` | 351 | 1.79 | +0.380 | +0.308 | 0.0000 | 119 | 1.09 | +0.061 |
| `NFLX` | `US_Equity` | `3d` | `CALENDAR_HOLDOUT` | `DGC_VSA_Climax` | 42 | 3.89 | +0.880 | +0.872 | 0.0366 | 19 | 3.16 | +0.690 |
| `POLS-USD` | `Crypto` | `1h` | `CHRONO_70_30` | `DGC_BuySellArea` | 172 | 1.70 | +0.364 | +0.299 | 0.6641 | 74 | 1.21 | +0.122 |
| `LYX-USD` | `Crypto` | `1h` | `CHRONO_70_30` | `DGC_BuySellArea` | 220 | 1.61 | +0.319 | +0.254 | 0.6641 | 71 | 1.36 | +0.215 |
| `EWT-USD` | `Crypto` | `1h` | `CHRONO_70_30` | `COMP_RSIDiv` | 143 | 1.76 | +0.386 | +0.303 | 0.6734 | 57 | 1.17 | +0.102 |
| `ADBE` | `US_Equity` | `1d` | `CALENDAR_HOLDOUT` | `DGC_VSA_NoSupply` | 43 | 2.48 | +0.587 | +0.564 | 0.9476 | 46 | 1.14 | +0.080 |
| `GOOGL` | `US_Equity` | `3d` | `CALENDAR_HOLDOUT` | `DGC_VSA_Climax` | 37 | 2.59 | +0.566 | +0.550 | 0.9476 | 14 | 1.68 | +0.345 |
| `AMAT` | `US_Equity` | `1d` | `CALENDAR_HOLDOUT` | `DGC_VSA_NoSupply` | 51 | 2.27 | +0.511 | +0.495 | 0.9476 | 54 | 1.12 | +0.068 |
| `DELL` | `US_Equity` | `30m` | `CHRONO_70_30` | `COMP_RSIDiv` | 75 | 2.10 | +0.478 | +0.423 | 0.9476 | 32 | 1.12 | +0.065 |
| `MA` | `US_Equity` | `1h` | `CALENDAR_HOLDOUT` | `DGC_BuySellArea` | 131 | 1.74 | +0.375 | +0.305 | 0.9476 | 84 | 1.14 | +0.085 |
| `POLS-USD` | `Crypto` | `1h` | `CHRONO_70_30` | `DGC_OB_All` | 128 | 1.65 | +0.331 | +0.264 | 0.9476 | 24 | 1.67 | +0.353 |
| `PANW` | `US_Equity` | `30m` | `CHRONO_70_30` | `DGC_AlignmentEnds` | 32 | 2.78 | +0.659 | +0.588 | 1.0000 | 16 | 3.26 | +0.880 |
| `LRCX` | `US_Equity` | `1d` | `CALENDAR_HOLDOUT` | `DGC_VSA_NoSupply` | 46 | 2.34 | +0.572 | +0.556 | 1.0000 | 45 | 1.07 | +0.042 |
| `BTAL` | `ETF_Index` | `3d` | `CALENDAR_HOLDOUT` | `DGC_VSA_Climax` | 35 | 2.46 | +0.569 | +0.545 | 1.0000 | 19 | 1.65 | +0.313 |
| `VETUSDT` | `Crypto` | `1d` | `CALENDAR_HOLDOUT` | `DGC_FVG` | 30 | 2.22 | +0.532 | +0.522 | 1.0000 | 54 | 1.25 | +0.145 |
| `USDCHF` | `Forex` | `3d` | `CALENDAR_HOLDOUT` | `DGC_GoodBuySell` | 42 | 2.33 | +0.518 | +0.494 | 1.0000 | 19 | 1.25 | +0.130 |
| `MU` | `US_Equity` | `4h` | `CHRONO_70_30` | `DGC_FVG` | 36 | 2.28 | +0.516 | +0.502 | 1.0000 | 20 | 1.24 | +0.122 |
| `DTE.DE` | `EU_Equity` | `3d` | `CALENDAR_HOLDOUT` | `DGC_GoodBuySell` | 33 | 2.39 | +0.515 | +0.496 | 1.0000 | 22 | 1.55 | +0.258 |

## 7. Hinweis zu Datenbasis & Parität

- `DGC_BuySellArea`, `DGC_NoTradeZone` (~100%) und `DGC_OB_All` (99.5%) sind exakt gegen TradingView-Exporte verifiziert; `DGC_GoodBuySell` und `DGC_AlignmentEnds` entsprechen dem kalibrierten Nachbau in `degencoder_engine.py`.
- Bei tausenden Einzel-Tests treten rein zufällige Treffer mit `p < 0.05` zahlreich auf. Maßgeblich für echte Robustheit sind primär die **gepoolten Ergebnisse auf Kalender-Holdout-Serien** mit `q_FDR < 0.05`, positivem `2×`-Kosten-Test und Bestätigung im `OOS / Holdout`.
