/**
 * 模型切换（自动 / 云端 / 本地）—— 归属 A。
 *
 * 引入：index.html 里放在 app.js 之后
 *   <script src="./assets/js/ai-mode.js" defer></script>
 *
 * 只调两个接口（GET/PUT /api/ai/mode）。**永远不许自己拼 base_url / api_key / model**，
 * 后端只认 auto / cloud / local 三个枚举，传别的字段会被 400。
 */
(function (global) {
  'use strict';

  var MODES = ['auto', 'cloud', 'local'];
  var LABELS = { auto: '自动', cloud: '云端', local: '本地' };
  var current = {
    mode: 'auto',
    effective: 'stub',
    model: '',
    reason: '',
    ai_enabled: false,
    loading: false,
    loaded: false,
    loadError: ''
  };

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function toast(text) {
    if (typeof global.notify === 'function') global.notify(text);
  }

  function requestMode(method, mode) {
    var options = {
      method: method,
      headers: { 'Accept': 'application/json' },
      cache: 'no-store'
    };
    if (method === 'PUT') {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify({ mode: mode });
    }
    return global.fetch('/api/ai/mode', options).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (body) {
        if (!response.ok) throw new Error(body && body.detail ? body.detail : '模式请求失败');
        if (!body || typeof body !== 'object') throw new Error('模式响应格式不正确');
        return body;
      });
    });
  }

  function applyState(body) {
    current.mode = MODES.indexOf(body.mode) !== -1 ? body.mode : (body.ai_enabled ? 'auto' : 'stub');
    current.effective = typeof body.effective === 'string' ? body.effective : 'stub';
    current.model = typeof body.model === 'string' ? body.model : '';
    current.reason = typeof body.reason === 'string' ? body.reason : '';
    current.ai_enabled = body.ai_enabled === true;
    current.loaded = true;
    current.loadError = '';
  }

  function badgeState(state) {
    if (state.loadError) return { tone: 'red', text: '模式状态读取失败' };
    if (!state.ai_enabled) return { tone: 'off', text: 'AI 已关闭' };
    if (state.mode === 'auto' && state.effective === 'local') {
      return { tone: 'yellow', text: '本地 · ' + (state.model || '模型未配置') + '（云端连不上）' };
    }
    if (state.mode === 'auto' && state.effective === 'cloud') {
      return { tone: 'green', text: '云端 · ' + (state.model || '模型未配置') };
    }
    if (state.mode === 'cloud' && state.reason) {
      return { tone: 'red', text: '云端不可用：' + state.reason };
    }
    if (state.mode === 'local' && state.reason) {
      return { tone: 'red', text: '本地不可用：' + state.reason };
    }
    if (state.mode === 'local') return { tone: 'blue', text: '本地 · ' + (state.model || '模型未配置') };
    if (state.mode === 'cloud') return { tone: 'green', text: '云端 · ' + (state.model || '模型未配置') };
    return { tone: 'off', text: state.effective === 'stub' ? 'AI 不可用' : '模式未确定' };
  }

  function renderMount(root) {
    if (!root) return;
    var disabled = !current.ai_enabled || current.loading;
    var badge = badgeState(current);
    var tabs = MODES.map(function (mode) {
      var active = mode === current.mode;
      return '<button type="button" class="ai-mode-tab ' + (active ? 'active' : '') +
        '" data-ai-mode="' + mode + '" aria-pressed="' + active + '"' +
        (disabled ? ' disabled' : '') + '>' + LABELS[mode] + '</button>';
    }).join('');
    root.innerHTML = '<div class="ai-mode-control" aria-busy="' + current.loading + '">' +
      '<div class="ai-mode-tabs" role="group" aria-label="AI 模型模式">' + tabs + '</div>' +
      '<span class="ai-badge ai-badge--' + badge.tone + '"><span class="ai-badge-dot"></span>' +
      escapeHtml(badge.text) + '</span></div>';
    root.querySelectorAll('[data-ai-mode]').forEach(function (button) {
      button.addEventListener('click', function () { switchMode(button.dataset.aiMode); });
    });
    if (typeof root.__aiModeOnChange === 'function') root.__aiModeOnChange(current);
  }

  function renderAll() {
    document.querySelectorAll('[data-ai-mode-root]').forEach(renderMount);
  }

  /**
   * 挂载三态分段按钮 + 状态徽标。
   *
   * @param {HTMLElement} root  容器（聊天页会话条右侧 / 设置页各挂一个，共用同一状态）
   * @param {Object} [opts]
   * @param {function(Object)} [opts.onChange]  切换成功后回调，用于刷新别的挂载点
   */
  function initAiMode(root, opts) {
    if (!root) return;
    root.setAttribute('data-ai-mode-root', '');
    root.__aiModeOnChange = opts && opts.onChange;
    renderMount(root);
    if (!current.loading && (!current.loaded || current.loadError)) {
      current.loading = true;
      renderAll();
      loadMode().catch(function (error) {
        current.loaded = false;
        current.loadError = error.message || '读取失败';
        toast('AI 模式读取失败：' + current.loadError);
      }).finally(function () {
        current.loading = false;
        renderAll();
      });
    }
  }

  /** GET /api/ai/mode → {mode, effective, model, reason, ai_enabled} */
  function loadMode() {
    return requestMode('GET').then(function (body) {
      applyState(body);
      return body;
    });
  }

  /**
   * PUT /api/ai/mode，body 只有 {"mode": "..."} 一个字段。
   * 成功后刷新徽标；失败 toast「切换失败，仍是 X」并把按钮回到原状态。
   */
  function switchMode(mode) {
    if (MODES.indexOf(mode) === -1 || !current.ai_enabled || current.loading) return Promise.resolve(false);
    var previous = current.mode;
    current.loading = true;
    renderAll();
    return requestMode('PUT', mode).then(function (body) {
      applyState(body);
      toast('AI 已切换到' + LABELS[mode] + '模式');
      return true;
    }).catch(function (error) {
      toast('切换失败，仍是' + LABELS[previous] + '：' + error.message);
      return false;
    }).finally(function () {
      current.loading = false;
      renderAll();
    });
  }

  /**
   * 五种状态文案（颜色见 app.css 的 .ai-badge--*）：
   *
   *   ai_enabled=false            「AI 已关闭」                         灰，按钮禁用
   *   mode=auto + effective=cloud 「● 云端 · <model>」                   绿
   *   mode=auto + effective=local 「● 本地 · <model>（云端连不上）」      黄
   *   mode=cloud + reason 非空     「● 云端不可用：<reason>」             红
   *   mode=local                  「● 本地 · <model>」                   蓝
   *
   * 注意：切到 local 但本地没起时，徽标要立刻变红并提示「本地模型未启动」。
   */
  function renderBadge(state) {
    var badge = badgeState(state || current);
    return '<span class="ai-badge ai-badge--' + badge.tone + '"><span class="ai-badge-dot"></span>' +
      escapeHtml(badge.text) + '</span>';
  }

  global.FinoraAiMode = {
    MODES: MODES,
    init: initAiMode,
    load: loadMode,
    switchTo: switchMode,
    render: renderBadge
  };

  function initializeExisting() {
    document.querySelectorAll('[data-ai-mode-root]').forEach(function (root) {
      if (!root.childElementCount) initAiMode(root);
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initializeExisting);
  else initializeExisting();
})(window);
