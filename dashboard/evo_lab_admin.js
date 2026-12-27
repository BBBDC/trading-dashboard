/* Admin-Unterseite: Hyperliquid & Shadow-Lab (FROZEN_F01_1D, 3 Shadow-Sleeves, WMA233, Cronjobs)
 * Lädt /api/data/evo_lab_status.json (Admin-only, TR-09) mit Fallback auf currentData.evo_lab_monitor.
 * Keine externen Abhängigkeiten. Alle Werte werden strikt HTML-escaped.
 */
(function () {
  'use strict';

  var state = {
    data: null,
    subtab: 'overview' // 'overview' | 'hl' | 'shadow' | 'crons'
  };

  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v === null || v === undefined ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtNum(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    return Number(v).toFixed(d === undefined ? 2 : d);
  }

  function fmtPct(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    var n = Number(v);
    return (n > 0 ? '+' : '') + n.toFixed(d === undefined ? 2 : d) + '%';
  }

  function fmtDay(d) {
    if (!d) return '–';
    var s = String(d);
    if (s.length === 8) return s.slice(6, 8) + '.' + s.slice(4, 6) + '.' + s.slice(0, 4);
    return s;
  }

  function fmtPrice(v) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    var n = Number(v);
    if (n >= 1000) return n.toLocaleString('de-DE', { maximumFractionDigits: 2 });
    if (n >= 10) return n.toFixed(3);
    return n.toFixed(5);
  }

  function fmtTimeUtc(iso) {
    if (!iso) return '–';
    return String(iso).replace('T', ' ').slice(0, 16) + ' UTC';
  }

  function statusPill(status) {
    var s = String(status || 'OK').toUpperCase();
    if (s === 'OK' || s === 'MATCH' || s === 'FREIGEGEBEN') {
      return '<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/35">' + esc(s) + '</span>';
    }
    if (s === 'WARNING' || s === 'EXPLAINED_VENUE_PRICE_BOUNDARY' || s.indexOf('GATED') >= 0) {
      return '<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/35">' + esc(s) + '</span>';
    }
    if (s === 'CRITICAL' || s === 'HALTED' || s === 'UNEXPLAINED_SIGNAL_MISMATCH' || s === 'GESPERRT') {
      return '<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-rose-500/15 text-rose-300 border border-rose-500/40">' + esc(s) + '</span>';
    }
    return '<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-slate-700/60 text-slate-300 border border-slate-600/60">' + esc(s) + '</span>';
  }

  function retColor(v) {
    var n = Number(v || 0);
    if (n > 0.0001) return 'text-emerald-300';
    if (n < -0.0001) return 'text-rose-300';
    return 'text-slate-200';
  }

  function updateHeaderBadges(d) {
    var hl = d.hyperliquid || {};
    var gate = hl.gate_30d || {};
    var sh = d.shadow_paper || {};
    var freeze = sh.freeze || {};

    var navBadge = $('admin-evolab-nav-badge');
    if (navBadge) {
      if (d.overall_status === 'CRITICAL') {
        navBadge.textContent = 'ALARM';
        navBadge.className = 'ml-1 px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-rose-500/20 text-rose-300 border border-rose-500/40';
      } else {
        navBadge.textContent = (gate.consecutive_clean_reconcile_days || 0) + '/30 Gate';
        navBadge.className = 'ml-1 px-1.5 py-0.2 rounded text-[9px] font-mono font-bold bg-cyan-500/20 text-cyan-300 border border-cyan-500/30';
      }
    }

    var quickHl = $('admin-quick-hl-val');
    if (quickHl) {
      quickHl.textContent = (gate.consecutive_clean_reconcile_days || 0) + '/30 Tage · ' + (hl.halted || hl.reconcile_halted ? 'HALT' : 'Read-Only OK');
    }
    var quickSh = $('admin-quick-shadow-val');
    if (quickSh) {
      var sls = sh.sleeves || [];
      var anyH = sls.some(function (s) { return s.halted; });
      quickSh.textContent = sls.length + ' Sleeves · ' + (anyH ? 'HALT' : (freeze.freeze_integrity_ok ? 'Freeze OK' : 'DRIFT!'));
    }
  }

  function renderSubtabBar() {
    var tabs = [
      { id: 'overview', label: '📋 Übersicht', desc: 'KPIs & Status' },
      { id: 'hl', label: '⚡ Hyperliquid Adapter', desc: 'Parität, L2 & Trades' },
      { id: 'shadow', label: '🧪 Shadow-Paper (3 Sleeves)', desc: 'F01 & US-Sektor' },
      { id: 'crons', label: '⏱️ Cronjobs & Logs', desc: 'WMA233 & Ausgaben' }
    ];
    return '<div class="flex flex-wrap items-center gap-1.5 p-1.5 rounded-xl bg-slate-950/75 border border-slate-800">' +
      tabs.map(function (t) {
        var active = state.subtab === t.id;
        var cls = active
          ? 'bg-cyan-500 text-slate-950 shadow-sm shadow-cyan-500/25'
          : 'bg-slate-900/60 text-slate-300 hover:text-white hover:bg-slate-800/80 border border-slate-800';
        return '<button type="button" data-evolab-subtab="' + esc(t.id) + '" class="px-3 py-1.5 rounded-lg text-xs font-bold transition cursor-pointer flex items-center gap-1.5 ' + cls + '">' +
          '<span>' + esc(t.label) + '</span>' +
          '<span class="hidden sm:inline text-[10px] font-normal opacity-75">' + esc(t.desc) + '</span>' +
        '</button>';
      }).join('') +
    '</div>';
  }

  function renderGovernanceAndAlerts(d) {
    var gov = d.opus_governance || {};
    var alerts = d.alerts_active || [];
    var alertHtml = '';
    if (alerts.length) {
      alertHtml = '<div class="p-3 rounded-xl border border-amber-500/40 bg-amber-950/20 space-y-1">' +
        '<div class="text-xs font-bold text-amber-300 flex items-center gap-1.5"><span>⚠️</span><span>Aktive Warnhinweise (' + alerts.length + ')</span></div>' +
        '<ul class="text-[11px] text-amber-100/90 space-y-0.5 list-disc list-inside">' +
        alerts.map(function (a) { return '<li>' + esc(a) + '</li>'; }).join('') +
        '</ul></div>';
    }
    return '<div class="space-y-3">' +
      '<div class="flex flex-wrap items-center justify-between gap-2 p-3 rounded-xl bg-slate-950/70 border border-slate-800 text-[11px]">' +
        '<div class="flex flex-wrap items-center gap-2">' +
          '<span class="text-slate-400 font-mono uppercase text-[10px]">Opus CRO-Status:</span>' +
          '<span class="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 font-mono">HL Dry-Run: ' + esc(gov.hl_dryrun || 'FREIGEGEBEN') + '</span>' +
          '<span class="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30 font-mono">Testnet: ' + esc(gov.testnet_orders || 'GATED') + '</span>' +
          '<span class="px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 border border-rose-500/35 font-mono">Mainnet-Kapital: ' + esc(gov.mainnet_capital || 'GESPERRT') + '</span>' +
          '<span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 font-mono">WMA233: ' + esc(gov.wma233_8h || 'NUR BEOBACHTUNG') + '</span>' +
        '</div>' +
        '<span class="text-[10px] font-mono text-slate-500">Stand: ' + esc(fmtTimeUtc(d.generated_at_utc)) + '</span>' +
      '</div>' +
      alertHtml +
    '</div>';
  }

  function renderKpiCards(d) {
    var hl = d.hyperliquid || {};
    var gate = hl.gate_30d || {};
    var sh = d.shadow_paper || {};
    var freeze = sh.freeze || {};
    var tg = d.telegram_alerts || {};

    var consec = Number(gate.consecutive_clean_reconcile_days || 0);
    var target = Number(gate.target_days || 30);
    var pct = Math.min(100, Math.max(0, Number(gate.progress_pct || 0)));
    var pTot = Number(gate.signal_parity_total || 0);
    var pMis = Number(gate.signal_parity_mismatches || 0);
    var pMatch = Math.max(0, pTot - pMis);
    var l2Avg = gate.avg_l2_slippage_bps;
    var modAvg = gate.avg_model_slippage_bps;
    var l2Max = gate.max_l2_slippage_bps;

    return '<div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3">' +
      // 1. 30-Tage-Gate
      '<div class="p-3.5 rounded-xl bg-slate-950/80 border border-cyan-500/30 space-y-2">' +
        '<div class="flex items-center justify-between text-[10px] font-mono uppercase text-slate-400"><span>30-Tage-Gate</span><span class="text-cyan-300">' + esc(pct.toFixed(0)) + '%</span></div>' +
        '<div class="text-xl font-bold font-mono text-white">' + esc(consec) + ' / ' + esc(target) + ' <span class="text-xs font-normal text-slate-400">Tage</span></div>' +
        '<div class="w-full h-1.5 rounded-full bg-slate-800 overflow-hidden"><div class="h-1.5 rounded-full bg-gradient-to-r from-cyan-500 to-emerald-400" style="width:' + pct + '%;"></div></div>' +
        '<div class="text-[10px] text-slate-400 font-mono">Frühestens: ' + esc(gate.earliest_gate_date || '2027-01-27') + '</div>' +
      '</div>' +
      // 2. Signalparität
      '<div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1.5">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">Signalparität BN ↔ HL</div>' +
        '<div class="text-xl font-bold font-mono ' + (Number(gate.unexplained_signal_mismatches || 0) > 0 ? 'text-rose-300' : 'text-emerald-300') + '">' + esc(pMatch) + ' / ' + esc(pTot) + '</div>' +
        '<div class="text-[10px] text-slate-400 font-mono">Ungeklärt: <strong class="text-slate-200">' + esc(gate.unexplained_signal_mismatches || 0) + '</strong> · Grenzfall: ' + esc(gate.signal_parity_explained || 0) + '</div>' +
      '</div>' +
      // 3. L2 Slippage vs Modell
      '<div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1.5">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">L2-Slippage vs. Modell</div>' +
        '<div class="text-lg font-bold font-mono text-white">' + (l2Avg !== null && l2Avg !== undefined ? esc(fmtNum(l2Avg, 2)) : '–') + ' <span class="text-xs font-normal text-slate-400">bps Ø</span></div>' +
        '<div class="text-[10px] text-slate-400 font-mono">Modell: ' + (modAvg !== null && modAvg !== undefined ? esc(fmtNum(modAvg, 2)) : '–') + ' bps · Max: ' + (l2Max !== null && l2Max !== undefined ? esc(fmtNum(l2Max, 2)) : '–') + ' bps</div>' +
      '</div>' +
      // 4. Shadow-Freeze-Hash
      '<div class="p-3.5 rounded-xl bg-slate-950/80 border ' + (freeze.freeze_integrity_ok ? 'border-emerald-500/30' : 'border-rose-500/50') + ' space-y-1.5">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">Shadow Freeze-Hash</div>' +
        '<div class="text-sm font-bold font-mono ' + (freeze.freeze_integrity_ok ? 'text-emerald-300' : 'text-rose-300') + '">' + (freeze.freeze_integrity_ok ? '✅ Intakt' : '🚨 DRIFT!') + '</div>' +
        '<div class="text-[10px] text-slate-400 font-mono truncate">' + esc(freeze.freeze_hash_short || '?') + ' (' + esc(freeze.checked_files || 0) + '/9 Dateien)</div>' +
      '</div>' +
      // 5. Offene HL-Positionen & Gross
      '<div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1.5">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">HL Exposure &amp; Trades</div>' +
        '<div class="text-xl font-bold font-mono text-white">' + esc(hl.open_count || 0) + ' <span class="text-xs font-normal text-slate-400">offen</span></div>' +
        '<div class="text-[10px] text-slate-400 font-mono">Gross: ' + esc(fmtNum(Number(hl.gross_exposure || 0) * 100, 1)) + '% · Geschl.: ' + esc(hl.total_trades_closed || 0) + '</div>' +
      '</div>' +
      // 6. Telegram Admin Alerts
      '<div class="p-3.5 rounded-xl bg-slate-950/80 border border-slate-800 space-y-1.5">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">Telegram Admin-Alerts</div>' +
        '<div class="text-sm font-bold font-mono ' + (tg.configured ? 'text-sky-300' : 'text-amber-300') + '">' + (tg.configured ? '🔔 Aktiv (' + esc(tg.admin_recipients || 1) + ' Admin)' : '⚠️ Nicht konfiguriert') + '</div>' +
        '<div class="text-[10px] text-slate-400 font-mono">Befehle: ' + esc((tg.commands || []).join(' ')) + '</div>' +
      '</div>' +
    '</div>';
  }

  function renderHyperliquidPanel(d) {
    var hl = d.hyperliquid || {};
    if (!hl.initialized) {
      return '<div class="p-4 rounded-xl border border-rose-500/40 bg-rose-950/20 text-xs text-rose-200">Hyperliquid Adapter ist noch nicht initialisiert.</div>';
    }
    var lim = hl.risk_limits || {};
    var parityRows = hl.latest_parity_rows || [];
    var l2Rows = hl.latest_l2_rows || [];
    var openPos = hl.open_positions || [];
    var trades = hl.recent_trades || [];

    var parityHtml = parityRows.length
      ? parityRows.map(function (r) {
          var st = r.status === 'MATCH'
            ? '<span class="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">MATCH</span>'
            : (r.status === 'EXPLAINED_VENUE_PRICE_BOUNDARY'
              ? '<span class="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/30">GRENZFALL</span>'
              : '<span class="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-rose-500/15 text-rose-300 border border-rose-500/40">MISMATCH</span>');
          return '<tr class="border-t border-slate-800/70 hover:bg-slate-900/60">' +
            '<td class="px-2.5 py-2 font-bold text-white">' + esc(r.coin) + '</td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-slate-300">' + esc(fmtPrice(r.hl_close)) + '</td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-slate-300">' + esc(fmtPrice(r.bn_close)) + '</td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-cyan-300">' + esc(fmtNum(r.close_diff_bps, 2)) + ' bps</td>' +
            '<td class="px-2.5 py-2 text-center font-mono text-slate-300">' + esc(r.hl_entry_sig) + '/' + esc(r.bn_entry_sig) + '</td>' +
            '<td class="px-2.5 py-2 text-right">' + st + '</td>' +
          '</tr>';
        }).join('')
      : '<tr><td colspan="6" class="px-3 py-4 text-center text-xs text-slate-500">Noch keine Signalparitäts-Daten.</td></tr>';

    var l2Html = l2Rows.length
      ? l2Rows.map(function (r) {
          var sideCls = r.side === 'BUY' ? 'text-emerald-300' : 'text-rose-300';
          return '<tr class="border-t border-slate-800/70 hover:bg-slate-900/60">' +
            '<td class="px-2.5 py-2 font-bold text-white">' + esc(r.coin) + ' <span class="text-[9px] font-mono ' + sideCls + '">' + esc(r.side) + '</span></td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-slate-300">' + esc(fmtNum(r.half_spread_bps, 2)) + '</td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-emerald-300 font-bold">' + esc(fmtNum(r.l2_slippage_bps, 2)) + '</td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-slate-400">' + esc(fmtNum(r.model_slippage_bps, 2)) + '</td>' +
            '<td class="px-2.5 py-2 text-right font-mono text-cyan-300">' + esc(fmtNum(r.diff_bps, 2)) + '</td>' +
          '</tr>';
        }).join('')
      : '<tr><td colspan="5" class="px-3 py-4 text-center text-xs text-slate-500">Noch keine L2-Orderbuch-Proben.</td></tr>';

    var posHtml = openPos.length
      ? '<div class="overflow-x-auto rounded-lg border border-slate-800">' +
          '<table class="w-full text-left text-[11px]"><thead class="bg-slate-900/80 text-[10px] uppercase text-slate-400"><tr>' +
          '<th class="px-2.5 py-1.5">Coin</th><th class="px-2.5 py-1.5">Richtung</th><th class="px-2.5 py-1.5 text-right">Entry</th>' +
          '<th class="px-2.5 py-1.5 text-right">SL (HL)</th><th class="px-2.5 py-1.5 text-right">Größe</th><th class="px-2.5 py-1.5 text-right">Gewicht</th><th class="px-2.5 py-1.5 text-right">Tage</th>' +
          '</tr></thead><tbody>' +
          openPos.map(function (p) {
            var dirBadge = p.direction === 1
              ? '<span class="text-emerald-300 font-bold">LONG</span>'
              : '<span class="text-rose-300 font-bold">SHORT</span>';
            return '<tr class="border-t border-slate-800/70 font-mono">' +
              '<td class="px-2.5 py-1.5 text-white font-bold">' + esc(p.coin) + '</td>' +
              '<td class="px-2.5 py-1.5">' + dirBadge + '</td>' +
              '<td class="px-2.5 py-1.5 text-right text-slate-200">' + esc(fmtPrice(p.entry_price)) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right text-amber-300">' + esc(fmtPrice(p.hl_sl_price || p.init_sl)) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right text-slate-300">' + esc(p.hl_size) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right text-slate-300">' + esc(fmtNum(Number(p.notional_weight || 0) * 100, 1)) + '%</td>' +
              '<td class="px-2.5 py-1.5 text-right text-slate-400">' + esc(p.hold_bars) + '/10</td>' +
            '</tr>';
          }).join('') +
          '</tbody></table></div>'
      : '<div class="p-3 rounded-lg bg-slate-950/60 border border-slate-800/80 text-xs text-slate-400">Aktuell 0 offene Dry-Run-Positionen (Flat, Anker-Tag: ' + esc(fmtDay(hl.anchor_day)) + ').</div>';

    var tradesHtml = trades.length
      ? '<div class="overflow-x-auto rounded-lg border border-slate-800">' +
          '<table class="w-full text-left text-[11px]"><thead class="bg-slate-900/80 text-[10px] uppercase text-slate-400"><tr>' +
          '<th class="px-2.5 py-1.5">Tag</th><th class="px-2.5 py-1.5">Event</th><th class="px-2.5 py-1.5">Coin</th><th class="px-2.5 py-1.5 text-right">Preis</th><th class="px-2.5 py-1.5 text-right">Ergebnis</th>' +
          '</tr></thead><tbody>' +
          trades.slice(0, 12).map(function (t) {
            var ev = t.event === 'OPEN' ? '<span class="text-cyan-300 font-bold">OPEN</span>' : '<span class="text-slate-200 font-bold">CLOSE</span>';
            var dir = Number(t.direction || 0) === 1 ? 'L' : 'S';
            var resTxt = t.event === 'CLOSE' ? (esc(fmtNum(t.net_r, 2)) + 'R (' + esc(t.exit_reason) + ')') : ('SL ' + esc(fmtPrice(t.hl_sl_price)));
            return '<tr class="border-t border-slate-800/70 font-mono">' +
              '<td class="px-2.5 py-1.5 text-slate-400">' + esc(fmtDay(t.exit_day || t.day)) + '</td>' +
              '<td class="px-2.5 py-1.5">' + ev + ' <span class="text-slate-400">(' + dir + ')</span></td>' +
              '<td class="px-2.5 py-1.5 text-white font-bold">' + esc(t.coin) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right text-slate-300">' + esc(fmtPrice(t.exit_price || t.entry_price)) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right ' + (t.event === 'CLOSE' ? retColor(t.net_r) : 'text-slate-400') + '">' + resTxt + '</td>' +
            '</tr>';
          }).join('') +
          '</tbody></table></div>'
      : '<div class="text-[11px] text-slate-500 font-mono px-1">Noch keine abgeschlossenen Dry-Run-Trades seit Start (' + esc(fmtDay(hl.anchor_day)) + ').</div>';

    return '<div class="rounded-2xl bg-slate-950/60 border border-cyan-500/30 p-4 space-y-4">' +
      '<div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-2 border-b border-slate-800">' +
        '<div>' +
          '<div class="flex items-center gap-2 flex-wrap">' +
            '<h4 class="font-bold text-white text-sm">⚡ Hyperliquid FROZEN_F01_1D Adapter</h4>' +
            statusPill(hl.status) +
            '<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-cyan-300 border border-slate-700">' + esc(hl.mainnet_mode) + '</span>' +
          '</div>' +
          '<p class="text-[11px] text-slate-400 mt-0.5">Referenz-Equity: $' + esc(Number(hl.ref_equity_usd || 10000).toLocaleString('de-DE')) + ' · Rendite: <strong class="' + retColor(hl.cum_return_pct) + '">' + esc(fmtPct(hl.cum_return_pct, 3)) + '</strong> · DD: ' + esc(fmtNum(hl.current_dd_pct, 2)) + '% (Max ' + esc(fmtNum(hl.max_dd_pct, 2)) + '%) · Tage: ' + esc(hl.days_tracked || 0) + '</p>' +
        '</div>' +
        '<div class="flex flex-wrap gap-1.5 text-[10px] font-mono">' +
          '<span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700 text-slate-300">Isolated 1×</span>' +
          '<span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700 text-slate-300">Gross ≤ ' + esc(Number(lim.max_gross_exposure || 1) * 100) + '%</span>' +
          '<span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700 text-slate-300">Daily-Stop -' + esc(lim.daily_loss_stop_pct || 2) + '%</span>' +
          '<span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700 text-slate-300">Kill -' + esc(lim.kill_switch_dd_pct || 10) + '%</span>' +
          '<span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700 text-emerald-300">Reduce-Only SL</span>' +
        '</div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-4">' +
        '<div class="space-y-2">' +
          '<div class="text-xs font-bold text-slate-200 flex items-center justify-between"><span>Binance ↔ Hyperliquid Signalparität</span><span class="text-[10px] font-mono text-slate-500">Caps: ≤ 25 bps Close / ≤ 50 bps Schwelle</span></div>' +
          '<div class="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70"><table class="w-full text-left text-[11px]">' +
            '<thead class="bg-slate-900/80 text-[10px] uppercase text-slate-400"><tr><th class="px-2.5 py-1.5">Coin</th><th class="px-2.5 py-1.5 text-right">HL Close</th><th class="px-2.5 py-1.5 text-right">BN Close</th><th class="px-2.5 py-1.5 text-right">Diff</th><th class="px-2.5 py-1.5 text-center">Sig</th><th class="px-2.5 py-1.5 text-right">Status</th></tr></thead>' +
            '<tbody>' + parityHtml + '</tbody></table></div>' +
        '</div>' +
        '<div class="space-y-2">' +
          '<div class="text-xs font-bold text-slate-200 flex items-center justify-between"><span>Mainnet Orderbuch-Slippage (l2Book)</span><span class="text-[10px] font-mono text-slate-500">in bps vs. Mid-Preis ($1.000 Ref)</span></div>' +
          '<div class="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70"><table class="w-full text-left text-[11px]">' +
            '<thead class="bg-slate-900/80 text-[10px] uppercase text-slate-400"><tr><th class="px-2.5 py-1.5">Coin / Seite</th><th class="px-2.5 py-1.5 text-right">Spread/2</th><th class="px-2.5 py-1.5 text-right">L2 real</th><th class="px-2.5 py-1.5 text-right">Modell</th><th class="px-2.5 py-1.5 text-right">Diff</th></tr></thead>' +
            '<tbody>' + l2Html + '</tbody></table></div>' +
        '</div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-4">' +
        '<div class="space-y-2"><div class="text-xs font-bold text-slate-200">Offene Positionen</div>' + posHtml + '</div>' +
        '<div class="space-y-2"><div class="text-xs font-bold text-slate-200">Letzte Trade-Events</div>' + tradesHtml + '</div>' +
      '</div>' +
    '</div>';
  }

  function renderShadowPanel(d) {
    var sh = d.shadow_paper || {};
    var freeze = sh.freeze || {};
    var sleeves = sh.sleeves || [];
    var trades = sh.recent_trades || [];

    var cards = sleeves.map(function (s) {
      var barCol = s.dd_usage_pct >= 80 ? 'bg-rose-500' : (s.dd_usage_pct >= 50 ? 'bg-amber-400' : 'bg-emerald-400');
      var previewHtml = (s.open_positions_preview && s.open_positions_preview.length)
        ? '<div class="flex flex-wrap gap-1 pt-1">' + s.open_positions_preview.slice(0, 8).map(function (p) {
            var cls = p.direction === 1 ? 'bg-emerald-500/10 text-emerald-300 border-emerald-500/25' : 'bg-rose-500/10 text-rose-300 border-rose-500/25';
            return '<span class="px-1.5 py-0.5 rounded border text-[9px] font-mono ' + cls + '">' + (p.direction === 1 ? 'L' : 'S') + ' ' + esc(p.symbol) + '</span>';
          }).join('') + '</div>'
        : '<div class="text-[10px] text-slate-500 font-mono pt-1">Keine offenen Positionen (Cash)</div>';

      return '<div class="p-4 rounded-xl bg-slate-950/80 border ' + (s.halted ? 'border-rose-500/50' : 'border-slate-800') + ' space-y-2.5">' +
        '<div class="flex items-start justify-between gap-2">' +
          '<div>' +
            '<div class="text-sm font-bold text-white">' + esc(s.label) + '</div>' +
            '<div class="text-[10px] font-mono text-indigo-300">' + esc(s.role_label) + ' · ' + esc(s.universe_label) + '</div>' +
          '</div>' +
          (s.halted ? statusPill('HALTED') : statusPill('OK')) +
        '</div>' +
        '<p class="text-[11px] text-slate-400 leading-snug">' + esc(s.description) + '</p>' +
        '<div class="grid grid-cols-3 gap-2 text-[11px] font-mono pt-1">' +
          '<div class="p-2 rounded-lg bg-slate-900/70 border border-slate-800/80"><span class="text-[9px] text-slate-500 block">Rendite</span><strong class="' + retColor(s.cum_return_pct) + '">' + esc(fmtPct(s.cum_return_pct, 2)) + '</strong></div>' +
          '<div class="p-2 rounded-lg bg-slate-900/70 border border-slate-800/80"><span class="text-[9px] text-slate-500 block">Tage</span><strong class="text-white">' + esc(s.days_tracked) + 'd</strong></div>' +
          '<div class="p-2 rounded-lg bg-slate-900/70 border border-slate-800/80"><span class="text-[9px] text-slate-500 block">Offen</span><strong class="text-cyan-300">' + esc(s.open_count) + '</strong></div>' +
        '</div>' +
        '<div class="space-y-1">' +
          '<div class="flex justify-between text-[10px] font-mono text-slate-400"><span>Drawdown / Kill-Switch</span><span>' + esc(fmtNum(s.current_dd_pct, 2)) + '% / ' + esc(fmtNum(s.kill_switch_dd_pct, 1)) + '%</span></div>' +
          '<div class="w-full h-1.5 rounded-full bg-slate-800 overflow-hidden"><div class="h-1.5 rounded-full ' + barCol + '" style="width:' + esc(s.dd_usage_pct) + '%;"></div></div>' +
        '</div>' +
        '<div class="flex justify-between text-[10px] font-mono text-slate-500"><span>Letzter Tag: ' + esc(fmtDay(s.last_processed_day)) + '</span><span>Abw.: ' + esc(s.signal_deviations) + ' · Geschl.: ' + esc(s.total_trades_closed || s.total_rebalances) + '</span></div>' +
        previewHtml +
      '</div>';
    }).join('');

    var trHtml = trades.length
      ? '<div class="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70"><table class="w-full text-left text-[11px]">' +
          '<thead class="bg-slate-900/80 text-[10px] uppercase text-slate-400"><tr><th class="px-2.5 py-1.5">Tag</th><th class="px-2.5 py-1.5">Sleeve</th><th class="px-2.5 py-1.5">Event</th><th class="px-2.5 py-1.5">Symbol</th><th class="px-2.5 py-1.5 text-right">Preis</th><th class="px-2.5 py-1.5 text-right">Net R</th></tr></thead><tbody>' +
          trades.slice(0, 15).map(function (t) {
            return '<tr class="border-t border-slate-800/70 font-mono">' +
              '<td class="px-2.5 py-1.5 text-slate-400">' + esc(fmtDay(t.exit_day || t.day)) + '</td>' +
              '<td class="px-2.5 py-1.5 text-slate-300">' + esc(t.sleeve === 'SLEEVE_A_CRYPTO_MAJORS' ? 'Majors' : (t.sleeve === 'SLEEVE_A_CRYPTO_CTRL' ? 'AltCtrl' : 'US')) + '</td>' +
              '<td class="px-2.5 py-1.5 text-cyan-300">' + esc(t.event) + '</td>' +
              '<td class="px-2.5 py-1.5 text-white font-bold">' + esc(t.symbol) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right text-slate-300">' + esc(fmtPrice(t.exit_price || t.entry_price)) + '</td>' +
              '<td class="px-2.5 py-1.5 text-right ' + retColor(t.net_r) + '">' + (t.event === 'CLOSE' ? esc(fmtNum(t.net_r, 2)) + 'R' : '–') + '</td>' +
            '</tr>';
          }).join('') +
          '</tbody></table></div>'
      : '<div class="p-3 rounded-lg bg-slate-950/60 border border-slate-800/80 text-xs text-slate-400">Noch keine Shadow-Paper-Trades seit Start (' + esc(fmtDay(sh.anchor_day)) + ').</div>';

    return '<div class="rounded-2xl bg-slate-950/60 border border-purple-500/30 p-4 space-y-4">' +
      '<div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-2 border-b border-slate-800">' +
        '<div>' +
          '<div class="flex items-center gap-2 flex-wrap">' +
            '<h4 class="font-bold text-white text-sm">🧪 Shadow-Paper Tracker v2.0 (Täglicher Cronjob 02:20 Uhr)</h4>' +
            statusPill(sh.status) +
            '<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-emerald-300 border border-slate-700">' + esc(sh.run_mode || 'PROSPECTIVE_LIVE') + '</span>' +
          '</div>' +
          '<p class="text-[11px] text-slate-400 mt-0.5">Ohne echtes Geld &bull; Eingefrorene Regeln (Hash <code class="text-slate-200">' + esc(freeze.freeze_hash_short || '?') + '</code>, ' + esc(freeze.checked_files || 0) + '/9 Dateien geprüft) &bull; Anker: ' + esc(fmtDay(sh.anchor_day)) + '</p>' +
        '</div>' +
      '</div>' +
      '<div class="grid grid-cols-1 lg:grid-cols-3 gap-3">' + cards + '</div>' +
      '<div class="space-y-2"><div class="text-xs font-bold text-slate-200">Letzte Shadow-Paper-Trades</div>' + trHtml + '</div>' +
    '</div>';
  }

  function renderCronsAndWmaPanel(d) {
    var crons = d.cronjobs || [];
    var wma = d.wma233_8h || {};

    var cronRows = crons.map(function (c) {
      var l = c.log || {};
      var ageTxt = (l.age_hours !== null && l.age_hours !== undefined) ? (fmtNum(l.age_hours, 1) + ' h') : 'noch kein Log';
      var activeBadge = c.active_in_cron
        ? (c.stale ? statusPill('WARNING') : statusPill('OK'))
        : statusPill('CRITICAL');
      return '<tr class="border-t border-slate-800/70">' +
        '<td class="px-3 py-2.5"><div class="font-bold text-white text-xs">' + esc(c.label) + '</div><div class="text-[10px] text-slate-400">' + esc(c.description) + '</div></td>' +
        '<td class="px-3 py-2.5 font-mono text-[11px] text-cyan-300 whitespace-nowrap">' + esc(c.schedule) + '<div class="text-[9px] text-slate-500">' + esc(c.schedule_cron) + '</div></td>' +
        '<td class="px-3 py-2.5 font-mono text-[10px] text-slate-300">' + esc(c.badge) + '</td>' +
        '<td class="px-3 py-2.5 font-mono text-[11px] text-slate-300 whitespace-nowrap">' + esc(ageTxt) + '</td>' +
        '<td class="px-3 py-2.5 text-right">' + activeBadge + '</td>' +
      '</tr>';
    }).join('');

    var logBlocks = crons.map(function (c) {
      var tail = (c.log && c.log.tail && c.log.tail.length) ? c.log.tail.join('\n') : '(Noch keine Log-Einträge vorhanden — nächster Lauf erfolgt automatisch per Cronjob.)';
      return '<details class="rounded-xl border border-slate-800 bg-slate-950/70 p-3">' +
        '<summary class="cursor-pointer text-xs font-semibold text-slate-200 flex items-center justify-between select-none">' +
          '<span>📄 ' + esc(c.label) + ' — <code class="text-[10px] text-slate-400">' + esc((c.log && c.log.path) || '') + '</code></span>' +
          '<span class="text-[10px] font-mono text-slate-500">anzeigen</span>' +
        '</summary>' +
        '<pre class="mt-2 p-2.5 rounded-lg bg-black/50 border border-slate-800/80 text-[10px] font-mono text-slate-300 overflow-x-auto max-h-48 whitespace-pre-wrap">' + esc(tail) + '</pre>' +
      '</details>';
    }).join('');

    return '<div class="space-y-4">' +
      '<div class="rounded-2xl bg-slate-950/60 border border-slate-800 p-4 space-y-3">' +
        '<div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">' +
          '<h4 class="font-bold text-white text-sm">⏱️ Aktive Strategie-Cronjobs &amp; Telegram-Anbindung</h4>' +
          '<span class="text-[10px] font-mono text-slate-400">Automatische Benachrichtigung an Admin bei Halt, Drift, Trade &amp; Tagesreport</span>' +
        '</div>' +
        '<div class="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70">' +
          '<table class="w-full text-left"><thead class="bg-slate-900/80 text-[10px] uppercase text-slate-400"><tr>' +
            '<th class="px-3 py-2">Job &amp; Aufgabe</th><th class="px-3 py-2">Zeitplan</th><th class="px-3 py-2">Modus</th><th class="px-3 py-2">Log-Alter</th><th class="px-3 py-2 text-right">Status</th>' +
          '</tr></thead><tbody>' + cronRows + '</tbody></table>' +
        '</div>' +
      '</div>' +

      '<div class="rounded-2xl bg-slate-950/60 border border-slate-700/60 p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">' +
        '<div>' +
          '<div class="flex items-center gap-2 flex-wrap">' +
            '<span class="font-bold text-white text-sm">👁️ WMA233 8h Beobachtungs-Monitor</span>' +
            '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-800 text-slate-300 border border-slate-700">' + esc(wma.status_badge || 'NUR BEOBACHTUNG') + '</span>' +
          '</div>' +
          '<p class="text-[11px] text-slate-400 mt-0.5">Läuft eigenständig 3× täglich. Darf laut Opus-CRO-Urteil keine Orders auslösen und wird nicht befördert.</p>' +
        '</div>' +
        '<div class="flex items-center gap-3 text-xs font-mono shrink-0">' +
          '<div class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-800"><span class="text-[9px] text-slate-500 block">Trades</span><strong class="text-white">' + esc(wma.total_trades || 0) + ' (' + esc(wma.active_count || 0) + ' offen)</strong></div>' +
          '<div class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-800"><span class="text-[9px] text-slate-500 block">Gesamt-R</span><strong class="' + retColor(wma.total_r) + '">' + esc(fmtNum(wma.total_r, 2)) + 'R</strong></div>' +
          '<div class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-800"><span class="text-[9px] text-slate-500 block">Max DD</span><strong class="text-amber-300">' + esc(fmtNum(wma.max_dd_r, 2)) + 'R</strong></div>' +
        '</div>' +
      '</div>' +

      '<div class="space-y-2">' + logBlocks + '</div>' +
    '</div>';
  }

  function render() {
    var body = $('admin-acc-evolab-body');
    if (!body) return;
    if (!state.data) {
      body.innerHTML = '<div class="p-4 text-xs text-slate-400 text-center">Lade Hyperliquid &amp; Shadow-Lab Daten &hellip;</div>';
      return;
    }
    var d = state.data;
    updateHeaderBadges(d);

    var headerBadge = $('evo-lab-overall-badge');
    if (headerBadge) {
      headerBadge.innerHTML = statusPill(d.overall_status);
    }

    var content = renderSubtabBar() + renderGovernanceAndAlerts(d);
    if (state.subtab === 'overview') {
      content += renderKpiCards(d) + renderHyperliquidPanel(d) + renderShadowPanel(d);
    } else if (state.subtab === 'hl') {
      content += renderKpiCards(d) + renderHyperliquidPanel(d);
    } else if (state.subtab === 'shadow') {
      content += renderKpiCards(d) + renderShadowPanel(d);
    } else {
      content += renderCronsAndWmaPanel(d);
    }
    body.innerHTML = '<div class="space-y-4">' + content + '</div>';

    var btns = body.querySelectorAll('[data-evolab-subtab]');
    Array.prototype.forEach.call(btns, function (b) {
      b.addEventListener('click', function () {
        state.subtab = b.getAttribute('data-evolab-subtab') || 'overview';
        render();
      });
    });
  }

  window.renderEvoLabSection = function (preloadedData) {
    if (preloadedData && preloadedData.hyperliquid) {
      state.data = preloadedData;
      render();
      return;
    }
    loadData();
  };

  function loadData() {
    if (!$('evo-lab-section')) return;
    if (window.location.protocol.startsWith('http') && (!window.currentAuthUser || window.currentAuthUser.role !== 'admin')) {
      return;
    }
    var url = (window.location.protocol.startsWith('http') ? '/api/data/evo_lab_status.json?nocache=' : 'evo_lab_status.json?nocache=') + Date.now();
    fetch(url, { cache: 'no-store', credentials: 'same-origin' })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (d) {
        if (!d || !d.hyperliquid) throw new Error('Ungültiges Format');
        state.data = d;
        render();
      })
      .catch(function () {
        // Fallback auf bereits geladene currentData.evo_lab_monitor (funktioniert sofort auch vor Pages-Function-Deploy!)
        if (window.currentData && window.currentData.evo_lab_monitor && window.currentData.evo_lab_monitor.hyperliquid) {
          state.data = window.currentData.evo_lab_monitor;
          render();
        } else {
          var body = $('admin-acc-evolab-body');
          if (body) {
            body.innerHTML = '<div class="p-4 text-xs text-amber-300 text-center rounded-xl border border-amber-500/30 bg-amber-950/15">Hyperliquid &amp; Shadow-Lab Daten werden geladen, sobald der Admin-Abruf abgeschlossen ist.</div>';
          }
        }
      });
  }

  window.addEventListener('tv-admin-authenticated', loadData);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', loadData);
  else loadData();
})();
