/**
 * 会话历史接口客户端 —— 归属 A。
 *
 * 契约依据：contract.py「v5 九」第 16~19 条 + v6 前端对接说明第 4 节。
 *
 * 三条硬约束（写错必挂）：
 *   1. 本文件是**普通 script**（index.html 里 <script defer>），
 *      **不许出现 export / import**，否则整个文件 Uncaught SyntaxError。
 *   2. 只处理 HTTP 往返与字段校验，**不碰 UI、不碰 state**；
 *      渲染和状态由 app.js 负责（避免两个文件抢同一份真相）。
 *   3. `/api/sessions*` 在 chat_store.py 交付前一定 500。这里把 5xx 标成
 *      `unavailable: true`，调用方据此显示「会话接口不可用」，**不许白屏**。
 *
 * 引入方式：index.html 里放在 app.js / chat_stream.js / ai-mode.js **之后**
 *   <script src="./assets/js/sessions.js" defer></script>
 */
(function (global) {
  'use strict';

  /** 契约钉死的 id 格式，与 backend/chat_store.SESSION_ID_RE 一字不差。 */
  var ID_RE = /^[A-Za-z0-9_-]{1,32}$/;
  var MAX_LIMIT = 200;

  /**
   * 统一错误对象。
   *   status        HTTP 状态码，网络层失败为 0
   *   unavailable   true = 接口没交付 / 服务挂了（5xx、断网）→ 提示「接口不可用」
   *                 false = 参数或资源问题（4xx）→ 提示 detail
   */
  function failure(status, detail) {
    var error = new Error(detail || ('会话接口返回 HTTP ' + status));
    error.status = status;
    error.unavailable = status === 0 || status >= 500;
    return error;
  }

  function request(path, options) {
    options = options || {};
    var init = {
      method: options.method || 'GET',
      cache: 'no-store',
      headers: { 'Accept': 'application/json' },
      credentials: 'same-origin'
    };
    if (options.method === 'POST') init.headers['Content-Type'] = 'application/json';

    return global.fetch(path, init).catch(function () {
      // fetch 只在网络层失败时 reject，这里一律当「服务不可用」
      throw failure(0, '无法连接服务，会话历史暂时读不到。');
    }).then(function (response) {
      return response.text().then(function (text) {
        var body = null;
        if (text) {
          try { body = JSON.parse(text); } catch (_) { body = null; }
        }
        if (!response.ok) {
          var detail = body && typeof body.detail === 'string' ? body.detail : '';
          throw failure(response.status, detail);
        }
        if (!body || typeof body !== 'object' || Array.isArray(body)) {
          throw failure(response.status, '会话接口没有返回有效 JSON。');
        }
        return body;
      });
    });
  }

  function validTime(value) {
    return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$/.test(value);
  }

  /** 第 16 条：{items: [{id,title,created_at,updated_at,turns}]}，updated_at 倒序。 */
  function normalizeItem(item) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return null;
    if (typeof item.id !== 'string' || !ID_RE.test(item.id)) return null;
    var turns = Number.isSafeInteger(item.turns) && item.turns >= 0 ? item.turns : 0;
    return {
      id: item.id,
      title: typeof item.title === 'string' && item.title.trim() ? item.title.trim() : '新对话',
      created_at: validTime(item.created_at) ? item.created_at : '',
      updated_at: validTime(item.updated_at) ? item.updated_at : '',
      turns: turns
    };
  }

  /**
   * GET /api/sessions?limit=N
   * 返回已校验的数组（按 updated_at 倒序，服务端保证；这里只按字符串兜底排一次）。
   * 单条不合法只丢那一条，不整批失败 —— 一条脏数据不该让历史全空。
   */
  function list(limit) {
    var size = Number.isSafeInteger(limit) ? Math.min(MAX_LIMIT, Math.max(1, limit)) : 50;
    return request('/api/sessions?limit=' + size).then(function (body) {
      if (!Array.isArray(body.items)) throw failure(200, '会话列表响应缺少 items。');
      var items = body.items.map(normalizeItem).filter(Boolean);
      return items.slice().sort(function (a, b) { return b.updated_at.localeCompare(a.updated_at); });
    });
  }

  /** 第 17 条：{"id": str, "title": "新对话"}，不写消息。 */
  function create() {
    return request('/api/sessions', { method: 'POST' }).then(function (body) {
      if (typeof body.id !== 'string' || !ID_RE.test(body.id)) throw failure(200, '新建会话响应缺少合法 id。');
      return { id: body.id, title: typeof body.title === 'string' ? body.title : '新对话' };
    });
  }

  /**
   * 第 18 条：回放。payload 是当时那一轮的结构，复原卡片靠它。
   * payload 反序列化失败服务端会给 null，这里原样透传，交给渲染层降级。
   */
  function detail(id) {
    if (typeof id !== 'string' || !ID_RE.test(id)) throw failure(400, '会话 id 格式不合法。');
    return request('/api/sessions/' + encodeURIComponent(id)).then(function (body) {
      if (typeof body.id !== 'string' || !ID_RE.test(body.id)) throw failure(200, '会话详情响应缺少合法 id。');
      var messages = Array.isArray(body.messages) ? body.messages : [];
      return {
        id: body.id,
        title: typeof body.title === 'string' && body.title.trim() ? body.title.trim() : '新对话',
        created_at: validTime(body.created_at) ? body.created_at : '',
        updated_at: validTime(body.updated_at) ? body.updated_at : '',
        messages: messages.filter(function (message) {
          return message && typeof message === 'object'
            && (message.role === 'user' || message.role === 'assistant');
        })
      };
    });
  }

  /** 第 19 条：{"deleted": true, "id": str}。只删 sessions.db，绝不碰账本。 */
  function remove(id) {
    if (typeof id !== 'string' || !ID_RE.test(id)) throw failure(400, '会话 id 格式不合法。');
    return request('/api/sessions/' + encodeURIComponent(id), { method: 'DELETE' }).then(function (body) {
      if (body.deleted !== true) throw failure(200, '删除会话响应缺少 deleted=true。');
      return true;
    });
  }

  global.FinoraSessions = {
    ID_RE: ID_RE,
    list: list,
    create: create,
    detail: detail,
    remove: remove
  };
})(window);
