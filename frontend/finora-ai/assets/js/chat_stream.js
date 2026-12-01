/**
 * SSE 流式对话客户端 —— 归属 A。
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

  var EVENTS = [
    'session', 'stage', 'plan', 'tool_call', 'tool_result',
    'draft', 'delta', 'notice', 'replace', 'done'
  ];

  function errorFromResponse(response) {
    return response.text().then(function (text) {
      var detail = '';
      try {
        var body = JSON.parse(text);
        detail = body && typeof body.detail === 'string' ? body.detail : '';
      } catch (_) {}
      return new Error(detail || '流式请求失败（HTTP ' + response.status + '）');
    });
  }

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
    opts = opts || {};
    var question = typeof opts.question === 'string' ? opts.question.trim() : '';
    if (!question) return Promise.reject(new Error('问题不能为空'));
    if (typeof global.fetch !== 'function' || typeof global.TextDecoder !== 'function') {
      return Promise.reject(new Error('当前浏览器不支持流式回答'));
    }

    var body = { question: question };
    if (opts.month) body.month = opts.month;
    if (opts.sessionId) body.session_id = opts.sessionId;

    return global.fetch('/api/chat/stream', {
      method: 'POST',
      headers: {
        'Accept': 'text/event-stream',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify(body),
      cache: 'no-store',
      signal: opts.signal
    }).then(function (response) {
      if (!response.ok) {
        return errorFromResponse(response).then(function (error) { throw error; });
      }
      if (!response.body || typeof response.body.getReader !== 'function') {
        throw new Error('当前浏览器无法读取流式响应');
      }

      var reader = response.body.getReader();
      var decoder = new TextDecoder('utf-8');
      var buffer = '';
      var finished = false;

      function emit(raw) {
        var parsed = parseFrame(raw);
        if (!parsed) return false;
        try {
          if (typeof opts.onEvent === 'function') opts.onEvent(parsed.event, parsed.data);
        } catch (error) {
          if (typeof opts.onError === 'function') opts.onError(error);
          finished = true;
        }
        if (parsed.event === 'done') finished = true;
        return finished;
      }

      function read() {
        return reader.read().then(function (result) {
          if (result.done) {
            buffer = (buffer + decoder.decode()).replace(/\r\n/g, '\n').replace(/\r/g, '\n');
            var tail = buffer.trim();
            if (tail) emit(tail);
            if (!finished && !(opts.signal && opts.signal.aborted) && typeof opts.onError === 'function') {
              opts.onError(new Error('连接中断，可重发。'));
            }
            return;
          }

          buffer = (buffer + decoder.decode(result.value, { stream: true }))
            .replace(/\r\n/g, '\n')
            .replace(/\r/g, '\n');
          var boundary = buffer.indexOf('\n\n');
          while (boundary !== -1 && !finished) {
            var frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            emit(frame);
            boundary = buffer.indexOf('\n\n');
          }
          if (finished) {
            return reader.cancel().catch(function () {});
          }
          return read();
        });
      }

      return read();
    }).catch(function (error) {
      if (error && error.name === 'AbortError') return;
      if (typeof opts.onError === 'function') opts.onError(error);
    });
  }

  /**
   * 解析一帧。输入可能是半帧（跨 chunk），全部交给上层 buffer 处理。
   * "event: delta\ndata: {\"text\":\"你\"}\n\n" → { event: 'delta', data: {...} }
   * 不认识的 event 返回 null，调用方静默忽略（契约要求）。
   */
  function parseFrame(raw) {
    if (typeof raw !== 'string') return null;
    var eventName = '';
    var dataLines = [];
    raw.split('\n').forEach(function (line) {
      if (!line || line.charAt(0) === ':') return;
      var colon = line.indexOf(':');
      var field = colon === -1 ? line : line.slice(0, colon);
      var value = colon === -1 ? '' : line.slice(colon + 1);
      if (value.charAt(0) === ' ') value = value.slice(1);
      if (field === 'event') eventName = value.trim();
      if (field === 'data') dataLines.push(value);
    });
    if (!eventName || EVENTS.indexOf(eventName) === -1 || !dataLines.length) return null;
    var data;
    try {
      data = JSON.parse(dataLines.join('\n'));
    } catch (_) {
      throw new Error('流式事件数据不是有效 JSON');
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
    return { event: eventName, data: data };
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
    if (!state || EVENTS.indexOf(name) === -1) return state;
    state.events = state.events || [];
    state.events.push(name);
    if (name === 'session') {
      state.sessionId = data.session_id || '';
      state.round = Number.isSafeInteger(data.round) ? data.round : state.round || 0;
      if (data.provider) state.provider = data.provider;
    } else if (name === 'stage') {
      state.stage = typeof data.text === 'string' ? data.text : '';
    } else if (name === 'plan') {
      state.plan = data;
    } else if (name === 'tool_call') {
      state.toolCall = data;
      state.stage = state.stage || '正在查询账本…';
    } else if (name === 'tool_result') {
      state.toolResult = data;
      state.stage = '正在整理结果…';
    } else if (name === 'draft') {
      state.draft = data;
      state.stage = '正在生成记账草稿…';
    } else if (name === 'delta') {
      if (!state.done && !state.replaced && typeof data.text === 'string') {
        state.answer = (state.answer || '') + data.text;
      }
    } else if (name === 'notice') {
      state.notice = data;
      if (data.code === 'interrupted') state.interrupted = true;
    } else if (name === 'replace') {
      if (!state.done && typeof data.answer === 'string') {
        state.answer = data.answer;
        state.replaced = true;
      }
    } else if (name === 'done') {
      if (state.done) return state;
      state.done = data;
      state.finished = true;
      state.kind = data.kind;
      if (data.result && typeof data.result.answer === 'string') state.answer = data.result.answer;
    }
    return state;
  }

  global.FinoraChatStream = {
    EVENTS: EVENTS,
    streamChat: streamChat,
    parseFrame: parseFrame,
    dispatch: dispatch
  };
})(window);
