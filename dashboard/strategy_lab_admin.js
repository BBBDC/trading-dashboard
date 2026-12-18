/* Admin-Bereich: Opus Strategy Lab & KI-Portfolio-Forschung
 * Lädt strategy_lab_results.json (74 Strategien über 5 Batches, 10 Holdout-Gewinner,
 * 10x10-Korrelation und Opus KI-Portfolio-Empfehlung). Alle Texte werden HTML-escaped.
 */
(function () {
  'use strict';

  var STATUS_META = {
    HOLDOUT_PASS:          { label: 'HOLDOUT PASS',          cls: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40', rank: 0 },
    IS_VAL_PASS:           { label: 'IS+VAL PASS',           cls: 'bg-teal-500/20 text-teal-300 border-teal-500/40',          rank: 1 },
    HOLDOUT_FAIL:          { label: 'HOLDOUT FAIL',          cls: 'bg-rose-500/20 text-rose-300 border-rose-500/40',          rank: 2 },
    NEAR_MISS:             { label: 'NEAR MISS',             cls: 'bg-amber-500/20 text-amber-300 border-amber-500/40',       rank: 3 },
    FAILED:                { label: 'FAILED',                cls: 'bg-rose-500/15 text-rose-300 border-rose-500/30',          rank: 4 },
    NEGATIVE_CONTROL_FAIL: { label: 'NEGATIVKONTROLLE FAIL', cls: 'bg-slate-700/50 text-slate-300 border-slate-600/50',       rank: 5 },
    EXCLUDED_PRE_BACKTEST: { label: 'VORAB AUSGESCHLOSSEN',  cls: 'bg-purple-500/15 text-purple-300 border-purple-500/30',    rank: 6 }
  };

  var state = { data: null, filter: 'PASS', search: '' };

  function esc(v) {
    return String(v === null || v === undefined ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function num(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    return Number(v).toFixed(d === undefined ? 2 : d);
  }
  function signed(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    var n = Number(v);
    return (n > 0 ? '+' : '') + n.toFixed(d === undefined ? 3 : d);
  }
  function $(id) { return document.getElementById(id); }

  function statusBadge(st) {
    var m = STATUS_META[st] || STATUS_META.FAILED;
    return '<span class="px-2 py-0.5 rounded border text-[10px] font-mono font-bold ' + m.cls + '">' + esc(m.label) + '</span>';
  }

  function renderHeaderAndCriteria(d) {
    var badge = $('sl-count-badge');
    var list = d.strategies || [];
    var hoPass = list.filter(function (s) { return s.final_status === 'HOLDOUT_PASS'; }).length;
    if (badge) {
      badge.textContent = hoPass + ' Holdout-Gewinner / ' + list.length + ' geprüft';
    }

    var rec = d.portfolio_recommendation || {};
    var core = rec.recommended_core || [];
    var resv = rec.reserve_or_redundant || [];
    var stratMap = {};
    list.forEach(function (s) { stratMap[s.id] = s; });

    var hero = $('sl-hero-box');
    if (hero) {
      var coreHtml = core.map(function (c) {
        var st = stratMap[c.id] || {};
        var ho = st.holdout || {};
        var corr = st.avg_abs_corr;
        return '<div class="rounded-xl bg-slate-950/70 border border-emerald-500/35 p-3 space-y-1.5">' +
          '<div class="flex items-center justify-between gap-2">' +
            '<span class="font-mono text-xs font-bold text-emerald-300">' + esc(c.id) + ' &bull; ' + esc(c.suggested_weight_pct) + '%</span>' +
            '<span class="px-1.5 py-0.5 rounded text-[9px] font-mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">' + esc(c.role) + '</span>' +
          '</div>' +
          '<div class="text-xs font-bold text-white">' + esc(st.name || '') + '</div>' +
          '<div class="text-[10px] font-mono text-slate-400">HO PF ' + num(ho.pf, 2) + ' | E[R] ' + signed(ho.exp_r, 3) + ' | t_cl ' + num(ho.t_clustered, 2) + (corr !== undefined && corr !== null ? ' | |corr| ' + num(corr, 3) : '') + '</div>' +
          '<p class="text-[11px] text-slate-300 leading-snug">' + esc(c.why) + '</p>' +
        '</div>';
      }).join('');

      var resvHtml = resv.map(function (r) {
        return '<div class="rounded-lg bg-slate-950/50 border border-slate-800 px-3 py-2 text-[11px]">' +
          '<span class="font-mono font-bold text-amber-300">' + esc(r.id) + '</span> ' +
          '<span class="px-1.5 py-0.5 rounded text-[9px] font-mono bg-slate-800 text-slate-300 mr-1">' + esc(r.status) + '</span>' +
          '<span class="text-slate-300">' + esc(r.why) + '</span>' +
        '</div>';
      }).join('');

      hero.innerHTML =
        '<div class="rounded-xl bg-gradient-to-br from-emerald-950/35 via-slate-950/80 to-purple-950/25 border border-emerald-500/35 p-4 space-y-3">' +
          '<div class="flex flex-wrap items-center justify-between gap-2">' +
            '<div class="flex items-center gap-2">' +
              '<span class="text-base">🏆</span>' +
              '<span class="text-xs font-bold uppercase tracking-wide text-emerald-300">Opus KI-Portfolio-Empfehlung (5 Kern-Strategien aus 10 Holdout-Gewinnern)</span>' +
            '</div>' +
            '<span class="text-[10px] font-mono text-slate-400">Stand: ' + esc((d.generated_at || '').slice(0, 16).replace('T', ' ')) + ' UTC</span>' +
          '</div>' +
          '<p class="text-xs text-slate-200 leading-relaxed">' + esc(rec.portfolio_summary || '') + '</p>' +
          (coreHtml ? '<div class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-5 gap-2.5">' + coreHtml + '</div>' : '') +
          (resvHtml ? '<details class="pt-1"><summary class="cursor-pointer text-[11px] font-bold text-amber-300 select-none">Weitere 5 Holdout-Gewinner (Reserve / Redundant)</summary><div class="mt-2 grid grid-cols-1 md:grid-cols-2 gap-2">' + resvHtml + '</div></details>' : '') +
        '</div>';
    }

    var critBox = $('sl-criteria-box');
    if (critBox) {
      var ac = d.acceptance_criteria || {};
      var exc = d.exclusion_criteria || [];
      var pre = d.holdout_preconditions || [];
      critBox.innerHTML =
        '<details class="rounded-xl bg-slate-950/50 border border-slate-800 p-3">' +
          '<summary class="cursor-pointer text-[11px] font-bold uppercase tracking-wide text-slate-300 select-none">Annahmekriterien, Ausschlusskriterien &amp; Holdout-Regeln</summary>' +
          '<div class="mt-3 grid grid-cols-1 lg:grid-cols-2 gap-3">' +
            '<div class="rounded-xl bg-slate-950/60 border border-emerald-500/25 p-3.5 space-y-2">' +
              '<div class="text-[11px] font-bold uppercase tracking-wide text-emerald-300">Annahmekriterien (IS+Val Gate)</div>' +
              '<div class="grid grid-cols-2 sm:grid-cols-3 gap-2 text-[11px] font-mono">' +
                '<div class="rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800"><span class="text-slate-400">Min Trades:</span> <b class="text-white">' + esc(ac.min_trades) + '</b></div>' +
                '<div class="rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800"><span class="text-slate-400">Min PF:</span> <b class="text-white">' + esc(ac.min_pf) + '</b></div>' +
                '<div class="rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800"><span class="text-slate-400">Min E[R]:</span> <b class="text-white">+' + esc(ac.min_exp_r) + '</b></div>' +
                '<div class="rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800"><span class="text-slate-400">2x Kosten:</span> <b class="text-white">&gt; ' + esc(ac.min_exp_r_2x_cost) + '</b></div>' +
                '<div class="rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800"><span class="text-slate-400">Max q_FDR:</span> <b class="text-white">&lt; ' + esc(ac.max_q_fdr) + '</b></div>' +
                '<div class="rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800"><span class="text-slate-400">Min t_cl:</span> <b class="text-white">&ge; ' + esc(ac.min_t_clustered) + '</b></div>' +
              '</div>' +
              '<p class="text-[11px] text-slate-400"><b class="text-slate-300">Kausalität:</b> ' + esc(ac.causality || '') + '</p>' +
            '</div>' +
            '<div class="rounded-xl bg-slate-950/60 border border-rose-500/25 p-3.5 space-y-1.5">' +
              '<div class="text-[11px] font-bold uppercase tracking-wide text-rose-300">Ausschlusskriterien</div>' +
              '<ul class="space-y-1 text-[11px] text-slate-300 leading-snug">' +
                exc.map(function (e) { return '<li>&bull; ' + esc(e) + '</li>'; }).join('') +
              '</ul>' +
            '</div>' +
          '</div>' +
          (pre.length ? '<ul class="mt-3 pt-2 border-t border-slate-800 space-y-1 text-[11px] text-slate-400">' + pre.map(function (p) { return '<li>&bull; ' + esc(p) + '</li>'; }).join('') + '</ul>' : '') +
        '</details>';
    }
  }

  function renderHoldoutAndPortfolio(d) {
    var box = $('sl-forensics-box');
    if (!box) return;
    var fore = d.is_forensics || {};
    var ho = d.holdout_audit || {};
    var plIs = fore.placebo_is || {};
    var plHo = ho.placebo_holdout || {};
    var s3 = d.strat03_monthly_portfolio || {};
    var ca = d.cross_asset_equities || {};
    var caAudit = ca.audit || {};
    var inc = d.opus_incubator || {};
    var incM = inc.metrics || {};

    var incHtml = '';
    if (inc.virtual_capital !== undefined) {
      var activeList = (inc.active_trades || []).map(function (t) {
        return '<div class="flex items-center justify-between gap-2 rounded bg-slate-900/80 px-2.5 py-1.5 border border-slate-800 text-[11px] font-mono">' +
          '<span class="text-white font-bold">' + esc(t.strategy_id) + ' &bull; ' + esc(t.symbol) + ' (' + esc(t.tf) + ')</span>' +
          '<span class="text-slate-300">Entry ' + num(t.entry_price, 4) + ' | SL ' + num(t.sl, 4) + ' | <b class="' + (t.unrealized_r >= 0 ? 'text-emerald-300' : 'text-rose-300') + '">' + signed(t.unrealized_r, 2) + ' R</b></span>' +
        '</div>';
      }).join('');
      incHtml =
        '<div class="rounded-xl bg-slate-950/60 border border-emerald-500/30 p-3.5 space-y-2 mt-3">' +
          '<div class="flex flex-wrap items-center justify-between gap-2">' +
            '<span class="text-[11px] font-bold uppercase tracking-wide text-emerald-300">🚀 Live Opus KI-Portfolio-Inkubator (0.5x Zielgröße &bull; Beta-Cap)</span>' +
            '<span class="text-[10px] font-mono ' + (inc.kill_switch_active ? 'text-rose-300 font-bold' : 'text-emerald-300') + '">' +
              (inc.kill_switch_active ? '🛑 KILL-SWITCH AKTIV' : '● AKTIV') +
              ' | Kapital: $' + num(inc.virtual_capital, 2) + ' | DD: ' + num(inc.drawdown_pct, 2) + '% | Offen: ' + esc(incM.active_count || 0) + ' | Geschl.: ' + esc(incM.total_closed || 0) +
            '</span>' +
          '</div>' +
          (activeList ? '<div class="grid grid-cols-1 md:grid-cols-2 gap-1.5">' + activeList + '</div>' : '<div class="text-[11px] text-slate-400">Aktuell keine offenen Inkubator-Positionen (wartet auf nächstes geschlossenes 4h/8h/1D-Signal).</div>') +
        '</div>';
    }
    var liveIncBox = $('opus-incubator-live-box');
    if (liveIncBox && incHtml) {
      liveIncBox.innerHTML = incHtml;
    }

    var caHtml = '';
    if (caAudit.equity_summary) {
      caHtml =
        '<div class="rounded-xl bg-slate-950/60 border border-cyan-500/30 p-3.5 space-y-2 mt-3">' +
          '<div class="flex flex-wrap items-center justify-between gap-2">' +
            '<span class="text-[11px] font-bold uppercase tracking-wide text-cyan-300">🌐 Aktien-/ETF-Quertest (' + esc(ca.equity_1d_count) + ' Titel 1D 2008–26 &bull; ' + esc(ca.equity_4h_count) + ' Titel 4h 2024–26)</span>' +
            '<span class="text-[10px] font-mono text-emerald-300 font-bold">Cross-Asset Pass: ' + esc((caAudit.cross_asset_winners || []).join(', ')) + '</span>' +
          '</div>' +
          '<p class="text-[11px] text-slate-300 leading-relaxed">' + esc(caAudit.equity_summary) + '</p>' +
        '</div>';
    }

    var s3Html = '';
    if (s3.dual_momentum_monthly) {
      var dm = s3.dual_momentum_monthly;
      var spy = s3.benchmark_spy || {};
      var b64 = s3.benchmark_60_40 || {};
      s3Html =
        '<div class="rounded-xl bg-slate-950/60 border border-slate-800 p-3.5 space-y-2">' +
          '<div class="text-[11px] font-bold uppercase tracking-wide text-amber-300">ETF-Portfolio-Iteration (STRAT_03 Dual-Momentum vs. Benchmarks)</div>' +
          '<div class="grid grid-cols-3 gap-2 text-[11px] font-mono">' +
            '<div class="rounded bg-slate-900/80 p-2 border border-rose-500/30"><div class="text-slate-400">Dual Mom.</div><div class="text-white font-bold">' + num(dm.cagr_pct) + '% CAGR</div><div class="text-slate-400">Sharpe ' + num(dm.sharpe) + ' | DD ' + num(dm.max_dd_pct) + '%</div></div>' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">SPY B&amp;H</div><div class="text-emerald-300 font-bold">' + num(spy.cagr_pct) + '% CAGR</div><div class="text-slate-400">Sharpe ' + num(spy.sharpe) + ' | DD ' + num(spy.max_dd_pct) + '%</div></div>' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">60/40 SPY/IEF</div><div class="text-cyan-300 font-bold">' + num(b64.cagr_pct) + '% CAGR</div><div class="text-slate-400">Sharpe ' + num(b64.sharpe) + ' | DD ' + num(b64.max_dd_pct) + '%</div></div>' +
          '</div>' +
        '</div>';
    }

    box.innerHTML =
      '<div class="grid grid-cols-1 lg:grid-cols-2 gap-3">' +
        '<div class="rounded-xl bg-slate-950/60 border border-slate-800 p-3.5 space-y-2">' +
          '<div class="text-[11px] font-bold uppercase tracking-wide text-purple-300">Placebo-Benchmark (Zufalls-Long im SMA200-Regime)</div>' +
          '<div class="grid grid-cols-2 gap-2 text-[11px] font-mono">' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">Placebo IS+Val (2018–22)</div><div class="text-white font-bold">' + signed(plIs.mean_exp_r) + ' R</div><div class="text-slate-400">PF ' + num(plIs.mean_pf) + ' | t_cl ' + num(plIs.mean_t_clustered) + '</div></div>' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">Placebo Holdout (2023–26)</div><div class="text-white font-bold">' + signed(plHo.mean_exp_r) + ' R</div><div class="text-slate-400">PF ' + num(plHo.mean_pf) + ' | t_cl ' + num(plHo.mean_t_clustered) + '</div></div>' +
          '</div>' +
        '</div>' +
        s3Html +
      '</div>' +
      incHtml +
      caHtml;
  }

  function filteredStrategies(d) {
    var list = (d.strategies || []).slice();
    var q = state.search.trim().toLowerCase();
    list = list.filter(function (s) {
      if (state.filter === 'CORE' && !s.opus_core_pick) return false;
      if (state.filter === 'PASS' && s.final_status !== 'HOLDOUT_PASS') return false;
      if (state.filter === 'FAIL' && (s.final_status === 'HOLDOUT_PASS' || s.final_status === 'EXCLUDED_PRE_BACKTEST')) return false;
      if (state.filter === 'EXCLUDED' && s.final_status !== 'EXCLUDED_PRE_BACKTEST') return false;
      if (q) {
        var hay = (s.id + ' ' + s.name + ' ' + s.category + ' ' + (s.hypothesis || '')).toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });
    list.sort(function (a, b) {
      var ca = a.opus_core_pick ? 0 : 1;
      var cb = b.opus_core_pick ? 0 : 1;
      if (ca !== cb) return ca - cb;
      var ra = (STATUS_META[a.final_status] || { rank: 9 }).rank;
      var rb = (STATUS_META[b.final_status] || { rank: 9 }).rank;
      if (ra !== rb) return ra - rb;
      return String(a.id).localeCompare(String(b.id));
    });
    return list;
  }

  function renderStrategies(d) {
    var container = $('sl-strategies-list');
    if (!container) return;
    var list = filteredStrategies(d);
    if (!list.length) {
      container.innerHTML = '<div class="text-xs text-slate-500 text-center py-6">Keine Strategien entsprechen dem Filter.</div>';
      return;
    }

    container.innerHTML = list.map(function (s) {
      var runsHtml = '';
      var activeRuns = (s.runs || []).filter(function (r) { return r && r.status !== 'EXCLUDED_PRE_BACKTEST'; });
      if (activeRuns.length) {
        runsHtml =
          '<div class="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 mt-2">' +
            '<table class="w-full text-left text-[11px] font-mono">' +
              '<thead class="bg-slate-900/90 text-[10px] uppercase text-slate-400">' +
                '<tr>' +
                  '<th class="px-2.5 py-1.5">Universum (IS+Val)</th>' +
                  '<th class="px-2.5 py-1.5 text-right">Trades</th>' +
                  '<th class="px-2.5 py-1.5 text-right">WR</th>' +
                  '<th class="px-2.5 py-1.5 text-right">PF</th>' +
                  '<th class="px-2.5 py-1.5 text-right">E[R]</th>' +
                  '<th class="px-2.5 py-1.5 text-right">2x Kosten</th>' +
                  '<th class="px-2.5 py-1.5 text-right">t_cl</th>' +
                  '<th class="px-2.5 py-1.5 text-right">q_FDR</th>' +
                  '<th class="px-2.5 py-1.5 text-right">Gate</th>' +
                '</tr>' +
              '</thead>' +
              '<tbody class="divide-y divide-slate-800/70">' +
                activeRuns.map(function (r) {
                  var gateCls = r.gate_pass ? 'text-emerald-300 font-bold' : 'text-slate-400';
                  var qTxt = r.q_fdr !== undefined ? num(r.q_fdr, 4) : (r.status === 'NEGATIVE_CONTROL' ? 'Neg.Ctrl' : '–');
                  return '<tr>' +
                    '<td class="px-2.5 py-1.5 text-slate-200">' + esc(r.universe) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right text-slate-300">' + esc(r.trades) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right text-slate-300">' + num(r.wr, 1) + '%</td>' +
                    '<td class="px-2.5 py-1.5 text-right font-bold ' + (r.pf >= 1.25 ? 'text-emerald-300' : 'text-slate-300') + '">' + num(r.pf, 3) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right font-bold ' + (r.exp_r >= 0.12 ? 'text-emerald-300' : (r.exp_r < 0 ? 'text-rose-300' : 'text-slate-300')) + '">' + signed(r.exp_r, 3) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right ' + (r.exp_r_2x_cost > 0 ? 'text-emerald-300' : 'text-rose-300') + '">' + signed(r.exp_r_2x_cost, 3) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right text-slate-300">' + signed(r.t_clustered, 2) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right text-slate-400">' + esc(qTxt) + '</td>' +
                    '<td class="px-2.5 py-1.5 text-right ' + gateCls + '">' + (r.gate_pass ? 'PASS' : 'FAIL') + '</td>' +
                  '</tr>';
                }).join('') +
              '</tbody>' +
            '</table>' +
          '</div>';
      }

      var hoHtml = '';
      if (s.holdout) {
        var ho = s.holdout;
        var f = ho.forensics || {};
        hoHtml =
          '<div class="mt-2 rounded-lg border ' + (ho.holdout_pass ? 'border-emerald-500/40 bg-emerald-950/20' : 'border-rose-500/30 bg-rose-950/15') + ' p-2.5 text-[11px] font-mono flex flex-wrap items-center justify-between gap-2">' +
            '<span class="font-bold ' + (ho.holdout_pass ? 'text-emerald-300' : 'text-rose-300') + '">HOLDOUT 2023–26: ' + (ho.holdout_pass ? 'BESTANDEN' : 'DURCHGEFALLEN') + '</span>' +
            '<span class="text-slate-200">Trades: <b>' + esc(ho.trades) + '</b> | PF: <b>' + num(ho.pf, 3) + '</b> | E[R]: <b>' + signed(ho.exp_r, 3) + '</b> (2x: ' + signed(ho.exp_r_2x_cost, 3) + ') | t_cl: <b>' + signed(ho.t_clustered, 2) + '</b> | MaxAsset: ' + esc(f.best_asset) + ' (' + num(f.best_asset_share_pct, 1) + '%)' + (s.avg_abs_corr !== null && s.avg_abs_corr !== undefined ? ' | Avg|corr|: <b>' + num(s.avg_abs_corr, 3) + '</b>' : '') + '</span>' +
          '</div>';
      }

      var eqHtml = '';
      if (s.equity_cross_test) {
        var eq = s.equity_cross_test;
        var eqHo = eq.holdout_1d || {};
        var eq4h = eq.recent_4h || {};
        var eqOk = eq.equity_1d_holdout_pass;
        eqHtml =
          '<div class="mt-2 rounded-lg border ' + (eqOk ? 'border-cyan-500/40 bg-cyan-950/20' : 'border-slate-800 bg-slate-950/60') + ' p-2.5 text-[11px] font-mono space-y-1">' +
            '<div class="flex flex-wrap items-center justify-between gap-2">' +
              '<span class="font-bold ' + (eqOk ? 'text-cyan-300' : 'text-slate-300') + '">AKTIEN/ETFs (66 Titel 1D): ' + (eqOk ? 'CROSS-ASSET PASS' : (eq.equity_1d_is_pass ? 'IS PASS / HO FAIL' : '1D NEAR-MISS / FAIL')) + '</span>' +
              '<span class="text-slate-300">1D-IS: tr=' + esc(eq.trades) + ', PF <b>' + num(eq.pf, 2) + '</b>, E[R] <b>' + signed(eq.exp_r, 3) + '</b>, t_cl ' + num(eq.t_clustered, 2) + ' | 1D-HO (22–26): tr=' + esc(eqHo.trades) + ', PF <b>' + num(eqHo.pf, 2) + '</b>, E[R] <b>' + signed(eqHo.exp_r, 3) + '</b>, t_cl ' + num(eqHo.t_clustered, 2) + ' | 4H (24–26): PF ' + num(eq4h.pf, 2) + '</span>' +
            '</div>' +
            (s.opus_equity_note ? '<div class="text-slate-400 font-sans">' + esc(s.opus_equity_note) + '</div>' : '') +
          '</div>';
      }

      var caBadge = '';
      if (s.cross_asset_status === 'CROSS_ASSET') {
        caBadge = '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-cyan-500/20 text-cyan-300 border border-cyan-500/40">🌐 CROSS-ASSET</span>';
      } else if (s.cross_asset_status === 'EQUITY_NEAR_MISS') {
        caBadge = '<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-sky-500/15 text-sky-300 border border-sky-500/30">📈 AKTIEN NEAR-MISS</span>';
      } else if (s.cross_asset_status === 'CRYPTO_ONLY') {
        caBadge = '<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-400 border border-slate-700">🪙 CRYPTO-ONLY</span>';
      }

      var coreBadge = s.opus_core_pick
        ? '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/40">★ OPUS KERN ' + esc(s.opus_core_pick.suggested_weight_pct) + '%</span>'
        : (s.opus_reserve_note ? '<span class="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-300 border border-slate-700">' + esc(s.opus_reserve_note.status) + '</span>' : '');

      var opusWhy = '';
      if (s.opus_core_pick) {
        opusWhy = '<div class="mt-2 text-[11px] text-emerald-200/90 bg-emerald-950/20 border border-emerald-500/25 rounded-lg p-2.5"><b class="text-emerald-300">Opus Portfolio-Empfehlung (' + esc(s.opus_core_pick.role) + '):</b> ' + esc(s.opus_core_pick.why) + '</div>';
      } else if (s.opus_reserve_note) {
        opusWhy = '<div class="mt-2 text-[11px] text-amber-200/90 bg-amber-950/20 border border-amber-500/25 rounded-lg p-2.5"><b class="text-amber-300">Opus Reserve-Notiz:</b> ' + esc(s.opus_reserve_note.why) + '</div>';
      } else {
        var firstRev = (s.runs || []).find(function (r) { return r && r.opus_why; });
        if (firstRev) {
          opusWhy = '<div class="mt-2 text-[11px] text-purple-200/90 bg-purple-950/20 border border-purple-500/25 rounded-lg p-2.5"><b class="text-purple-300">Opus-Audit:</b> ' + esc(firstRev.opus_why) + '</div>';
        }
      }

      return '<details class="rounded-xl border border-slate-800 bg-slate-950/50 p-3.5 group">' +
        '<summary class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 select-none">' +
          '<div class="flex items-center gap-2 flex-wrap">' +
            '<span class="font-mono text-xs font-bold text-cyan-300">' + esc(s.id) + '</span>' +
            '<span class="font-bold text-xs sm:text-sm text-white">' + esc(s.name) + '</span>' +
            '<span class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-300">' + esc((s.universes || []).join(', ')) + '</span>' +
            '<span class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-900 text-slate-400">' + esc(s.category) + '</span>' +
          '</div>' +
          '<div class="flex items-center gap-2 flex-wrap">' + caBadge + coreBadge + statusBadge(s.final_status) + '</div>' +
        '</summary>' +
        '<div class="mt-3 pt-3 border-t border-slate-800/80 space-y-2 text-xs text-slate-300">' +
          '<p><b class="text-slate-200">Hypothese:</b> ' + esc(s.hypothesis) + '</p>' +
          '<div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px]">' +
            '<div class="rounded bg-slate-900/70 p-2 border border-slate-800/80"><b class="text-slate-200">Entry:</b> ' + esc(s.entry_rule) + '</div>' +
            '<div class="rounded bg-slate-900/70 p-2 border border-slate-800/80"><b class="text-slate-200">Exit:</b> ' + esc(s.exit_rule) + '</div>' +
          '</div>' +
          '<p class="text-[11px] text-slate-400"><b class="text-slate-300">Batch / Pre-Screen:</b> ' + esc(s.pre_screen_reason) + '</p>' +
          runsHtml +
          hoHtml +
          eqHtml +
          opusWhy +
        '</div>' +
      '</details>';
    }).join('');
  }

  function renderAll() {
    if (!state.data) return;
    renderHeaderAndCriteria(state.data);
    renderHoldoutAndPortfolio(state.data);
    renderStrategies(state.data);
  }

  function bindEvents() {
    var btns = document.querySelectorAll('[data-sl-filter]');
    btns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        state.filter = btn.getAttribute('data-sl-filter') || 'ALL';
        btns.forEach(function (b) {
          var active = b === btn;
          b.className = 'px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 cursor-pointer ' +
            (active ? 'bg-purple-500 text-slate-950' : 'text-slate-300');
        });
        renderStrategies(state.data);
      });
    });
    var search = $('sl-search');
    if (search) {
      search.addEventListener('input', function () {
        state.search = search.value || '';
        renderStrategies(state.data);
      });
    }
  }

  function init() {
    if (window.location.protocol.startsWith('http') && (!window.currentAuthUser || window.currentAuthUser.role !== 'admin')) {
      return;
    }
    bindEvents();
    var url = (window.location.protocol.startsWith('http') ? '/api/data/strategy_lab_results.json?t=' : 'strategy_lab_results.json?t=') + Date.now();
    fetch(url, { cache: 'no-store', credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (d) { state.data = d; renderAll(); })
      .catch(function (err) {
        var box = $('sl-strategies-list');
        if (box) box.innerHTML = '<div class="text-xs text-rose-400 py-4 text-center">Strategy-Lab Daten konnten nicht geladen werden: ' + esc(err.message) + '</div>';
      });
  }

  window.addEventListener('tv-admin-authenticated', init);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
