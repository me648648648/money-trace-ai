/**
 * 模型切换（自动 / 云端 / 本地）—— 归属 A。
 *
 * ⚠️ 骨架：函数体全部待实现。**普通 script，不许 export / import**。
 * 引入：index.html 里放在 app.js 之后
 *   <script src="./assets/js/ai-mode.js" defer></script>
 *
 * 只调两个接口（GET/PUT /api/ai/mode）。**永远不许自己拼 base_url / api_key / model**，
 * 后端只认 auto / cloud / local 三个枚举，传别的字段会被 400。
 */
(function (global) {
  'use strict';

  var MODES = ['auto', 'cloud', 'local'];

  /**
   * 挂载三态分段按钮 + 状态徽标。
   *
   * @param {HTMLElement} root  容器（聊天页会话条右侧 / 设置页各挂一个，共用同一状态）
   * @param {Object} [opts]
   * @param {function(Object)} [opts.onChange]  切换成功后回调，用于刷新别的挂载点
   */
  function initAiMode(root, opts) {
    throw new Error('TODO(A): 渲染 [自动][云端][本地] + 徽标');
  }

  /** GET /api/ai/mode → {mode, effective, model, reason, ai_enabled} */
  function loadMode() {
    throw new Error('TODO(A)');
  }

  /**
   * PUT /api/ai/mode，body 只有 {"mode": "..."} 一个字段。
   * 成功后刷新徽标；失败 toast「切换失败，仍是 X」并把按钮回到原状态。
   */
  function switchMode(mode) {
    throw new Error('TODO(A)');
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
    throw new Error('TODO(A)');
  }

  global.FinoraAiMode = {
    MODES: MODES,
    init: initAiMode,
    load: loadMode,
    switchTo: switchMode,
    render: renderBadge
  };
})(window);
