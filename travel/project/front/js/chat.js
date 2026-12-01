/* =========================================================
   检索对话页：历史会话（最近 3 条）+ SSE 流式 + 节点耗时
   ========================================================= */
(function () {
  'use strict';
  const RAG = window.RAG;
  const api = RAG.api;
  const u = RAG.util;
  const esc = u.escapeHtml;

  const NODES = [
    { key: 'connect', label: '建立连接', desc: 'POST /chat/stream' },
    { key: 'retrieval', label: '检索与融合', desc: '向量召回 · HyDE · MCP · RRF · 重排' },
    { key: 'generate', label: '答案生成', desc: 'Qwen-Flash 流式生成' },
    { key: 'citations', label: '引用整理', desc: '去重、排序与落位' },
    { key: 'done', label: '完成', desc: '消息落库与统计' }
  ];
  const FALLBACK_TEXT = { no_hit: '未命中', low_confidence: '低置信', retrieval_error: '检索失败', need_clarify: '未识别景点' };

  const el = function (id) { return document.getElementById(id); };

  const state = {
    mode: 'demo',
    busy: false,
    sessionId: null,
    historySessionId: null,
    historyTitle: '',
    hasHistory: false,
    controller: null,
    sim: null,
    nodes: [],
    t0: 0,
    firstDeltaAt: null,
    chars: 0,
    answer: '',
    summary: {},
    currentAssistant: null,
    tickTimer: null,
    renderTimer: null
  };

  /* ---------------- 小工具 ---------------- */

  function setBadge(id, text, cls) {
    const node = el(id);
    if (!node) return;
    node.className = 'badge ' + (cls || '');
    node.textContent = text;
  }

  function nearBottom() {
    const box = el('chat-scroll');
    if (!box) return true;
    return box.scrollHeight - box.scrollTop - box.clientHeight < 140;
  }

  function scrollBottom(force) {
    const box = el('chat-scroll');
    if (!box) return;
    if (force || nearBottom()) box.scrollTop = box.scrollHeight;
  }

  function shortId(id) {
    if (!id) return '—';
    return id.length > 12 ? id.slice(0, 6) + '…' + id.slice(-4) : id;
  }

  /* ---------------- 消息渲染 ---------------- */

  function citationsHtml(citations) {
    if (!citations || !citations.length) return '';
    const items = citations.map(function (c) {
      const title = esc(c.doc_name || '未命名文档') + (c.page_no ? ' · 第 ' + c.page_no + ' 页' : '');
      const score = c.score != null ? '<span class="score">' + Number(c.score).toFixed(4) + '</span>' : '';
      const typeBadge = c.type === 'image' ? '<span class="badge coral" style="padding:0 6px;font-size:9.5px">图片</span>'
        : c.type === 'web' ? '<span class="badge blue" style="padding:0 6px;font-size:9.5px">联网</span>' : '';
      const link = c.url && /^https?:/i.test(c.url)
        ? ' <a href="' + esc(c.url) + '" target="_blank" rel="noopener noreferrer">打开来源</a>' : '';
      const imgUrl = c.image_url && /^https?:/i.test(c.image_url) ? c.image_url : '';
      const gallery = [imgUrl].concat((c.images || []).map(function (it) { return it && it.url; }))
        .filter(function (u, i, arr) { return u && /^https?:/i.test(u) && arr.indexOf(u) === i; })
        .slice(0, 3);
      const thumb = gallery.length
        ? '<div class="cite-imgs">' + gallery.map(function (u) {
            return '<a class="cite-img" href="' + esc(u) + '" target="_blank" rel="noopener noreferrer">' +
              '<img src="' + esc(u) + '" alt="' + esc(c.doc_name || '图片') + '" loading="lazy" decoding="async">' +
            '</a>';
          }).join('') + '</div>'
        : '';
      return '<div class="citation">' +
        '<span class="cite-rank">' + esc(c.rank || 1) + '</span>' +
        '<div class="cite-main">' +
          '<div class="cite-title">' + title + ' ' + typeBadge + score + link + '</div>' +
          '<div class="cite-snippet">' + esc(c.snippet || '') + '</div>' +
          thumb +
        '</div>' +
      '</div>';
    }).join('');
    return '<details class="citations"><summary>引用 ' + citations.length + ' 条 · 查看来源</summary><div class="citation-list">' + items + '</div></details>';
  }

  function messageMetaLabel(role) {
    return role === 'user' ? '我' : '助手';
  }

  function createMessageEl(msg) {
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + (msg.role === 'user' ? 'user' : 'assistant');
    const avatarText = msg.role === 'user' ? '我' : 'AI';
    const roleLabel = messageMetaLabel(msg.role);
    const timeText = msg.created_at ? u.fmtTime(msg.created_at) : u.fmtTime(new Date());

    wrap.innerHTML =
      '<div class="avatar">' + avatarText + '</div>' +
      '<div class="msg-body">' +
        '<div class="msg-meta"><span>' + roleLabel + '</span><span>' + timeText + '</span><span data-role="latency"></span><span data-role="flag"></span></div>' +
        '<div class="bubble"></div>' +
      '</div>';

    const refs = {
      root: wrap,
      bubble: wrap.querySelector('.bubble'),
      latency: wrap.querySelector('[data-role="latency"]'),
      flag: wrap.querySelector('[data-role="flag"]')
    };
    refs.bubble.innerHTML = msg.role === 'user'
      ? esc(msg.content || '').replace(/\n/g, '<br>')
      : u.mdToHtml(msg.content || '');

    if (msg.latency_ms != null) refs.latency.textContent = '耗时 ' + u.fmtMs(msg.latency_ms);
    if (msg.citations && msg.citations.length) {
      refs.bubble.insertAdjacentHTML('afterend', citationsHtml(msg.citations));
    }
    return refs;
  }

  function appendMessage(msg) {
    const refs = createMessageEl(msg);
    el('messages').appendChild(refs.root);
    el('chat-empty').classList.add('hidden');
    scrollBottom(true);
    return refs;
  }

  function appendStreamingAssistant() {
    const wrap = document.createElement('div');
    wrap.className = 'msg assistant';
    wrap.innerHTML =
      '<div class="avatar">AI</div>' +
      '<div class="msg-body">' +
        '<div class="msg-meta"><span>助手</span><span>' + u.fmtTime(new Date()) + '</span><span data-role="latency"></span><span data-role="flag"></span></div>' +
        '<div class="bubble"><span class="typing"><i></i><i></i><i></i></span></div>' +
      '</div>';
    el('messages').appendChild(wrap);
    el('chat-empty').classList.add('hidden');
    scrollBottom(true);
    return {
      root: wrap,
      bubble: wrap.querySelector('.bubble'),
      latency: wrap.querySelector('[data-role="latency"]'),
      flag: wrap.querySelector('[data-role="flag"]'),
      citationsAdded: false
    };
  }

  function renderAnswer() {
    if (!state.currentAssistant) return;
    const stick = nearBottom();
    const html = state.answer ? u.mdToHtml(state.answer) : '<span class="typing"><i></i><i></i><i></i></span>';
    state.currentAssistant.bubble.innerHTML = html;
    if (stick) scrollBottom(true);
  }

  function scheduleAnswerRender() {
    if (state.renderTimer) return;
    state.renderTimer = setTimeout(function () {
      state.renderTimer = null;
      renderAnswer();
    }, 55);
  }

  function addCitationsToAssistant(citations) {
    if (!state.currentAssistant || !citations || !citations.length) return;
    if (state.currentAssistant.citationsAdded) return;
    const stick = nearBottom();
    state.currentAssistant.citationsAdded = true;
    state.currentAssistant.bubble.insertAdjacentHTML('afterend', citationsHtml(citations));
    if (stick) scrollBottom(true);
  }

  function finishAssistant(opts) {
    opts = opts || {};
    if (!state.currentAssistant) return;
    if (state.renderTimer) { clearTimeout(state.renderTimer); state.renderTimer = null; }
    const stick = nearBottom();
    state.answer = opts.aborted && !state.answer ? '（已停止生成）' : state.answer;
    state.currentAssistant.bubble.innerHTML = u.mdToHtml(state.answer || '（无内容）');
    if (opts.fallback) state.currentAssistant.bubble.classList.add('fallback');
    if (opts.latency != null) state.currentAssistant.latency.textContent = '耗时 ' + u.fmtMs(opts.latency);
    let flag = '';
    if (opts.fallback) flag = '<span class="badge amber">兜底回答</span>';
    else if (opts.aborted) flag = '<span class="badge amber">已停止</span>';
    else if (opts.error) flag = '<span class="badge red">生成失败</span>';
    state.currentAssistant.flag.innerHTML = flag;
    if (stick) scrollBottom(true);
  }

  /* ---------------- 检索链路 ---------------- */

  function resetNodes() {
    state.nodes = NODES.map(function (n) {
      return { key: n.key, label: n.label, desc: n.desc, state: 'pending', startedAt: null, time: null, detail: null };
    });
    state.summary = {};
    state.t0 = performance.now();
    state.firstDeltaAt = null;
    state.chars = 0;
    renderPipeline();
    renderMeta();
    setCurrent('—', '');
    setBadge('pipe-state', '运行中', 'teal');
  }

  function nodeByKey(key) {
    for (let i = 0; i < state.nodes.length; i++) if (state.nodes[i].key === key) return state.nodes[i];
    return null;
  }

  function startNode(key) {
    const n = nodeByKey(key);
    if (!n || n.state === 'active' || n.state === 'done') return;
    n.state = 'active';
    n.startedAt = performance.now();
    renderPipeline();
    setCurrent(n.label, '0 ms');
  }

  function finishNode(key, detail, forceState) {
    const n = nodeByKey(key);
    if (!n || n.state === 'done') return;
    if (!n.startedAt) n.startedAt = state.t0;
    n.state = forceState || 'done';
    n.time = performance.now() - n.startedAt;
    if (detail !== undefined && detail !== null) n.detail = detail;
    renderPipeline();
    const active = state.nodes.filter(function (x) { return x.state === 'active'; })[0];
    setCurrent(active ? active.label : (state.busy ? '整理中…' : '—'), active ? u.fmtMs(performance.now() - active.startedAt) : '');
  }

  function detailHtml(n) {
    const d = n.detail;
    if (!d) return '';
    if (typeof d === 'string') return esc(d);
    const parts = [];
    if (d.route_times && d.route_times.length) {
      parts.push(d.route_times.map(function (r) {
        return '<span class="route">' + esc(r.route) + ' <b>' + u.fmtMs(r.ms) + '</b></span>';
      }).join(''));
    }
    if (d.routes && d.routes.length) {
      parts.push('<span class="route">路数 <b>' + esc(d.routes.join(' / ')) + '</b></span>');
    }
    if (d.candidate_count != null) parts.push('<span class="route">候选 <b>' + esc(d.candidate_count) + '</b></span>');
    if (d.reranked_count != null) parts.push('<span class="route">重排入上下文 <b>' + esc(d.reranked_count) + '</b></span>');
    if (d.degraded_routes && d.degraded_routes.length) {
      parts.push('<span class="route" style="color:var(--amber)">降级 <b>' + esc(d.degraded_routes.join(', ')) + '</b></span>');
    }
    return parts.join('');
  }

  function nodeTimeText(n) {
    if (n.state === 'active') return u.fmtMs(performance.now() - n.startedAt);
    if (n.time != null) return u.fmtMs(n.time);
    return '';
  }

  function renderPipeline() {
    const ol = el('pipeline');
    if (!ol) return;
    ol.innerHTML = state.nodes.map(function (n) {
      const check = n.state === 'done'
        ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 5 5L20 7"/></svg>'
        : '';
      return '<li class="' + n.state + '">' +
        '<span class="node-dot">' + check + '</span>' +
        '<div class="node-main"><span class="node-name">' + esc(n.label) + '</span>' +
          '<span class="node-time" data-node-time="' + n.key + '">' + nodeTimeText(n) + '</span></div>' +
        (n.detail ? '<div class="node-detail" data-node-detail="' + n.key + '">' + detailHtml(n) + '</div>' : '') +
      '</li>';
    }).join('');
  }

  function setCurrent(label, elapsed) {
    el('pipe-current').textContent = label || '—';
    el('pipe-elapsed').textContent = elapsed || '';
  }

  function renderMeta() {
    const box = el('pipe-meta');
    if (!box) return;
    const s = state.summary;
    const rows = [];
    if (state.sessionId) rows.push(['会话', shortId(state.sessionId)]);
    if (s.candidateCount != null) rows.push(['检索候选', String(s.candidateCount)]);
    if (s.reranked != null) rows.push(['重排入上下文', String(s.reranked)]);
    if (s.degraded && s.degraded.length) rows.push(['降级路数', s.degraded.join(', ')]);
    if (s.ttft != null) rows.push(['首字延迟 TTFT', u.fmtMs(s.ttft)]);
    if (s.latency != null) rows.push(['端到端耗时', u.fmtMs(s.latency)]);
    if (s.tokens != null) rows.push(['Token 用量', String(s.tokens)]);
    box.innerHTML = rows.map(function (r) {
      return '<div class="kv"><span>' + esc(r[0]) + '</span><b>' + esc(r[1]) + '</b></div>';
    }).join('');
  }

  function tick() {
    const active = state.nodes.filter(function (n) { return n.state === 'active'; })[0];
    if (!active) return;
    const t = document.querySelector('[data-node-time="' + active.key + '"]');
    const elapsed = performance.now() - active.startedAt;
    if (t) t.textContent = u.fmtMs(elapsed);
    setCurrent(active.label, u.fmtMs(elapsed));
    if (active.key === 'generate' && state.currentAssistant) {
      const detail = document.querySelector('[data-node-detail="generate"]');
      if (!detail) {
        const li = document.querySelector('[data-node-time="generate"]');
        if (li) li.closest('li').insertAdjacentHTML('beforeend', '<div class="node-detail" data-node-detail="generate">已生成 ' + state.chars + ' 字</div>');
      } else {
        detail.textContent = '已生成 ' + state.chars + ' 字';
      }
    }
  }

  function startTick() {
    stopTick();
    state.tickTimer = setInterval(tick, 130);
  }

  function stopTick() {
    if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = null; }
  }

  /* ---------------- 生成生命周期 ---------------- */

  function startGeneration() {
    state.busy = true;
    state.answer = '';
    state.summary = {};
    state.firstDeltaAt = null;
    state.chars = 0;
    resetNodes();
    startNode('connect');
    setBadge('chat-status', '正在检索', 'teal');
    el('send-btn').disabled = true;
    el('chat-input').disabled = true;
    el('stop-btn').hidden = false;
    startTick();
  }

  function endGeneration() {
    state.busy = false;
    state.controller = null;
    state.sim = null;
    el('send-btn').disabled = false;
    el('chat-input').disabled = false;
    el('stop-btn').hidden = true;
    stopTick();
    const active = state.nodes.filter(function (n) { return n.state === 'active'; })[0];
    if (active) setCurrent(active.label, u.fmtMs(performance.now() - active.startedAt));
  }

  function handleDelta(text) {
    if (!text) return;
    if (state.firstDeltaAt == null) state.firstDeltaAt = performance.now();
    state.answer += text;
    state.chars += text.length;
    if (state.summary.ttft == null) state.summary.ttft = state.firstDeltaAt - state.t0;
    scheduleAnswerRender();
  }

  function handleCitations(citations) {
    addCitationsToAssistant(citations);
  }

  function handleStage(key, status, detail) {
    if (status === 'active') { startNode(key); return; }
    if (status === 'done') {
      finishNode(key, detail);
      const n = nodeByKey(key);
      if (key === 'generate' && n && n.time != null) {
        n.detail = '生成 ' + state.chars + ' 字';
        renderPipeline();
      }
      if (key === 'retrieval' && detail && typeof detail === 'object') {
        state.summary.candidateCount = detail.candidate_count;
        state.summary.reranked = detail.reranked_count;
        state.summary.degraded = detail.degraded_routes || [];
        renderMeta();
      }
      if (key === 'citations' && detail) {
        state.summary.citations = detail;
      }
    }
  }

  function finalizeDone(data) {
    if (!state.busy) return;
    data = data || {};
    const latency = data.latency_ms != null ? data.latency_ms : Math.round(performance.now() - state.t0);
    state.summary.latency = latency;
    if (state.summary.ttft == null && state.firstDeltaAt != null) state.summary.ttft = state.firstDeltaAt - state.t0;
    if (data.usage) state.summary.tokens = data.usage.total_tokens;
    if (data.session_id) {
      state.sessionId = data.session_id;
      updateSessionTitle();
    }
    // 若服务端未发送 citations 事件，仍有节点停留在 active，收尾时统一结束
    state.nodes.forEach(function (n) {
      if (n.state === 'active') {
        n.state = 'done';
        n.time = performance.now() - n.startedAt;
      }
    });
    renderPipeline();
    finishNode('done');
    renderMeta();

    if (state.currentAssistant) {
      // 兜底或失败时也补齐引用
      finishAssistant({
        latency: latency,
        fallback: !!data.fallback,
        fallbackReason: data.fallback_reason
      });
      if (data.fallback && data.fallback_reason) {
        state.currentAssistant.flag.innerHTML += ' <span class="faint" style="font-size:10px">' + esc(FALLBACK_TEXT[data.fallback_reason] || data.fallback_reason) + '</span>';
      }
    }
    setBadge('chat-status', data.fallback ? '兜底回答' : '已完成', data.fallback ? 'amber' : 'green');
    setBadge('pipe-state', '已完成', 'green');
    setCurrent('—', '');
    endGeneration();
    scrollBottom(false);
  }

  function failGeneration(message) {
    if (!state.busy) return;
    const active = state.nodes.filter(function (n) { return n.state === 'active'; })[0];
    if (active) {
      active.state = 'failed';
      active.time = performance.now() - active.startedAt;
      renderPipeline();
    }
    if (state.currentAssistant) {
      state.currentAssistant.bubble.classList.add('fallback');
      if (!state.answer) {
        state.currentAssistant.bubble.innerHTML = '<span class="muted">生成失败：' + esc(message || '未知错误') + '</span>';
      }
      finishAssistant({ error: true, latency: performance.now() - state.t0 });
    }
    setBadge('chat-status', '生成失败', 'red');
    setBadge('pipe-state', '失败', 'red');
    setCurrent('—', '');
    RAG.ui.toast(message || '生成失败', 'error');
    endGeneration();
  }

  function abortGeneration() {
    if (!state.busy) return;
    if (state.controller) { try { state.controller.abort(); } catch (e) { /* ignore */ } }
    if (state.sim) { try { state.sim.abort(); } catch (e) { /* ignore */ } }
    const active = state.nodes.filter(function (n) { return n.state === 'active'; })[0];
    if (active) {
      active.state = 'aborted';
      active.time = performance.now() - active.startedAt;
      renderPipeline();
    }
    if (state.currentAssistant) {
      finishAssistant({ aborted: true, latency: performance.now() - state.t0 });
    }
    setBadge('chat-status', '已停止', 'amber');
    setBadge('pipe-state', '已停止', 'amber');
    setCurrent('—', '');
    endGeneration();
    RAG.ui.toast('已停止生成', 'warn');
  }

  /* ---------------- 发送 ---------------- */

  function updateSessionTitle() {
    const title = state.historyTitle || '';
    const label = state.sessionId
      ? (title || shortId(state.sessionId))
      : '未建立';
    el('session-title').innerHTML = '当前会话：<b>' + esc(label) + '</b>';
  }

  async function send(question) {
    if (state.busy) return;
    question = String(question || '').trim();
    if (!question) { RAG.ui.toast('请输入问题', 'warn'); return; }
    if (question.length > 1000) { RAG.ui.toast('问题长度需在 1~1000 字符内', 'warn'); return; }

    appendMessage({ role: 'user', content: question, created_at: new Date().toISOString() });
    el('chat-input').value = '';
    resizeInput();
    state.currentAssistant = appendStreamingAssistant();
    startGeneration();

    if (state.mode === 'demo') {
      state.sim = RAG.demo.simulateChat(question, {
        onStage: handleStage,
        onDelta: handleDelta,
        onCitations: handleCitations,
        onDone: function (data) {
          state.historyTitle = state.historyTitle || '云南漫游 · 当前会话';
          finalizeDone(data);
        }
      });
      return;
    }

    const ctrl = new AbortController();
    state.controller = ctrl;
    const payload = { question: question };
    if (state.sessionId) payload.session_id = state.sessionId;

    try {
      await api.chatStream(payload, function (evt, data) {
        if (evt === '__open__') {
          finishNode('connect');
          startNode('retrieval');
          return;
        }
        if (evt === 'meta') {
          finishNode('retrieval', data.retrieval || null);
          if (data.retrieval) {
            state.summary.candidateCount = data.retrieval.candidate_count;
            state.summary.reranked = data.retrieval.reranked_count;
            state.summary.degraded = data.retrieval.degraded_routes || [];
            renderMeta();
          }
          if (data.session_id) { state.sessionId = data.session_id; updateSessionTitle(); }
          startNode('generate');
          return;
        }
        if (evt === 'delta') {
          handleDelta(data.content || '');
          return;
        }
        if (evt === 'citations') {
          handleStage('generate', 'done');
          startNode('citations');
          handleCitations(data.citations || []);
          finishNode('citations', ((data.citations || []).length) + ' 条引用');
          startNode('done');
          return;
        }
        if (evt === 'done') {
          finalizeDone(data);
          return;
        }
        if (evt === 'error') {
          failGeneration(data.message || '生成失败');
        }
      }, ctrl.signal);
      if (state.busy && !ctrl.signal.aborted) failGeneration('流式连接中断，未收到完成事件');
    } catch (e) {
      if (ctrl.signal.aborted) return;
      failGeneration(e && e.message ? e.message : '请求失败');
    }
  }

  /* ---------------- 历史会话 ---------------- */

  function renderHistory(messages, title) {
    const list = (messages || []).slice(-3);
    if (!list.length) return false;
    el('messages').innerHTML = '';
    list.forEach(function (m) {
      const refs = createMessageEl({
        role: m.role,
        content: m.content,
        citations: m.citations,
        latency_ms: m.latency_ms,
        created_at: m.created_at
      });
      el('messages').appendChild(refs.root);
    });
    state.hasHistory = true;
    const note = el('history-note');
    note.classList.remove('hidden');
    el('history-label').textContent = '上次会话「' + (title || '未命名') + '」· 最近 ' + list.length + ' 条';
    el('chat-empty').classList.add('hidden');
    scrollBottom(true);
    return true;
  }

  async function loadHistory() {
    if (state.mode === 'live') {
      try {
        const sessions = await api.get('/sessions', { page: 1, page_size: 1, sort: 'updated_at:desc' });
        if (sessions.items && sessions.items.length) {
          const s = sessions.items[0];
          const msgs = await api.get('/sessions/' + encodeURIComponent(s.id) + '/messages', { page: 1, page_size: 3, order: 'desc' });
          const list = (msgs.items || []).slice().reverse();
          state.sessionId = s.id;
          state.historySessionId = s.id;
          state.historyTitle = s.title || '';
          updateSessionTitle();
          if (renderHistory(list, s.title)) return;
        }
        state.sessionId = null;
        updateSessionTitle();
        return;
      } catch (e) {
        RAG.ui.toast('历史会话加载失败，展示演示记录', 'warn');
      }
    }

    // 演示历史
    const h = RAG.demo.historySession;
    state.historyTitle = h.title;
    state.sessionId = h.session_id;
    state.historySessionId = h.session_id;
    updateSessionTitle();
    renderHistory(h.messages, h.title);
  }

  function resetChat(keepHistory) {
    el('messages').innerHTML = '';
    el('chat-empty').classList.remove('hidden');
    if (!keepHistory) {
      el('history-note').classList.add('hidden');
      state.hasHistory = false;
    }
    state.answer = '';
    state.currentAssistant = null;
    state.summary = {};
    state.nodes = [];
    renderPipeline();
    renderMeta();
    setCurrent('—', '');
    setBadge('pipe-state', '待运行', '');
    setBadge('chat-status', '空闲', '');
  }

  async function newSession() {
    if (state.busy) abortGeneration();
    resetChat(false);
    state.sessionId = null;
    state.historySessionId = null;
    state.historyTitle = '';
    updateSessionTitle();
    el('chat-input').focus();
    RAG.ui.toast('已开启新会话', 'success');
  }

  async function clearHistory() {
    if (state.busy) { RAG.ui.toast('请先停止当前生成', 'warn'); return; }
    if (!state.hasHistory && !state.historySessionId) {
      RAG.ui.toast('暂无历史会话可清除', 'warn');
      return;
    }
    const ok = window.confirm('清空上一次会话的历史记录？服务端会话及其消息将被删除，操作不可恢复。');
    if (!ok) return;
    const target = state.historySessionId;
    if (state.mode === 'live' && target) {
      try {
        await api.del('/sessions/' + encodeURIComponent(target));
      } catch (e) {
        if (e.status !== 404) {
          RAG.ui.toast(e.message || '清除失败', 'error');
          return;
        }
      }
    } else if (target === RAG.demo.historySession.session_id) {
      RAG.demo.historySession.messages = [];
    }
    state.hasHistory = false;
    state.historySessionId = null;
    state.sessionId = null;
    state.historyTitle = '';
    resetChat(false);
    updateSessionTitle();
    RAG.ui.toast('历史会话已清空', 'success');
  }

  /* ---------------- 交互 ---------------- */

  function resizeInput() {
    const ta = el('chat-input');
    ta.style.height = 'auto';
    ta.style.height = Math.min(120, ta.scrollHeight) + 'px';
  }

  function bind() {
    el('chat-form').addEventListener('submit', function (e) {
      e.preventDefault();
      if (state.busy) return;
      send(el('chat-input').value);
    });
    el('chat-input').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        if (!state.busy) send(el('chat-input').value);
      }
    });
    el('chat-input').addEventListener('input', resizeInput);
    el('stop-btn').addEventListener('click', abortGeneration);
    el('new-session').addEventListener('click', newSession);
    el('clear-history').addEventListener('click', clearHistory);
    el('history-clear').addEventListener('click', clearHistory);
  }

  async function boot() {
    state.mode = await RAG.layout.ready;
    state.nodes = NODES.map(function (n) {
      return { key: n.key, label: n.label, desc: n.desc, state: 'pending', startedAt: null, time: null, detail: null };
    });
    renderPipeline();
    bind();
    loadHistory();
    if (state.mode !== 'live' && !sessionStorage.getItem('rag_demo_notice')) {
      sessionStorage.setItem('rag_demo_notice', '1');
      RAG.ui.toast('后端未连接或未授权，当前为离线演示；可在左下角配置接口与 Token', 'warn', 4800);
    }
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
