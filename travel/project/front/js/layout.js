/* =========================================================
   公共布局：侧边导航 / 连接状态 / 设置弹窗
   ========================================================= */
(function (global) {
  'use strict';
  const RAG = global.RAG;
  const api = RAG.api;
  const esc = RAG.util.escapeHtml;

  const ICONS = {
    logo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18.5 9 9l4 5.5L16.5 10 21 18.5"/><circle cx="17.2" cy="5.8" r="1.8"/></svg>',
    upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4m0 0 4 4m-4-4L8 8"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/></svg>',
    chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a7.5 7.5 0 0 1-8 7.5 8.4 8.4 0 0 1-3.2-.6L4 20l1.6-4.4A7.3 7.3 0 0 1 4.5 12 7.5 7.5 0 0 1 12 4.5a7.5 7.5 0 0 1 9 7Z"/><path d="M8.5 12h.01M12 12h.01M15.5 12h.01"/></svg>',
    chart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20V10m5.3 10V4m5.4 16v-7m5.3 7V8"/><path d="M2.5 20h19"/></svg>',
    gear: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.11-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1.11 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34H9a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.55 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87V9a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1Z"/></svg>',
    check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 5 5L20 7"/></svg>',
    history: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/><path d="M12 8v4l3 2"/></svg>',
    inbox: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 13h4l2 3h4l2-3h4"/><path d="M5.5 5h13L21 13v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5L5.5 5Z"/></svg>'
  };

  const NAV = [
    { id: 'import', href: 'import.html', label: '文档导入', icon: ICONS.upload, hint: 'M1' },
    { id: 'chat', href: 'chat.html', label: '检索对话', icon: ICONS.chat, hint: 'M2' },
    { id: 'evaluate', href: 'evaluate.html', label: '评估看板', icon: ICONS.chart, hint: 'M7' },
    { id: 'eval-local', href: 'eval-local.html', label: '评估报告', icon: ICONS.chart, hint: 'RAGAS' }
  ];

  const MODE_TEXT = {
    live: { label: '已连接后端', sub: 'LIVE', dot: 'live' },
    auth: { label: '未授权 · 演示中', sub: 'AUTH', dot: 'err' },
    demo: { label: '离线演示模式', sub: 'DEMO', dot: 'demo' },
    unknown: { label: '检测中…', sub: '…', dot: '' }
  };

  let readyResolve;
  const ready = new Promise(function (resolve) { readyResolve = resolve; });

  function renderSidebar() {
    const page = document.body.getAttribute('data-page') || 'import';
    const aside = document.getElementById('app-sidebar');
    if (!aside) return;
    aside.innerHTML =
      '<div class="brand">' +
        '<div class="brand-mark">' + ICONS.logo + '</div>' +
        '<div class="brand-text"><h1>旅游 RAG</h1><p>Knowledge Console</p></div>' +
      '</div>' +
      '<p class="nav-label">工作台</p>' +
      '<nav class="nav">' +
        NAV.map(function (n) {
          return '<a class="nav-item' + (n.id === page ? ' active' : '') + '" href="' + n.href + '"' + (n.id === page ? ' aria-current="page"' : '') + '>' +
            n.icon + '<span>' + n.label + '</span><span class="nav-hint">' + n.hint + '</span></a>';
        }).join('') +
      '</nav>' +
      '<div class="sidebar-foot">' +
        '<button class="conn-chip" id="conn-chip" type="button" title="连接设置">' +
          '<span class="dot" id="conn-dot"></span>' +
          '<span id="conn-label">检测连接…</span>' +
          '<span class="conn-sub" id="conn-sub"></span>' +
        '</button>' +
        '<p class="sidebar-note">旅游 RAG 知识库管理台<br>前端原型 · 零外部依赖</p>' +
      '</div>';

    document.getElementById('conn-chip').addEventListener('click', openSettings);
  }

  function updateMode(mode) {
    const m = MODE_TEXT[mode] || MODE_TEXT.unknown;
    const dot = document.getElementById('conn-dot');
    const label = document.getElementById('conn-label');
    const sub = document.getElementById('conn-sub');
    if (dot) dot.className = 'dot ' + m.dot;
    if (label) label.textContent = m.label;
    if (sub) sub.textContent = m.sub;
    document.querySelectorAll('[data-mode-chip]').forEach(function (el) {
      el.innerHTML = '<span class="dot ' + m.dot + '"></span><span>' + m.label + '</span>';
    });
    try {
      global.dispatchEvent(new CustomEvent('rag:mode', { detail: mode }));
    } catch (e) { /* ignore */ }
  }

  function settingsDialog() {
    let dlg = document.getElementById('settings-dialog');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.className = 'modal';
    dlg.id = 'settings-dialog';
    dlg.innerHTML =
      '<div class="modal-head"><h3>连接设置</h3><button class="modal-close" type="button" data-close aria-label="关闭">×</button></div>' +
      '<div class="modal-body"><div class="setting-group">' +
        '<div class="field"><label for="set-base">后端地址</label><input class="input" id="set-base" placeholder="http://localhost:8000" autocomplete="off"></div>' +
        '<div class="field"><label for="set-token">访问令牌 Token</label><input class="input" id="set-token" type="password" placeholder="Bearer Token（管理员）" autocomplete="off"></div>' +
        '<label class="check"><input type="checkbox" id="set-demo"> 强制离线演示（不请求后端）</label>' +
        '<div class="setting-note">' +
          '接口前缀默认为 <code>/api/v1</code>，无需写入地址末尾。后端未启动、跨域受限或未授权时，页面自动使用内置演示数据，界面与流程保持完整。<br>' +
          '若以文件方式直接打开页面，建议改用本地静态服务器（例如在 <code>front/</code> 目录执行 <code>python -m http.server 5500</code>）以避免浏览器跨域限制。' +
        '</div>' +
      '</div></div>' +
      '<div class="modal-foot"><button class="btn ghost" type="button" data-close>取消</button><button class="btn primary" type="button" id="set-save">保存并重新加载</button></div>';
    document.body.appendChild(dlg);

    dlg.querySelectorAll('[data-close]').forEach(function (b) {
      b.addEventListener('click', function () { dlg.close(); });
    });
    dlg.querySelector('#set-save').addEventListener('click', function () {
      const base = dlg.querySelector('#set-base').value.trim();
      api.configure({
        base: base || 'http://localhost:8000',
        token: dlg.querySelector('#set-token').value.trim(),
        forceDemo: dlg.querySelector('#set-demo').checked
      });
      dlg.close();
      location.reload();
    });
    dlg.addEventListener('click', function (e) {
      if (e.target === dlg) dlg.close();
    });
    return dlg;
  }

  function openSettings() {
    const dlg = settingsDialog();
    dlg.querySelector('#set-base').value = api.state.base;
    dlg.querySelector('#set-token').value = api.state.token;
    dlg.querySelector('#set-demo').checked = api.state.forceDemo;
    if (typeof dlg.showModal === 'function') dlg.showModal();
    else dlg.setAttribute('open', '');
  }

  function boot() {
    renderSidebar();
    const chip = document.querySelector('[data-mode-chip]');
    if (chip) chip.innerHTML = '<span class="dot"></span><span>检测连接…</span>';
    api.probe().then(function (mode) {
      updateMode(mode);
      readyResolve(mode);
    });
  }

  RAG.layout = {
    ready: ready,
    openSettings: openSettings,
    updateMode: updateMode,
    icons: ICONS,
    badge: function (kind, label) { return '<span class="badge ' + (kind || '') + '">' + esc(label) + '</span>'; }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})(window);
