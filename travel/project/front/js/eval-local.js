/* =========================================================
   评估报告（离线 RAGAS 结果）
   数据源：/api/v1/eval-local/runs（读 EvaluationAndOptimization/results/*.csv）
   ========================================================= */
(function () {
  'use strict';

  const RAG = window.RAG;
  const api = RAG.api;
  const esc = RAG.util.escapeHtml;

  const METRICS = [
    { key: 'Faithfulness', name: '忠实度' },
    { key: 'Answer Relevancy', name: '答案相关性' },
    { key: 'Context Precision', name: '上下文精确率' },
    { key: 'Context Recall', name: '上下文召回率' },
    { key: 'Answer Correctness', name: '答案正确性' }
  ];

  const el = function (id) { return document.getElementById(id); };
  const state = { runs: [], current: null };

  function fmt(v) {
    return (v === null || v === undefined || Number.isNaN(Number(v))) ? '—' : Number(v).toFixed(3);
  }

  /** 0~1 分映射颜色：≥0.8 绿、≥0.6 黄绿、≥0.4 橙、其余红 */
  function tone(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '#c7ccd6';
    const n = Number(v);
    if (n >= 0.8) return '#1f9d61';
    if (n >= 0.6) return '#8aa832';
    if (n >= 0.4) return '#d99a20';
    return '#cf4b3f';
  }

  function setStatus(text, kind) {
    const chip = el('el-status');
    if (!chip) return;
    chip.className = 'chip' + (kind ? ' ' + kind : '');
    chip.innerHTML = '<span class="dot"></span><span>' + esc(text) + '</span>';
  }

  function renderRuns(runs) {
    const box = el('el-run');
    if (!runs.length) {
      box.innerHTML = '<option value="">暂无结果文件</option>';
      return;
    }
    box.innerHTML = runs.map(function (r) {
      const avg = r.metrics ? r.metrics['Faithfulness'] : null;
      return '<option value="' + esc(r.name) + '">' +
        esc(r.name) + ' · ' + (r.samples || 0) + ' 条 · 忠实度 ' + fmt(avg) + '</option>';
    }).join('');
  }

  function metricCards(summary) {
    return '<div class="el-metrics">' + METRICS.map(function (m) {
      const v = summary.metrics ? summary.metrics[m.key] : null;
      return '<div class="el-metric">' +
        '<div class="name">' + esc(m.name) + '</div>' +
        '<div class="value" style="color:' + tone(v) + '">' + fmt(v) + '</div>' +
        '<div class="key">' + esc(m.key) + '</div></div>';
    }).join('') + '</div>';
  }

  function bars(summary) {
    return '<div class="el-bars">' + METRICS.map(function (m) {
      const v = summary.metrics ? summary.metrics[m.key] : null;
      const width = (v === null || v === undefined) ? 0 : Math.max(2, Math.round(Number(v) * 100));
      return '<div class="el-bar">' +
        '<span>' + esc(m.name) + '</span>' +
        '<span class="track"><span class="fill" style="width:' + width + '%;background:' + tone(v) + '"></span></span>' +
        '<span class="val" style="color:' + tone(v) + '">' + fmt(v) + '</span></div>';
    }).join('') + '</div>';
  }

  function categoryTable(summary) {
    const by = summary.by_category || {};
    const names = Object.keys(by);
    if (!names.length) return '';
    const head = METRICS.map(function (m) { return '<th>' + esc(m.name) + '</th>'; }).join('');
    const rows = names.map(function (name) {
      const item = by[name] || {};
      const cells = METRICS.map(function (m) {
        const v = (item.metrics || {})[m.key];
        return '<td class="num" style="color:' + tone(v) + '">' + fmt(v) + '</td>';
      }).join('');
      return '<tr><td>' + esc(name) + '</td><td class="num">' + (item.samples || 0) + '</td>' + cells + '</tr>';
    }).join('');
    return '<h2 style="font-size:15px;margin:22px 0 10px">分类表现</h2>' +
      '<div style="overflow:auto"><table class="el-table"><thead><tr><th>分类</th><th>样本</th>' +
      head + '</tr></thead><tbody>' + rows + '</tbody></table></div>';
  }

  function detailRow(item) {
    const cells = METRICS.map(function (m) {
      const v = item.metrics ? item.metrics[m.key] : null;
      return '<td class="num" style="color:' + tone(v) + '">' + fmt(v) + '</td>';
    }).join('');
    const contexts = (item.contexts || []).map(function (c, i) {
      return '<div style="margin-bottom:8px"><div class="el-meta">#' + (i + 1) + '</div><pre class="el-pre">' +
        esc(c) + '</pre></div>';
    }).join('') || '<p class="el-empty" style="padding:12px">本次没有召回上下文</p>';

    return '<tr>' +
        '<td class="num">' + item.index + '</td>' +
        '<td><div class="el-q">' + esc(item.question) + '</div>' +
          '<div class="el-meta">' + esc(item.category || '未分类') + ' · ' + esc(item.source_doc || '-') + '</div></td>' +
        cells +
        '<td class="num">' + (item.latency_ms / 1000).toFixed(1) + 's</td></tr>' +
      '<tr class="el-detail"><td colspan="8"><details>' +
        '<summary>查看答案 / 标准答案 / 上下文（' + (item.contexts || []).length + ' 条）</summary>' +
        '<div class="body">' +
          '<h4>模型答案</h4><pre class="el-pre">' + esc(item.answer || '（空）') + '</pre>' +
          '<h4>标准答案</h4><pre class="el-pre gt">' + esc(item.ground_truth || '') + '</pre>' +
          '<h4>召回上下文</h4>' + contexts +
        '</div></details></td></tr>';
  }

  function renderDetail(payload) {
    const summary = payload.summary || {};
    const items = payload.items || [];
    const head = METRICS.map(function (m) { return '<th>' + esc(m.name) + '</th>'; }).join('');
    const rows = items.map(detailRow).join('');
    const warn = summary.warnings || {};

    el('el-main').innerHTML =
      metricCards(summary) +
      '<section class="card" style="margin-bottom:22px">' +
        '<h2 style="font-size:15px;margin:0 0 14px">' + esc(payload.name) + '</h2>' +
        '<div class="el-meta" style="margin-bottom:12px">' +
          (summary.samples || items.length) + ' 条样本 · 耗时 ' + (summary.elapsed_s || 0) + 's' +
          (summary.generated_at ? ' · 生成于 ' + esc(summary.generated_at) : '') +
          (warn.fallback ? ' · 兜底 ' + warn.fallback + ' 条' : '') +
          (warn.nan_metrics ? ' · 指标缺失 ' + warn.nan_metrics + ' 条' : '') +
        '</div>' + bars(summary) + categoryTable(summary) +
      '</section>' +
      '<section class="card">' +
        '<h2 style="font-size:15px;margin:0 0 12px">逐题明细</h2>' +
        '<div style="overflow:auto"><table class="el-table"><thead><tr>' +
          '<th>#</th><th>问题</th>' + head + '<th>耗时</th>' +
        '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '</section>';
  }

  async function loadRuns() {
    try {
      const data = await api.get('/eval-local/runs', { limit: 30 });
      state.runs = (data && data.items) || [];
      renderRuns(state.runs);
      setStatus('已连接', 'green');
      if (state.runs.length) {
        const first = state.runs[0].name;
        el('el-run').value = first;
        await loadRun(first);
      } else {
        el('el-main').innerHTML = '<div class="el-empty">results 目录还没有 result_*.csv，先运行 eval.py</div>';
      }
    } catch (err) {
      setStatus('读取失败', 'coral');
      el('el-main').innerHTML = '<div class="el-empty">读取失败：' + esc(err.message || '未知错误') + '</div>';
    }
  }

  async function loadRun(name) {
    if (!name) return;
    try {
      el('el-main').innerHTML = '<div class="el-empty">加载中…</div>';
      const data = await api.get('/eval-local/runs/' + encodeURIComponent(name), { limit: 200 });
      state.current = data;
      renderDetail(data);
    } catch (err) {
      el('el-main').innerHTML = '<div class="el-empty">加载失败：' + esc(err.message || '未知错误') + '</div>';
    }
  }

  function bind() {
    el('el-load').addEventListener('click', function () { loadRun(el('el-run').value); });
    el('el-run').addEventListener('change', function () { loadRun(el('el-run').value); });
    el('el-refresh').addEventListener('click', loadRuns);
  }

  function boot() {
    bind();
    loadRuns();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
