# AI Incubator (`5m/15m/30m`) — Stilllegung & Einfrierung

**Datum:** 2026-12-06  
**Entscheidung:** Archiviert & dauerhaft deaktiviert gemäß Opus-5.5-Audit (kein Reset, kein Umbau auf `1h/4h`).

## Bilanz zum Einfrierungszeitpunkt
- **Quelle:** `knowledge_base/incubator_trades.json`
- **Archiv-Kopie:** `knowledge_base/incubator_trades_frozen_archive_20261206.json`
- **SHA-256:** `778f9280b9b0438a1eae82102a5d30f2a86068195c079bbf787296d6641ac5be`
- **Ergebnis:** `609` historische Trades, `36,0 %` Win-Rate, `-53,8 R` Gesamtverlust (`~ -0,09 R` pro Trade), Drawdown `-16,05 R` (Hard-Stop am `-15,0 R` Circuit Breaker).

## Begründung
1. Über 609 Trades ist `-0,09 R/Trade` ein statistisch klares Negativmuster.
2. Eigene BH-FDR-Parquet-Studien haben bestätigt, dass `1h`- und `4h`-Einzelsignale nach `2×` Kosten negativ bzw. Null sind.
3. Ein bloßes Zurücksetzen würde Belege löschen; der Circuit Breaker bleibt als harter Stopp bestehen und `run_incubator_cycle()` wird in `update_dashboard.py` deaktiviert (spart Rechenzeit & AI-Quota).
4. Ein späterer Wiederanlauf ist ausschließlich über eine neue, vorab registrierte Hypothese mit bestandener `IS+Val`-Validierung zulässig.
