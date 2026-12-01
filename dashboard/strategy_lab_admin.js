/* Admin-Bereich: Opus Strategy Lab & Backtest-Forschung
 * Lädt strategy_lab_results.json und rendert Kriterien, Strategien, Backtests,
 * Placebo-Forensik, Holdout-Audit und Opus-Urteile. Alle Texte werden HTML-escaped.
 */
(function () {
  'use strict';

  var STATUS_META = {
    HOLDOUT_PASS:          { label: 'HOLDOUT PASS (SHADOW)', cls: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40', rank: 0 },
    IS_VAL_PASS:           { label: 'IS+VAL PASS',           cls: 'bg-teal-500/20 text-teal-300 border-teal-500/40',          rank: 1 },
    HOLDOUT_FAIL:          { label: 'HOLDOUT FAIL',          cls: 'bg-rose-500/20 text-rose-300 border-rose-500/40',          rank: 2 },
    NEAR_MISS:             { label: 'NEAR MISS',             cls: 'bg-amber-500/20 text-amber-300 border-amber-500/40',       rank: 3 },
    FAILED:                { label: 'FAILED',                cls: 'bg-rose-500/15 text-rose-300 border-rose-500/30',          rank: 4 },
    NEGATIVE_CONTROL_FAIL: { label: 'NEGATIVKONTROLLE FAIL', cls: 'bg-slate-700/50 text-slate-300 border-slate-600/50',       rank: 5 },
    EXCLUDED_PRE_BACKTEST: { label: 'VORAB AUSGESCHLOSSEN',  cls: 'bg-purple-500/15 text-purple-300 border-purple-500/30',    rank: 6 }
  };

  var state = { data: null, filter: 'ALL', search: '' };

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
      badge.textContent = hoPass + ' Holdout-Pass / ' + list.length + ' Kandidaten';
    }

    var fv = d.final_verdict || {};
    var hero = $('sl-hero-box');
    if (hero) {
      var caveatsHtml = (fv.strat01_caveats || []).map(function (c) {
        return '<li class="text-[11px] text-amber-200/90 leading-relaxed">&bull; ' + esc(c) + '</li>';
      }).join('');
      hero.innerHTML =
        '<div class="rounded-xl bg-gradient-to-br from-emerald-950/35 via-slate-950/80 to-purple-950/25 border border-emerald-500/35 p-4 space-y-2.5">' +
          '<div class="flex flex-wrap items-center justify-between gap-2">' +
            '<div class="flex items-center gap-2">' +
              '<span class="text-base">🏆</span>' +
              '<span class="text-xs font-bold uppercase tracking-wide text-emerald-300">Opus Final-Urteil: ' + esc(fv.final_champion || '–') + '</span>' +
              '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">' + esc(fv.final_status || '–') + '</span>' +
            '</div>' +
            '<span class="text-[10px] font-mono text-slate-400">Stand: ' + esc((d.generated_at || '').slice(0, 16).replace('T', ' ')) + ' UTC</span>' +
          '</div>' +
          '<p class="text-xs text-slate-200 leading-relaxed">' + esc(fv.executive_summary || d.overall_assessment || '') + '</p>' +
          (caveatsHtml ? '<div class="pt-1.5 border-t border-slate-800/80"><div class="text-[10px] font-bold uppercase tracking-wide text-amber-300 mb-1">Vorbehalte &amp; Kill-Kriterien</div><ul class="space-y-1">' + caveatsHtml + '</ul></div>' : '') +
        '</div>';
    }

    var critBox = $('sl-criteria-box');
    if (critBox) {
      var ac = d.acceptance_criteria || {};
      var exc = d.exclusion_criteria || [];
      var pre = d.holdout_preconditions || [];
      critBox.innerHTML =
        '<div class="grid grid-cols-1 lg:grid-cols-2 gap-3">' +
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
            '<div class="text-[11px] font-bold uppercase tracking-wide text-rose-300">Ausschlusskriterien (Pre-Backtest &amp; Struktur)</div>' +
            '<ul class="space-y-1 text-[11px] text-slate-300 leading-snug">' +
              exc.map(function (e) { return '<li>&bull; ' + esc(e) + '</li>'; }).join('') +
            '</ul>' +
          '</div>' +
        '</div>' +
        (pre.length ? (
          '<details class="rounded-xl bg-slate-950/50 border border-slate-800 p-3 mt-3">' +
            '<summary class="cursor-pointer text-[11px] font-bold uppercase tracking-wide text-cyan-300 select-none">Eingefrorene Holdout-Vorbedingungen (' + pre.length + ' Regeln)</summary>' +
            '<ul class="mt-2 space-y-1 text-[11px] text-slate-300">' +
              pre.map(function (p) { return '<li>&bull; ' + esc(p) + '</li>'; }).join('') +
            '</ul>' +
          '</details>'
        ) : '');
    }
  }

  function renderHoldoutAndPortfolio(d) {
    var box = $('sl-forensics-box');
    if (!box) return;
    var fore = d.is_forensics || {};
    var ho = d.holdout_audit || {};
    var plIs = fore.placebo_is || {};
    var plHo = ho.placebo_holdout || {};
    var corr = fore.correlation_01_vs_05 || {};
    var s3 = d.strat03_monthly_portfolio || {};

    var s3Html = '';
    if (s3.dual_momentum_monthly) {
      var dm = s3.dual_momentum_monthly;
      var spy = s3.benchmark_spy || {};
      var b64 = s3.benchmark_60_40 || {};
      s3Html =
        '<div class="rounded-xl bg-slate-950/60 border border-slate-800 p-3.5 space-y-2">' +
          '<div class="text-[11px] font-bold uppercase tracking-wide text-amber-300">STRAT_03 Iteration: Monatliches Dual-Momentum (ETF_1d, 2008–2021)</div>' +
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
          '<div class="text-[11px] font-bold uppercase tracking-wide text-purple-300">Placebo-Benchmark &amp; Korrelation (CRYPTO_4h)</div>' +
          '<div class="grid grid-cols-3 gap-2 text-[11px] font-mono">' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">Placebo IS+Val</div><div class="text-white font-bold">' + signed(plIs.mean_exp_r) + ' R</div><div class="text-slate-400">PF ' + num(plIs.mean_pf) + ' | t=' + num(plIs.mean_t_clustered) + '</div></div>' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">Placebo Holdout</div><div class="text-white font-bold">' + signed(plHo.mean_exp_r) + ' R</div><div class="text-slate-400">PF ' + num(plHo.mean_pf) + ' | t=' + num(plHo.mean_t_clustered) + '</div></div>' +
            '<div class="rounded bg-slate-900/80 p-2 border border-slate-800"><div class="text-slate-400">Korr. 01 vs 05</div><div class="text-cyan-300 font-bold">r = ' + num(corr.pearson_r, 3) + '</div><div class="text-slate-400">Overlap ' + num(corr.day_overlap_pct, 1) + '%</div></div>' +
          '</div>' +
        '</div>' +
        s3Html +
      '</div>';
  }

  function filteredStrategies(d) {
    var list = (d.strategies || []).slice();
    var q = state.search.trim().toLowerCase();
    list = list.filter(function (s) {
      if (state.filter === 'PASS' && s.final_status !== 'HOLDOUT_PASS' && s.final_status !== 'IS_VAL_PASS') return false;
      if (state.filter === 'FAIL' && (s.final_status === 'HOLDOUT_PASS' || s.final_status === 'EXCLUDED_PRE_BACKTEST')) return false;
      if (state.filter === 'EXCLUDED' && s.final_status !== 'EXCLUDED_PRE_BACKTEST') return false;
      if (q) {
        var hay = (s.id + ' ' + s.name + ' ' + s.category + ' ' + (s.hypothesis || '')).toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });
    list.sort(function (a, b) {
      var ra = (STATUS_META[a.final_status] || { rank: 9 }).rank;
      var rb = (STATUS_META[b.final_status] || { rank: 9 }).rank;
      return ra - rb;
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
      var activeRuns = (s.runs || []).filter(function (r) { return r.status !== 'EXCLUDED_PRE_BACKTEST'; });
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
            '<span class="font-bold ' + (ho.holdout_pass ? 'text-emerald-300' : 'text-rose-300') + '">HOLDOUT 2023+: ' + (ho.holdout_pass ? 'BESTANDEN' : 'DURCHGEFALLEN') + '</span>' +
            '<span class="text-slate-200">Trades: <b>' + esc(ho.trades) + '</b> | PF: <b>' + num(ho.pf, 3) + '</b> | E[R]: <b>' + signed(ho.exp_r, 3) + '</b> (2x: ' + signed(ho.exp_r_2x_cost, 3) + ') | t_cl: <b>' + signed(ho.t_clustered, 2) + '</b> | MaxAsset: ' + esc(f.best_asset) + ' (' + num(f.best_asset_share_pct, 1) + '%) | Ohne Top 5%: <b>' + signed(f.exp_r_no_top5pct, 3) + '</b></span>' +
          '</div>';
      }

      var opusWhy = '';
      var firstRev = (s.runs || []).find(function (r) { return r.opus_why; });
      if (firstRev) {
        opusWhy = '<div class="mt-2 text-[11px] text-purple-200/90 bg-purple-950/20 border border-purple-500/25 rounded-lg p-2.5"><b class="text-purple-300">Opus-Audit:</b> ' + esc(firstRev.opus_why) + '</div>';
      }

      return '<details class="rounded-xl border border-slate-800 bg-slate-950/50 p-3.5 group" ' + (s.final_status === 'HOLDOUT_PASS' ? 'open' : '') + '>' +
        '<summary class="cursor-pointer flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 select-none">' +
          '<div class="flex items-center gap-2 flex-wrap">' +
            '<span class="font-mono text-xs font-bold text-cyan-300">' + esc(s.id) + '</span>' +
            '<span class="font-bold text-xs sm:text-sm text-white">' + esc(s.name) + '</span>' +
            '<span class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-300">' + esc(s.category) + '</span>' +
          '</div>' +
          '<div class="flex items-center gap-2">' + statusBadge(s.final_status) + '</div>' +
        '</summary>' +
        '<div class="mt-3 pt-3 border-t border-slate-800/80 space-y-2 text-xs text-slate-300">' +
          '<p><b class="text-slate-200">Hypothese:</b> ' + esc(s.hypothesis) + '</p>' +
          '<div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px]">' +
            '<div class="rounded bg-slate-900/70 p-2 border border-slate-800/80"><b class="text-slate-200">Entry:</b> ' + esc(s.entry_rule) + '</div>' +
            '<div class="rounded bg-slate-900/70 p-2 border border-slate-800/80"><b class="text-slate-200">Exit:</b> ' + esc(s.exit_rule) + '</div>' +
          '</div>' +
          '<p class="text-[11px] text-slate-400"><b class="text-slate-300">Pre-Screen (' + esc(s.pre_screen_decision) + '):</b> ' + esc(s.pre_screen_reason) + '</p>' +
          runsHtml +
          hoHtml +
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
    bindEvents();
    fetch('strategy_lab_results.json?t=' + Date.now())
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (d) { state.data = d; renderAll(); })
      .catch(function (err) {
        var box = $('sl-strategies-list');
        if (box) box.innerHTML = '<div class="text-xs text-rose-400 py-4 text-center">Strategy-Lab Daten konnten nicht geladen werden: ' + esc(err.message) + '</div>';
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
