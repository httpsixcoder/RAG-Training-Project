/* =========================================================
   RAGAS 评估：上传测试集 → 启动评估 → 结果看板
   数据源：/api/v1/eval-local/*（驱动 EvaluationAndOptimization/eval.py）
   ========================================================= */
(function () {
  'use strict';

  const RAG = window.RAG;
  const api = RAG.api;
  const util = RAG.util;
  const esc = util.escapeHtml;
  const toast = RAG.ui.toast;

  const METRICS = [
    { key: 'Faithfulness', name: '忠实度', short: '忠实度' },
    { key: 'Answer Relevancy', name: '答案相关性', short: '相关性' },
    { key: 'Context Precision', name: '上下文精确率', short: '精确率' },
    { key: 'Context Recall', name: '上下文召回率', short: '召回率' },
    { key: 'Answer Correctness', name: '答案正确性', short: '正确性' }
  ];
  const STAGE_LABELS = ['加载测试集', '逐题跑 RAG', '准备评估器', '计算五项指标', '写入明细', '汇总结果'];
  const STATUS = {
    running: { text: '运行中', cls: 'amber', dot: 'demo' },
    done: { text: '已完成', cls: 'green', dot: 'live' },
    failed: { text: '失败', cls: 'red', dot: 'err' },
    cancelled: { text: '已终止', cls: 'coral', dot: 'err' },
    interrupted: { text: '已中断', cls: 'coral', dot: 'err' },
    unknown: { text: '未知', cls: '', dot: '' }
  };

  const el = function (id) { return document.getElementById(id); };
  const state = { datasets: [], runs: [], runId: '', jobId: '', timer: null, polling: false, uploading: false };

  function fmt(v) {
    return (v === null || v === undefined || isNaN(Number(v))) ? '—' : Number(v).toFixed(3);
  }

  function statusOf(name) { return STATUS[name] || STATUS.unknown; }

  /** 0~1 分映射颜色：≥0.8 绿、≥0.6 墨绿、≥0.4 琥珀、其余红 */
  function tone(v) {
    if (v === null || v === undefined || isNaN(Number(v))) return '#b9c4c0';
    const n = Number(v);
    if (n >= 0.8) return '#1f9d61';
    if (n >= 0.6) return '#7f9c34';
    if (n >= 0.4) return '#c98a2e';
    return '#c25450';
  }

  function setStatus(text, dot) {
    const chip = el('el-status');
    if (!chip) return;
    chip.innerHTML = '<span class="dot ' + (dot || '') + '"></span><span>' + esc(text) + '</span>';
  }

  function emptyBlock(title, desc) {
    return '<div class="el-empty"><b>' + esc(title) + '</b>' + esc(desc || '') + '</div>';
  }

  /* ---------------- 测试集 ---------------- */

  function currentDataset() {
    const id = el('ds-select').value;
    return state.datasets.filter(function (d) { return d.id === id; })[0] || null;
  }

  function renderDatasets(preferId) {
    const select = el('ds-select');
    const list = state.datasets;
    if (!list.length) {
      select.innerHTML = '<option value="">暂无测试集</option>';
      el('ds-count').textContent = '0 个';
      el('ds-info').innerHTML = '';
      return;
    }
    const builtin = list.filter(function (d) { return d.source !== 'uploaded'; });
    const uploaded = list.filter(function (d) { return d.source === 'uploaded'; });

    function options(items) {
      return items.map(function (d) {
        return '<option value="' + esc(d.id) + '"' + (d.valid ? '' : ' disabled') + '>' +
          esc(d.name) + ' · ' + d.samples + ' 条' + (d.valid ? '' : '（不可用）') + '</option>';
      }).join('');
    }

    let html = '';
    if (builtin.length) html += '<optgroup label="内置测试集">' + options(builtin) + '</optgroup>';
    if (uploaded.length) html += '<optgroup label="已上传">' + options(uploaded) + '</optgroup>';
    select.innerHTML = html;

    const wanted = preferId || select.value;
    const exists = list.some(function (d) { return d.id === wanted && d.valid; });
    if (exists) select.value = wanted;
    else {
      const firstValid = list.filter(function (d) { return d.valid; })[0];
      select.value = firstValid ? firstValid.id : '';
    }
    el('ds-count').textContent = list.length + ' 个';
    renderDsInfo();
  }

  function renderDsInfo() {
    const ds = currentDataset();
    const box = el('ds-info');
    if (!ds) { box.innerHTML = ''; return; }
    box.innerHTML =
      '<span>样本 <b>' + ds.samples + '</b> 条</span>' +
      '<span>景点 <b>' + esc((ds.spots || []).length ? ds.spots.join(' / ') : '未标注') + '</b></span>' +
      '<span>来源 <b>' + (ds.source === 'uploaded' ? '已上传' : '内置') + '</b></span>' +
      '<span>列 <b>' + esc((ds.columns || []).join(', ')) + '</b></span>' +
      (ds.valid ? '' : '<span class="warn">' + esc(ds.error || '测试集不可用') + '</span>') +
      (ds.source === 'uploaded' ? '<span><button class="btn xs ghost" id="ds-del" type="button">删除该测试集</button></span>' : '');

    const del = el('ds-del');
    if (del) del.addEventListener('click', deleteDataset);

    // 只保留不超过样本数的条数选项，避免"前 20 条"实际只有 10 条造成误解
    Array.prototype.forEach.call(el('run-limit').options, function (opt) {
      const n = Number(opt.value);
      opt.hidden = n > 0 && n > ds.samples;
    });
    if (Number(el('run-limit').value) > ds.samples) el('run-limit').value = '0';
  }

  async function loadDatasets(preferId) {
    try {
      const data = await api.get('/eval-local/datasets');
      state.datasets = (data && data.items) || [];
      renderDatasets(preferId);
      setStatus('已连接', 'live');
    } catch (err) {
      el('ds-select').innerHTML = '<option value="">后端未连接</option>';
      el('ds-count').textContent = '—';
      setStatus('未连接后端', 'err');
    }
  }

  async function deleteDataset() {
    const ds = currentDataset();
    if (!ds || ds.source !== 'uploaded') return;
    if (!window.confirm('删除测试集「' + ds.name + '」？已跑出的结果不会删除。')) return;
    try {
      await api.del('/eval-local/datasets/' + encodeURIComponent(ds.id));
      toast('已删除测试集', 'ok');
      await loadDatasets();
    } catch (err) {
      toast('删除失败：' + (err.message || ''), 'err');
    }
  }

  async function uploadFile(file) {
    if (!file || state.uploading) return;
    if (!/\.csv$/i.test(file.name)) { toast('只支持 .csv 文件', 'err'); return; }
    state.uploading = true;
    setStatus('上传测试集…', 'demo');
    const fd = new FormData();
    fd.append('file', file);
    try {
      const ds = await api.upload('/eval-local/datasets', fd, {
        timeout: 60000,
        onProgress: function (p) { setStatus('上传中 ' + p + '%', 'demo'); }
      });
      toast('测试集已上传：' + ds.name + '（' + ds.samples + ' 条）', 'ok');
      await loadDatasets(ds.id);
      setStatus('已连接', 'live');
    } catch (err) {
      toast('上传失败：' + (err.message || '未知错误'), 'err');
      setStatus('上传失败', 'err');
    } finally {
      state.uploading = false;
      el('ds-file').value = '';
    }
  }

  /* ---------------- 启动与轮询 ---------------- */

  async function startRun() {
    const ds = el('ds-select').value;
    if (!ds) { toast('请先选择或上传测试集', 'err'); return; }
    el('run-start').disabled = true;
    el('run-hint').textContent = '正在启动评估进程…';
    try {
      const job = await api.post('/eval-local/runs', {
        dataset: ds,
        limit: Number(el('run-limit').value) || 0,
        workers: Number(el('run-workers').value) || 2,
        tag: 'ui'
      });
      toast('评估已启动，先跑 RAG 再算指标', 'ok');
      poll(job.id);
    } catch (err) {
      toast(err.message || '启动失败', 'err');
      el('run-start').disabled = false;
      el('run-hint').textContent = '启动失败：确认后端已启动、模型密钥可用。';
    }
  }

  function stopPolling() {
    if (state.timer) { clearInterval(state.timer); state.timer = null; }
  }

  function poll(id) {
    if (state.jobId && state.jobId !== id) stopPolling();
    state.jobId = id;
    el('job-card').hidden = false;
    el('job-title').textContent = id;
    el('run-start').disabled = true;
    el('run-hint').textContent = '评估进行中，可切到其他页面，回来后会自动接上进度。';
    if (!state.timer) state.timer = setInterval(function () { pollOnce(id); }, 2500);
    pollOnce(id);
  }

  async function pollOnce(id) {
    if (state.polling) return;
    state.polling = true;
    try {
      const job = await api.get('/eval-local/jobs/' + encodeURIComponent(id), { tail: 90 });
      renderJob(job);
      if (job.status !== 'running') {
        stopPolling();
        el('run-start').disabled = false;
        if (job.status === 'done') {
          el('run-hint').textContent = '评估完成，可在上方切换历史结果做对比。';
          toast('评估完成', 'ok');
          await loadRuns(id);
        } else {
          el('run-hint').textContent = '本次运行未完成，原因见日志尾部。';
          toast('评估未完成：' + (job.error || job.status), 'err');
          await loadRuns(id);
        }
      }
    } catch (err) {
      stopPolling();
      el('run-start').disabled = false;
      el('run-hint').textContent = '状态查询失败，请刷新页面重试。';
    } finally {
      state.polling = false;
    }
  }

  function renderJob(job) {
    const st = statusOf(job.status);
    el('job-title').innerHTML = '<span class="badge ' + st.cls + '">' + esc(st.text) + '</span>';

    el('job-steps').innerHTML = STAGE_LABELS.map(function (label, i) {
      const no = i + 1;
      const done = job.status === 'done' || job.stage > no;
      const active = job.status === 'running' && job.stage === no;
      let text = label;
      if (no === 2 && job.progress) text += ' ' + job.progress.done + '/' + job.progress.total;
      return '<li class="el-step ' + (done ? 'done' : '') + (active ? ' active' : '') + '">' +
        '<span class="no">' + (done ? '✓' : no) + '</span><span>' + esc(text) + '</span></li>';
    }).join('');

    const log = el('job-log');
    if (job.log) {
      log.textContent = job.log;
      log.scrollTop = log.scrollHeight;
    }
  }

  /* ---------------- 结果 ---------------- */

  function computeStats(values) {
    const arr = values.filter(function (v) { return v !== null && v !== undefined && !isNaN(Number(v)); })
      .map(Number).sort(function (a, b) { return a - b; });
    if (!arr.length) return null;
    const n = arr.length;
    const mid = Math.floor(n / 2);
    const median = n % 2 ? arr[mid] : (arr[mid - 1] + arr[mid]) / 2;
    const sum = arr.reduce(function (a, b) { return a + b; }, 0);
    return {
      mean: sum / n, median: median, min: arr[0], max: arr[n - 1],
      pass_rate: arr.filter(function (v) { return v >= 0.7; }).length / n, valid: n
    };
  }

  function metricCards(metrics) {
    return '<div class="el-metrics">' + METRICS.map(function (m) {
      const v = metrics ? metrics[m.key] : null;
      return '<div class="el-metric">' +
        '<div class="name">' + esc(m.name) + '</div>' +
        '<div class="value" style="color:' + tone(v) + '">' + fmt(v) + '</div>' +
        '<div class="key">' + esc(m.key) + '</div></div>';
    }).join('') + '</div>';
  }

  function statsPanel(summary, items) {
    const stats = summary.metric_stats || {};
    const rows = METRICS.map(function (m) {
      const s = stats[m.key] || computeStats(items.map(function (it) {
        return it.metrics ? it.metrics[m.key] : null;
      }));
      if (!s) {
        return '<tr><td>' + esc(m.name) + '</td><td class="num" colspan="5">无有效分数</td></tr>';
      }
      return '<tr><td>' + esc(m.name) + '</td>' +
        '<td class="num" style="color:' + tone(s.mean) + '">' + fmt(s.mean) + '</td>' +
        '<td class="num">' + fmt(s.median) + '</td>' +
        '<td class="num">' + fmt(s.min) + '</td>' +
        '<td class="num">' + fmt(s.max) + '</td>' +
        '<td class="num">' + Math.round(s.pass_rate * 100) + '%</td></tr>';
    }).join('');

    return '<div class="el-panel"><h3>指标分布</h3>' +
      '<div style="overflow:auto"><table class="el-table"><thead><tr>' +
        '<th>指标</th><th>均值</th><th>中位数</th><th>最低</th><th>最高</th><th>达标率<em>≥0.7</em></th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div></div>';
  }

  function radarPanel(summary) {
    return '<div class="el-panel"><h3>五项指标雷达</h3><div class="el-chart" id="el-radar"></div></div>';
  }

  function spotBlock(summary) {
    const by = summary.by_spot || summary.by_category || {};
    const names = Object.keys(by);
    if (!names.length) return '';

    function scoreOf(name) {
      const m = (by[name] || {}).metrics || {};
      const vals = METRICS.map(function (x) { return m[x.key]; })
        .filter(function (v) { return v !== null && v !== undefined && !isNaN(Number(v)); });
      if (!vals.length) return null;
      return vals.reduce(function (a, b) { return a + Number(b); }, 0) / vals.length;
    }

    const bars = names.map(function (name) {
      const score = scoreOf(name);
      const width = score === null ? 0 : Math.max(2, Math.round(score * 100));
      return '<div class="el-catbar"><span>' + esc(name) + '</span>' +
        '<span class="track"><span class="fill" style="width:' + width + '%;background:' + tone(score) + '"></span></span>' +
        '<span style="text-align:right;font-weight:600;color:' + tone(score) + '">' + fmt(score) + '</span></div>';
    }).join('');

    const head = METRICS.map(function (m) { return '<th>' + esc(m.short) + '</th>'; }).join('');
    const rows = names.map(function (name) {
      const item = by[name] || {};
      const cells = METRICS.map(function (m) {
        const v = (item.metrics || {})[m.key];
        return '<td class="num" style="color:' + tone(v) + '">' + fmt(v) + '</td>';
      }).join('');
      return '<tr><td>' + esc(name) + '</td><td class="num">' + (item.samples || 0) + '</td>' + cells + '</tr>';
    }).join('');

    return '<div class="el-section"><h2>景点表现</h2>' +
      '<div class="el-grid2">' +
        '<div class="el-panel"><h3>景点均分</h3><div class="el-catbars">' + bars + '</div></div>' +
        '<div class="el-panel"><h3>景点 × 指标</h3><div style="overflow:auto"><table class="el-table">' +
          '<thead><tr><th>景点</th><th>样本</th>' + head + '</tr></thead><tbody>' + rows + '</tbody>' +
        '</table></div></div>' +
      '</div></div>';
  }

  function detailRows(items) {
    return items.map(function (item) {
      const cells = METRICS.map(function (m) {
        const v = item.metrics ? item.metrics[m.key] : null;
        return '<td class="num" style="color:' + tone(v) + '">' + fmt(v) + '</td>';
      }).join('');
      const contexts = (item.contexts || []).map(function (c, i) {
        return '<div style="margin-bottom:8px"><div class="el-meta">片段 #' + (i + 1) + '</div>' +
          '<pre class="el-pre">' + esc(c) + '</pre></div>';
      }).join('') || '<p class="el-meta">本次没有召回上下文</p>';

      const flags = [];
      if (item.fallback) flags.push('兜底');
      if (item.need_clarify) flags.push('未识别景点');
      if (!String(item.answer || '').trim()) flags.push('空答案');

      return '<tr>' +
          '<td class="num">' + item.index + '</td>' +
          '<td><div class="el-q">' + esc(item.question) + '</div>' +
            '<div class="el-meta">' + esc(item.spot || item.category || '未标注') + ' · ' + esc(item.source_doc || '-') +
            (flags.length ? ' · ' + esc(flags.join(' / ')) : '') + '</div></td>' +
          cells +
          '<td class="num">' + (item.latency_ms / 1000).toFixed(1) + 's</td></tr>' +
        '<tr class="el-detail"><td colspan="8"><details>' +
          '<summary>查看答案 / 标准答案 / 上下文（' + (item.contexts || []).length + ' 条）</summary>' +
          '<div class="body">' +
            '<h4>模型答案</h4><pre class="el-pre">' + esc(item.answer || '（空）') + '</pre>' +
            '<h4>标准答案</h4><pre class="el-pre gt">' + esc(item.ground_truth || '') + '</pre>' +
            '<h4>召回上下文</h4>' + contexts +
          '</div></details></td></tr>';
    }).join('');
  }

  function renderResult(data) {
    const summary = data.summary || {};
    const items = data.items || [];
    const metrics = summary.metrics || {};
    const st = statusOf(data.status);

    if (!items.length) {
      el('run-main').innerHTML = data.status === 'running'
        ? emptyBlock('评估进行中', '逐题跑完 RAG 后才会写明细，稍等片刻。')
        : emptyBlock('这次运行没有可用明细', data.status === 'failed' ? '查看运行日志里的报错。' : '换一次结果看看。');
      return;
    }

    const latency = summary.latency || {};
    const warnings = summary.warnings || {};
    const metaParts = [
      '测试集 ' + (summary.dataset || data.id),
      (summary.samples || items.length) + ' 条',
      summary.elapsed_s ? '总耗时 ' + util.fmtDuration(summary.elapsed_s * 1000) : '',
      latency.avg_s ? '平均 ' + latency.avg_s + 's/题' : '',
      latency.p95_s ? 'P95 ' + latency.p95_s + 's' : '',
      summary.generated_at ? '生成于 ' + summary.generated_at : ''
    ].filter(Boolean);

    const weakest = summary.weakest;
    const warnBits = [
      { label: '兜底 ' + (warnings.fallback || 0) + ' 条', on: warnings.fallback },
      { label: '未识别景点 ' + (warnings.need_clarify || 0) + ' 条', on: warnings.need_clarify },
      { label: '空答案 ' + (warnings.empty_answer || 0) + ' 条', on: warnings.empty_answer },
      { label: '指标缺失 ' + (warnings.nan_metrics || 0) + ' 条', on: warnings.nan_metrics }
    ];

    const head = METRICS.map(function (m) {
      return '<th>' + esc(m.short) + '<em>' + esc(m.key) + '</em></th>';
    }).join('');

    el('run-main').innerHTML =
      '<div class="el-run-head">' +
        '<div><h2><code>' + esc(data.id) + '</code><span class="badge ' + st.cls + '">' + esc(st.text) + '</span></h2>' +
          '<div class="el-run-meta">' + esc(metaParts.join(' · ')) + '</div></div>' +
        (weakest ? '<div class="el-run-meta">短板：' + esc(weakest.metric) + ' ' + fmt(weakest.value) + '</div>' : '') +
      '</div>' +
      metricCards(metrics) +
      '<div class="el-grid2">' + radarPanel(summary) + statsPanel(summary, items) + '</div>' +
      spotBlock(summary) +
      '<div class="el-section"><h2>逐题明细</h2>' +
        '<div style="overflow:auto"><table class="el-table"><thead><tr>' +
          '<th>#</th><th>问题</th>' + head + '<th>耗时</th>' +
        '</tr></thead><tbody>' + detailRows(items) + '</tbody></table></div></div>' +
      '<div class="el-warn">' + warnBits.map(function (w) {
        return '<span class="' + (w.on ? '' : 'zero') + '">' + esc(w.label) + '</span>';
      }).join('') + '</div>';

    RAG.charts.radar(el('el-radar'), {
      values: METRICS.map(function (m) {
        const v = metrics[m.key];
        return (v === null || v === undefined || isNaN(Number(v))) ? null : Number(v);
      }),
      labels: METRICS.map(function (m) { return m.short; })
    });
  }

  function renderRuns(preferId) {
    const select = el('run-select');
    if (!state.runs.length) {
      select.innerHTML = '<option value="">暂无结果</option>';
      el('run-main').innerHTML = emptyBlock('还没有评估结果', '先选一条测试集，点「开始评估」。');
      return null;
    }
    select.innerHTML = state.runs.map(function (r) {
      const st = statusOf(r.status);
      return '<option value="' + esc(r.id) + '">' + esc(r.id) + ' · ' +
        (r.samples || 0) + ' 条 · ' + esc(st.text) + '</option>';
    }).join('');

    const exists = function (id) { return state.runs.some(function (r) { return r.id === id; }); };
    const id = (preferId && exists(preferId)) ? preferId
      : (exists(state.runId) ? state.runId : state.runs[0].id);
    select.value = id;
    return id;
  }

  async function loadRuns(preferId) {
    try {
      const data = await api.get('/eval-local/runs', { limit: 40 });
      state.runs = (data && data.items) || [];
      const id = renderRuns(preferId);
      if (id) await loadRun(id);
    } catch (err) {
      el('run-main').innerHTML = emptyBlock('读取结果失败', err.message || '未知错误');
    }
  }

  async function loadRun(id) {
    if (!id) return;
    state.runId = id;
    try {
      el('run-main').innerHTML = '<div class="el-empty">加载中…</div>';
      const data = await api.get('/eval-local/runs/' + encodeURIComponent(id),
        { limit: 300, context_chars: 900 }, { timeout: 45000 });
      renderResult(data);
    } catch (err) {
      el('run-main').innerHTML = emptyBlock('加载失败', err.message || '未知错误');
    }
  }

  /* ---------------- 绑定 ---------------- */

  function bind() {
    const drop = el('ds-drop');
    const input = el('ds-file');

    drop.addEventListener('click', function () { input.click(); });
    drop.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); }
    });
    input.addEventListener('change', function () { uploadFile(input.files && input.files[0]); });

    ['dragenter', 'dragover'].forEach(function (name) {
      drop.addEventListener(name, function (e) { e.preventDefault(); drop.classList.add('drag'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
      drop.addEventListener(name, function (e) { e.preventDefault(); drop.classList.remove('drag'); });
    });
    drop.addEventListener('drop', function (e) {
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      uploadFile(file);
    });

    el('ds-select').addEventListener('change', renderDsInfo);
    el('run-start').addEventListener('click', startRun);
    el('run-refresh').addEventListener('click', function () { loadRuns(el('run-select').value); });
    el('run-select').addEventListener('change', function () { loadRun(el('run-select').value); });
    el('run-csv').addEventListener('click', function () {
      const id = el('run-select').value || state.runId;
      if (!id) { toast('还没有可下载的结果', 'err'); return; }
      api.download('/eval-local/runs/' + encodeURIComponent(id) + '/csv', 'ragas_' + id + '.csv')
        .catch(function (err) { toast('下载失败：' + (err.message || ''), 'err'); });
    });
  }

  async function boot() {
    bind();
    await loadDatasets();
    await loadRuns();
    const running = state.runs.filter(function (r) { return r.status === 'running'; })[0];
    if (running) poll(running.id);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
