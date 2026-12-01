/* =========================================================
   文档导入页：上传 + 两段式进度 + 阶段耗时 + 最近导入
   ========================================================= */
(function () {
  'use strict';
  const RAG = window.RAG;
  const api = RAG.api;
  const u = RAG.util;
  const esc = u.escapeHtml;

  const STAGES = [
    { key: 'uploaded', label: '上传', hint: '原始文件已写入对象存储（raw-docs），任务已创建' },
    { key: 'parsing', label: '解析', hint: 'MinerU 解析 PDF / 图片，抽取图片并生成 VLM 描述' },
    { key: 'chunking', label: '切块', hint: '文本切块并补充 doc_id / page_no 元数据' },
    { key: 'embedding', label: '向量化', hint: 'BGE-M3 批量向量化，写入候选向量' },
    { key: 'indexing', label: '入库', hint: '写入 Milvus 向量库与 MongoDB 元数据' },
    { key: 'done', label: '完成', hint: '任务已到达终态' }
  ];
  const STATUS = {
    uploading: ['teal', '上传中'],
    queued: ['teal', '排队中'],
    pending: ['teal', '排队中'],
    processing: ['coral', '处理中'],
    success: ['green', '已完成'],
    failed: ['red', '失败'],
    aborted: ['amber', '已取消']
  };
  const EXT_LIMIT = { pdf: 100 * 1024 * 1024, jpg: 20 * 1024 * 1024, jpeg: 20 * 1024 * 1024, png: 20 * 1024 * 1024, webp: 20 * 1024 * 1024, md: 10 * 1024 * 1024, markdown: 10 * 1024 * 1024 };
  const ACTIVE = { uploading: 1, queued: 1, pending: 1, processing: 1 };

  const state = { mode: 'demo', tasks: [], groups: [] };
  const el = function (id) { return document.getElementById(id); };

  /* ---------------- UI helpers ---------------- */

  function stageIndex(key) {
    for (let i = 0; i < STAGES.length; i++) if (STAGES[i].key === key) return i;
    return 0;
  }

  function statusBadge(status) {
    const s = STATUS[status] || ['teal', status || '—'];
    return '<span class="badge ' + s[0] + '">' + esc(s[1]) + '</span>';
  }

  function fileKind(file) {
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    if (['jpg', 'jpeg', 'png', 'webp'].indexOf(ext) >= 0) return 'img';
    if (ext === 'md' || ext === 'markdown') return 'md';
    return 'pdf';
  }

  function kindLabel(kind) {
    return kind === 'img' ? 'IMG' : kind === 'md' ? 'MD' : 'PDF';
  }

  function validateFile(file) {
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    if (!EXT_LIMIT[ext]) return '不支持的文件类型：.' + ext + '（仅支持 PDF / JPG / PNG / WEBP / MD）';
    if (file.size > EXT_LIMIT[ext]) return '文件超过大小限制（' + u.fmtSize(EXT_LIMIT[ext]) + '）';
    if (!file.size) return '文件为空';
    return null;
  }

  function currentGroupName() {
    const sel = el('group-select');
    if (!sel || !sel.selectedOptions.length) return '默认知识组';
    return sel.selectedOptions[0].textContent.replace('（默认）', '');
  }

  function currentGroupId() {
    const sel = el('group-select');
    return sel && sel.value ? sel.value : '';
  }

  /* ---------------- 任务卡 ---------------- */

  function createTask(file) {
    const task = {
      id: u.uid('task'),
      file: file,
      name: file.name,
      ext: (file.name.split('.').pop() || '').toLowerCase(),
      kind: fileKind(file),
      size: file.size,
      group: currentGroupName(),
      groupId: currentGroupId(),
      status: 'queued',
      phase: 'upload',
      stage: 'uploaded',
      progress: 0,
      network_pct: 0,
      chunk_count: 0,
      image_count: 0,
      page_count: 0,
      error: null,
      startedAt: Date.now(),
      stageStartedAt: Date.now(),
      stageTimes: {},
      elapsed: null,
      docId: null,
      taskId: null,
      controller: null,
      abortCtrl: null,
      pollTimer: null,
      pollStopped: false,
      finished: false
    };

    const card = document.createElement('article');
    card.className = 'task';
    card.dataset.taskId = task.id;
    card.innerHTML =
      '<div class="task-top">' +
        '<div class="file-ico ' + (task.kind === 'pdf' ? '' : task.kind) + '">' + kindLabel(task.kind) + '</div>' +
        '<div class="task-title">' +
          '<h3 title="' + esc(task.name) + '">' + esc(task.name) + '</h3>' +
          '<p>' + u.fmtSize(task.size) + ' · ' + esc(task.group) + ' · .' + esc(task.ext) + '</p>' +
        '</div>' +
        '<span class="badge teal" data-role="badge">排队中</span>' +
        '<div class="ring" data-role="ring" style="--p:0"><span>0%</span></div>' +
      '</div>' +
      '<div class="task-body">' +
        '<div class="progress-row"><span data-role="phase">准备中</span><b data-role="pct">0%</b></div>' +
        '<div class="progress"><i data-role="bar" style="width:0%"></i></div>' +
        '<ol class="stage-track" data-role="stages"></ol>' +
        '<p class="task-hint"><span data-role="hint">已加入队列</span><span class="elapsed" data-role="elapsed">0.0 秒</span></p>' +
        '<div class="task-actions" data-role="actions" style="margin-top:9px;display:flex;gap:8px;justify-content:flex-end"></div>' +
      '</div>';

    task.el = card;
    return task;
  }

  function renderTask(task) {
    if (!task.el) return;
    const root = task.el;
    const pct = task.phase === 'upload' ? task.network_pct : task.progress;
    const rounded = Math.max(0, Math.min(100, Math.round(pct || 0)));

    const ring = root.querySelector('[data-role="ring"]');
    ring.style.setProperty('--p', rounded);
    ring.querySelector('span').textContent = rounded + '%';

    const badge = root.querySelector('[data-role="badge"]');
    const s = STATUS[task.status] || ['teal', task.status || '—'];
    badge.className = 'badge ' + s[0];
    badge.textContent = s[1];

    root.querySelector('[data-role="phase"]').textContent =
      task.phase === 'upload' ? '网络上传' : (task.status === 'pending' ? '服务端排队' : '服务端处理');
    root.querySelector('[data-role="pct"]').textContent = rounded + '%';
    root.querySelector('[data-role="bar"]').style.width = rounded + '%';

    // 阶段轨道
    const idx = stageIndex(task.stage);
    const active = ACTIVE[task.status] ? true : false;
    const stagesHtml = STAGES.map(function (st, i) {
      let cls = '';
      if (!active) {
        if (task.status === 'success') cls = 'done';
        else if (task.status === 'failed') cls = i < idx ? 'done' : (i === idx ? 'failed' : '');
        else if (task.status === 'aborted') cls = i < idx ? 'done' : '';
      } else {
        if (i < idx) cls = 'done';
        else if (i === idx) cls = 'active';
      }
      let time = '';
      if (task.stageTimes[st.key] != null) time = u.fmtMs(task.stageTimes[st.key]);
      else if (cls === 'active' && task.stageStartedAt) time = u.fmtMs(Date.now() - task.stageStartedAt);
      return '<li class="' + cls + '"><span class="stage-dot"></span>' + st.label + '<span class="stage-time">' + time + '</span></li>';
    }).join('');
    root.querySelector('[data-role="stages"]').innerHTML = stagesHtml;

    // 提示文案
    let hint = '';
    if (task.status === 'uploading') hint = '正在上传原始文件（网络层），完成后转入服务端处理';
    else if (task.status === 'queued') hint = '已加入队列，等待上传';
    else if (task.status === 'pending') hint = '文件已接收，等待后台解析任务';
    else if (task.status === 'processing') hint = STAGES[Math.max(0, Math.min(idx, STAGES.length - 1))].hint;
    else if (task.status === 'success') hint = '导入完成 · ' + (task.chunk_count || 0) + ' 个切块 · ' + (task.page_count || 0) + ' 页 · 抽取 ' + (task.image_count || 0) + ' 张图片';
    else if (task.status === 'failed') hint = '失败：' + (task.error || '未知错误');
    else if (task.status === 'aborted') hint = '已停止，服务端可能仍在后台处理';
    root.querySelector('[data-role="hint"]').textContent = hint;
    root.querySelector('[data-role="hint"]').style.color = task.status === 'failed' ? 'var(--red)' : '';

    const elapsed = task.elapsed != null ? task.elapsed : Date.now() - task.startedAt;
    root.querySelector('[data-role="elapsed"]').textContent = u.fmtDuration(elapsed);

    // 操作
    const actions = root.querySelector('[data-role="actions"]');
    let btns = '';
    if (task.status === 'uploading' || task.status === 'pending' || task.status === 'processing') {
      btns = '<button class="btn ghost xs" type="button" data-action="cancel">取消</button>';
    } else if (task.status === 'failed' || task.status === 'aborted') {
      btns = '<button class="btn ghost xs" type="button" data-action="retry">重试</button>' +
        '<button class="btn ghost xs" type="button" data-action="remove">移除</button>';
    } else if (task.status === 'success') {
      btns = '<button class="btn ghost xs" type="button" data-action="remove">移除</button>';
    }
    actions.innerHTML = btns;
  }

  function updateQueueMeta() {
    el('queue-count').textContent = state.tasks.length ? '· ' + state.tasks.length + ' 个' : '';
    el('queue-empty').classList.toggle('hidden', state.tasks.length > 0);
  }

  function addTask(task) {
    state.tasks.unshift(task);
    el('task-list').prepend(task.el);
    updateQueueMeta();
    renderTask(task);
  }

  function removeTask(task) {
    const i = state.tasks.indexOf(task);
    if (i >= 0) state.tasks.splice(i, 1);
    if (task.el) task.el.remove();
    updateQueueMeta();
  }

  function setStage(task, stage) {
    if (!stage || task.stage === stage) return;
    if (task.stage) task.stageTimes[task.stage] = Date.now() - task.stageStartedAt;
    task.stage = stage;
    task.stageStartedAt = Date.now();
  }

  function stopTask(task) {
    task.pollStopped = true;
    if (task.pollTimer) { clearTimeout(task.pollTimer); task.pollTimer = null; }
    if (task.abortCtrl) { try { task.abortCtrl.abort(); } catch (e) { /* ignore */ } task.abortCtrl = null; }
    if (task.controller) { try { task.controller.abort(); } catch (e) { /* ignore */ } task.controller = null; }
  }

  /* ---------------- 上传流程 ---------------- */

  function startUpload(file) {
    const err = validateFile(file);
    if (err) { RAG.ui.toast(err, 'error'); return; }

    const task = createTask(file);
    addTask(task);

    if (state.mode === 'live') runLive(task);
    else runDemo(task);
  }

  function runDemo(task) {
    task.status = 'uploading';
    task.phase = 'upload';
    task.startedAt = Date.now();
    task.stageStartedAt = Date.now();
    task.stage = 'uploaded';
    task.stageTimes = {};
    task.finished = false;
    renderTask(task);

    task.controller = RAG.demo.simulateUpload(task.file, {
      onStart: function (snap) { applySnapshot(task, snap); },
      onUpdate: function (snap) { applySnapshot(task, snap); },
      onDone: function (snap) { applySnapshot(task, snap); }
    });
  }

  function applySnapshot(task, snap) {
    if (task.finished && task.status !== 'success') return;
    if (snap.phase) task.phase = snap.phase;
    if (snap.network_pct != null) task.network_pct = snap.network_pct;
    if (snap.stage) setStage(task, snap.stage);
    if (snap.status) task.status = snap.status;
    if (snap.progress != null) task.progress = snap.progress;
    if (snap.chunk_count != null) task.chunk_count = snap.chunk_count;
    if (snap.image_count != null) task.image_count = snap.image_count;
    if (snap.page_count != null) task.page_count = snap.page_count;
    if (snap.error_message) task.error = snap.error_message;
    if (snap.elapsed_ms != null) task.elapsed = snap.status === 'success' ? snap.elapsed_ms : null;
    if (snap.status === 'success') finishSuccess(task, snap.elapsed_ms);
    renderTask(task);
  }

  function finishSuccess(task, elapsed) {
    if (task.finished) return;
    task.finished = true;
    task.status = 'success';
    task.phase = 'server';
    task.progress = 100;
    task.network_pct = 100;
    setStage(task, 'done');
    task.elapsed = elapsed != null ? elapsed : Date.now() - task.startedAt;
    stopTask(task);
    renderTask(task);
    RAG.ui.toast('「' + task.name + '」导入完成', 'success');
    loadRecent();
  }

  function finishFailed(task, message) {
    if (task.finished) return;
    task.finished = true;
    task.status = 'failed';
    task.error = message || '导入失败';
    task.elapsed = Date.now() - task.startedAt;
    stopTask(task);
    renderTask(task);
    RAG.ui.toast('「' + task.name + '」导入失败：' + task.error, 'error', 5000);
  }

  async function runLive(task) {
    task.status = 'uploading';
    task.phase = 'upload';
    task.network_pct = 0;
    renderTask(task);
    task.abortCtrl = new AbortController();

    const fd = new FormData();
    fd.append('file', task.file);
    if (task.groupId) fd.append('knowledge_group_id', task.groupId);
    fd.append('enable_vlm', el('enable-vlm').checked ? 'true' : 'false');
    const chunkSize = el('chunk-size').value.trim();
    const overlap = el('chunk-overlap').value.trim();
    if (chunkSize) fd.append('chunk_size', chunkSize);
    if (overlap) fd.append('chunk_overlap', overlap);

    try {
      const data = await api.upload('/documents/upload', fd, {
        signal: task.abortCtrl.signal,
        onProgress: function (p) {
          task.network_pct = p;
          task.status = 'uploading';
          renderTask(task);
        }
      });
      task.docId = data.id;
      task.taskId = data.task_id;
      task.network_pct = 100;
      task.phase = 'server';
      task.status = data.status || 'pending';
      task.progress = 0;
      task.stage = 'uploaded';
      task.stageStartedAt = Date.now();
      task.abortCtrl = null;
      renderTask(task);
      schedulePoll(task, 1200);
    } catch (e) {
      task.abortCtrl = null;
      if (e.status === 409 && e.payload && e.payload.data) {
        task.docId = e.payload.data.id;
        finishFailed(task, e.message || '该文件已存在于当前知识组');
      } else if (e.status === 0 && /取消/.test(e.message)) {
        task.status = 'aborted';
        task.finished = true;
        stopTask(task);
        renderTask(task);
      } else {
        finishFailed(task, e.message || '上传失败');
      }
    }
  }

  function schedulePoll(task, delay) {
    if (task.pollStopped || task.finished) return;
    task.pollTimer = setTimeout(function () { pollTask(task); }, delay == null ? 2000 : delay);
  }

  async function pollTask(task) {
    if (task.pollStopped || task.finished || !task.docId) return;
    if (document.hidden) { schedulePoll(task, 5000); return; }

    let noChange = 0;
    try {
      const data = await api.get('/documents/' + encodeURIComponent(task.docId) + '/status');
      if (data.stage) setStage(task, data.stage);
      if (data.progress != null && data.progress === task.progress) noChange++;
      task.status = data.status;
      task.progress = data.progress != null ? data.progress : task.progress;
      task.error = data.error_message || null;
      renderTask(task);

      if (data.status === 'success') {
        try {
          const detail = await api.get('/documents/' + encodeURIComponent(task.docId));
          task.chunk_count = detail.chunk_count;
          task.image_count = detail.image_count;
          task.page_count = detail.page_count;
        } catch (e) { /* 详情失败不影响终态 */ }
        finishSuccess(task);
        return;
      }
      if (data.status === 'failed') {
        finishFailed(task, data.error_message || '导入失败');
        return;
      }
      schedulePoll(task, noChange >= 2 ? 5000 : 2000);
    } catch (e) {
      if (e.status === 404) { finishFailed(task, '文档不存在或已删除'); return; }
      schedulePoll(task, 5000);
    }
  }

  async function cancelTask(task) {
    if (task.phase === 'upload' && task.abortCtrl) {
      task.abortCtrl.abort();
      task.abortCtrl = null;
    }
    if (task.status === 'uploading') {
      task.status = 'aborted';
      task.finished = true;
      stopTask(task);
      renderTask(task);
      RAG.ui.toast('已取消上传', 'warn');
      return;
    }
    stopTask(task);
    task.status = 'aborted';
    task.finished = true;
    task.elapsed = Date.now() - task.startedAt;
    renderTask(task);
    RAG.ui.toast('已停止跟踪该任务，服务端仍会继续处理', 'warn');
  }

  async function retryTask(task) {
    if (state.mode === 'live' && task.docId) {
      try {
        await api.post('/documents/' + encodeURIComponent(task.docId) + '/retry', {});
        task.finished = false;
        task.status = 'pending';
        task.phase = 'server';
        task.progress = 0;
        task.stage = 'uploaded';
        task.stageStartedAt = Date.now();
        task.stageTimes = {};
        task.error = null;
        task.startedAt = Date.now();
        task.elapsed = null;
        task.pollStopped = false;
        renderTask(task);
        schedulePoll(task, 1500);
        RAG.ui.toast('已提交重试', 'success');
      } catch (e) {
        RAG.ui.toast(e.message || '重试失败', 'error');
      }
      return;
    }
    task.el.remove();
    const i = state.tasks.indexOf(task);
    if (i >= 0) state.tasks.splice(i, 1);
    const fresh = createTask(task.file);
    addTask(fresh);
    if (state.mode === 'live') runLive(fresh);
    else runDemo(fresh);
  }

  /* ---------------- 最近导入 ---------------- */

  function docIcon(doc) {
    const ext = (doc.file_ext || doc.doc_type || '').toLowerCase();
    if (['jpg', 'jpeg', 'png', 'webp'].indexOf(ext) >= 0) return 'img';
    if (ext === 'md') return 'md';
    return 'pdf';
  }

  // 以景点为组织维度：显示识别出的目的地 + 景点，替代旧的「知识组 / 分类」列
  function spotCell(doc) {
    const city = doc.city || '';
    const list = (Array.isArray(doc.spots) ? doc.spots : []).filter(function (x) { return x && x !== city; });
    if (!city && !list.length) return '<span class="faint">识别中…</span>';
    const shown = list.slice(0, 2).join('、');
    const more = list.length > 2 ? ' +' + (list.length - 2) : '';
    return esc(city || list[0]) + (shown ? '<span class="faint"> · ' + esc(shown) + more + '</span>' : '');
  }

  function renderRecent(items, total) {
    const body = el('recent-body');
    el('recent-count').textContent = items.length ? '· 共 ' + (total != null ? total : items.length) + ' 条' : '';
    if (!items.length) {
      body.innerHTML = '<tr><td colspan="6" class="faint" style="padding:26px;text-align:center">暂无文档</td></tr>';
      return;
    }
    body.innerHTML = items.map(function (doc) {
      const kind = docIcon(doc);
      const s = STATUS[doc.status] || ['teal', doc.status || '—'];
      return '<tr>' +
        '<td><div class="doc-cell"><div class="file-ico ' + kind + '">' + kindLabel(kind) + '</div>' +
          '<span class="doc-name" title="' + esc(doc.doc_name) + '">' + esc(doc.doc_name) + '</span></div></td>' +
        '<td class="faint">' + esc((doc.doc_type || doc.file_ext || '').toUpperCase()) + '</td>' +
        '<td>' + spotCell(doc) + '</td>' +
        '<td><span class="badge ' + s[0] + '" title="' + esc(doc.error_message || '') + '">' + esc(s[1]) + '</span></td>' +
        '<td class="num">' + (doc.chunk_count != null ? doc.chunk_count : '—') + '</td>' +
        '<td class="faint">' + u.fmtDateTime(doc.created_at) + '</td>' +
      '</tr>';
    }).join('');
  }

  async function loadRecent() {
    if (state.mode === 'live') {
      try {
        const data = await api.get('/documents', { page: 1, page_size: 6, sort: 'created_at:desc' });
        renderRecent(data.items || [], data.total);
        return;
      } catch (e) {
        renderRecent(RAG.demo.documents, RAG.demo.documents.length);
        RAG.ui.toast('文档列表加载失败，已展示演示数据', 'warn');
        return;
      }
    }
    renderRecent(RAG.demo.documents, RAG.demo.documents.length);
  }

  /* ---------------- 知识组 ---------------- */

  async function loadGroups() {
    const sel = el('group-select');
    let items = [];
    if (state.mode === 'live') {
      try {
        const data = await api.get('/knowledge-groups', { page: 1, page_size: 100, sort: 'created_at:desc' });
        items = data.items || [];
      } catch (e) {
        items = RAG.demo.groups;
        RAG.ui.toast('知识组加载失败，使用演示分组', 'warn');
      }
    } else {
      items = RAG.demo.groups;
    }
    state.groups = items;
    let html = '<option value="">默认知识组</option>';
    html += items.map(function (g) {
      return '<option value="' + esc(g.id) + '">' + esc(g.knowledge_group_name) + (g.is_default ? '（默认）' : '') + '</option>';
    }).join('');
    sel.innerHTML = html;
    const def = items.filter(function (g) { return g.is_default; })[0];
    sel.value = def ? def.id : (items[0] ? items[0].id : '');
  }

  /* ---------------- 事件绑定 ---------------- */

  function bindDropzone() {
    const dz = el('dropzone');
    const input = el('file-input');

    dz.addEventListener('click', function () { input.click(); });
    dz.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); }
    });
    ['dragenter', 'dragover'].forEach(function (t) {
      dz.addEventListener(t, function (e) { e.preventDefault(); dz.classList.add('drag'); });
    });
    ['dragleave', 'dragend'].forEach(function (t) {
      dz.addEventListener(t, function (e) { e.preventDefault(); dz.classList.remove('drag'); });
    });
    dz.addEventListener('drop', function (e) {
      e.preventDefault();
      dz.classList.remove('drag');
      const files = Array.from(e.dataTransfer.files || []);
      if (!files.length) return;
      files.forEach(startUpload);
    });
    input.addEventListener('change', function () {
      const files = Array.from(input.files || []);
      input.value = '';
      files.forEach(startUpload);
    });
  }

  function bindActions() {
    el('task-list').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-action]');
      if (!btn) return;
      const card = btn.closest('.task');
      if (!card) return;
      const task = state.tasks.filter(function (t) { return t.id === card.dataset.taskId; })[0];
      if (!task) return;
      const action = btn.dataset.action;
      if (action === 'cancel') cancelTask(task);
      else if (action === 'retry') retryTask(task);
      else if (action === 'remove') removeTask(task);
    });

    el('clear-done').addEventListener('click', function () {
      state.tasks.slice().forEach(function (t) {
        if (['success', 'failed', 'aborted'].indexOf(t.status) >= 0) removeTask(t);
      });
    });

    el('refresh-docs').addEventListener('click', loadRecent);
  }

  /* ---------------- 启动 ---------------- */

  async function boot() {
    state.mode = await RAG.layout.ready;
    bindDropzone();
    bindActions();
    await loadGroups();
    loadRecent();

    if (state.mode !== 'live' && !sessionStorage.getItem('rag_demo_notice')) {
      sessionStorage.setItem('rag_demo_notice', '1');
      RAG.ui.toast('后端未连接或未授权，当前使用离线演示数据；可在左下角连接设置中配置接口与 Token', 'warn', 5200);
    }

    // 活跃任务计时器：250ms 刷新耗时与当前节点
    setInterval(function () {
      state.tasks.forEach(function (t) {
        if (ACTIVE[t.status]) renderTask(t);
      });
    }, 250);
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
