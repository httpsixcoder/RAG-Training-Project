/* =========================================================
   旅游 RAG 前端 · 公共客户端
   - REST 封装（统一 {code,message,data} 约定）
   - XHR 上传进度 / SSE 流式解析 / 文件下载
   - 连接状态探测与本地设置
   - 轻量工具函数（无第三方依赖）
   ========================================================= */
(function (global) {
  'use strict';

  const RAG = global.RAG || (global.RAG = {});

  const LS = {
    base: 'rag_api_base',
    token: 'rag_api_token',
    demo: 'rag_force_demo'
  };
  const DEFAULT_BASE = 'http://localhost:8000';

  const state = {
    base: (localStorage.getItem(LS.base) || DEFAULT_BASE).replace(/\/+$/, ''),
    token: localStorage.getItem(LS.token) || '',
    forceDemo: localStorage.getItem(LS.demo) === '1',
    /** unknown | live | auth | demo */
    mode: 'unknown'
  };

  class ApiError extends Error {
    constructor(message, code, status, payload) {
      super(message || '请求失败');
      this.name = 'ApiError';
      this.code = code || 0;
      this.status = status || 0;
      this.payload = payload || null;
    }
  }

  function apiBase() {
    return /\/api\/v\d+$/.test(state.base) ? state.base : state.base + '/api/v1';
  }

  function url(path, params) {
    let u = /^https?:/i.test(path) ? path : apiBase() + (path.startsWith('/') ? path : '/' + path);
    if (params) {
      const q = new URLSearchParams();
      Object.keys(params).forEach(function (k) {
        const v = params[k];
        if (v !== undefined && v !== null && v !== '') q.append(k, v);
      });
      const qs = q.toString();
      if (qs) u += (u.indexOf('?') >= 0 ? '&' : '?') + qs;
    }
    return u;
  }

  function headers(json) {
    const h = { Accept: 'application/json' };
    if (json) h['Content-Type'] = 'application/json; charset=utf-8';
    if (state.token) h['Authorization'] = 'Bearer ' + state.token;
    return h;
  }

  function withTimeout(signal, ms) {
    const ctrl = new AbortController();
    const timer = setTimeout(function () { ctrl.abort(new ApiError('请求超时', 0, 0, null)); }, ms || 20000);
    function abortFromOuter() { clearTimeout(timer); ctrl.abort(signal.reason || new ApiError('请求已取消', 0, 0, null)); }
    if (signal) {
      if (signal.aborted) abortFromOuter();
      else signal.addEventListener('abort', abortFromOuter, { once: true });
    }
    return { signal: ctrl.signal, cleanup: function () { clearTimeout(timer); if (signal) signal.removeEventListener('abort', abortFromOuter); } };
  }

  function normalizeError(resp, payload) {
    return new ApiError(
      (payload && payload.message) || 'HTTP ' + resp.status + ' 请求失败',
      payload && payload.code != null ? payload.code : resp.status,
      resp.status,
      payload
    );
  }

  async function request(path, opts) {
    opts = opts || {};
    if (state.forceDemo) throw new ApiError('当前为离线演示模式', 0, 0, null);
    const wt = withTimeout(opts.signal, opts.timeout);
    let resp;
    try {
      resp = await fetch(url(path, opts.params), {
        method: opts.method || 'GET',
        headers: headers(opts.body !== undefined),
        body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
        signal: wt.signal
      });
    } catch (e) {
      if (e instanceof ApiError) throw e;
      throw new ApiError('无法连接后端服务，已切换离线演示', 0, 0, null);
    } finally {
      wt.cleanup();
    }
    let payload = null;
    try { payload = await resp.json(); } catch (e) { /* 非 JSON */ }
    if (!resp.ok) throw normalizeError(resp, payload);
    if (payload && payload.code !== 0) throw normalizeError(resp, payload);
    return payload ? payload.data : null;
  }

  const api = {
    state: state,
    ApiError: ApiError,
    base: apiBase,

    get: function (path, params, opts) {
      return request(path, Object.assign({}, opts, { params: params }));
    },
    post: function (path, body, opts) {
      return request(path, Object.assign({}, opts, { method: 'POST', body: body || {} }));
    },
    put: function (path, body, opts) {
      return request(path, Object.assign({}, opts, { method: 'PUT', body: body || {} }));
    },
    del: function (path, body, opts) {
      return request(path, Object.assign({}, opts, { method: 'DELETE', body: body }));
    },

    /** multipart 上传，带网络层进度（0~100） */
    upload: function (path, formData, opts) {
      opts = opts || {};
      if (state.forceDemo) return Promise.reject(new ApiError('当前为离线演示模式', 0, 0, null));
      return new Promise(function (resolve, reject) {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', url(path));
        xhr.timeout = opts.timeout || 120000;
        if (state.token) xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
        xhr.upload.onprogress = function (e) {
          if (e.lengthComputable && opts.onProgress) opts.onProgress(Math.round((e.loaded / e.total) * 100));
        };
        xhr.onload = function () {
          let payload = null;
          try { payload = JSON.parse(xhr.responseText); } catch (e) { /* ignore */ }
          if (xhr.status >= 200 && xhr.status < 300) {
            if (payload && payload.code !== 0) reject(normalizeError({ status: xhr.status }, payload));
            else resolve(payload ? payload.data : null);
          } else {
            reject(normalizeError({ status: xhr.status }, payload));
          }
        };
        xhr.onerror = function () { reject(new ApiError('网络错误，无法连接后端服务', 0, 0, null)); };
        xhr.ontimeout = function () { reject(new ApiError('上传超时', 0, 0, null)); };
        xhr.onabort = function () { reject(new ApiError('已取消上传', 0, 0, null)); };
        if (opts.signal) {
          if (opts.signal.aborted) { xhr.abort(); return; }
          opts.signal.addEventListener('abort', function () { xhr.abort(); }, { once: true });
        }
        xhr.send(formData);
      });
    },

    /** 下载二进制（带鉴权头），触发浏览器保存 */
    download: async function (path, fallbackName, params) {
      if (state.forceDemo) throw new ApiError('当前为离线演示模式', 0, 0, null);
      const resp = await fetch(url(path, params), { headers: headers(false) });
      if (!resp.ok) {
        let payload = null;
        try { payload = await resp.json(); } catch (e) { /* ignore */ }
        throw normalizeError(resp, payload);
      }
      const blob = await resp.blob();
      let name = fallbackName || 'download.csv';
      const cd = resp.headers.get('Content-Disposition') || '';
      const m = /filename\*?=(?:UTF-8''|")?([^";]+)/i.exec(cd);
      if (m) { try { name = decodeURIComponent(m[1].replace(/"/g, '')); } catch (e) { name = m[1]; } }
      downloadBlob(blob, name);
    },

    /**
     * SSE 流式提问：POST /chat/stream
     * onEvent(eventName, data)，返回 fetch Response 供外部 aborted 判断
     */
    chatStream: async function (payload, onEvent, signal) {
      if (state.forceDemo) throw new ApiError('当前为离线演示模式', 0, 0, null);
      const resp = await fetch(url('/chat/stream'), {
        method: 'POST',
        headers: headers(true),
        body: JSON.stringify(payload),
        signal: signal
      });
      if (!resp.ok) {
        let errPayload = null;
        try { errPayload = await resp.json(); } catch (e) { /* ignore */ }
        throw normalizeError(resp, errPayload);
      }
      if (!resp.body) throw new ApiError('浏览器不支持流式响应', 0, 0, null);

      const reader = resp.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let started = false;
      if (onEvent) onEvent('__open__', null);

      function emitFrame(frame) {
        if (!frame || frame.charAt(0) === ':') return;
        let event = 'message';
        const dataLines = [];
        frame.split(/\r?\n/).forEach(function (line) {
          if (line.indexOf('event:') === 0) event = line.slice(6).trim();
          else if (line.indexOf('data:') === 0) dataLines.push(line.slice(5).replace(/^ /, ''));
        });
        if (!dataLines.length) return;
        let data = null;
        try { data = JSON.parse(dataLines.join('\n')); } catch (e) { return; }
        started = true;
        if (onEvent) onEvent(event, data);
      }

      while (true) {
        const r = await reader.read();
        if (r.done) break;
        buffer += decoder.decode(r.value, { stream: true });
        let idx;
        while ((idx = buffer.search(/\r?\n\r?\n/)) >= 0) {
          const frame = buffer.slice(0, idx);
          buffer = buffer.slice(idx + (buffer.slice(idx, idx + 2) === '\r\n' ? 4 : 2));
          emitFrame(frame);
        }
      }
      if (buffer.trim()) emitFrame(buffer);
      return started;
    },

    /** 探测连接：live / auth / demo */
    probe: async function () {
      if (state.forceDemo) {
        state.mode = 'demo';
        return state.mode;
      }
      try {
        await request('/knowledge-groups', { params: { page: 1, page_size: 1 }, timeout: 5000 });
        state.mode = 'live';
      } catch (e) {
        if (e && (e.status === 401 || e.status === 403)) state.mode = 'auth';
        else state.mode = 'demo';
      }
      return state.mode;
    },

    configure: function (cfg) {
      if (cfg.base !== undefined) {
        state.base = String(cfg.base || DEFAULT_BASE).trim().replace(/\/+$/, '');
        localStorage.setItem(LS.base, state.base);
      }
      if (cfg.token !== undefined) {
        state.token = String(cfg.token || '').trim();
        localStorage.setItem(LS.token, state.token);
      }
      if (cfg.forceDemo !== undefined) {
        state.forceDemo = !!cfg.forceDemo;
        localStorage.setItem(LS.demo, state.forceDemo ? '1' : '0');
      }
    }
  };

  /* ================= 工具函数 ================= */

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtSize(bytes) {
    if (!bytes && bytes !== 0) return '—';
    const units = ['B', 'KB', 'MB', 'GB'];
    let v = Number(bytes);
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return (i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : 1)) + ' ' + units[i];
  }

  function fmtMs(ms) {
    if (ms == null || isNaN(ms)) return '—';
    if (ms < 1000) return Math.round(ms) + ' ms';
    return (ms / 1000).toFixed(ms < 10000 ? 2 : 1) + ' s';
  }

  function fmtDuration(ms) {
    if (ms == null || isNaN(ms)) return '—';
    const total = Math.max(0, Math.floor(ms / 1000));
    const m = Math.floor(total / 60);
    const s = total % 60;
    if (m > 0) return m + ' 分 ' + String(s).padStart(2, '0') + ' 秒';
    return (ms / 1000).toFixed(1) + ' 秒';
  }

  function toDate(v) {
    if (!v) return null;
    const d = v instanceof Date ? v : new Date(v);
    return isNaN(d.getTime()) ? null : d;
  }

  function fmtTime(v) {
    const d = toDate(v);
    if (!d) return '—';
    return d.toLocaleTimeString('zh-CN', { hour12: false });
  }

  function fmtDateTime(v) {
    const d = toDate(v);
    if (!d) return '—';
    return d.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function timeAgo(v) {
    const d = toDate(v);
    if (!d) return '';
    const diff = Date.now() - d.getTime();
    if (diff < 60000) return '刚刚';
    if (diff < 3600000) return Math.floor(diff / 60000) + ' 分钟前';
    if (diff < 86400000) return Math.floor(diff / 3600000) + ' 小时前';
    return Math.floor(diff / 86400000) + ' 天前';
  }

  function pct(v, digits) {
    if (v == null || isNaN(v)) return '—';
    return (Number(v) * 100).toFixed(digits == null ? 1 : digits) + '%';
  }

  function uid(prefix) {
    return (prefix || 'id') + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
  }

  /** 极简 Markdown → HTML（先转义，安全渲染） */
  function mdToHtml(src) {
    if (!src) return '';
    let text = escapeHtml(src);
    const codes = [];
    text = text.replace(/```([\s\S]*?)```/g, function (_, code) {
      codes.push('<pre><code>' + code.replace(/^\n+|\n+$/g, '') + '</code></pre>');
      return '\u0000CODE' + (codes.length - 1) + '\u0000';
    });
    text = text.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    text = text.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    // 图片：仅渲染 http(s) 地址（MinIO 已转存），避免相对路径/data: 注入
    text = text.replace(/!\[([^\]\n]*)\]\((https?:\/\/[^)\s]+)\)/g, function (_, alt, url) {
      return '<img class="msg-img" src="' + url + '" alt="' + alt + '" loading="lazy" decoding="async">';
    });
    text = text.replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');

    const lines = text.split('\n');
    const out = [];
    let para = [];
    let list = null;

    function flushPara() {
      if (para.length) { out.push('<p>' + para.join('<br>') + '</p>'); para = []; }
    }
    function flushList() {
      if (list) { out.push('<' + list.type + '>' + list.items.map(function (i) { return '<li>' + i + '</li>'; }).join('') + '</' + list.type + '>'); list = null; }
    }

    lines.forEach(function (raw) {
      const line = raw.replace(/\s+$/, '');
      if (!line.trim()) { flushPara(); flushList(); return; }
      if (/^###\s+/.test(line)) { flushPara(); flushList(); out.push('<h3>' + line.replace(/^###\s+/, '') + '</h3>'); return; }
      if (/^##\s+/.test(line)) { flushPara(); flushList(); out.push('<h2>' + line.replace(/^##\s+/, '') + '</h2>'); return; }
      if (/^#\s+/.test(line)) { flushPara(); flushList(); out.push('<h1>' + line.replace(/^#\s+/, '') + '</h1>'); return; }
      if (/^>\s?/.test(line)) { flushPara(); flushList(); out.push('<blockquote>' + line.replace(/^>\s?/, '') + '</blockquote>'); return; }
      const ul = /^[-*]\s+(.*)$/.exec(line);
      const ol = /^\d+[.)]\s+(.*)$/.exec(line);
      if (ul || ol) {
        flushPara();
        const type = ul ? 'ul' : 'ol';
        if (!list || list.type !== type) { flushList(); list = { type: type, items: [] }; }
        list.items.push((ul || ol)[1]);
        return;
      }
      if (/^\u0000CODE\d+\u0000$/.test(line)) { flushPara(); flushList(); out.push(line); return; }
      if (/^<img class="msg-img"/.test(line)) { flushPara(); flushList(); out.push(line); return; }
      flushList();
      para.push(line);
    });
    flushPara();
    flushList();
    return out.join('').replace(/\u0000CODE(\d+)\u0000/g, function (_, i) { return codes[Number(i)] || ''; });
  }

  /** RFC4180 简易 CSV 解析（兼容 BOM 与引号换行） */
  function parseCSV(text) {
    let s = String(text || '').replace(/^﻿/, '');
    const rows = [];
    let row = [];
    let field = '';
    let inQuotes = false;
    for (let i = 0; i < s.length; i++) {
      const c = s[i];
      if (inQuotes) {
        if (c === '"') {
          if (s[i + 1] === '"') { field += '"'; i++; }
          else inQuotes = false;
        } else field += c;
      } else if (c === '"') {
        inQuotes = true;
      } else if (c === ',') {
        row.push(field); field = '';
      } else if (c === '\n' || c === '\r') {
        if (c === '\r' && s[i + 1] === '\n') i++;
        row.push(field); field = '';
        if (row.length > 1 || row[0].trim() !== '') rows.push(row);
        row = [];
      } else {
        field += c;
      }
    }
    row.push(field);
    if (row.length > 1 || (row[0] && row[0].trim() !== '')) rows.push(row);
    return rows;
  }

  function csvEscape(v) {
    const s = v == null ? '' : String(v);
    return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }

  function toCSV(headers, rows) {
    return '﻿' + [headers.map(csvEscape).join(',')].concat(rows.map(function (r) { return r.map(csvEscape).join(','); })).join('\r\n');
  }

  function downloadBlob(blob, filename) {
    const a = document.createElement('a');
    const href = URL.createObjectURL(blob);
    a.href = href;
    a.download = filename || 'download';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(href); a.remove(); }, 800);
  }

  function downloadText(filename, text, mime) {
    downloadBlob(new Blob([text], { type: (mime || 'text/csv') + ';charset=utf-8' }), filename);
  }

  function toast(message, type, ms) {
    let stack = document.querySelector('.toast-stack');
    if (!stack) {
      stack = document.createElement('div');
      stack.className = 'toast-stack';
      document.body.appendChild(stack);
    }
    const el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.innerHTML = '<span>' + escapeHtml(message) + '</span><button class="toast-close" aria-label="关闭">×</button>';
    stack.appendChild(el);
    const close = function () { el.remove(); };
    el.querySelector('.toast-close').addEventListener('click', close);
    setTimeout(close, ms || 3600);
  }

  function percentile(values, p) {
    const arr = values.filter(function (v) { return v != null && !isNaN(v); }).slice().sort(function (a, b) { return a - b; });
    if (!arr.length) return null;
    if (arr.length === 1) return arr[0];
    const pos = (arr.length - 1) * (p / 100);
    const base = Math.floor(pos);
    const rest = pos - base;
    return arr[base] + (arr[base + 1] != null ? rest * (arr[base + 1] - arr[base]) : 0);
  }

  function mean(values) {
    const arr = values.filter(function (v) { return v != null && !isNaN(v); });
    if (!arr.length) return null;
    return arr.reduce(function (a, b) { return a + b; }, 0) / arr.length;
  }

  RAG.api = api;
  RAG.util = {
    escapeHtml: escapeHtml,
    fmtSize: fmtSize,
    fmtMs: fmtMs,
    fmtDuration: fmtDuration,
    fmtTime: fmtTime,
    fmtDateTime: fmtDateTime,
    timeAgo: timeAgo,
    pct: pct,
    uid: uid,
    mdToHtml: mdToHtml,
    parseCSV: parseCSV,
    toCSV: toCSV,
    csvEscape: csvEscape,
    downloadBlob: downloadBlob,
    downloadText: downloadText,
    percentile: percentile,
    mean: mean
  };
  RAG.ui = { toast: toast };
})(window);
