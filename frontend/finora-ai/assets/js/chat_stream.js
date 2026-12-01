/**
 * SSE 流式对话客户端 —— 归属 A。
 *
 * ⚠️ 骨架：函数体全部待实现（throw 只是占位，写完要删）。
 *
 * 三条硬约束（写错必挂）：
 *   1. 本文件是**普通 script**（index.html 里 <script defer>），
 *      **不许出现 export / import**，否则整个文件 Uncaught SyntaxError。
 *   2. 必须用 fetch + ReadableStream，**不能用 EventSource**（它只能 GET，我们要 POST）。
 *   3. 不许做金额换算：一律用事件里的整数分，只许 `/100` 显示。
 *
 * 引入方式：index.html 里放在 app.js **之后**
 *   <script src="./assets/js/chat_stream.js" defer></script>
 */
(function (global) {
  'use strict';

  // 事件名：与 contract.py「v5·九」第 15 条逐字一致，不许改名
  var EVENTS = [
    'session', 'stage', 'plan', 'tool_call', 'tool_result',
    'draft', 'delta', 'notice', 'replace', 'done'
  ];

  /**
   * 发起一轮流式对话。
   *
   * @param {Object} opts
   * @param {string} opts.question            用户输入
   * @param {string} [opts.sessionId]         上一轮 session 事件给的 id
   * @param {string} [opts.month]             YYYY-MM
   * @param {AbortSignal} [opts.signal]       切换会话/关页面时中断
   * @param {function(string, Object)} opts.onEvent   每个事件回调 (name, data)
   * @param {function(Error)} [opts.onError]  网络层失败（HTTP 非 200 / 连接断）
   * @return {Promise<void>}                  done 收到或断开后 resolve
   */
  function streamChat(opts) {
    throw new Error('TODO(A): fetch POST /api/chat/stream + 读 ReadableStream');
  }

  /**
   * 解析一帧。输入可能是半帧（跨 chunk），全部交给上层 buffer 处理。
   * "event: delta\ndata: {\"text\":\"你\"}\n\n" → { event: 'delta', data: {...} }
   * 不认识的 event 返回 null，调用方静默忽略（契约要求）。
   */
  function parseFrame(raw) {
    throw new Error('TODO(A)');
  }

  /**
   * 按事件更新本地 state 并回调 UI。这里**只做呈现**，不做业务判断。
   *
   * 必须遵守：
   *   - 收到 done 之前，消息不许标成「已完成」
   *   - replace 要丢弃此前所有 delta，用新 answer 覆盖
   *   - notice 按 code 显示：guard / fallback / degraded / interrupted
   *   - done 之后不许再接收 delta（防御）
   */
  function dispatch(state, name, data) {
    throw new Error('TODO(A)');
  }

  global.FinoraChatStream = {
    EVENTS: EVENTS,
    streamChat: streamChat,
    parseFrame: parseFrame,
    dispatch: dispatch
  };
})(window);
