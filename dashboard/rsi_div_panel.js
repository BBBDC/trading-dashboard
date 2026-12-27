/* Multi-Asset RSI-Divergenz-Scanner Panel (1h - 1W)
 * Lädt /api/data/rsi_divergences.json (Trader + Admin, TR-09) bzw. lokal rsi_divergences.json.
 * Keine externen Abhängigkeiten. Alle dynamischen Werte werden strikt HTML-escaped.
 */
(function () {
  'use strict';

  var CHART_RE = /^charts\/div_[A-Za-z0-9._-]+\.svg$/;
  var TIMEFRAMES = ['ALL', '1h', '4h', '8h', '1D', '3D', '1W'];
  var DIV_TYPES = [
    { id: 'ALL', label: 'Alle Typen' },
    { id: 'REG_BULL', label: 'Reg. Bull' },
    { id: 'HID_BULL', label: 'Hid. Bull' },
    { id: 'REG_BEAR', label: 'Reg. Bear' },
    { id: 'HID_BEAR', label: 'Hid. Bear' }
  ];

  var state = {
    data: null,
    tf: 'ALL',
    type: 'ALL',
    strongOnly: false,
    search: '',
    expandedKey: '',
    limit: 30,
    errorText: ''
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

  function fmtPrice(v) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    var n = Number(v);
    var av = Math.abs(n);
    if (av >= 1000) return n.toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (av >= 10) return n.toFixed(2);
    if (av >= 0.5) return n.toFixed(4);
    return n.toFixed(6);
  }

  function fmtNum(v, d) {
    if (v === null || v === undefined || isNaN(Number(v))) return '–';
    return Number(v).toFixed(d === undefined ? 1 : d);
  }

  function fmtTsUtc(ts, tf) {
    if (!ts) return '–';
    var dt = new Date(Number(ts) * 1000);
    if (isNaN(dt.getTime())) return '–';
    var dd = String(dt.getUTCDate()).padStart(2, '0');
    var mm = String(dt.getUTCMonth() + 1).padStart(2, '0');
    var yy = dt.getUTCFullYear();
    if (tf === '1h' || tf === '4h' || tf === '8h') {
      var hh = String(dt.getUTCHours()).padStart(2, '0');
      var mi = String(dt.getUTCMinutes()).padStart(2, '0');
      return dd + '.' + mm + '.' + yy + ' ' + hh + ':' + mi + ' UTC';
    }
    return dd + '.' + mm + '.' + yy;
  }

  function typeBadge(divType, shortLabel) {
    var cls = 'bg-slate-700/60 text-slate-200 border-slate-600/60';
    var icon = '•';
    if (divType === 'REG_BULL') {
      cls = 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
      icon = '🟢';
    } else if (divType === 'HID_BULL') {
      cls = 'bg-cyan-500/15 text-cyan-300 border-cyan-500/40';
      icon = '🔵';
    } else if (divType === 'REG_BEAR') {
      cls = 'bg-rose-500/15 text-rose-300 border-rose-500/40';
      icon = '🔴';
    } else if (divType === 'HID_BEAR') {
      cls = 'bg-amber-500/15 text-amber-300 border-amber-500/40';
      icon = '🟠';
    }
    return '<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold border ' + cls + '">' +
      icon + ' ' + esc(shortLabel || divType) + '</span>';
  }

  function safeChartUrl(chartSvg) {
    if (!chartSvg || typeof chartSvg !== 'string') return '';
    if (!CHART_RE.test(chartSvg)) return '';
    return (window.location.protocol.startsWith('http') ? '/api/data/' : '') + chartSvg;
  }

  function safeTvUrl(symbol) {
    return 'https://www.tradingview.com/chart/?symbol=' + encodeURIComponent(String(symbol || ''));
  }

  function getFiltered() {
    var list = (state.data && Array.isArray(state.data.divergences)) ? state.data.divergences : [];
    var q = state.search.trim().toLowerCase();
    return list.filter(function (ev) {
      if (state.tf !== 'ALL' && ev.tf !== state.tf) return false;
      if (state.type !== 'ALL' && ev.type !== state.type) return false;
      if (state.strongOnly && ev.strength !== 'STARK') return false;
      if (q) {
        var hay = [
          ev.display_name,
          ev.symbol,
          ev.feed_ticker,
          ev.effective_feed,
          ev.category,
          ev.short_label,
          ev.type
        ].join(' ').toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });
  }

  function renderKpiStrip(d) {
    var s = d.summary || {};
    var gen = d.generated_at_utc ? String(d.generated_at_utc).replace('T', ' ').slice(0, 16) + ' UTC' : '–';
    var badge = $('rsi-div-header-badge');
    if (badge) {
      badge.textContent = (s.total_recent || 0) + ' Signale · ' + (s.strong_recent || 0) + ' stark';
    }
    return '<div class="grid grid-cols-2 lg:grid-cols-5 gap-2.5">' +
      '<div class="p-3 rounded-xl bg-slate-950/75 border border-slate-800">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">Aktuell (≤10 Kerzen)</div>' +
        '<div class="text-lg font-bold font-mono text-white mt-0.5">' + esc(s.total_recent || 0) + '</div>' +
      '</div>' +
      '<div class="p-3 rounded-xl bg-slate-950/75 border border-amber-500/30">' +
        '<div class="text-[10px] font-mono uppercase text-amber-300">⭐ STARK</div>' +
        '<div class="text-lg font-bold font-mono text-amber-300 mt-0.5">' + esc(s.strong_recent || 0) + '</div>' +
      '</div>' +
      '<div class="p-3 rounded-xl bg-slate-950/75 border border-emerald-500/30">' +
        '<div class="text-[10px] font-mono uppercase text-emerald-300">Frisch (Push-Pool)</div>' +
        '<div class="text-lg font-bold font-mono text-emerald-300 mt-0.5">' + esc(s.total_fresh || 0) + '</div>' +
      '</div>' +
      '<div class="p-3 rounded-xl bg-slate-950/75 border border-slate-800">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">Feeds</div>' +
        '<div class="text-lg font-bold font-mono text-cyan-300 mt-0.5">' + esc(d.canonical_feeds || 0) + '</div>' +
      '</div>' +
      '<div class="p-3 rounded-xl bg-slate-950/75 border border-slate-800 col-span-2 lg:col-span-1">' +
        '<div class="text-[10px] font-mono uppercase text-slate-400">Stand</div>' +
        '<div class="text-xs font-bold font-mono text-slate-200 mt-1.5">' + esc(gen) + '</div>' +
      '</div>' +
    '</div>' +
    '<div class="px-3 py-2 rounded-lg bg-slate-950/60 border border-slate-800/80 text-[11px] text-slate-400">' +
      'ℹ️ Wicks (Low/High), Wilder RSI(14), Pivot 5/2 bestätigt nach 2 geschlossenen Kerzen. ' +
      '<span class="text-amber-300/90">Hinweis:</span> 4h/8h-Buckets bei FX/Futures (=X/=F) nutzen UTC und können ebenso wie Aktien-3D von TradingView-Sessiongrenzen abweichen; .DE/Spot-Proxy-Feeds sind jeweils explizit unter „Feed“ angegeben.' +
    '</div>';
  }

  function renderControls(totalFiltered) {
    var byTf = (state.data && state.data.summary && state.data.summary.counts_by_tf) || {};
    var tfPills = TIMEFRAMES.map(function (tf) {
      var active = state.tf === tf;
      var cnt = tf === 'ALL' ? ((state.data && state.data.summary && state.data.summary.total_recent) || 0) : (byTf[tf] || 0);
      var cls = active
        ? 'bg-cyan-500 text-slate-950 border-cyan-400 shadow-sm shadow-cyan-500/20'
        : 'bg-slate-900/80 text-slate-300 hover:text-white border-slate-700/70 hover:bg-slate-800';
      return '<button type="button" data-div-tf="' + esc(tf) + '" class="px-2.5 py-1 rounded-lg text-[11px] font-mono font-bold border transition cursor-pointer ' + cls + '">' +
        esc(tf === 'ALL' ? 'Alle' : tf) + ' <span class="opacity-75">(' + esc(cnt) + ')</span></button>';
    }).join('');

    var typeOpts = DIV_TYPES.map(function (t) {
      return '<option value="' + esc(t.id) + '"' + (state.type === t.id ? ' selected' : '') + '>' + esc(t.label) + '</option>';
    }).join('');

    var strongCls = state.strongOnly
      ? 'bg-amber-500 text-slate-950 border-amber-400'
      : 'bg-slate-900/80 text-slate-300 border-slate-700/70 hover:text-white';

    return '<div class="flex flex-col gap-2.5 p-3 rounded-xl bg-slate-950/75 border border-slate-800">' +
      '<div class="flex flex-wrap items-center gap-1.5">' + tfPills + '</div>' +
      '<div class="flex flex-col sm:flex-row sm:items-center gap-2">' +
        '<select id="rsi-div-type-select" class="px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700/80 text-xs text-slate-100 focus:outline-none focus:border-cyan-500">' + typeOpts + '</select>' +
        '<button type="button" id="rsi-div-strong-btn" class="px-3 py-1.5 rounded-lg text-xs font-bold border transition cursor-pointer shrink-0 ' + strongCls + '">⭐ Nur STARK</button>' +
        '<div class="relative flex-1">' +
          '<input id="rsi-div-search-input" type="text" value="' + esc(state.search) + '" placeholder="Asset, Ticker oder Feed suchen (z. B. NVDA, BTC, ETH)…" class="w-full px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700/80 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-cyan-500">' +
        '</div>' +
        '<span class="text-[11px] font-mono text-slate-400 shrink-0">' + esc(totalFiltered) + ' Treffer</span>' +
      '</div>' +
    '</div>';
  }

  function renderCards(items) {
    if (!items.length) {
      return '<div class="p-6 text-center text-xs text-slate-400 rounded-xl border border-slate-800 bg-slate-950/50">Keine Divergenzen für diese Filterkombination.</div>';
    }
    var shown = items.slice(0, state.limit);
    var cards = shown.map(function (ev) {
      var key = String(ev.event_id || (ev.symbol + '|' + ev.tf + '|' + ev.type + '|' + ev.p2_ts));
      var isExp = state.expandedKey === key;
      var chartUrl = safeChartUrl(ev.chart_svg);
      var effFeed = ev.effective_feed || ((ev.provider || '') + ':' + (ev.feed_ticker || ''));
      var stBadge = ev.strength === 'STARK'
        ? '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/35">⭐ STARK (' + esc(ev.score) + ')</span>'
        : '<span class="px-2 py-0.5 rounded text-[10px] font-mono font-semibold bg-slate-800 text-slate-300 border border-slate-700">Standard (' + esc(ev.score) + ')</span>';
      var deltaNum = Number(ev.rsi_delta || 0);
      var deltaTxt = (deltaNum > 0 ? '+' : '') + fmtNum(deltaNum, 1);

      var chartBlock = '';
      if (isExp && chartUrl) {
        chartBlock = '<div class="mt-3 pt-3 border-t border-slate-800/80">' +
          '<img loading="lazy" src="' + esc(chartUrl) + '" alt="' + esc(ev.display_name + ' ' + ev.tf + ' ' + ev.type) + '" class="w-full rounded-xl border border-slate-800 bg-slate-950">' +
        '</div>';
      } else if (isExp && !chartUrl) {
        chartBlock = '<div class="mt-3 pt-3 border-t border-slate-800/80 text-[11px] text-slate-400">Kein SVG-Chart für diesen älteren Eintrag zwischengespeichert (max. 80 Charts je Lauf).</div>';
      }

      return '<div class="p-3.5 rounded-xl bg-slate-950/75 border border-slate-800 hover:border-cyan-500/35 transition">' +
        '<div class="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">' +
          '<div class="space-y-1 min-w-0">' +
            '<div class="flex flex-wrap items-center gap-1.5">' +
              '<span class="font-bold text-white text-sm">' + esc(ev.display_name || ev.symbol) + '</span>' +
              '<span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-500/15 text-indigo-300 border border-indigo-500/35">' + esc(ev.tf) + '</span>' +
              typeBadge(ev.type, ev.short_label) +
              stBadge +
              (ev.is_fresh_for_alert ? '<span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">FRISCH</span>' : '') +
            '</div>' +
            '<div class="text-[11px] font-mono text-slate-400 flex flex-wrap gap-x-3 gap-y-0.5">' +
              '<span>Symbol: <span class="text-slate-200">' + esc(ev.symbol) + '</span></span>' +
              '<span>Feed: <span class="text-cyan-300">' + esc(effFeed) + '</span></span>' +
              '<span>Alter: ' + esc(ev.bars_since_confirm) + ' Kerzen</span>' +
            '</div>' +
          '</div>' +
          '<div class="flex items-center gap-1.5 shrink-0">' +
            (chartUrl
              ? '<button type="button" data-div-toggle-chart="' + esc(key) + '" class="px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer transition">' +
                (isExp ? 'Chart ausblenden' : '📈 Chart') + '</button>'
              : '') +
            '<a href="' + esc(safeTvUrl(ev.tv_reference_symbol || ev.symbol)) + '" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-200 border border-indigo-500/40 transition">TV ↗</a>' +
          '</div>' +
        '</div>' +
        '<div class="grid grid-cols-1 sm:grid-cols-3 gap-2 mt-2.5 text-[11px] font-mono">' +
          '<div class="px-2.5 py-1.5 rounded-lg bg-slate-900/80 border border-slate-800/80">' +
            '<span class="text-slate-500 block text-[10px]">P1 (Open) · ' + esc(fmtTsUtc(ev.p1_ts, ev.tf)) + '</span>' +
            '<span class="text-slate-100">' + esc(fmtPrice(ev.p1_price)) + '</span> <span class="text-slate-500">|</span> RSI <strong class="text-white">' + esc(fmtNum(ev.p1_rsi, 1)) + '</strong>' +
          '</div>' +
          '<div class="px-2.5 py-1.5 rounded-lg bg-slate-900/80 border border-slate-800/80">' +
            '<span class="text-slate-500 block text-[10px]">P2 (Open) · ' + esc(fmtTsUtc(ev.p2_ts, ev.tf)) + '</span>' +
            '<span class="text-slate-100">' + esc(fmtPrice(ev.p2_price)) + '</span> <span class="text-slate-500">|</span> RSI <strong class="text-white">' + esc(fmtNum(ev.p2_rsi, 1)) + '</strong> <span class="text-slate-400">(Δ ' + esc(deltaTxt) + ')</span>' +
          '</div>' +
          '<div class="px-2.5 py-1.5 rounded-lg bg-slate-900/80 border border-slate-800/80">' +
            '<span class="text-slate-500 block text-[10px]">Letzter Schlusskurs · Abstand ' + esc(ev.bar_distance) + ' K.</span>' +
            '<span class="text-slate-100">' + esc(fmtPrice(ev.current_close)) + '</span> <span class="text-slate-500">|</span> RSI ' + esc(fmtNum(ev.current_rsi, 1)) +
          '</div>' +
        '</div>' +
        chartBlock +
      '</div>';
    }).join('');

    var moreBtn = '';
    if (items.length > state.limit) {
      moreBtn = '<div class="text-center pt-1">' +
        '<button type="button" id="rsi-div-load-more" class="px-4 py-1.5 rounded-lg text-xs font-semibold bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer transition">' +
          'Weitere ' + esc(items.length - state.limit) + ' Signale anzeigen</button></div>';
    }
    return '<div class="space-y-2.5">' + cards + moreBtn + '</div>';
  }

  function render() {
    var body = $('rsi-div-panel-body');
    if (!body) return;
    if (!state.data) {
      if (state.errorText) {
        body.innerHTML = '<div class="p-4 rounded-xl border border-amber-500/30 bg-amber-950/15 text-xs text-amber-200 text-center">' +
          esc(state.errorText) + '</div>';
      } else {
        body.innerHTML = '<div class="p-4 text-xs text-slate-400 text-center">Lade RSI-Divergenz-Signale (1h – 1W) &hellip;</div>';
      }
      return;
    }
    var filtered = getFiltered();
    var hadFocus = document.activeElement && document.activeElement.id === 'rsi-div-search-input';
    var selPos = hadFocus ? document.activeElement.selectionStart : null;

    body.innerHTML = '<div class="space-y-3">' +
      renderKpiStrip(state.data) +
      renderControls(filtered.length) +
      renderCards(filtered) +
    '</div>';

    Array.prototype.forEach.call(body.querySelectorAll('[data-div-tf]'), function (btn) {
      btn.addEventListener('click', function () {
        state.tf = btn.getAttribute('data-div-tf') || 'ALL';
        state.limit = 30;
        render();
      });
    });

    var typeSel = $('rsi-div-type-select');
    if (typeSel) {
      typeSel.addEventListener('change', function () {
        state.type = typeSel.value || 'ALL';
        state.limit = 30;
        render();
      });
    }

    var strongBtn = $('rsi-div-strong-btn');
    if (strongBtn) {
      strongBtn.addEventListener('click', function () {
        state.strongOnly = !state.strongOnly;
        state.limit = 30;
        render();
      });
    }

    var searchEl = $('rsi-div-search-input');
    if (searchEl) {
      searchEl.addEventListener('input', function () {
        state.search = searchEl.value || '';
        state.limit = 30;
        render();
      });
      if (hadFocus) {
        searchEl.focus();
        try {
          if (selPos !== null) searchEl.setSelectionRange(selPos, selPos);
        } catch (e) {}
      }
    }

    Array.prototype.forEach.call(body.querySelectorAll('[data-div-toggle-chart]'), function (btn) {
      btn.addEventListener('click', function () {
        var k = btn.getAttribute('data-div-toggle-chart') || '';
        state.expandedKey = (state.expandedKey === k) ? '' : k;
        render();
      });
    });

    var moreBtn = $('rsi-div-load-more');
    if (moreBtn) {
      moreBtn.addEventListener('click', function () {
        state.limit += 30;
        render();
      });
    }
  }

  function loadData() {
    if (!$('rsi-div-section')) return;
    if (window.location.protocol.startsWith('http') && !window.currentAuthUser) {
      return;
    }
    var url = (window.location.protocol.startsWith('http') ? '/api/data/rsi_divergences.json?nocache=' : 'rsi_divergences.json?nocache=') + Date.now();
    fetch(url, { cache: 'no-store', credentials: 'same-origin' })
      .then(function (r) {
        if (!r.ok) {
          throw new Error('HTTP ' + r.status);
        }
        return r.json();
      })
      .then(function (d) {
        if (!d || !Array.isArray(d.divergences)) throw new Error('Ungültiges Datenformat');
        state.data = d;
        state.errorText = '';
        render();
      })
      .catch(function (err) {
        state.errorText = 'RSI-Divergenz-Daten noch nicht im Live-API-Endpunkt verfügbar (' + (err && err.message ? err.message : 'Fehler') + '). Nach dem Cloudflare-Pages-Deployment stehen sie hier automatisch bereit; in Telegram funktioniert /div sofort.';
        render();
      });
  }

  window.addEventListener('tv-user-authenticated', loadData);
  window.addEventListener('tv-admin-authenticated', loadData);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', loadData);
  else loadData();
})();
