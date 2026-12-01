/* =========================================================
   轻量 SVG 图表（零依赖）：雷达图 / 柱状图
   ========================================================= */
(function (global) {
  'use strict';
  const RAG = global.RAG || (global.RAG = {});
  let gid = 0;

  function esc(s) { return RAG.util.escapeHtml(s); }
  function fmt(v, digits) { return v == null || isNaN(v) ? '—' : Number(v).toFixed(digits == null ? 1 : digits); }

  function emptyHtml(text) {
    return '<div class="empty-state" style="padding:52px 12px">' +
      '<div class="empty-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19V9m5.3 10V5m5.4 14v-6m5.3 6V7"/></svg></div>' +
      esc(text || '暂无数据') + '</div>';
  }

  /**
   * 雷达图
   * opts: { values:[0~1|null], labels:[短标签], fullLabels:[完整名称] }
   */
  function radar(el, opts) {
    if (!el) return;
    opts = opts || {};
    const values = opts.values || [];
    const labels = opts.labels || ['指标 1', '指标 2', '指标 3', '指标 4', '指标 5'];
    const hasData = values.some(function (v) { return v != null && !isNaN(v); });
    if (!hasData) { el.innerHTML = emptyHtml('运行评估后展示五要素雷达图'); return; }

    const W = 430, H = 330;
    const cx = 210, cy = 165, R = 104;
    const n = labels.length;
    const angle = function (i) { return -Math.PI / 2 + (i * 2 * Math.PI) / n; };
    const pt = function (i, ratio) { return [cx + Math.cos(angle(i)) * R * ratio, cy + Math.sin(angle(i)) * R * ratio]; };

    const rings = [0.25, 0.5, 0.75, 1];
    let grid = '';
    rings.forEach(function (r) {
      const pts = [];
      for (let i = 0; i < n; i++) { const p = pt(i, r); pts.push(p[0].toFixed(1) + ',' + p[1].toFixed(1)); }
      grid += '<polygon points="' + pts.join(' ') + '" fill="none" stroke="#dfe8e4" stroke-width="' + (r === 1 ? 1.3 : 0.8) + '"/>';
    });
    let axes = '';
    for (let i = 0; i < n; i++) {
      const p = pt(i, 1);
      axes += '<line x1="' + cx + '" y1="' + cy + '" x2="' + p[0].toFixed(1) + '" y2="' + p[1].toFixed(1) + '" stroke="#e3ebe7" stroke-width="0.9"/>';
    }

    const dataPts = [];
    const dots = [];
    for (let i = 0; i < n; i++) {
      const v = values[i] == null || isNaN(values[i]) ? 0 : Math.max(0, Math.min(1, Number(values[i])));
      const p = pt(i, v);
      dataPts.push(p[0].toFixed(1) + ',' + p[1].toFixed(1));
      dots.push('<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="3.6" fill="#0f7a74" stroke="#fff" stroke-width="1.6"><title>' + esc(labels[i]) + ' ' + (values[i] == null ? '—' : fmt(values[i] * 100, 1) + '%') + '</title></circle>');
    }

    let ticks = '';
    const tickVals = [0, 0.5, 1];
    tickVals.forEach(function (tv) {
      const p = pt(0, tv);
      ticks += '<text x="' + (cx + 3) + '" y="' + (p[1] - 3) + '" font-size="8.5" fill="#a3b1ad" text-anchor="start">' + Math.round(tv * 100) + '</text>';
    });

    let labelEls = '';
    for (let i = 0; i < n; i++) {
      const p = pt(i, 1.23);
      const cos = Math.cos(angle(i));
      const anchor = Math.abs(cos) < 0.25 ? 'middle' : (cos > 0 ? 'start' : 'end');
      const dy = Math.sin(angle(i)) > 0.5 ? 8 : (Math.sin(angle(i)) < -0.5 ? -2 : 3);
      labelEls += '<text x="' + p[0].toFixed(1) + '" y="' + (p[1] + dy).toFixed(1) + '" font-size="10.5" fill="#5b6d6a" text-anchor="' + anchor + '">' + esc(labels[i]) + '</text>';
    }

    el.innerHTML =
      '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="五要素指标雷达图">' +
        grid + axes + ticks +
        '<polygon points="' + dataPts.join(' ') + '" fill="rgba(15,122,116,0.16)" stroke="#0f7a74" stroke-width="2" stroke-linejoin="round"/>' +
        dots.join('') + labelEls +
      '</svg>';
  }

  /**
   * 柱状图
   * opts: { values:[number], labels:[string], unit, threshold (number|null), thresholdLabel }
   */
  function bars(el, opts) {
    if (!el) return;
    opts = opts || {};
    const values = (opts.values || []).map(function (v) { return (v == null || isNaN(v)) ? 0 : Number(v); });
    const labels = opts.labels || [];
    if (!values.length) { el.innerHTML = emptyHtml(opts.emptyText || '暂无延迟数据'); return; }

    const W = 560, H = opts.height || 210;
    const pad = { l: 40, r: 12, t: 16, b: 28 };
    const plotW = W - pad.l - pad.r;
    const plotH = H - pad.t - pad.b;
    const maxVal = Math.max.apply(null, values.concat([opts.threshold || 0, 1]));
    const scaleMax = Math.max(maxVal * 1.15, 1);
    const stepX = plotW / values.length;
    const barW = Math.min(30, Math.max(3, stepX * 0.62));
    const id = 'barg' + (++gid);

    const y = function (v) { return pad.t + plotH - (v / scaleMax) * plotH; };

    let grid = '';
    [0, 0.5, 1].forEach(function (r) {
      const yy = pad.t + plotH * (1 - r);
      const axisVal = scaleMax * r;
      grid += '<line x1="' + pad.l + '" y1="' + yy + '" x2="' + (W - pad.r) + '" y2="' + yy + '" stroke="#e6eeea" stroke-width="0.9"/>';
      grid += '<text x="' + (pad.l - 7) + '" y="' + (yy + 3) + '" font-size="9" fill="#9aa9a5" text-anchor="end">' + (scaleMax < 10 ? axisVal.toFixed(1) : Math.round(axisVal)) + '</text>';
    });

    let barsHtml = '';
    const labelEvery = Math.max(1, Math.ceil(values.length / 10));
    for (let i = 0; i < values.length; i++) {
      const x = pad.l + stepX * i + (stepX - barW) / 2;
      const yy = y(values[i]);
      const h = Math.max(1, pad.t + plotH - yy);
      const isPeak = opts.highlightIndex === i;
      const dec = opts.decimals == null ? 0 : opts.decimals;
      barsHtml += '<rect x="' + x.toFixed(1) + '" y="' + yy.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + h.toFixed(1) + '" rx="2" fill="' + (isPeak ? '#d97757' : 'url(#' + id + ')') + '"><title>#' + (i + 1) + ' ' + esc(labels[i] || '') + ' · ' + fmt(values[i], dec) + ' ' + esc(opts.unit || 'ms') + '</title></rect>';
      if (i % labelEvery === 0 || i === values.length - 1) {
        barsHtml += '<text x="' + (x + barW / 2).toFixed(1) + '" y="' + (H - 9) + '" font-size="9" fill="#9aa9a5" text-anchor="middle">' + esc(labels[i] != null ? labels[i] : String(i + 1)) + '</text>';
      }
    }

    let threshold = '';
    if (opts.threshold != null && !isNaN(opts.threshold)) {
      const ty = y(opts.threshold);
      threshold = '<line x1="' + pad.l + '" y1="' + ty.toFixed(1) + '" x2="' + (W - pad.r) + '" y2="' + ty.toFixed(1) + '" stroke="#d97757" stroke-width="1.1" stroke-dasharray="5 4"/>' +
        '<text x="' + (W - pad.r) + '" y="' + (ty - 5).toFixed(1) + '" font-size="9" fill="#c1684b" text-anchor="end">' + esc(opts.thresholdLabel || 'P95') + '</text>';
    }

    el.innerHTML =
      '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + esc(opts.title || '柱状图') + '">' +
        '<defs><linearGradient id="' + id + '" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#37a89f"/><stop offset="100%" stop-color="#0f7a74"/></linearGradient></defs>' +
        grid + barsHtml + threshold +
      '</svg>';
  }

  function tone(v) {
    if (v == null || isNaN(v)) return 'na';
    if (v >= 0.8) return 'hi';
    if (v >= 0.6) return 'mid';
    return 'lo';
  }

  RAG.charts = { radar: radar, bars: bars, tone: tone, empty: emptyHtml };
})(window);
