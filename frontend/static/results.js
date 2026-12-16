/*
 * The public results page (/results, no login; docs/WEB.md "Public results").
 * It reads GET /api/public/results once and draws it. Every server string goes in with textContent,
 * never as markup; the chart is built with createElementNS. Nothing is loaded from another host.
 */
(function () {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const MINUS = '−';
  const KIND_WORDS = { announced: 'Зарласан', simulation: 'Симуляц' };
  const OUTCOME_WORDS = { tp: 'TP', sl: 'SL', time: 'Хугацаа дууссан', expired: 'Орж амжаагүй' };
  const COLORS = { M15: '#8fb0ff', M1: '#32c8ac', M5: '#f4c96b', M30: '#f47787' };

  function $(id) {
    return document.getElementById(id);
  }

  function isNum(value) {
    return typeof value === 'number' && Number.isFinite(value);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function pct(value) {
    return isNum(value) ? (value * 100).toFixed(1) + '%' : '—';
  }

  function signed(value, digits) {
    if (!isNum(value)) return '—';
    const text = Math.abs(value).toFixed(digits);
    return (value < 0 ? MINUS : value > 0 ? '+' : '') + text;
  }

  function utc(seconds) {
    if (!isNum(seconds)) return '—';
    return new Date(seconds * 1000).toISOString().slice(0, 16).replace('T', ' ');
  }

  function day(seconds) {
    return isNum(seconds) ? new Date(seconds * 1000).toISOString().slice(0, 10) : '—';
  }

  function line(label, value) {
    const row = el('div', 'results-line');
    row.appendChild(el('span', 'tone-muted', label));
    row.appendChild(el('span', 'results-value', value));
    return row;
  }

  function summaryCard(block) {
    const card = el('article', 'results-card');
    card.appendChild(el('h3', 'results-card-title', block.timeframe + ' · ' + (KIND_WORDS[block.kind] || block.kind)));
    card.appendChild(line('Хаагдсан дохио', String(block.closed) + ' (TP/хожил ' + block.wins + ', алдагдал ' + block.losses + ')'));
    if (block.enough) {
      card.appendChild(line('Хожлын хувь', pct(block.win_rate) + ' [95%: ' + pct(block.win_rate_ci[0]) + '–' + pct(block.win_rate_ci[1]) + ']'));
      card.appendChild(line('Алдагдалгүй байх хамгийн бага хожлын хувь', pct(block.break_even_win_rate)));
      card.appendChild(line('Дундаж цэвэр R', signed(block.avg_net_r, 3) + ' [95%: ' + signed(block.avg_net_r_ci[0], 3) + ' … ' + signed(block.avg_net_r_ci[1], 3) + ']'));
    } else {
      card.appendChild(el('p', 'results-few', block.few_note || ''));
    }
    card.appendChild(line('Нийт цэвэр R', signed(block.total_net_r, 2)));
    card.appendChild(line('Нээлттэй / орж амжаагүй', String(block.open) + ' / ' + String(block.expired)));
    card.appendChild(line('Эхний / сүүлийн дохио', day(block.first_signal) + ' / ' + day(block.last_signal)));
    return card;
  }

  function equityChart(blocks) {
    const width = 720, height = 260, pad = 36;
    const series = blocks.filter(function (b) { return Array.isArray(b.equity) && b.equity.length; });
    const host = $('results-equity');
    host.replaceChildren();
    if (!series.length) {
      host.appendChild(el('p', 'empty', 'Хаагдсан дохио хараахан алга.'));
      return;
    }
    let tMin = Infinity, tMax = -Infinity, rMin = 0, rMax = 0;
    for (const b of series) {
      for (const p of b.equity) {
        tMin = Math.min(tMin, p[0]); tMax = Math.max(tMax, p[0]);
        rMin = Math.min(rMin, p[1]); rMax = Math.max(rMax, p[1]);
      }
    }
    if (tMax === tMin) tMax = tMin + 1;
    if (rMax === rMin) rMax = rMin + 1;
    const x = function (t) { return pad + (t - tMin) / (tMax - tMin) * (width - 2 * pad); };
    const y = function (r) { return height - pad - (r - rMin) / (rMax - rMin) * (height - 2 * pad); };
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + width + ' ' + height);
    svg.setAttribute('class', 'results-svg');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', 'Хугацаа тус бүрийн хуримтлагдсан цэвэр R');
    const zero = document.createElementNS(SVG_NS, 'line');
    zero.setAttribute('x1', String(pad)); zero.setAttribute('x2', String(width - pad));
    zero.setAttribute('y1', String(y(0))); zero.setAttribute('y2', String(y(0)));
    zero.setAttribute('class', 'results-zero');
    svg.appendChild(zero);
    for (const b of series) {
      const path = document.createElementNS(SVG_NS, 'polyline');
      path.setAttribute('points', b.equity.map(function (p) { return x(p[0]).toFixed(1) + ',' + y(p[1]).toFixed(1); }).join(' '));
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', COLORS[b.timeframe] || '#8fb0ff');
      path.setAttribute('stroke-width', '2');
      svg.appendChild(path);
    }
    for (const [value, at] of [[rMax, y(rMax)], [rMin, y(rMin)]]) {
      const label = document.createElementNS(SVG_NS, 'text');
      label.setAttribute('x', '2'); label.setAttribute('y', String(at + 4));
      label.setAttribute('class', 'results-axis');
      label.textContent = signed(value, 1) + 'R';
      svg.appendChild(label);
    }
    host.appendChild(svg);
    const legend = el('div', 'results-legend');
    for (const b of series) {
      const item = el('span', 'results-legend-item', b.timeframe + ' · ' + (KIND_WORDS[b.kind] || b.kind) + ': ' + signed(b.total_net_r, 2) + 'R');
      item.style.borderColor = COLORS[b.timeframe] || '#8fb0ff';
      legend.appendChild(item);
    }
    host.appendChild(legend);
  }

  function recentRows(rows) {
    const body = $('results-rows');
    body.replaceChildren();
    for (const row of rows) {
      const tr = el('tr');
      tr.appendChild(el('td', '', utc(row.time)));
      tr.appendChild(el('td', '', row.timeframe));
      tr.appendChild(el('td', '', KIND_WORDS[row.kind] || row.kind));
      tr.appendChild(el('td', '', row.side));
      tr.appendChild(el('td', '', OUTCOME_WORDS[row.outcome] || row.outcome));
      tr.appendChild(el('td', isNum(row.net_r) ? (row.net_r < 0 ? 'tone-down' : 'tone-up') : '', signed(row.net_r, 2)));
      body.appendChild(tr);
    }
    $('results-empty').hidden = rows.length > 0;
  }

  function draw(data) {
    $('results-note').textContent = String(data.note || '');
    $('results-meta').textContent = data.symbol + ' · тооцоолсон: ' + utc(data.generated_at) + ' UTC · ' +
      'хувь гаргах доод хэмжээ: ' + data.min_closed + ' хаагдсан дохио';
    const grid = $('results-summary');
    grid.replaceChildren();
    for (const block of data.timeframes) {
      grid.appendChild(summaryCard(block));
    }
    equityChart(data.timeframes);
    recentRows(Array.isArray(data.recent) ? data.recent : []);
  }

  function fail() {
    $('results-note').textContent = 'Үр дүнг серверээс авч чадсангүй. Хэсэг хугацааны дараа хуудсаа дахин ачаална уу.';
    $('results-summary').textContent = '';
  }

  fetch('/api/public/results', { credentials: 'omit', cache: 'no-store' })
    .then(function (response) {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    })
    .then(function (data) {
      if (!data || !Array.isArray(data.timeframes)) throw new Error('shape');
      draw(data);
    })
    .catch(fail);
})();
