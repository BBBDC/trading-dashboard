/* Admin-Bereich: Kritische Indikator- & Strategie-Forschung (Opus + Antigravity)
 * Lädt custom_strategies_report.json. Alle Texte werden HTML-escaped.
 */
(function () {
  'use strict';

  var STATUS_META = {
    FAILED_IN_HOLDOUT: { label: 'HOLDOUT FAIL', cls: 'bg-rose-500/20 text-rose-300 border-rose-500/40' },
    FAILED_IN_VAL:     { label: 'VAL FAIL',     cls: 'bg-amber-500/20 text-amber-300 border-amber-500/40' },
    FAILED_IN_IS:      { label: 'IS FAIL',      cls: 'bg-slate-700/60 text-slate-300 border-slate-600/60' }
  };

  var state = { data: null, bucket: 'ALL', search: '' };

  function esc(v) {
    return String(v === null || v === undefined ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function $(id) { return document.getElementById(id); }
  function fmt(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    return Number(v).toFixed(d === undefined ? 2 : d);
  }
  function fmtSigned(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    var n = Number(v);
    return (n > 0 ? '+' : '') + n.toFixed(d === undefined ? 3 : d);
  }

  function renderSummary(d) {
    var badge = $('cr-count-badge');
    var list = d.hypotheses || [];
    if (badge) {
      badge.textContent = list.length + ' Studien-Blöcke • Nullbefund auf OHLCV';
    }
    var box = $('cr-hero-box');
    if (!box) return;
    var pts = (d.summary_points || []).map(function (p) {
      return '<li class="text-xs text-slate-300 leading-relaxed">&bull; ' + esc(p) + '</li>';
    }).join('');
    box.innerHTML =
      '<div class="rounded-xl bg-gradient-to-br from-rose-950/30 via-slate-950/85 to-amber-950/20 border border-amber-500/35 p-4 space-y-2.5">' +
        '<div class="flex flex-wrap items-center justify-between gap-2">' +
          '<div class="flex items-center gap-2">' +
            '<span class="text-base">🔬</span>' +
            '<span class="text-xs font-bold uppercase tracking-wide text-amber-300">' + esc(d.headline || '') + '</span>' +
          '</div>' +
          '<span class="px-2 py-0.5 rounded border text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border-amber-500/35">' + esc(d.executive_verdict || '') + '</span>' +
        '</div>' +
        '<ul class="space-y-1">' + pts + '</ul>' +
      '</div>';
  }

  function renderCards(d) {
    var container = $('cr-hypotheses-list');
    if (!container) return;
    var q = state.search.trim().toLowerCase();
    var list = (d.hypotheses || []).filter(function (h) {
      if (state.bucket !== 'ALL' && h.bucket !== state.bucket) return false;
      if (q) {
        var hay = [h.id, h.title, h.family, h.indicator_name, h.mechanism, h.opus_review_and_failure].join(' ').toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });

    if (!list.length) {
      container.innerHTML = '<div class="text-xs text-slate-500 py-4 text-center">Keine Einträge für diesen Filter.</div>';
      return;
    }

    container.innerHTML = list.map(function (h, idx) {
      var st = STATUS_META[h.status] || STATUS_META.FAILED_IN_IS;
      var metricsHtml = (h.metrics_rationale || []).map(function (m) {
        return '<div class="rounded-lg bg-slate-900/70 border border-slate-800 px-2.5 py-1.5 text-[11px]">' +
          '<span class="font-mono font-bold text-cyan-300">' + esc(m.metric) + ':</span> ' +
          '<span class="text-slate-300">' + esc(m.why) + '</span>' +
        '</div>';
      }).join('');

      var resObj = h.results || {};
      var resRows = Object.keys(resObj).map(function (stage) {
        var r = resObj[stage] || {};
        return '<tr class="border-t border-slate-800/70 text-[11px] font-mono">' +
          '<td class="px-2.5 py-1.5 text-slate-200 font-semibold">' + esc(stage) + '</td>' +
          '<td class="px-2.5 py-1.5 text-right text-slate-300">' + esc(r.trades !== null && r.trades !== undefined ? r.trades : '–') + '</td>' +
          '<td class="px-2.5 py-1.5 text-right text-slate-300">' + (r.wr_pct !== null && r.wr_pct !== undefined ? fmt(r.wr_pct, 1) + '%' : '–') + '</td>' +
          '<td class="px-2.5 py-1.5 text-right text-slate-300">' + fmt(r.pf, 3) + '</td>' +
          '<td class="px-2.5 py-1.5 text-right ' + (Number(r.exp_r) > 0 ? 'text-emerald-300' : 'text-rose-300') + '">' + fmtSigned(r.exp_r, 3) + '</td>' +
          '<td class="px-2.5 py-1.5 text-right text-slate-300">' + fmtSigned(r.exp_r_2x, 3) + '</td>' +
          '<td class="px-2.5 py-1.5 text-right text-slate-300">' + fmtSigned(r.trimmed_r, 3) + '</td>' +
          '<td class="px-2.5 py-1.5 text-right text-slate-300">' + fmtSigned(r.t_stat, 2) + '</td>' +
          '<td class="px-2.5 py-1.5 text-slate-400 font-sans">' + esc(r.note || '') + '</td>' +
        '</tr>';
      }).join('');

      return '<details ' + (idx < 2 ? 'open ' : '') + 'class="rounded-xl bg-slate-950/65 border border-slate-800 p-3.5 space-y-2.5">' +
        '<summary class="cursor-pointer select-none flex flex-wrap items-center justify-between gap-2">' +
          '<div class="flex flex-wrap items-center gap-2">' +
            '<span class="px-2 py-0.5 rounded border text-[10px] font-mono font-bold ' + st.cls + '">' + esc(st.label) + '</span>' +
            '<span class="px-2 py-0.5 rounded bg-indigo-500/15 text-indigo-300 border border-indigo-500/30 text-[10px] font-mono">' + esc(h.bucket_label) + '</span>' +
            '<span class="text-xs font-bold text-white">' + esc(h.title) + '</span>' +
          '</div>' +
          '<span class="text-[10px] font-mono text-slate-400">' + esc(h.timeframe) + '</span>' +
        '</summary>' +
        '<div class="pt-2 border-t border-slate-800/80 space-y-2.5">' +
          '<div class="grid grid-cols-1 lg:grid-cols-2 gap-2.5 text-[11px]">' +
            '<div class="rounded-lg bg-slate-900/50 border border-slate-800/80 p-2.5 space-y-1">' +
              '<div><b class="text-slate-200">Indikator:</b> <span class="text-cyan-300 font-mono">' + esc(h.indicator_name) + '</span></div>' +
              '<div><b class="text-slate-200">Familie:</b> <span class="text-slate-300">' + esc(h.family) + '</span></div>' +
              '<div><b class="text-slate-200">Mechanismus:</b> <span class="text-slate-300">' + esc(h.mechanism) + '</span></div>' +
            '</div>' +
            '<div class="rounded-lg bg-slate-900/50 border border-slate-800/80 p-2.5 space-y-1">' +
              '<div><b class="text-slate-200">Timeframe-Begründung:</b> <span class="text-slate-300">' + esc(h.timeframe_rationale) + '</span></div>' +
              '<div><b class="text-slate-200">Vorregistrierung:</b> <span class="font-mono text-purple-300">' + esc(h.prereg) + '</span></div>' +
            '</div>' +
          '</div>' +
          '<div class="space-y-1.5">' +
            '<div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Begründung jeder Indikator-Metrik</div>' +
            '<div class="grid grid-cols-1 md:grid-cols-2 gap-1.5">' + metricsHtml + '</div>' +
          '</div>' +
          '<div class="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900/40">' +
            '<table class="w-full text-left">' +
              '<thead class="bg-slate-900/90 text-[10px] uppercase tracking-wide text-slate-400">' +
                '<tr>' +
                  '<th class="px-2.5 py-1.5">Stufe</th>' +
                  '<th class="px-2.5 py-1.5 text-right">N</th>' +
                  '<th class="px-2.5 py-1.5 text-right">WR</th>' +
                  '<th class="px-2.5 py-1.5 text-right">PF</th>' +
                  '<th class="px-2.5 py-1.5 text-right">E[R]</th>' +
                  '<th class="px-2.5 py-1.5 text-right">2xCost</th>' +
                  '<th class="px-2.5 py-1.5 text-right">Trim</th>' +
                  '<th class="px-2.5 py-1.5 text-right">t</th>' +
                  '<th class="px-2.5 py-1.5">Diagnose / Detail</th>' +
                '</tr>' +
              '</thead>' +
              '<tbody>' + resRows + '</tbody>' +
            '</table>' +
          '</div>' +
          '<div class="grid grid-cols-1 lg:grid-cols-2 gap-2 text-[11px]">' +
            '<div class="rounded-lg bg-slate-900/50 border border-slate-800 p-2.5"><b class="text-amber-300">Placebo &amp; Benchmark:</b> <span class="text-slate-300">' + esc(h.benchmark_vs_placebo) + '</span></div>' +
            '<div class="rounded-lg bg-rose-950/20 border border-rose-500/25 p-2.5"><b class="text-rose-300">Opus-Kritik &amp; Grund des Scheiterns:</b> <span class="text-slate-200">' + esc(h.opus_review_and_failure) + '</span></div>' +
          '</div>' +
        '</div>' +
      '</details>';
    }).join('');
  }

  function renderLedgers(d) {
    var box = $('cr-ledger-box');
    if (!box) return;
    var hl = (d.holdout_ledger || []).map(function (row) {
      return '<tr class="border-t border-slate-800/70 text-[11px]">' +
        '<td class="px-2.5 py-1.5 font-mono text-slate-200">' + esc(row.window) + '</td>' +
        '<td class="px-2.5 py-1.5 font-mono font-bold text-amber-300">' + esc(row.status) + '</td>' +
        '<td class="px-2.5 py-1.5 text-slate-300">' + esc(row.opened_by) + '</td>' +
        '<td class="px-2.5 py-1.5 text-slate-400">' + esc(row.finding) + '</td>' +
      '</tr>';
    }).join('');

    var fam = (d.family_summary || []).map(function (row) {
      return '<tr class="border-t border-slate-800/70 text-[11px]">' +
        '<td class="px-2.5 py-1.5 font-semibold text-slate-200">' + esc(row.family) + '</td>' +
        '<td class="px-2.5 py-1.5 font-mono text-slate-300">' + esc(row.tested) + '</td>' +
        '<td class="px-2.5 py-1.5 text-slate-400">' + esc(row.status) + '</td>' +
      '</tr>';
    }).join('');

    box.innerHTML =
      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3">' +
        '<div class="rounded-xl bg-slate-950/60 border border-slate-800 p-3 space-y-2">' +
          '<div class="text-[11px] font-bold uppercase tracking-wide text-amber-300">Holdout-Ledger (Verbrauchte &amp; unberührte Fenster)</div>' +
          '<div class="overflow-x-auto"><table class="w-full text-left"><thead class="text-[10px] uppercase text-slate-400"><tr><th class="px-2.5 py-1">Fenster</th><th class="px-2.5 py-1">Status</th><th class="px-2.5 py-1">Geöffnet durch</th><th class="px-2.5 py-1">Befund</th></tr></thead><tbody>' + hl + '</tbody></table></div>' +
        '</div>' +
        '<div class="rounded-xl bg-slate-950/60 border border-slate-800 p-3 space-y-2">' +
          '<div class="text-[11px] font-bold uppercase tracking-wide text-cyan-300">Familien- &amp; Mehrfachtest-Übersicht</div>' +
          '<div class="overflow-x-auto"><table class="w-full text-left"><thead class="text-[10px] uppercase text-slate-400"><tr><th class="px-2.5 py-1">Familie</th><th class="px-2.5 py-1">Getestete Varianten</th><th class="px-2.5 py-1">Gesamturteil</th></tr></thead><tbody>' + fam + '</tbody></table></div>' +
        '</div>' +
      '</div>';
  }

  function wireControls() {
    document.querySelectorAll('[data-cr-bucket]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        state.bucket = btn.getAttribute('data-cr-bucket') || 'ALL';
        document.querySelectorAll('[data-cr-bucket]').forEach(function (b) {
          var active = b.getAttribute('data-cr-bucket') === state.bucket;
          b.className = 'px-2.5 py-1 rounded-lg text-[11px] font-bold border border-slate-700 cursor-pointer ' +
            (active ? 'bg-cyan-500 text-slate-950' : 'text-slate-300');
        });
        if (state.data) renderCards(state.data);
      });
    });
    var srch = $('cr-search');
    if (srch) {
      srch.addEventListener('input', function () {
        state.search = srch.value || '';
        if (state.data) renderCards(state.data);
      });
    }
  }

  function init() {
    if (window.location.protocol.startsWith('http') && (!window.currentAuthUser || window.currentAuthUser.role !== 'admin')) {
      return;
    }
    wireControls();
    var url = (window.location.protocol.startsWith('http') ? '/api/data/custom_strategies_report.json?t=' : 'custom_strategies_report.json?t=') + Date.now();
    fetch(url, { cache: 'no-store', credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (d) {
        state.data = d;
        renderSummary(d);
        renderCards(d);
        renderLedgers(d);
      })
      .catch(function (err) {
        var c = $('cr-hypotheses-list');
        if (c) c.innerHTML = '<div class="text-xs text-rose-400 py-3">Fehler beim Laden von custom_strategies_report.json: ' + esc(err) + '</div>';
      });
  }

  window.addEventListener('tv-admin-authenticated', init);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
