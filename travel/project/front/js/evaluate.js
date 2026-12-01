/* =========================================================
   评估看板：测试集 / 运行进度 / 五要素 / TTFT·P95 / 逐题结果
   ========================================================= */
(function () {
  'use strict';
  const RAG = window.RAG;
  const api = RAG.api;
  const u = RAG.util;
  const esc = u.escapeHtml;

  const METRICS = [
    { key: 'context_recall', name: '上下文召回率', short: '召回率', en: 'Context Recall' },
    { key: 'context_precision', name: '上下文精确率', short: '精确率', en: 'Context Precision' },
    { key: 'faithfulness', name: '忠实度', short: '忠实度', en: 'Faithfulness' },
    { key: 'answer_relevancy', name: '答案相关性', short: '相关性', en: 'Answer Relevancy' },
    { key: 'answer_correctness', name: '答案正确性', short: '正确性', en: 'Answer Correctness' }
  ];
  const RUN_STATUS = {
    pending: ['teal', '排队中'],
    running: ['coral', '运行中'],
    canceling: ['amber', '取消中'],
    success: ['green', '已完成'],
    failed: ['red', '失败'],
    canceled: ['amber', '已取消']
  };
  const PRESSURE_QUESTIONS = [
    '云南大理古城有哪些必去景点？',
    '从昆明到大理有哪些交通方式？',
    '丽江古城和束河古镇有什么区别？',
    '去玉龙雪山会有高原反应吗？',
    '西双版纳必去景点有哪些？'
  ];

  const el = function (id) { return document.getElementById(id); };

  const state = {
    mode: 'demo',
    datasets: [],
    groups: [],
    results: [],
    runId: null,
    runStatus: null,
    running: false,
    totalCases: 0,
    startedAt: 0,
    pollTimer: null,
    elapsedTimer: null,
    demoRun: null,
    pressure: null,
    pressureRunning: false,
    pressureSim: null,
    latencySource: 'eval',
    lastFinished: 0,
    defaultDatasetId: null,
    taskDetail: null,
    traceData: null,
    costData: null,
    pressureData: null
  };

  /* ---------------- 状态与渲染 ---------------- */

  function setRunBadge(status) {
    const s = RUN_STATUS[status] || ['teal', status || '—'];
    const node = el('run-status');
    node.className = 'badge ' + s[0];
    node.textContent = s[1];
    state.runStatus = status;
  }

  function renderMetrics(aggs) {
    METRICS.forEach(function (m) {
      const card = document.querySelector('[data-metric="' + m.key + '"]');
      if (!card) return;
      const v = aggs ? aggs[m.key] : null;
      card.classList.toggle('na', v == null);
      card.querySelector('[data-val]').textContent = v == null ? '—' : (v * 100).toFixed(1);
      card.querySelector('[data-bar]').style.width = (v == null ? 0 : Math.max(0, Math.min(100, v * 100))) + '%';
    });
  }

  function renderRadar(aggs) {
    const values = METRICS.map(function (m) { return aggs ? aggs[m.key] : null; });
    RAG.charts.radar(el('radar'), {
      values: values,
      labels: METRICS.map(function (m) { return m.short; })
    });
  }

  function renderLegend(aggs) {
    el('radar-legend').innerHTML = METRICS.map(function (m) {
      const v = aggs ? aggs[m.key] : null;
      return '<div class="lg-item">' +
        '<div class="lg-row"><span>' + esc(m.name) + '</span><b>' + (v == null ? '—' : (v * 100).toFixed(1) + '%') + '</b></div>' +
        '<div class="lg-bar"><i style="width:' + (v == null ? 0 : Math.max(0, Math.min(100, v * 100))) + '%"></i></div>' +
      '</div>';
    }).join('');
  }

  function computeAggregates(results) {
    const agg = {};
    METRICS.forEach(function (m) {
      const vals = results
        .filter(function (r) { return r.status !== 'failed' && r.metrics && r.metrics[m.key] != null; })
        .map(function (r) { return r.metrics[m.key]; });
      agg[m.key] = vals.length ? Math.round(u.mean(vals) * 10000) / 10000 : null;
    });
    const ok = results.filter(function (r) { return r.status === 'success'; });
    agg.case_count = results.length;
    agg.success_case_count = ok.length;
    agg.failed_case_count = results.length - ok.length;
    const lat = ok.map(function (r) { return r.latency_ms; }).filter(function (v) { return v != null; });
    agg.avg_latency_ms = lat.length ? Math.round(u.mean(lat)) : 0;
    return agg;
  }

  /* ---------------- 延迟统计 ---------------- */

  function currentLatencyData() {
    if (state.latencySource === 'pressure' && state.pressure) {
      return {
        lat: state.pressure.totals.slice(),
        ttfts: state.pressure.ttfts.slice(),
        success: state.pressure.ok,
        total: state.pressure.total,
        source: 'pressure'
      };
    }
    const ok = state.results.filter(function (r) { return r.status === 'success'; });
    return {
      lat: ok.map(function (r) { return r.latency_ms; }).filter(function (v) { return v != null; }),
      ttfts: ok.map(function (r) { return r.ttft_ms; }).filter(function (v) { return v != null; }),
      success: ok.length,
      total: state.results.length,
      source: 'eval'
    };
  }

  function renderLatencyStats() {
    const d = currentLatencyData();
    const ttftAvg = u.mean(d.ttfts);
    const ttftP95 = u.percentile(d.ttfts, 95);
    const p95 = u.percentile(d.lat, 95);
    el('st-ttft-avg').textContent = ttftAvg == null ? '—' : Math.round(ttftAvg);
    el('st-ttft-p95').textContent = ttftP95 == null ? '—' : Math.round(ttftP95);
    el('st-p95').textContent = p95 == null ? '—' : Math.round(p95);
    el('st-success').textContent = d.total ? Math.round((d.success / d.total) * 100) + '%' : '—';
    el('st-success-sub').textContent = d.total ? d.success + ' / ' + d.total + ' 成功' : '成功题数 / 总题数';
    renderLatencyChart(d);
  }

  function renderLatencyChart(data) {
    const d = data || currentLatencyData();
    if (!d.lat.length) {
      RAG.charts.bars(el('latency-chart'), { values: [], emptyText: '运行评估或压测后展示延迟分布' });
      return;
    }
    const p95 = u.percentile(d.lat, 95);
    RAG.charts.bars(el('latency-chart'), {
      values: d.lat.map(function (v) { return v / 1000; }),
      labels: d.lat.map(function (_, i) { return d.source === 'pressure' ? '请求' + (i + 1) : '#' + (i + 1); }),
      unit: 's',
      decimals: 2,
      threshold: p95 != null ? p95 / 1000 : null,
      thresholdLabel: 'P95'
    });
  }

  /* ---------------- 进度与日志 ---------------- */

  function updateProgressUI(finished, total, percent, failed) {
    const pctVal = percent != null ? percent : (total ? Math.round((finished / total) * 100) : 0);
    el('run-bar').style.width = Math.max(0, Math.min(100, pctVal)) + '%';
    el('run-pct').textContent = pctVal + '%';
    el('run-info').textContent = '已完成 ' + (finished || 0) + ' / ' + (total || 0) + ' 题 · 失败 ' + (failed || 0) + ' 题';
  }

  function appendLog(text) {
    const box = el('run-log');
    const empty = box.querySelector('.log-empty');
    if (empty) empty.remove();
    const div = document.createElement('div');
    div.className = 'log-row';
    div.innerHTML = '<span class="log-q" style="flex:1">' + esc(text) + '</span>';
    box.appendChild(div);
    while (box.children.length > 80) box.firstElementChild.remove();
    box.scrollTop = box.scrollHeight;
  }

  function appendCaseLog(r) {
    const box = el('run-log');
    const empty = box.querySelector('.log-empty');
    if (empty) empty.remove();
    const ok = r.status === 'success';
    const div = document.createElement('div');
    div.className = 'log-row';
    div.innerHTML =
      '<span class="log-idx">#' + String(r.case_index || 0).padStart(2, '0') + '</span>' +
      '<span class="log-q">' + esc(r.question || '') + '</span>' +
      '<span class="log-ms">' + (r.latency_ms != null ? u.fmtMs(r.latency_ms) : '—') + '</span>' +
      '<span class="log-status ' + (ok ? 'ok' : 'bad') + '">' + (ok ? '成功' : '失败') + '</span>';
    box.appendChild(div);
    while (box.children.length > 80) box.firstElementChild.remove();
    box.scrollTop = box.scrollHeight;
  }

  function startElapsedTimer() {
    stopElapsedTimer();
    state.elapsedTimer = setInterval(function () {
      if (!state.startedAt) return;
      el('run-elapsed').textContent = u.fmtDuration(Date.now() - state.startedAt);
    }, 500);
  }

  function stopElapsedTimer() {
    if (state.elapsedTimer) { clearInterval(state.elapsedTimer); state.elapsedTimer = null; }
  }

  /* ---------------- 逐题表格 ---------------- */

  function renderCases(results) {
    const body = el('cases-body');
    el('case-count').textContent = results.length ? '· ' + results.length + ' 题' : '';
    if (!results.length) {
      body.innerHTML = '<tr><td colspan="9" class="faint" style="padding:30px;text-align:center">尚未运行评估</td></tr>';
      return;
    }
    el('case-note').textContent = '点击任意行查看完整答案与检索上下文';
    body.innerHTML = results.map(function (r, i) {
      const idx = r.case_index || (i + 1);
      const m = r.metrics || {};
      const cells = METRICS.map(function (mm) {
        const v = m[mm.key];
        const tone = RAG.charts.tone(v);
        return '<td><span class="metric-mini"><span class="' + tone + '" title="' + esc(mm.name) + '">' +
          (v == null ? '—' : Math.round(v * 100)) + '</span></span></td>';
      }).join('');
      const status = r.status === 'failed'
        ? '<span class="badge red" title="' + esc(r.error_message || '') + '">失败</span>'
        : '<span class="badge green">成功</span>';
      return '<tr class="clickable" data-case="' + esc(idx) + '">' +
        '<td class="num faint">' + esc(idx) + '</td>' +
        '<td><div class="question-cell" title="' + esc(r.question || '') + '">' + esc(r.question || '') + '</div></td>' +
        cells +
        '<td class="num">' + (r.latency_ms != null ? u.fmtMs(r.latency_ms) : '—') + '</td>' +
        '<td>' + status + '</td>' +
      '</tr>';
    }).join('');
  }

  function renderAll(results, aggregates) {
    state.results = results || [];
    const aggs = aggregates || computeAggregates(state.results);
    renderMetrics(aggs);
    renderRadar(aggs);
    renderLegend(aggs);
    renderLatencyStats();
    renderCases(state.results);
  }

  /* ---------------- 链路追踪 / 成本 / 节点耗时 ---------------- */

  function fmtTokens(n) {
    if (n == null) return '—';
    if (n >= 1000000) return (n / 1000000).toFixed(2) + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1) + 'k';
    return String(n);
  }

  function fmtMoney(v) {
    if (v == null) return '—';
    if (v === 0) return '0';
    if (v < 0.01) return v.toFixed(6);
    return v.toFixed(4);
  }

  function nodeBadge(status) {
    const map = { success: ['success', '成功'], failed: ['failed', '失败'], skipped: ['skipped', '跳过'], pending: ['', '运行中'] };
    const b = map[status] || ['', status || '—'];
    return '<span class="node-badge ' + b[0] + '">' + esc(b[1]) + '</span>';
  }

  function tipJson(obj) {
    if (!obj || !Object.keys(obj).length) return '（无）';
    return esc(JSON.stringify(obj, null, 1)).replace(/\n/g, '<br>');
  }

  function renderNodeTimeline(changes) {
    const box = el('node-timeline');
    if (!changes || !changes.length) {
      box.innerHTML = '<p class="faint" style="font-size:12px;margin:0">暂无节点追踪数据。</p>';
      return;
    }
    const maxMs = Math.max.apply(null, changes.map(function (n) { return n.duration_ms || 0; })) || 1;
    box.innerHTML = changes.map(function (n) {
      const pct = Math.max(2, Math.round((n.duration_ms || 0) / maxMs * 100));
      return '<div class="node-row">' +
        '<span class="node-name" title="' + esc(n.node) + '">' + esc(n.node.replace(/_node$/, '')) + '</span>' +
        '<span class="node-bar"><i style="width:' + pct + '%"></i></span>' +
        '<span class="node-ms">' + (n.duration_ms != null ? u.fmtMs(n.duration_ms) : '—') + '</span>' +
        nodeBadge(n.status) +
        '<div class="node-tip"><div><span class="tip-key">节点：</span>' + esc(n.node) + '</div>' +
        '<div><span class="tip-key">阶段：</span>' + esc(n.stage || '—') + ' · <span class="tip-key">耗时：</span>' + (n.duration_ms || 0) + ' ms</div>' +
        (n.usage && n.usage.total_tokens ? '<div><span class="tip-key">Token：</span>' + n.usage.total_tokens + ' · <span class="tip-key">成本：</span>' + fmtMoney(n.cost) + '</div>' : '') +
        '<div><span class="tip-key">Before：</span>' + tipJson(n.before) + '</div>' +
        '<div><span class="tip-key">After：</span>' + tipJson(n.after) + '</div>' +
        (n.message ? '<div><span class="tip-key">说明：</span>' + esc(n.message) + '</div>' : '') +
        '</div></div>';
    }).join('');
  }

  function renderObservability() {
    const task = state.taskDetail;
    const trace = state.traceData;
    const nodes = (task && task.node_changes) || (trace && trace.nodes) || [];
    const active = trace && trace.nodes && trace.nodes.length ? trace : task;
    const usage = (active && active.usage) || {};
    const cost = (active && active.cost) != null ? active.cost : (task && task.cost);
    el('obs-tokens').textContent = usage.total_tokens != null ? fmtTokens(usage.total_tokens) : '—';
    el('obs-token-breakdown').textContent = '输入 ' + fmtTokens(usage.prompt_tokens) + ' / 输出 ' + fmtTokens(usage.completion_tokens);
    el('obs-cost').textContent = fmtMoney(cost);
    el('cost-currency').textContent = (state.costData && state.costData.currency) || (active && active.currency) || 'CNY';
    el('cost-calls').textContent = (state.costData && state.costData.runs) ? ('累计 ' + state.costData.runs + ' 次运行') : '— 次调用';
    el('obs-cost-note').textContent = state.costData
      ? '全部运行累计 ' + fmtTokens((state.costData.usage || {}).total_tokens) + ' token'
      : '按 token 用量 × 单价估算';
    el('trace-count').textContent = nodes.length ? nodes.length + ' 个' : '—';
    el('obs-trace-nodes').textContent = nodes.length || '—';
    const backend = trace && trace.backend ? (trace.backend === 'langfuse' ? 'Langfuse' : '本地追踪') : '—';
    el('trace-backend').textContent = '后端：' + backend;
    el('trace-backend-note').textContent = backend;
    el('trace-backend').className = 'chip' + (backend === 'Langfuse' ? '' : '');
    const engine = (task && task.metric_engine) || (state.runDetail && state.runDetail.metric_engine) || '—';
    el('obs-trace-engine').textContent = '指标引擎：' + (engine === 'ragas' ? 'RAGAS' : engine === 'heuristic' ? '启发式降级' : engine);
    el('obs-engine-badge').textContent = engine === 'ragas' ? 'RAGAS' : engine === 'heuristic' ? '降级' : '—';
    el('obs-llm-judges').textContent = nodes.length + ' 个追踪节点';
    renderNodeTimeline(nodes);
  }

  async function loadObservability(runId) {
    if (state.mode !== 'live' || !runId) {
      // demo 模式：用逐题数据合成一个简化追踪视图
      const changes = state.results.map(function (r, i) {
        return { node: 'case#' + (r.case_index || i + 1), stage: 'rag', status: r.status,
          duration_ms: r.latency_ms || 0, before: {}, after: { answer: r.generated_answer || r.generated_answer_preview || '' } };
      });
      state.taskDetail = { node_changes: changes, usage: {}, cost: null };
      state.traceData = { backend: 'demo', nodes: changes, usage: {}, cost: null };
      renderObservability();
      return;
    }
    try {
      const task = await api.get('/eval/tasks/' + encodeURIComponent(runId));
      state.taskDetail = task;
      renderObservability();
    } catch (e) { /* ignore */ }
    try {
      const trace = await api.get('/eval/tasks/' + encodeURIComponent(runId) + '/trace');
      state.traceData = trace;
      renderObservability();
    } catch (e) { /* ignore */ }
    try {
      const cost = await api.get('/eval/cost');
      state.costData = cost;
      renderObservability();
    } catch (e) { /* ignore */ }
  }

  /* ---------------- 启动评估 ---------------- */

  function readConfig() {
    const topk = parseInt(el('cfg-topk').value, 10);
    const topn = parseInt(el('cfg-topn').value, 10);
    const rrf = parseInt(el('cfg-rrf').value, 10);
    if (!(topk >= 1 && topk <= 100)) { RAG.ui.toast('top_k 需在 1~100 之间', 'warn'); return null; }
    if (!(topn >= 1 && topn <= 20) || topn > topk) { RAG.ui.toast('top_n 需在 1~20 之间且不大于 top_k', 'warn'); return null; }
    if (!(rrf >= 1 && rrf <= 1000)) { RAG.ui.toast('rrf_k 需在 1~1000 之间', 'warn'); return null; }
    return {
      top_k: topk,
      top_n: topn,
      rrf_k: rrf,
      enable_hyde: el('cfg-hyde').checked,
      enable_mcp: el('cfg-mcp').checked,
      llm_model: 'qwen-flash',
      embedding_model: 'bge-m3'
    };
  }

  function groupVal() {
    return el('eval-group').value || '';
  }

  function selectedDataset() {
    const id = el('dataset-select').value;
    if (!id) return null;
    if (id === '__default__') {
      if (state.mode === 'demo') return RAG.demo.datasets[0];
      return { id: '__default__', name: '内置默认测试集 · 云南 20 题', case_count: RAG.demo.defaultCases.length, cases: RAG.demo.defaultCases };
    }
    return state.datasets.filter(function (d) { return d.id === id; })[0] || null;
  }

  async function ensureDefaultDataset() {
    if (state.defaultDatasetId) return state.defaultDatasetId;
    const csv = u.toCSV(
      ['question', 'reference_answer'],
      RAG.demo.defaultCases.map(function (c) { return [c.question, c.reference_answer]; })
    );
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const fd = new FormData();
    fd.append('file', blob, 'default_travel_eval.csv');
    fd.append('name', '内置默认测试集 · 云南 20 题');
    fd.append('description', '页面内置默认测试集，由前端自动创建');
    el('run-sub').textContent = '正在创建内置默认测试集…';
    const ds = await api.upload('/eval/datasets', fd, { timeout: 60000 });
    state.defaultDatasetId = ds.id;
    await loadDatasets(ds.id);
    return ds.id;
  }

  function resetRunUI(total, datasetName) {
    state.results = [];
    state.latencySource = 'eval';
    state.pressure = null;
    state.lastFinished = 0;
    state.totalCases = total;
    el('progress-card').classList.remove('hidden');
    el('run-name').textContent = '评估 · ' + datasetName;
    el('run-sub').textContent = '测试集：' + datasetName + ' · 共 ' + total + ' 题';
    el('run-elapsed').textContent = '0.0 秒';
    el('run-log').innerHTML = '<div class="log-empty">等待首个题目完成…</div>';
    updateProgressUI(0, total, 0, 0);
    setRunBadge('running');
    renderMetrics(null);
    renderRadar(null);
    renderLegend(null);
    renderLatencyStats();
    renderCases([]);
    state.taskDetail = null;
    state.traceData = null;
    state.costData = null;
    state.runDetail = null;
    renderObservability();
    el('case-count').textContent = '';
    el('case-note').textContent = '评估进行中，完成后可查看每题详情';
    el('export-btn').disabled = true;
    el('run-btn').disabled = true;
    el('cancel-btn').hidden = false;
    el('pressure-note').textContent = '尚未运行压测。端到端 P95 来自逐题耗时；点击「运行压测」可用 5 路并发流式请求实测 TTFT 与 P95。';
    state.startedAt = Date.now();
    startElapsedTimer();
  }

  function restoreControls() {
    el('run-btn').disabled = false;
    el('cancel-btn').hidden = true;
    el('export-btn').disabled = !state.results.length;
    stopElapsedTimer();
  }

  async function startRun() {
    if (state.running) return;
    const ds = selectedDataset();
    if (!ds) { RAG.ui.toast('请选择测试集', 'warn'); return; }
    const cfg = readConfig();
    if (!cfg) return;

    const total = ds.cases && ds.cases.length ? ds.cases.length : (ds.case_count || 0);
    resetRunUI(total, ds.name);
    state.running = true;

    if (state.mode === 'demo') {
      state.demoRun = RAG.demo.startEval(ds, {
        onStart: function (info) {
          state.totalCases = info.total;
          el('run-sub').textContent = '测试集：' + ds.name + ' · 共 ' + info.total + ' 题';
          appendLog('任务已启动 · 共 ' + info.total + ' 题');
        },
        onCase: function (r, finished, t) {
          state.results.push(r);
          state.totalCases = t;
          updateProgressUI(finished, t, Math.round((finished / t) * 100), state.results.filter(function (x) { return x.status === 'failed'; }).length);
          appendCaseLog(r);
          renderAll(state.results, computeAggregates(state.results));
        },
        onDone: function (data) {
          finalizeDemo(data, ds.name);
        }
      });
      return;
    }

    try {
      let datasetId = ds.id;
      if (datasetId === '__default__') datasetId = await ensureDefaultDataset();
      const body = { name: '评估 · ' + ds.name, dataset_id: datasetId, config: cfg };
      if (groupVal()) body.knowledge_group_id = groupVal();
      const run = await api.post('/eval/runs', body);
      state.runId = run.id;
      state.totalCases = (run.progress && run.progress.total_cases) || total;
      setRunBadge(run.status || 'pending');
      el('run-sub').textContent = '测试集：' + (run.dataset_name || ds.name) + ' · 共 ' + state.totalCases + ' 题';
      appendLog('评估任务已创建 · run ' + run.id.slice(0, 8));
      state.pollTimer = setTimeout(pollStatus, 1200);
    } catch (e) {
      state.running = false;
      setRunBadge('failed');
      appendLog('启动失败：' + (e.message || '未知错误'));
      RAG.ui.toast(e.message || '启动失败', 'error');
      restoreControls();
    }
  }

  function finalizeDemo(data, datasetName) {
    const results = data.results || [];
    const canceled = !!data.canceled;
    state.running = false;
    state.demoRun = null;
    const total = state.totalCases || results.length || 1;
    updateProgressUI(results.length, total, Math.round((results.length / total) * 100), results.filter(function (r) { return r.status === 'failed'; }).length);
    renderAll(results, computeAggregates(results));
    loadObservability(null);
    setRunBadge(canceled ? 'canceled' : 'success');
    el('run-elapsed').textContent = u.fmtDuration(data.durationMs || (Date.now() - state.startedAt));
    appendLog(canceled ? '运行已取消，保留已完成结果' : '运行完成 · 共 ' + results.length + ' 题');
    restoreControls();
    if (canceled) RAG.ui.toast('评估已取消，已保留完成部分', 'warn');
    else RAG.ui.toast('评估完成 · ' + results.length + ' 题', 'success');
  }

  async function pollStatus() {
    if (!state.running || !state.runId) return;
    try {
      const s = await api.get('/eval/runs/' + encodeURIComponent(state.runId) + '/status');
      const p = s.progress || {};
      const finished = p.finished_cases || 0;
      const total = p.total_cases || state.totalCases || 0;
      updateProgressUI(finished, total, p.percent, s.failed_case_count || 0);
      setRunBadge(s.status);
      if (finished > state.lastFinished) {
        appendLog('进度更新 · 已完成 ' + finished + '/' + total + ' 题 · 失败 ' + (s.failed_case_count || 0));
        state.lastFinished = finished;
      }
      if (s.status === 'canceling') el('run-sub').textContent = '已请求取消，等待当前题结束后停止…';
      if (s.status === 'success' || s.status === 'failed' || s.status === 'canceled') {
        state.running = false;
        stopElapsedTimer();
        await finalizeLive(s);
        return;
      }
      state.pollTimer = setTimeout(pollStatus, 1600);
    } catch (e) {
      appendLog('状态轮询失败：' + (e.message || '网络错误') + '，稍后重试');
      state.pollTimer = setTimeout(pollStatus, 4000);
    }
  }

  async function finalizeLive(statusData) {
    const s = statusData || {};
    try {
      const run = await api.get('/eval/runs/' + encodeURIComponent(state.runId));
      const cases = await api.get('/eval/runs/' + encodeURIComponent(state.runId) + '/cases', { page: 1, page_size: 100 });
      const results = cases.items || [];
      state.runDetail = run;
      renderAll(results, run.aggregates || null);
      await loadObservability(state.runId);
      const p = run.progress || s.progress || {};
      updateProgressUI(p.finished_cases || results.length, p.total_cases || state.totalCases, p.percent, run.failed_case_count || 0);
      setRunBadge(run.status || s.status);
      el('run-name').textContent = '评估 · ' + (run.name || '运行 ' + state.runId.slice(0, 8));
      el('run-sub').textContent = '测试集：' + (run.dataset_name || '—') + ' · 共 ' + (p.total_cases || state.totalCases) + ' 题' + (run.finished_at ? ' · ' + u.fmtDateTime(run.finished_at) : '');
      el('run-elapsed').textContent = u.fmtDuration(Date.now() - state.startedAt);
      appendLog('运行结束 · 状态 ' + (RUN_STATUS[run.status] ? RUN_STATUS[run.status][1] : run.status) + ' · 失败 ' + (run.failed_case_count || 0) + ' 题');
      restoreControls();
      if (run.status === 'success') RAG.ui.toast('评估完成 · ' + results.length + ' 题', 'success');
      else if (run.status === 'canceled') RAG.ui.toast('评估已取消，已保留完成部分', 'warn');
      else RAG.ui.toast('评估失败' + (run.error_message ? '：' + run.error_message : ''), 'error');
    } catch (e) {
      setRunBadge(s.status || 'failed');
      updateProgressUI((s.progress && s.progress.finished_cases) || 0, (s.progress && s.progress.total_cases) || state.totalCases, s.progress && s.progress.percent, s.failed_case_count || 0);
      appendLog('结果加载失败：' + (e.message || '未知错误'));
      restoreControls();
      RAG.ui.toast(e.message || '结果加载失败', 'error');
    }
  }

  async function cancelRun() {
    if (!state.running) return;
    el('cancel-btn').disabled = true;
    try {
      if (state.mode === 'demo') {
        if (state.demoRun) state.demoRun.cancel();
      } else if (state.runId) {
        await api.post('/eval/runs/' + encodeURIComponent(state.runId) + '/cancel', {});
        setRunBadge('canceling');
      }
    } catch (e) {
      RAG.ui.toast(e.message || '取消失败', 'error');
    } finally {
      el('cancel-btn').disabled = false;
    }
  }

  /* ---------------- 压测 ---------------- */

  async function runPressure() {
    if (state.pressureRunning) return;
    if (state.running) { RAG.ui.toast('请等待当前评估结束后再运行压测', 'warn'); return; }
    state.pressureRunning = true;
    el('pressure-btn').disabled = true;
    el('pressure-note').textContent = '压测进行中：5 路并发流式请求，测量首字延迟（TTFT）与端到端耗时…';

    try {
      if (state.mode === 'demo') {
        await new Promise(function (resolve) {
          state.pressureSim = RAG.demo.pressureTest(5, {
            onStart: function () { /* noop */ },
            onProgress: function (p) {
              el('pressure-note').textContent = '压测进行中 ' + p.done + ' / ' + p.total + ' 路请求…';
            },
            onDone: function (data) {
              state.pressureSim = null;
              finalizePressure(data.requests || []);
              resolve();
            }
          });
        });
      } else {
        await runPressureLive();
      }
    } catch (e) {
      el('pressure-note').textContent = '压测失败：' + (e.message || '未知错误');
      RAG.ui.toast(e.message || '压测失败', 'error');
    } finally {
      state.pressureRunning = false;
      el('pressure-btn').disabled = false;
    }
  }

  function finalizePressure(requests) {
    const sorted = requests.slice().sort(function (a, b) { return a.index - b.index; });
    const ok = sorted.filter(function (r) { return r.ok && r.total_ms != null; });
    state.pressure = {
      total: sorted.length,
      ok: ok.length,
      totals: ok.map(function (r) { return r.total_ms; }),
      ttfts: ok.map(function (r) { return r.ttft_ms; }).filter(function (v) { return v != null; })
    };
    state.latencySource = 'pressure';
    renderLatencyStats();
    const p95 = u.percentile(state.pressure.totals, 95);
    const ttftAvg = u.mean(state.pressure.ttfts);
    if (!ok.length) {
      el('pressure-note').textContent = '压测完成，但 5 路请求均失败，请检查后端或 Token。';
      RAG.ui.toast('压测请求全部失败', 'error');
      return;
    }
    el('pressure-note').textContent = '最近压测：' + sorted.length + ' 并发 · 成功 ' + ok.length + '/' + sorted.length +
      ' · TTFT 平均 ' + (ttftAvg == null ? '—' : Math.round(ttftAvg) + ' ms') +
      ' · 端到端 P95 ' + (p95 == null ? '—' : Math.round(p95) + ' ms');
    RAG.ui.toast('压测完成 · 成功 ' + ok.length + '/' + sorted.length, 'success');
  }

  async function runPressureLive() {
    // 优先走后端压测接口（服务端并发 + token/成本统计），失败时回退前端 SSE 压测
    try {
      const body = { concurrency: 5, rounds: 1, questions: PRESSURE_QUESTIONS };
      const group = groupVal();
      if (group) body.knowledge_group_id = group;
      el('pressure-note').textContent = '服务端压测中：5 并发流式问答，统计 TTFT / P95 / token / 成本…';
      const report = await api.post('/eval/pressure', body, { timeout: 90000 });
      state.pressureData = report;
      const requests = (report.results || []).map(function (r, i) {
        return { index: r.index || i + 1, ok: !!r.ok,
          ttft_ms: r.ttft_ms, total_ms: r.latency_ms, error: r.error };
      });
      finalizePressure(requests);
      el('pressure-note').textContent = '最近压测：' + report.concurrency + ' 并发 × ' + report.rounds +
        ' 轮 · 成功 ' + report.success_count + '/' + report.total_requests +
        ' · TTFT 平均 ' + (report.avg_ttft_ms == null ? '—' : Math.round(report.avg_ttft_ms) + ' ms') +
        ' · 端到端 P95 ' + (report.p95_latency_ms == null ? '—' : Math.round(report.p95_latency_ms) + ' ms') +
        ' · 成本 ' + fmtMoney(report.cost) + ' ' + (report.currency || 'CNY') +
        '（服务端统计，含 token）';
      return;
    } catch (e) {
      appendLog('后端压测不可用，回退浏览器 SSE 压测：' + (e.message || '未知错误'));
    }
    // 回退：前端 SSE 并发压测
    const ctrl = new AbortController();
    const timeout = setTimeout(function () { ctrl.abort(); }, 45000);
    const sessions = new Set();
    const results = [];
    let finished = 0;

    const tasks = PRESSURE_QUESTIONS.map(function (q, i) {
      return pressureOne(q, i + 1, ctrl.signal, sessions).then(function (r) {
        results.push(r);
        finished++;
        el('pressure-note').textContent = '压测进行中 ' + finished + ' / ' + PRESSURE_QUESTIONS.length +
          ' · 成功 ' + results.filter(function (x) { return x.ok; }).length;
        return r;
      });
    });

    await Promise.allSettled(tasks);
    clearTimeout(timeout);
    finalizePressure(results);

    sessions.forEach(function (sid) {
      api.del('/sessions/' + encodeURIComponent(sid)).catch(function () { /* ignore */ });
    });
  }

  async function pressureOne(question, index, signal, sessions) {
    const t0 = performance.now();
    let ttft = null;
    let total = null;
    try {
      await api.chatStream({ question: question }, function (evt, data) {
        if (evt === 'meta' && data.session_id) sessions.add(data.session_id);
        if (evt === 'delta' && ttft == null) ttft = performance.now() - t0;
        if (evt === 'done') total = performance.now() - t0;
      }, signal);
      if (total == null) total = performance.now() - t0;
      return { index: index, ok: true, ttft_ms: ttft != null ? Math.round(ttft) : null, total_ms: Math.round(total) };
    } catch (e) {
      return { index: index, ok: false, ttft_ms: null, total_ms: null, error: e.message };
    }
  }

  /* ---------------- 测试集 ---------------- */

  async function loadDatasets(preferId) {
    const sel = el('dataset-select');
    if (state.mode === 'live') {
      try {
        const data = await api.get('/eval/datasets', { page: 1, page_size: 100, sort: 'created_at:desc' });
        state.datasets = data.items || [];
        let html = '<option value="__default__">内置默认测试集 · 云南 20 题</option>';
        html += state.datasets.map(function (d) {
          const st = d.status === 'generating' ? '（生成中）' : d.status === 'failed' ? '（生成失败）' : '';
          return '<option value="' + esc(d.id) + '"' + (d.status !== 'ready' ? ' disabled' : '') + '>' +
            esc(d.name) + ' · ' + (d.case_count || 0) + ' 题' + st + '</option>';
        }).join('');
        sel.innerHTML = html;
        const prev = preferId || sel.value;
        if (prev && Array.prototype.some.call(sel.options, function (o) { return o.value === prev && !o.disabled; })) sel.value = prev;
        else if (Array.prototype.some.call(sel.options, function (o) { return o.value === '__default__'; })) sel.value = '__default__';
      } catch (e) {
        state.datasets = [];
        sel.innerHTML = '<option value="__default__">内置默认测试集 · 云南 20 题</option>';
        RAG.ui.toast('测试集列表加载失败，可使用内置默认测试集', 'warn');
      }
      return;
    }

    state.datasets = RAG.demo.datasets;
    const prev = preferId || sel.value;
    sel.innerHTML = state.datasets.map(function (d) {
      return '<option value="' + esc(d.id) + '">' + esc(d.name) + '</option>';
    }).join('') + '<option value="__default__">内置默认测试集 · 云南 20 题</option>';
    if (prev && Array.prototype.some.call(sel.options, function (o) { return o.value === prev; })) sel.value = prev;
    else if (state.datasets.length) sel.selectedIndex = 0;
  }

  function parseCases(text) {
    const rows = u.parseCSV(text);
    if (!rows.length) throw new Error('CSV 为空');
    const header = rows[0].map(function (h) { return String(h).trim().toLowerCase(); });
    const qi = header.indexOf('question');
    const ri = header.indexOf('reference_answer');
    if (qi < 0 || ri < 0) throw new Error('CSV 表头必须包含 question 与 reference_answer 两列');
    const cases = [];
    for (let i = 1; i < rows.length; i++) {
      const row = rows[i];
      const q = String(row[qi] || '').trim();
      const a = String(row[ri] || '').trim();
      if (!q && !a) continue;
      if (!q) throw new Error('第 ' + (i + 1) + ' 行 question 为空');
      if (q.length > 1000) throw new Error('第 ' + (i + 1) + ' 行 question 超过 1000 字符');
      if (!a) throw new Error('第 ' + (i + 1) + ' 行 reference_answer 为空');
      if (a.length > 5000) throw new Error('第 ' + (i + 1) + ' 行 reference_answer 超过 5000 字符');
      cases.push({ case_index: cases.length + 1, question: q, reference_answer: a });
      if (cases.length > 5000) throw new Error('CSV 超过 5000 行上限');
    }
    if (!cases.length) throw new Error('CSV 中没有有效题目');
    return cases;
  }

  async function onDatasetFile(e) {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    if (!/\.csv$/i.test(file.name)) { RAG.ui.toast('仅支持 .csv 文件', 'error'); return; }
    if (file.size > 10 * 1024 * 1024) { RAG.ui.toast('CSV 文件不能超过 10MB', 'error'); return; }

    let cases;
    try {
      const text = await file.text();
      cases = parseCases(text);
    } catch (err) {
      RAG.ui.toast(err.message || 'CSV 解析失败', 'error', 4500);
      return;
    }
    const name = file.name.replace(/\.csv$/i, '') || '上传测试集';

    if (state.mode === 'demo') {
      const ds = RAG.demo.addDataset(name, cases, 'upload');
      await loadDatasets(ds.id);
      RAG.ui.toast('已载入「' + name + '」· ' + cases.length + ' 题', 'success');
      return;
    }

    const fd = new FormData();
    fd.append('file', file);
    fd.append('name', name);
    if (groupVal()) fd.append('knowledge_group_id', groupVal());
    el('upload-dataset').disabled = true;
    try {
      const ds = await api.upload('/eval/datasets', fd, { timeout: 60000 });
      await loadDatasets(ds.id);
      RAG.ui.toast('测试集已上传 · ' + (ds.case_count || cases.length) + ' 题', 'success');
    } catch (err) {
      RAG.ui.toast(err.message || '测试集上传失败', 'error', 4500);
    } finally {
      el('upload-dataset').disabled = false;
    }
  }

  /* ---------------- 题目详情 ---------------- */

  function caseDetailHtml(r) {
    const m = r.metrics || {};
    const metricHtml = METRICS.map(function (mm) {
      const v = m[mm.key];
      return '<div class="cm">' + esc(mm.name) + '<b>' + (v == null ? '—' : (v * 100).toFixed(1) + '%') + '</b></div>';
    }).join('');
    const ctx = (r.retrieved_contexts || []).map(function (c) {
      return '<div class="ctx-item"><div class="ctx-title">' + esc(c.doc_name || '—') +
        (c.page_no ? ' · 第 ' + c.page_no + ' 页' : '') +
        (c.score != null ? ' · 分值 ' + Number(c.score).toFixed(4) : '') + '</div>' +
        '<div class="ctx-text">' + esc(c.text || '') + '</div></div>';
    }).join('') || '<p class="faint">无检索上下文</p>';

    return '<div class="cd-block"><h4>问题</h4><p>' + esc(r.question || '') + '</p></div>' +
      '<div class="cd-block"><h4>参考答案</h4><p>' + esc(r.reference_answer || '') + '</p></div>' +
      '<div class="cd-block"><h4>生成答案</h4><p>' + esc(r.generated_answer || r.generated_answer_preview || '（无内容）') + '</p></div>' +
      '<div class="cd-block"><h4>五要素指标</h4><div class="case-metrics">' + metricHtml + '</div></div>' +
      '<div class="cd-block"><h4>检索上下文</h4>' + ctx + '</div>' +
      '<div class="cd-block"><h4>运行信息</h4><p class="faint">状态：' + esc(r.status === 'success' ? '成功' : r.status === 'failed' ? '失败' : (r.status || '—')) +
        ' · 耗时：' + (r.latency_ms != null ? u.fmtMs(r.latency_ms) : '—') +
        (r.usage && r.usage.total_tokens ? ' · Token：' + r.usage.total_tokens + '（输入 ' + (r.usage.prompt_tokens || 0) + ' / 输出 ' + (r.usage.completion_tokens || 0) + '）' : '') +
        (r.error_message ? ' · 错误：' + esc(r.error_message) : '') + '</p></div>' +
      (r.node_timings && Object.keys(r.node_timings).length
        ? '<div class="cd-block"><h4>链路节点耗时</h4><p class="faint">' +
          Object.keys(r.node_timings).map(function (k) { return esc(k) + ' ' + u.fmtMs(r.node_timings[k]); }).join(' · ') + '</p></div>'
        : '');
  }

  async function openCase(idx) {
    const dlg = el('case-dialog');
    el('case-dialog-title').textContent = '第 ' + idx + ' 题';
    el('case-detail').innerHTML = '<p class="faint">加载中…</p>';
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');

    let r = state.results.filter(function (x) { return String(x.case_index) === String(idx); })[0];
    try {
      if (state.mode === 'live' && state.runId && (!r || !r.generated_answer)) {
        r = await api.get('/eval/runs/' + encodeURIComponent(state.runId) + '/cases/' + encodeURIComponent(idx));
      }
      el('case-detail').innerHTML = r ? caseDetailHtml(r) : '<p class="faint">未找到该题结果</p>';
    } catch (e) {
      el('case-detail').innerHTML = '<p class="faint">详情加载失败：' + esc(e.message || '未知错误') + '</p>';
    }
  }

  /* ---------------- 导出 ---------------- */

  async function exportResults() {
    if (!state.results.length) { RAG.ui.toast('暂无可导出的结果', 'warn'); return; }
    if (state.mode === 'live' && state.runId) {
      try {
        await api.download('/eval/runs/' + encodeURIComponent(state.runId) + '/export', 'eval_' + state.runId + '.csv');
      } catch (e) {
        RAG.ui.toast(e.message || '导出失败', 'error');
      }
      return;
    }
    const headers = ['case_index', 'question', 'reference_answer', 'retrieved_contexts', 'generated_answer',
      'context_recall', 'context_precision', 'faithfulness', 'answer_relevancy', 'answer_correctness', 'latency_ms', 'status'];
    const rows = state.results.map(function (r) {
      const m = r.metrics || {};
      const ctx = (r.retrieved_contexts || []).map(function (c) {
        return { doc_name: c.doc_name, page_no: c.page_no, type: c.type, score: c.score, text: c.text };
      });
      return [
        r.case_index, r.question || '', r.reference_answer || '', JSON.stringify(ctx),
        r.generated_answer || r.generated_answer_preview || '',
        m.context_recall, m.context_precision, m.faithfulness, m.answer_relevancy, m.answer_correctness,
        r.latency_ms, r.status
      ].map(function (v) { return v == null ? '' : v; });
    });
    u.downloadText('eval_demo_' + Date.now() + '.csv', u.toCSV(headers, rows));
    RAG.ui.toast('结果 CSV 已生成', 'success');
  }

  /* ---------------- 知识组与事件 ---------------- */

  async function loadGroups() {
    const sel = el('eval-group');
    let items = [];
    if (state.mode === 'live') {
      try {
        const data = await api.get('/knowledge-groups', { page: 1, page_size: 100, sort: 'created_at:desc' });
        items = data.items || [];
      } catch (e) {
        items = RAG.demo.groups;
      }
    } else {
      items = RAG.demo.groups;
    }
    state.groups = items;
    sel.innerHTML = '<option value="">全量（不限）</option>' + items.map(function (g) {
      return '<option value="' + esc(g.id) + '">' + esc(g.knowledge_group_name) + '</option>';
    }).join('');
  }

  function bind() {
    el('run-btn').addEventListener('click', startRun);
    el('cancel-btn').addEventListener('click', cancelRun);
    el('pressure-btn').addEventListener('click', runPressure);
    el('export-btn').addEventListener('click', exportResults);
    el('upload-dataset').addEventListener('click', function () { el('dataset-file').click(); });
    el('dataset-file').addEventListener('change', onDatasetFile);

    el('cases-body').addEventListener('click', function (e) {
      const row = e.target.closest('tr[data-case]');
      if (!row) return;
      openCase(row.dataset.case);
    });

    const dlg = el('case-dialog');
    dlg.querySelectorAll('[data-close]').forEach(function (b) {
      b.addEventListener('click', function () { dlg.close(); });
    });
    dlg.addEventListener('click', function (e) {
      if (e.target === dlg) dlg.close();
    });
  }

  async function boot() {
    state.mode = await RAG.layout.ready;
    bind();
    renderMetrics(null);
    renderRadar(null);
    renderLegend(null);
    renderLatencyStats();
    renderCases([]);
    renderObservability();
    await Promise.all([loadGroups(), loadDatasets()]);

    if (state.mode !== 'live' && !sessionStorage.getItem('rag_demo_notice')) {
      sessionStorage.setItem('rag_demo_notice', '1');
      RAG.ui.toast('后端未连接或未授权，当前为离线演示；可在左下角配置接口与 Token', 'warn', 4800);
    }
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
