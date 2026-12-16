/* ==========================================================================
 * 考试沙箱操作台 · 前端脚本（纯静态、无框架、无构建、无第三方依赖）
 *
 * 安全约束（对应 docs/07-操作台前端.md §6）：
 *   1. 所有动态文本（场次/文件名/命令输出/审计/错误信息）一律通过
 *      textContent / createTextNode / document.createElement 渲染；
 *      本文件不做任何 HTML 字符串解析或赋值。
 *   2. 无内联事件；所有事件用 addEventListener。
 *   3. 无内联样式；动态样式通过 class / el.style.xxx（本文件仅用 class）。
 *   4. 破坏性操作（销毁场次、删除题包）必须手打确认词。
 *   5. 所有写请求带 X-Exam-Console: 1 与正确的 Content-Type。
 *
 * 结构：
 *   1. 常量与状态        2. DOM 工具        3. 格式化工具
 *   4. toast / 弹层      5. API 封装        6. 健康状态条 / 安全自检
 *   7. 场次列表与新建    8. 概览            9. 终端
 *  10. 文件             11. 题包           12. 答卷
 *  13. 审计             14. tab 切换与启动
 * ========================================================================== */
(function () {
  'use strict';

  /* ======================================================================
   * 1. 常量与状态
   * ==================================================================== */

  var HEALTH_POLL_MS = 10000;
  var DEFAULT_WORKSPACE = '/workspace';
  var SESSION_ID_RE = /^[a-z0-9][a-z0-9-]{2,40}$/;
  var PACKAGE_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$/;
  var PACKAGE_SUFFIXES = ['.zip', '.tar', '.gz', '.tgz'];
  var MAX_REQUEST_BYTES = 64 * 1024 * 1024; /* 后端请求体上限 64 MiB */
  var AUDIT_LIMIT = 200;
  var TOAST_OK_MS = 3000;
  var TOAST_ERR_MS = 8000;

  var state = {
    /* 顶部健康 */
    health: null,
    healthError: null,
    healthToastKey: null,
    pollTimer: null,
    /* 场次列表 */
    sessions: [],
    sessionsLoading: false,
    sessionsError: null,
    search: '',
    /* 当前场次 */
    selectedId: null,
    detail: null,
    detailError: null,
    detailLoading: false,
    detailToken: 0,
    /* 当前 tab */
    activeTab: 'overview',
    /* 文件 */
    filesPath: DEFAULT_WORKSPACE,
    filesData: null,
    filesLoading: false,
    filesError: null,
    /* 题包 */
    packages: null,
    packagesLoading: false,
    packagesError: null,
    /* 答卷 */
    answersData: null,
    answersFor: null,
    answersLoading: false,
    answersError: null,
    answerVerify: null,
    /* 审计 */
    auditEvents: [],
    auditTotal: 0,
    auditReturned: 0,
    auditGlobal: false,
    auditLoading: false,
    auditError: null,
    auditToken: 0,
    /* 终端 */
    execHistory: [],
    execHistoryPos: 0,
    execMode: 'shell',
    execRunning: false,
    /* 弹层 */
    modal: null,
    lastOutputNode: null
  };

  /* 本文件所有动态节点都走这两个工厂，保证不会出现 HTML 解析。 */
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function textNode(text) {
    return document.createTextNode(text === undefined || text === null ? '' : String(text));
  }

  function clear(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function append(parent) {
    for (var i = 1; i < arguments.length; i += 1) {
      var child = arguments[i];
      if (child === null || child === undefined || child === false) continue;
      if (Array.isArray(child)) {
        for (var j = 0; j < child.length; j += 1) append(parent, child[j]);
      } else if (typeof child === 'string' || typeof child === 'number') {
        parent.appendChild(textNode(child));
      } else if (child instanceof Node) {
        parent.appendChild(child);
      }
    }
    return parent;
  }

  function setText(node, text) {
    if (!node) return;
    node.textContent = text === undefined || text === null ? '' : String(text);
  }

  function setHidden(node, hidden) {
    if (node) node.hidden = !!hidden;
  }

  function button(label, extraClass, handler) {
    var b = el('button', extraClass ? 'btn ' + extraClass : 'btn', label);
    b.type = 'button';
    if (handler) b.addEventListener('click', handler);
    return b;
  }

  function badge(kind, text) {
    return el('span', 'badge badge-' + kind, text);
  }

  function mono(text) {
    return el('span', 'mono', text);
  }

  /* ======================================================================
   * 2. 格式化工具
   * ==================================================================== */

  function pad2(value) {
    return value < 10 ? '0' + value : String(value);
  }

  function toDate(value) {
    if (!value) return null;
    var d = value instanceof Date ? value : new Date(value);
    return isNaN(d.getTime()) ? null : d;
  }

  function fmtLocal(value, withSeconds) {
    var d = toDate(value);
    if (!d) return value ? String(value) : '—';
    var date = d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
    var time = pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    if (withSeconds) time += ':' + pad2(d.getSeconds());
    return date + ' ' + time;
  }

  function fmtLocalShort(value) {
    var d = toDate(value);
    if (!d) return value ? String(value) : '—';
    return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function fmtClock(date) {
    var d = toDate(date) || new Date();
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function fmtNumber(value) {
    if (typeof value !== 'number' || !isFinite(value)) return value === undefined || value === null ? '—' : String(value);
    return String(value);
  }

  function fmtBytes(value) {
    if (typeof value !== 'number' || !isFinite(value) || value < 0) return '—';
    if (value < 1024) return value + ' B';
    var units = ['KiB', 'MiB', 'GiB', 'TiB'];
    var n = value / 1024;
    var i = 0;
    while (n >= 1024 && i < units.length - 1) {
      n /= 1024;
      i += 1;
    }
    return (n >= 100 ? n.toFixed(0) : n >= 10 ? n.toFixed(1) : n.toFixed(2)) + ' ' + units[i];
  }

  function fmtSeconds(value) {
    if (typeof value !== 'number' || !isFinite(value)) return '—';
    return (value >= 100 ? value.toFixed(1) : value.toFixed(2)) + ' s';
  }

  function fmtMs(value) {
    if (typeof value !== 'number' || !isFinite(value)) return '—';
    return value >= 1000 ? (value / 1000).toFixed(2) + ' s' : value + ' ms';
  }

  function shortHash(value) {
    if (!value) return '—';
    var text = String(value);
    return text.length > 12 ? text.slice(0, 12) : text;
  }

  function isObject(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  }

  function isPrimitive(value) {
    return value === null || (typeof value !== 'object' && typeof value !== 'function');
  }

  function jsonText(value) {
    if (value === undefined) return 'undefined';
    try {
      var text = JSON.stringify(value, null, 2);
      return text === undefined ? String(value) : text;
    } catch (err) {
      return String(value);
    }
  }

  function jsonDetails(value, summary) {
    var details = el('details', 'json-details');
    details.appendChild(el('summary', null, summary || 'JSON'));
    details.appendChild(el('pre', 'pre-json', jsonText(value)));
    return details;
  }

  function enc(value) {
    return encodeURIComponent(String(value));
  }

  function joinPath(base, name) {
    var root = String(base || '/').replace(/\/+$/, '');
    return (root === '' ? '' : root) + '/' + String(name).replace(/^\/+/, '');
  }

  function statusBadge(status) {
    var labels = { active: '运行中', destroyed: '已销毁', 'destroy-unverified': '销毁未确认' };
    var kinds = { active: 'ok', destroyed: 'muted', 'destroy-unverified': 'fail' };
    var text = status === undefined || status === null || status === '' ? '未知' : String(status);
    return badge(kinds[text] || 'warn', labels[text] || text);
  }

  function okBadge(ok) {
    if (ok === true) return badge('ok', 'ok');
    if (ok === false) return badge('fail', 'fail');
    return badge('muted', '—');
  }

  function passBadge(pass) {
    return pass === true ? badge('ok', 'pass') : badge('fail', 'fail');
  }

  /* ======================================================================
   * 3. 剪贴板
   * ==================================================================== */

  function selectNodeText(node) {
    if (!node) return false;
    try {
      var range = document.createRange();
      range.selectNodeContents(node);
      var selection = window.getSelection();
      if (!selection) return false;
      selection.removeAllRanges();
      selection.addRange(range);
      return true;
    } catch (err) {
      return false;
    }
  }

  function copyText(text, sourceNode, successMessage) {
    var value = String(text === undefined || text === null ? '' : text);
    var fallback = function () {
      if (selectNodeText(sourceNode)) toast('warn', '剪贴板不可用，已选中文本，请按 Ctrl+C 复制');
      else toast('err', '复制失败：剪贴板不可用');
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(value).then(function () {
        toast('ok', successMessage || '已复制');
      }).catch(function () {
        fallback();
      });
      return;
    }
    fallback();
  }

  function copyButton(text, sourceGetter) {
    var btn = el('button', 'copy-btn', '复制');
    btn.type = 'button';
    btn.title = '复制';
    btn.addEventListener('click', function () {
      var node = typeof sourceGetter === 'function' ? sourceGetter() : sourceGetter;
      copyText(text, node);
    });
    return btn;
  }

  /* ======================================================================
   * 4. toast 与弹层
   * ==================================================================== */

  function toast(kind, message, options) {
    if (!dom || !dom.toastRegion) return;
    var opts = options || {};
    var wrapper = el('div', 'toast toast-' + kind);
    wrapper.appendChild(el('div', 'toast-text', message));
    var close = el('button', 'toast-close', '×');
    close.type = 'button';
    close.title = '关闭';
    close.setAttribute('aria-label', '关闭提示');
    close.addEventListener('click', remove);
    wrapper.appendChild(close);
    dom.toastRegion.appendChild(wrapper);
    while (dom.toastRegion.children.length > 6) dom.toastRegion.removeChild(dom.toastRegion.firstChild);
    window.requestAnimationFrame(function () {
      wrapper.classList.add('in');
    });
    var timeout = typeof opts.duration === 'number' ? opts.duration : (kind === 'ok' ? TOAST_OK_MS : kind === 'err' ? TOAST_ERR_MS : 5000);
    var timer = window.setTimeout(remove, timeout);
    function remove() {
      window.clearTimeout(timer);
      if (wrapper.parentNode) wrapper.parentNode.removeChild(wrapper);
    }
  }

  function closeModal() {
    var modal = state.modal;
    if (!modal) return;
    state.modal = null;
    if (modal.keyHandler) document.removeEventListener('keydown', modal.keyHandler);
    if (modal.overlay && modal.overlay.parentNode) modal.overlay.parentNode.removeChild(modal.overlay);
    if (typeof modal.onClose === 'function') {
      try {
        modal.onClose();
      } catch (err) {
        /* 关闭钩子失败不应阻塞 UI */
      }
    }
  }

  function openModal(options) {
    closeModal();
    var opts = options || {};
    var overlay = el('div', 'modal-overlay');
    var dialog = el('div', 'modal' + (opts.size ? ' modal-' + opts.size : ''));
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');

    var head = el('div', 'modal-head');
    var headings = el('div', 'modal-headings');
    headings.appendChild(el('h2', 'modal-title', opts.title || ''));
    if (opts.subtitle) headings.appendChild(el('div', 'modal-sub', opts.subtitle));
    head.appendChild(headings);
    var closeX = el('button', 'modal-close', '×');
    closeX.type = 'button';
    closeX.title = '关闭';
    closeX.setAttribute('aria-label', '关闭弹层');
    closeX.addEventListener('click', function () {
      closeModal();
    });
    head.appendChild(closeX);

    var body = el('div', 'modal-body');
    var foot = el('div', 'modal-foot');
    if (opts.footNote) foot.appendChild(el('span', 'modal-foot-note', opts.footNote));

    if (opts.body !== undefined && opts.body !== null) append(body, opts.body);
    if (opts.footer === undefined || opts.footer === null) {
      foot.hidden = true;
    } else {
      append(foot, opts.footer);
    }

    dialog.appendChild(head);
    dialog.appendChild(body);
    dialog.appendChild(foot);
    overlay.appendChild(dialog);

    var keyHandler = function (event) {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeModal();
      }
    };
    document.addEventListener('keydown', keyHandler);
    overlay.addEventListener('mousedown', function (event) {
      if (event.target === overlay) closeModal();
    });

    var modal = {
      overlay: overlay,
      dialog: dialog,
      body: body,
      foot: foot,
      head: head,
      keyHandler: keyHandler,
      onClose: opts.onClose
    };
    state.modal = modal;
    dom.modalRoot.appendChild(overlay);

    window.setTimeout(function () {
      var focusable = body.querySelector('input, select, textarea, button');
      if (focusable && typeof focusable.focus === 'function') focusable.focus();
    }, 0);
    return modal;
  }

  function withButtonLoading(btn, busyLabel, task) {
    if (!btn) return task();
    var original = btn.textContent;
    btn.disabled = true;
    btn.textContent = busyLabel;
    return Promise.resolve()
      .then(task)
      .finally(function () {
        btn.disabled = false;
        btn.textContent = original;
      });
  }

  /* ======================================================================
   * 5. API 封装与错误展示
   * ==================================================================== */

  function ApiError(status, code, message, detail, hint, errorObject) {
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.message = message;
    this.detail = detail;
    this.hint = hint || '';
    this.errorObject = errorObject || null;
    this.stack = new Error(message).stack;
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  var HTTP_HINTS = {
    400: '请求参数不合法（INVALID_REQUEST）：检查表单字段后重试。',
    401: '未授权：控制台会话未通过鉴权。',
    403: '被安全策略拒绝：可能是写请求缺少 X-Exam-Console: 1 头、来源（Origin）不被允许，或路径越界（POLICY_VIOLATION）。',
    404: '目标不存在：场次 / 文件 / 题包可能已被移除。',
    405: '该方法不被允许。',
    409: '状态冲突：资源已存在、检测到残留，或隔离自检失败。',
    413: '请求体过大：超过控制台上限（64 MiB 或策略中的 max_upload_bytes）。',
    421: 'Host 不被允许：请使用 http://127.0.0.1:<port> 或 http://localhost:<port> 访问。',
    429: '超出预算：该场次的命令次数或累计执行耗时已达上限（BUDGET_EXCEEDED）。',
    500: '服务端内部错误（INTERNAL）。',
    502: '沙箱调用失败（SANDBOX_CALL_FAILED）：后端可达但该操作失败，常见于镜像内缺 python3、exec 异常或文件读取失败。',
    503: '沙箱不可用（SANDBOX_UNAVAILABLE）：OpenSandbox server / Docker 未就绪，或前端静态文件缺失。'
  };

  var CODE_HINTS = {
    ISOLATION_FAILED: '隔离自检未通过；服务端已自动销毁该沙箱（detail.checks 是完整探针证据）。',
    RESIDUE_DETECTED: '检测到残留：请逐条核对 detail.checks 中的容器 / 卷 / 网络证据。',
    CSRF_REJECTED: '写请求必须带 X-Exam-Console: 1 头；本页面已自动添加，出现此错误通常说明页面与后端版本不一致。',
    BAD_HOST: '请使用 http://127.0.0.1:<port> 或 http://localhost:<port> 打开操作台。',
    BAD_ORIGIN: '浏览器 Origin 不在允许列表；请改用 127.0.0.1 / localhost 访问。',
    BAD_CONTENT_TYPE: '写请求的 Content-Type 不符合要求。',
    CONFLICT: '题包同名已存在；确认覆盖需要 X-Exam-Overwrite: 1 请求头。',
    PAYLOAD_TOO_LARGE: '请求体超过上限，请改用更小的题包。',
    FRONTEND_NOT_BUILT: '后端在运行，但静态文件缺失（503）。请确认 static/ 下的 index.html、app.js、style.css 存在。',
    METHOD_NOT_ALLOWED: '该 HTTP 方法不被支持。',
    NETWORK_ERROR: '无法连接控制台后端。'
  };

  function apiExtraHint(error) {
    if (!error) return '';
    if (error.hint) return error.hint;
    return CODE_HINTS[error.code] || '';
  }

  function apiErrorText(error) {
    if (!error) return '未知错误';
    if (error instanceof ApiError) {
      var prefix = error.status ? 'HTTP ' + error.status + ' · ' : '';
      return prefix + error.code + '：' + error.message;
    }
    return error.message ? String(error.message) : String(error);
  }

  function requestErrorHint(status) {
    return HTTP_HINTS[status] || '';
  }

  function api(method, path, body, options) {
    var opts = options || {};
    var headers = {};
    var payload;

    if (body !== undefined && body !== null) {
      if (opts.rawBody) {
        headers['Content-Type'] = 'application/octet-stream';
        payload = body;
      } else if (typeof body === 'string') {
        headers['Content-Type'] = 'application/json';
        payload = body;
      } else {
        headers['Content-Type'] = 'application/json';
        payload = JSON.stringify(body);
      }
    }
    if (method !== 'GET') {
      headers['X-Exam-Console'] = '1';
      if (!headers['Content-Type'] && !opts.rawBody) headers['Content-Type'] = 'application/json';
      if (payload === undefined && !opts.rawBody) payload = '{}';
    }
    if (opts.headers) {
      for (var key in opts.headers) {
        if (Object.prototype.hasOwnProperty.call(opts.headers, key)) headers[key] = opts.headers[key];
      }
    }

    return fetch(path, {
      method: method,
      headers: headers,
      body: payload,
      cache: 'no-store',
      credentials: 'same-origin'
    }).then(function (response) {
      return response.text().then(function (text) {
        var data = null;
        if (text) {
          try {
            data = JSON.parse(text);
          } catch (err) {
            data = null;
          }
        }
        if (!response.ok) {
          var errorObject = data && typeof data === 'object' && data.error && typeof data.error === 'object' ? data.error : null;
          var code = errorObject && errorObject.code ? String(errorObject.code) : 'HTTP_' + response.status;
          var message = errorObject && errorObject.message
            ? String(errorObject.message)
            : (text ? text.slice(0, 800) : response.statusText || '请求失败');
          var detail = errorObject && errorObject.detail !== undefined ? errorObject.detail : null;
          throw new ApiError(response.status, code, message, detail, requestErrorHint(response.status), errorObject);
        }
        if (data === null) {
          throw new ApiError(response.status, 'BAD_RESPONSE', '后端返回了非 JSON 响应', { raw: text.slice(0, 500) }, '');
        }
        return data;
      });
    }).catch(function (error) {
      if (error instanceof ApiError) throw error;
      throw new ApiError(
        0,
        'NETWORK_ERROR',
        '无法连接到操作台后端：' + (error && error.message ? error.message : String(error)),
        null,
        '请确认 exam_console 进程仍在运行，并通过 http://127.0.0.1:<port> 或 http://localhost:<port> 访问。'
      );
    });
  }

  function extractChecks(value) {
    if (!value || typeof value !== 'object') return null;
    if (Array.isArray(value.checks)) return value.checks;
    if (value.detail && Array.isArray(value.detail.checks)) return value.detail.checks;
    return null;
  }

  function renderChecks(checks) {
    var list = el('ul', 'detail-checks');
    if (!Array.isArray(checks)) return list;
    for (var i = 0; i < checks.length; i += 1) {
      var check = checks[i] && typeof checks[i] === 'object' ? checks[i] : {};
      var item = el('li', 'detail-check');
      var head = el('div', 'detail-check-head');
      head.appendChild(passBadge(check.pass === true));
      head.appendChild(el('span', 'detail-check-name', check.name ? String(check.name) : '(未命名检查项)'));
      if (check.informational === true) head.appendChild(badge('info', 'informational'));
      item.appendChild(head);
      if (check.expected !== undefined && check.expected !== null) {
        item.appendChild(el('div', 'detail-check-expected', 'expected: ' + (isPrimitive(check.expected) ? String(check.expected) : jsonText(check.expected))));
      }
      if (check.note) item.appendChild(el('div', 'detail-check-expected', 'note: ' + String(check.note)));
      if (check.observed !== undefined) {
        item.appendChild(el('div', 'detail-check-expected', 'observed:'));
        item.appendChild(el('pre', 'pre-json', jsonText(check.observed)));
      }
      list.appendChild(item);
    }
    return list;
  }

  function makeResultBox(title, ok) {
    var box = el('div', 'result-box ' + (ok ? 'result-ok' : 'result-fail'));
    var head = el('div', 'result-head');
    head.appendChild(badge(ok ? 'ok' : 'fail', ok ? '成功' : '失败'));
    head.appendChild(el('span', 'result-title', title || '操作结果'));
    head.appendChild(el('span', 'result-time', fmtClock(new Date())));
    box.appendChild(head);
    var body = el('div', 'result-body');
    box.appendChild(body);
    return { box: box, body: body };
  }

  function fillApiErrorResult(body, error, prefix) {
    var codeLine = el('div', 'error-code');
    codeLine.textContent = (error && error.status ? 'HTTP ' + error.status + ' · ' : '') + (error && error.code ? error.code : 'ERROR');
    body.appendChild(codeLine);
    body.appendChild(el('div', 'result-message', (prefix ? prefix + '：' : '') + (error && error.message ? error.message : '请求失败')));
    var hint = error instanceof ApiError ? apiExtraHint(error) : '';
    if (hint) body.appendChild(el('div', 'error-hint', hint));
    if (error && error.detail) {
      var checks = extractChecks(error.detail);
      if (checks && checks.length) body.appendChild(renderChecks(checks));
      body.appendChild(jsonDetails(error.detail, 'detail JSON'));
    }
  }

  function fillSuccessResult(body, data, message, options) {
    var opts = options || {};
    if (message) body.appendChild(el('div', 'result-message', message));
    if (opts.extraNodes) append(body, opts.extraNodes);
    var checks = opts.checks || extractChecks(data);
    if (checks && checks.length) body.appendChild(renderChecks(checks));
    if (opts.noJson !== true && data !== undefined) body.appendChild(jsonDetails(data, '响应 JSON'));
  }

  function pushOverviewResult(box) {
    if (!dom.ovResults) return;
    dom.ovResults.insertBefore(box, dom.ovResults.firstChild);
    while (dom.ovResults.children.length > 8) {
      dom.ovResults.removeChild(dom.ovResults.lastChild);
    }
  }

  function logOverviewError(title, error) {
    var result = makeResultBox(title, false);
    fillApiErrorResult(result.body, error);
    pushOverviewResult(result.box);
  }

  function ensureSessionSelected() {
    if (state.selectedId) return true;
    toast('warn', '请先选择场次');
    return false;
  }

  /* ======================================================================
   * 6. 健康状态条 / 安全自检
   * ==================================================================== */

  function workspaceRoot() {
    if (state.health && state.health.policy && typeof state.health.policy.workspace_root === 'string' && state.health.policy.workspace_root) {
      return state.health.policy.workspace_root.replace(/\/+$/, '') || DEFAULT_WORKSPACE;
    }
    return DEFAULT_WORKSPACE;
  }

  function explainServerDetail(detail) {
    if (detail === undefined || detail === null) return '未提供原因（server.detail 为空）';
    if (typeof detail === 'string') return detail;
    if (isObject(detail)) {
      if (typeof detail.reason === 'string' && detail.reason) return detail.reason;
      if (detail.reachable === false && detail.reason) return String(detail.reason);
      return jsonText(detail);
    }
    return String(detail);
  }

  function renderPolicyChips(policy) {
    clear(dom.policyRow);
    if (!policy || typeof policy !== 'object') return;
    var limits = policy.limits && typeof policy.limits === 'object' ? policy.limits : {};
    var network = policy.network && typeof policy.network === 'object' ? policy.network : {};
    var chips = [];
    function addChip(label, value) {
      if (value === undefined || value === null || value === '') return;
      var chip = el('span', 'chip');
      chip.appendChild(textNode(label + ' '));
      chip.appendChild(el('strong', null, String(value)));
      chips.push(chip);
    }
    addChip('镜像', policy.image);
    addChip('CPU', limits.cpu ? String(limits.cpu) + ' 核' : null);
    addChip('内存', limits.memory);
    addChip('磁盘', limits.disk);
    if (policy.max_exec_calls !== undefined || policy.max_exec_seconds_total !== undefined) {
      addChip('命令预算', (policy.max_exec_calls === undefined ? '?' : policy.max_exec_calls) + ' 次 / ' + (policy.max_exec_seconds_total === undefined ? '?' : policy.max_exec_seconds_total) + 's');
    }
    addChip('单命令超时', policy.exec_timeout_seconds !== undefined ? policy.exec_timeout_seconds + 's' : null);
    addChip('会话超时', policy.timeout_seconds !== undefined ? policy.timeout_seconds + 's' : null);
    if (network.default_action) {
      var hostCount = Array.isArray(network.approved_hosts) ? network.approved_hosts.length : 0;
      addChip('网络', String(network.default_action) + (hostCount ? ' · 白名单 ' + hostCount : ' · 无白名单'));
    }
    if (policy.max_upload_bytes !== undefined) addChip('上传上限', fmtBytes(policy.max_upload_bytes));
    if (!chips.length) return;
    for (var i = 0; i < chips.length; i += 1) dom.policyRow.appendChild(chips[i]);
  }

  function renderHealth() {
    var data = state.health;
    if (!data) {
      dom.healthDot.className = 'dot dot-bad';
      dom.healthDot.title = '无法连接控制台后端';
      setText(dom.healthServer, 'server —');
      setText(dom.healthText, 'console 不可达');
      setHidden(dom.diskWarning, true);
      clear(dom.policyRow);
      setHidden(dom.healthError, false);
      setText(dom.healthError, state.healthError ? '控制台后端不可达：' + apiErrorText(state.healthError) : '正在连接控制台后端…');
      return;
    }
    var healthy = data.healthy === true;
    var server = data.server && typeof data.server === 'object' ? data.server : {};
    dom.healthDot.className = 'dot ' + (healthy ? 'dot-ok' : 'dot-bad');
    dom.healthDot.title = healthy ? '后端健康' : '后端不健康';
    setText(dom.healthServer, 'server ' + (server.domain || '—'));
    setText(dom.healthText, healthy
      ? 'healthy · ' + (server.protocol || 'http') + (server.api_key_configured ? ' · api_key 已配置' : ' · api_key 未配置')
      : 'unhealthy');
    renderPolicyChips(data.policy);
    var policy = data.policy || {};
    setHidden(dom.diskWarning, policy.require_disk_quota !== false);
    if (!healthy) {
      setHidden(dom.healthError, false);
      setText(dom.healthError, '后端健康检查失败：' + explainServerDetail(server.detail));
    } else {
      setHidden(dom.healthError, true);
      setText(dom.healthError, '');
    }
  }

  function loadHealth(options) {
    var opts = options || {};
    return api('GET', '/api/health').then(function (data) {
      state.health = data;
      state.healthError = null;
      state.healthToastKey = null;
      renderHealth();
      return data;
    }).catch(function (error) {
      state.health = null;
      state.healthError = error;
      renderHealth();
      var key = (error && error.status ? error.status : 0) + '|' + (error && error.code ? error.code : '');
      if (state.healthToastKey !== key) {
        state.healthToastKey = key;
        toast('err', '健康检查失败：' + apiErrorText(error));
      }
      if (!opts.quiet) toast('err', '刷新健康状态失败：' + apiErrorText(error));
      return null;
    });
  }

  function startHealthPolling() {
    stopHealthPolling();
    state.pollTimer = window.setInterval(function () {
      if (document.hidden) return;
      loadHealth({ quiet: true });
    }, HEALTH_POLL_MS);
  }

  function stopHealthPolling() {
    if (state.pollTimer !== null) {
      window.clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function handleVisibilityChange() {
    if (document.hidden) {
      stopHealthPolling();
    } else {
      loadHealth({ quiet: true });
      startHealthPolling();
    }
  }

  function openSelftestModal() {
    var modal = openModal({
      title: '安全自检',
      subtitle: 'source: examctl.cli.run_selftest（TOML 解析后的真实取值）',
      size: 'wide',
      body: el('div', 'empty-note', '正在执行安全自检…'),
      footer: [button('关闭', '', function () { closeModal(); })]
    });
    withButtonLoading(dom.btnSelftest, '自检中…', function () {
      return api('GET', '/api/selftest').then(function (data) {
        clear(modal.body);
        var summary = el('div', 'btn-row');
        summary.appendChild(badge(data.all_pass === true ? 'ok' : 'fail', data.all_pass === true ? '全部通过' : '存在失败项'));
        summary.appendChild(el('span', 'kv-inline', 'all_pass: ' + String(data.all_pass)));
        if (data.version) summary.appendChild(el('span', 'kv-inline', 'version: ' + data.version));
        if (data.source) summary.appendChild(el('span', 'dim small', 'source: ' + data.source));
        modal.body.appendChild(summary);
        var checks = Array.isArray(data.checks) ? data.checks : [];
        if (!checks.length) {
          modal.body.appendChild(el('div', 'empty-note', '（后端未返回 checks）'));
        } else {
          for (var i = 0; i < checks.length; i += 1) {
            var check = checks[i] && typeof checks[i] === 'object' ? checks[i] : {};
            var card = el('div', 'selftest-check');
            var head = el('div', 'check-head');
            head.appendChild(passBadge(check.pass === true));
            head.appendChild(el('span', 'check-name', check.name ? String(check.name) : '(未命名)'));
            card.appendChild(head);
            card.appendChild(el('div', 'check-observed'));
            card.lastChild.appendChild(jsonDetails(check.observed, 'observed JSON'));
            modal.body.appendChild(card);
          }
        }
      }).catch(function (error) {
        clear(modal.body);
        var result = makeResultBox('安全自检', false);
        fillApiErrorResult(result.body, error);
        modal.body.appendChild(result.box);
      });
    });
  }

  /* ======================================================================
   * 7. 场次列表与新建考试
   * ==================================================================== */

  function loadSessions(options) {
    var opts = options || {};
    state.sessionsLoading = true;
    state.sessionsError = null;
    renderSessionList();
    return api('GET', '/api/sessions').then(function (data) {
      state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      return data;
    }).catch(function (error) {
      state.sessions = [];
      state.sessionsError = error;
      if (!opts.silent) toast('err', '加载场次失败：' + apiErrorText(error));
      return null;
    }).finally(function () {
      state.sessionsLoading = false;
      renderSessionList();
    });
  }

  function filterSessions() {
    var needle = state.search.trim().toLowerCase();
    if (!needle) return state.sessions;
    var out = [];
    for (var i = 0; i < state.sessions.length; i += 1) {
      var session = state.sessions[i];
      if (session && String(session.session_id || '').toLowerCase().indexOf(needle) !== -1) out.push(session);
    }
    return out;
  }

  function renderSessionList() {
    if (!dom.sessionList) return;
    clear(dom.sessionList);
    if (state.sessionsLoading && !state.sessions.length) {
      dom.sessionList.appendChild(el('div', 'placeholder', '加载中…'));
      setText(dom.sessionFoot, '');
      return;
    }
    if (state.sessionsError) {
      var errorBlock = el('div', 'placeholder', '加载场次失败：' + apiErrorText(state.sessionsError));
      var retry = button('重试', '', function () { loadSessions(); });
      errorBlock.appendChild(retry);
      dom.sessionList.appendChild(errorBlock);
      setText(dom.sessionFoot, '');
      return;
    }
    var sessions = filterSessions();
    if (!sessions.length) {
      dom.sessionList.appendChild(el('div', 'placeholder', state.search ? '没有匹配的场次' : '暂无场次'));
    }
    for (var i = 0; i < sessions.length; i += 1) {
      var session = sessions[i] || {};
      var sessionId = String(session.session_id || '');
      var item = el('button', 'session-item' + (sessionId === state.selectedId ? ' selected' : ''));
      item.type = 'button';
      item.setAttribute('role', 'listitem');
      var top = el('div', 'session-item-top');
      top.appendChild(el('span', 'session-id', sessionId));
      top.appendChild(statusBadge(session.status));
      var meta = el('div', 'session-meta');
      meta.appendChild(el('span', null, '创建 ' + fmtLocalShort(session.created_at)));
      meta.appendChild(el('span', null, 'exec ' + (session.exec_calls === undefined || session.exec_calls === null ? 0 : session.exec_calls) + ' 次'));
      item.appendChild(top);
      item.appendChild(meta);
      (function (id) {
        item.addEventListener('click', function () {
          selectSession(id);
        });
      })(sessionId);
      dom.sessionList.appendChild(item);
    }
    var total = state.sessions.length;
    var shown = sessions.length;
    setText(dom.sessionFoot, state.search ? '匹配 ' + shown + ' / ' + total + ' 个场次' : '共 ' + total + ' 个场次');
  }

  function selectSession(sessionId) {
    if (!sessionId) return;
    var changed = state.selectedId !== sessionId;
    state.selectedId = sessionId;
    if (changed) {
      state.detail = null;
      state.detailError = null;
      state.detailToken += 1;
      state.filesPath = workspaceRoot();
      state.filesData = null;
      state.filesError = null;
      state.answersData = null;
      state.answersFor = null;
      state.answersError = null;
      state.answerVerify = null;
      state.auditEvents = [];
      state.auditError = null;
      resetTerminalForSession(sessionId);
    }
    updateSessionDependentViews();
    renderSessionList();
    loadSessionDetail(sessionId);
    renderAnswers();
    if (state.activeTab === 'files' && changed) loadFiles(state.filesPath);
    if (state.activeTab === 'audit') loadAudit();
  }

  function updateSessionDependentViews() {
    var has = !!state.selectedId;
    setHidden(dom.termPlaceholder, has);
    setHidden(dom.termView, !has);
    setHidden(dom.filesPlaceholder, has);
    setHidden(dom.ansPlaceholder, has);
    if (!has) setHidden(dom.filesView, true);
    if (!has) setHidden(dom.ansView, true);
  }

  function generateSessionId() {
    var now = new Date();
    var stamp = '' + now.getFullYear() + pad2(now.getMonth() + 1) + pad2(now.getDate()) + '-' + pad2(now.getHours()) + pad2(now.getMinutes());
    var alphabet = 'abcdefghijklmnopqrstuvwxyz0123456789';
    var bytes;
    try {
      bytes = new Uint8Array(4);
      if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
      else for (var k = 0; k < 4; k += 1) bytes[k] = Math.floor(Math.random() * 256);
    } catch (err) {
      bytes = [0, 0, 0, 0];
      for (var j = 0; j < 4; j += 1) bytes[j] = Math.floor(Math.random() * 256);
    }
    var suffix = '';
    for (var i = 0; i < 4; i += 1) suffix += alphabet[bytes[i] % alphabet.length];
    return 'exam-' + stamp + '-' + suffix;
  }

  function describeCreateConfig(create) {
    if (!create || typeof create !== 'object') return '';
    var parts = [];
    if (create.image) parts.push(String(create.image));
    if (create.resource && typeof create.resource === 'object') {
      var r = create.resource;
      if (r.cpu || r.memory || r.disk) {
        parts.push('cpu ' + (r.cpu || '?') + ' / mem ' + (r.memory || '?') + ' / disk ' + (r.disk || '?'));
      }
    }
    if (create.verification && typeof create.verification === 'object') {
      var verification = create.verification;
      var ok = verification.ok;
      parts.push('容器配置校验 ' + (ok === undefined ? '已读取' : ok ? 'ok' : 'fail'));
    }
    return parts.join(' · ');
  }

  function openNewSessionModal() {
    var idInput = el('input');
    idInput.type = 'text';
    idInput.value = generateSessionId();
    idInput.spellcheck = false;
    idInput.autocomplete = 'off';
    idInput.setAttribute('aria-label', 'session id');

    var regenBtn = button('重新生成', 'btn-small', function () {
      idInput.value = generateSessionId();
    });

    var isolateCheckbox = el('input');
    isolateCheckbox.type = 'checkbox';
    isolateCheckbox.checked = true;

    var packageSelect = el('select');
    var emptyOption = el('option', null, '不导入题包（可稍后在「题包」页导入）');
    emptyOption.value = '';
    packageSelect.appendChild(emptyOption);
    var loadingOption = el('option', null, '正在加载题包…');
    loadingOption.value = '__loading__';
    loadingOption.disabled = true;
    packageSelect.appendChild(loadingOption);
    packageSelect.disabled = true;

    var stagesBox = el('div', 'stage-list');
    stagesBox.hidden = true;
    var errorBox = el('div', 'modal-error');
    errorBox.hidden = true;

    var body = el('div');
    var idRow = el('div', 'field-row');
    idRow.appendChild(el('label', null, 'session id'));
    var idInline = el('div', 'field-inline');
    idInline.appendChild(idInput);
    idInline.appendChild(regenBtn);
    idRow.appendChild(idInline);
    idRow.appendChild(el('div', 'form-note', '必须匹配 ^[a-z0-9][a-z0-9-]{2,40}$；留空则由服务端生成。'));
    body.appendChild(idRow);

    var isolateRow = el('div', 'field-row');
    var isolateLabel = el('label', 'check-field');
    isolateLabel.appendChild(isolateCheckbox);
    isolateLabel.appendChild(textNode(' 自动执行隔离自检（创建后立即验证隔离；失败时服务端自动销毁沙箱）'));
    isolateRow.appendChild(isolateLabel);
    body.appendChild(isolateRow);

    var packageRow = el('div', 'field-row');
    packageRow.appendChild(el('label', null, '可选：创建后导入题包'));
    packageRow.appendChild(packageSelect);
    packageRow.appendChild(el('div', 'form-note', '导入走 POST /api/sessions/{id}/import（include_hidden: false）。'));
    body.appendChild(packageRow);

    body.appendChild(stagesBox);
    body.appendChild(errorBox);

    var submitBtn = button('创建考试', 'btn-primary');
    var cancelBtn = button('取消', '', function () { closeModal(); });
    var modal = openModal({
      title: '新建考试',
      subtitle: 'POST /api/sessions',
      body: body,
      footer: [cancelBtn, submitBtn],
      footNote: '创建成功后自动选中新场次'
    });

    var busy = false;
    var createdSessionId = null;
    var packageName = '';
    var autoIsolate = true;

    function showError(message, extraNodes) {
      errorBox.hidden = false;
      clear(errorBox);
      errorBox.appendChild(textNode(message));
      if (extraNodes) append(errorBox, extraNodes);
    }

    function hideError() {
      errorBox.hidden = true;
      clear(errorBox);
    }

    function renderStages(stages) {
      stagesBox.hidden = false;
      clear(stagesBox);
      var words = { pending: '等待', active: '进行中', done: '完成', fail: '失败', skip: '跳过' };
      for (var i = 0; i < stages.length; i += 1) {
        var stage = stages[i];
        var item = el('div', 'stage-item stage-' + stage.status);
        item.appendChild(el('span', 'stage-dot'));
        item.appendChild(el('span', 'stage-label', stage.label));
        if (stage.note) item.appendChild(el('span', 'stage-note', stage.note));
        item.appendChild(el('span', 'stage-status-word', words[stage.status] || ''));
        stagesBox.appendChild(item);
      }
    }

    function setSubmitMode(label, disabled) {
      submitBtn.textContent = label;
      submitBtn.disabled = !!disabled;
      cancelBtn.disabled = !!disabled;
    }

    function finishIntoSession() {
      var target = createdSessionId;
      closeModal();
      loadSessions({ silent: true }).then(function () {
        if (target) selectSession(target);
      });
    }

    submitBtn.addEventListener('click', function () {
      if (createdSessionId && !busy) {
        finishIntoSession();
        return;
      }
      if (busy) return;
      var typedId = idInput.value.trim();
      if (typedId && !SESSION_ID_RE.test(typedId)) {
        showError('session id 必须匹配 ^[a-z0-9][a-z0-9-]{2,40}$');
        return;
      }
      hideError();
      packageName = packageSelect.value && packageSelect.value !== '__loading__' ? packageSelect.value : '';
      autoIsolate = isolateCheckbox.checked;
      var stages = [
        { label: '创建沙箱', status: 'active', note: '' },
        { label: '读取容器配置', status: 'pending', note: '' },
        { label: '隔离自检', status: autoIsolate ? 'pending' : 'skip', note: autoIsolate ? '' : '未勾选' },
        { label: '导入题包', status: packageName ? 'pending' : 'skip', note: packageName ? '' : '未选择题包' }
      ];
      renderStages(stages);
      busy = true;
      setSubmitMode('创建中…', true);

      var payload = { auto_verify_isolation: autoIsolate };
      if (typedId) payload.session_id = typedId;

      api('POST', '/api/sessions', payload).then(function (created) {
        createdSessionId = created.session_id || typedId || null;
        stages[0].status = 'done';
        stages[0].note = created.session_id || typedId || '';
        stages[1].status = 'done';
        stages[1].note = describeCreateConfig(created.create);
        if (autoIsolate) {
          stages[2].status = 'done';
          stages[2].note = created.isolation ? 'isolation.ok=' + String(created.isolation.ok) : '服务端未返回 isolation';
        } else {
          stages[2].status = 'skip';
          stages[2].note = '未勾选';
        }
        renderStages(stages);

        if (!packageName) {
          return null;
        }
        stages[3].status = 'active';
        renderStages(stages);
        return api('POST', '/api/sessions/' + enc(createdSessionId) + '/import', {
          package: packageName,
          include_hidden: false
        }).then(function (imported) {
          stages[3].status = 'done';
          stages[3].note = (imported.files === undefined ? '?' : imported.files) + ' 个文件';
          renderStages(stages);
          return null;
        }).catch(function (importError) {
          stages[3].status = 'fail';
          stages[3].note = importError.code || '失败';
          renderStages(stages);
          var extra = el('div');
          extra.appendChild(textNode('场次已创建（' + createdSessionId + '），但导入题包失败；可关闭后到「题包」页重试。'));
          append(extra, jsonDetails(importError.detail || { message: importError.message, code: importError.code }, '导入错误 detail'));
          showError('导入题包失败：' + apiErrorText(importError), extra);
          busy = false;
          setSubmitMode('完成并进入场次', false);
          return null;
        });
      }).then(function () {
        if (busy === false && createdSessionId) return null;
        if (!createdSessionId) return null;
        finishIntoSession();
        return null;
      }).catch(function (error) {
        busy = false;
        if (error instanceof ApiError && error.code === 'ISOLATION_FAILED') {
          stages[0].status = 'done';
          stages[1].status = 'done';
          stages[2].status = 'fail';
          stages[2].note = 'HTTP ' + error.status;
          renderStages(stages);
          var checks = extractChecks(error.detail) || [];
          var extra = el('div');
          if (checks.length) extra.appendChild(renderChecks(checks));
          if (error.detail) extra.appendChild(jsonDetails(error.detail, 'error.detail JSON'));
          showError((error.detail && error.detail.destroyed === false)
            ? '隔离自检未通过（沙箱未能确认销毁，请到概览执行「残留校验」）：' + error.message
            : '隔离自检未通过，沙箱已自动销毁。', extra);
          if (error.detail && error.detail.session_id) {
            createdSessionId = error.detail.session_id;
            setSubmitMode('关闭并查看场次记录', false);
          } else {
            setSubmitMode('创建考试', false);
          }
          loadSessions({ silent: true });
          return;
        }
        var activeStage = null;
        for (var i = 0; i < stages.length; i += 1) {
          if (stages[i].status === 'active') activeStage = stages[i];
        }
        if (activeStage) activeStage.status = 'fail';
        renderStages(stages);
        var extraNodes = null;
        if (error && error.detail) extraNodes = jsonDetails(error.detail, 'error.detail JSON');
        showError('创建考试失败：' + apiErrorText(error), extraNodes);
        setSubmitMode('创建考试', false);
      });
    });

    /* 异步加载题包下拉，不阻塞弹层出现 */
    api('GET', '/api/packages').then(function (data) {
      packageSelect.disabled = false;
      var entries = Array.isArray(data.entries) ? data.entries : [];
      while (packageSelect.options.length > 0) packageSelect.remove(0);
      var placeholder = el('option', null, '不导入题包（可稍后在「题包」页导入）');
      placeholder.value = '';
      packageSelect.appendChild(placeholder);
      for (var i = 0; i < entries.length; i += 1) {
        var entry = entries[i] || {};
        var name = entry.name ? String(entry.name) : '';
        if (!name) continue;
        var option = el('option', null, (entry.type === 'dir' ? '[目录] ' : '[文件] ') + name + '  (' + fmtBytes(entry.size) + ')');
        option.value = name;
        packageSelect.appendChild(option);
      }
      if (!entries.length) {
        var none = el('option', null, '（packages/ 为空）');
        none.value = '';
        none.disabled = true;
        packageSelect.appendChild(none);
      }
    }).catch(function (error) {
      packageSelect.disabled = false;
      clear(packageSelect);
      var opt = el('option', null, '（题包列表加载失败，可稍后导入）');
      opt.value = '';
      packageSelect.appendChild(opt);
      showError('加载题包列表失败：' + apiErrorText(error));
    });
  }

  /* ======================================================================
   * 8. 概览
   * ==================================================================== */

  function kpiCell(label, buildValue, subText) {
    var cell = el('div', 'kpi');
    cell.appendChild(el('div', 'kpi-label', label));
    var value = el('div', 'kpi-value');
    if (typeof buildValue === 'function') {
      buildValue(value);
    } else if (buildValue instanceof Node) {
      /* 允许直接传一个已经构建好的节点（例如状态徽章 + 文本的组合）。 */
      value.appendChild(buildValue);
    } else if (buildValue !== undefined && buildValue !== null) {
      value.textContent = String(buildValue);
    }
    cell.appendChild(value);
    if (subText) cell.appendChild(el('div', 'kpi-sub', subText));
    return cell;
  }

  function errorLikeBox(code, message, detail) {
    var box = el('div', 'result-box result-fail');
    var head = el('div', 'result-head');
    head.appendChild(badge('fail', '错误'));
    head.appendChild(el('span', 'result-title', code ? String(code) : '错误'));
    box.appendChild(head);
    if (message) box.appendChild(el('div', 'result-message', String(message)));
    if (detail !== undefined && detail !== null) box.appendChild(jsonDetails(detail, 'detail JSON'));
    return box;
  }

  function renderMetrics(status) {
    clear(dom.ovMetrics);
    var statusObject = status && typeof status === 'object' ? status : {};
    if (statusObject.metrics_error) {
      dom.ovMetrics.appendChild(errorLikeBox('metrics_error', '读取实时 metrics 失败', statusObject.metrics_error));
      return;
    }
    var metrics = statusObject.metrics;
    if (!isObject(metrics)) {
      var reason = statusObject.sandbox_state === 'UNREACHABLE' ? '沙箱不可达，暂无 metrics' : '（无 metrics）';
      dom.ovMetrics.appendChild(el('div', 'empty-note', reason));
      return;
    }
    var keys = Object.keys(metrics).sort();
    if (!keys.length) {
      dom.ovMetrics.appendChild(el('div', 'empty-note', '（metrics 为空 dict）'));
      return;
    }
    var table = el('table', 'metrics-table');
    var thead = el('thead');
    var headRow = el('tr');
    headRow.appendChild(el('th', null, 'key'));
    headRow.appendChild(el('th', null, 'value'));
    thead.appendChild(headRow);
    table.appendChild(thead);
    var tbody = el('tbody');
    for (var i = 0; i < keys.length; i += 1) {
      var key = keys[i];
      var value = metrics[key];
      var row = el('tr');
      row.appendChild(el('td', 'metrics-key mono', key));
      var valueCell = el('td');
      if (isPrimitive(value)) {
        valueCell.appendChild(el('span', 'mono', value === null ? 'null' : String(value)));
      } else {
        valueCell.appendChild(el('pre', 'pre-json', jsonText(value)));
      }
      row.appendChild(valueCell);
      tbody.appendChild(row);
    }
    table.appendChild(tbody);
    dom.ovMetrics.appendChild(table);
  }

  function renderOverview() {
    var hasSession = !!state.selectedId;
    if (!hasSession) {
      setHidden(dom.ovView, true);
      setHidden(dom.ovPlaceholder, false);
      clear(dom.ovPlaceholder);
      dom.ovPlaceholder.appendChild(textNode('从左侧选择一个场次，或点击「+ 新建考试」。'));
      return;
    }
    if (!state.detail && (state.detailLoading || !state.detailError)) {
      setHidden(dom.ovView, true);
      setHidden(dom.ovPlaceholder, false);
      clear(dom.ovPlaceholder);
      dom.ovPlaceholder.appendChild(el('span', 'loading-text', '正在加载场次 ' + state.selectedId + ' …'));
      return;
    }
    if (!state.detail && state.detailError) {
      setHidden(dom.ovView, true);
      setHidden(dom.ovPlaceholder, false);
      clear(dom.ovPlaceholder);
      dom.ovPlaceholder.appendChild(el('div', null, '无法加载场次详情：' + apiErrorText(state.detailError)));
      dom.ovPlaceholder.appendChild(button('重试', '', function () {
        loadSessionDetail(state.selectedId);
      }));
      return;
    }

    var detail = state.detail || {};
    var record = detail.record && typeof detail.record === 'object' ? detail.record : {};
    var status = detail.status && typeof detail.status === 'object' ? detail.status : {};
    var answer = detail.answer && typeof detail.answer === 'object' ? detail.answer : {};
    var policy = state.health && state.health.policy ? state.health.policy : {};

    setHidden(dom.ovPlaceholder, true);
    setHidden(dom.ovView, false);
    setText(dom.ovSessionLabel, state.selectedId || '');

    /* KPI 网格 */
    clear(dom.ovKpis);

    var statusNode = el('span');
    statusNode.appendChild(statusBadge(record.status));
    if (record.status) statusNode.appendChild(el('span', 'dim small', ' ' + String(record.status)));
    dom.ovKpis.appendChild(kpiCell('状态', statusNode, detail.status_error ? 'status 调用失败：' + (detail.status_error.code || '') : ''));

    var sandboxId = record.sandbox_id ? String(record.sandbox_id) : '';
    var sandboxText = el('span', 'mono', sandboxId || '—');
    sandboxText.title = sandboxId;
    dom.ovKpis.appendChild(kpiCell('sandbox_id', function (value) {
      value.appendChild(sandboxText);
      if (sandboxId) value.appendChild(copyButton(sandboxId, sandboxText));
    }, sandboxId ? '副本仅本机可见' : ''));

    dom.ovKpis.appendChild(kpiCell('创建时间', fmtLocal(record.created_at, true), fmtLocalShort(record.created_at)));

    var expiresAt = status.expires_at || record.expires_at || null;
    dom.ovKpis.appendChild(kpiCell('过期时间 expires_at',
      expiresAt ? fmtLocal(expiresAt, true) : '—',
      status.sandbox_state ? 'sandbox_state: ' + status.sandbox_state : ''));

    dom.ovKpis.appendChild(kpiCell('命令次数 exec_calls',
      record.exec_calls === undefined || record.exec_calls === null ? '0' : String(record.exec_calls),
      policy.max_exec_calls !== undefined ? '预算 ' + policy.max_exec_calls + ' 次' : ''));

    dom.ovKpis.appendChild(kpiCell('累计耗时 exec_seconds',
      fmtSeconds(record.exec_seconds === undefined ? 0 : record.exec_seconds),
      policy.max_exec_seconds_total !== undefined ? '预算 ' + policy.max_exec_seconds_total + 's' : ''));

    var packageInfo = record.package && typeof record.package === 'object' ? record.package : {};
    dom.ovKpis.appendChild(kpiCell('package 文件数',
      packageInfo.files === undefined ? '0' : String(packageInfo.files),
      packageInfo.imported_at ? '导入于 ' + fmtLocal(packageInfo.imported_at, true) : '未导入题包'));

    var answerNode = el('span');
    if (answer.exported === true) {
      answerNode.appendChild(badge('ok', '已导出'));
      answerNode.appendChild(el('span', 'small', ' ' + (answer.file_count === undefined ? '?' : answer.file_count) + ' 个文件'));
    } else {
      answerNode.appendChild(badge('muted', '未导出'));
      if (answer.error) answerNode.appendChild(el('span', 'small', ' manifest 读取失败'));
    }
    dom.ovKpis.appendChild(kpiCell('答卷状态', answerNode,
      answer.exported ? fmtBytes(answer.bytes) + (answer.complete === false ? ' · 不完整' : '') : '销毁闸门生效'));

    /* 限额 chips（来自 record.limits） */
    clear(dom.ovLimits);
    var limits = record.limits && typeof record.limits === 'object' ? record.limits : {};
    var limitKeys = Object.keys(limits);
    if (!limitKeys.length) {
      dom.ovLimits.appendChild(el('span', 'dim small', '—'));
    } else {
      for (var i = 0; i < limitKeys.length; i += 1) {
        var chip = el('span', 'chip');
        chip.appendChild(textNode(limitKeys[i] + ' '));
        chip.appendChild(el('strong', null, isPrimitive(limits[limitKeys[i]]) ? String(limits[limitKeys[i]]) : jsonText(limits[limitKeys[i]])));
        dom.ovLimits.appendChild(chip);
      }
    }

    /* metrics */
    renderMetrics(status);

    /* status_error 提示 */
    if (detail.status_error) {
      var statusErrorBox = errorLikeBox('status_error', 'svc.status() 调用失败（不影响其余信息）', detail.status_error);
      dom.ovMetrics.appendChild(statusErrorBox);
    }
  }

  function loadSessionDetail(sessionId, options) {
    var opts = options || {};
    var token = state.detailToken + 1;
    state.detailToken = token;
    state.detailLoading = true;
    state.detailError = null;
    renderOverview();
    return api('GET', '/api/sessions/' + enc(sessionId)).then(function (data) {
      if (token !== state.detailToken || state.selectedId !== sessionId) return null;
      state.detail = data;
      return data;
    }).catch(function (error) {
      if (token !== state.detailToken || state.selectedId !== sessionId) return null;
      state.detail = null;
      state.detailError = error;
      if (!opts.silent) toast('err', '加载场次详情失败：' + apiErrorText(error));
      return null;
    }).finally(function () {
      if (token === state.detailToken) {
        state.detailLoading = false;
        renderOverview();
        if (state.activeTab === 'answers') renderAnswers();
      }
    });
  }

  function reloadDetailQuietly() {
    if (!state.selectedId) return Promise.resolve(null);
    return loadSessionDetail(state.selectedId, { silent: true });
  }

  function overviewActionIsolation(btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '自检中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/verify-isolation', {}).then(function (data) {
        var ok = data.ok === true;
        var result = makeResultBox('隔离自检', ok);
        var message = ok ? '沙箱自报隔离自检通过（权威判定仍以 tests/acceptance.py 为准）。' : '沙箱自报隔离自检未通过。';
        fillSuccessResult(result.body, data, message, { noJson: false });
        if (data.note) result.body.appendChild(el('div', 'error-hint', 'note: ' + String(data.note)));
        pushOverviewResult(result.box);
        toast(ok ? 'ok' : 'err', ok ? '隔离自检通过（沙箱自报）' : '隔离自检未通过（沙箱自报）');
        reloadDetailQuietly();
      }).catch(function (error) {
        logOverviewError('隔离自检', error);
        toast('err', '隔离自检请求失败：' + apiErrorText(error));
      });
    });
  }

  function overviewActionExport(btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '导出中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/export', { allow_partial: false }).then(function (data) {
        var result = makeResultBox('导出答卷', true);
        fillSuccessResult(result.body, data, '导出完成：' + (data.file_count === undefined ? '?' : data.file_count) + ' 个文件 · ' + fmtBytes(data.bytes) + (data.complete === false ? '（不完整）' : ''));
        pushOverviewResult(result.box);
        toast('ok', '答卷已导出：' + (data.file_count === undefined ? '?' : data.file_count) + ' 个文件');
        reloadDetailQuietly();
        if (state.activeTab === 'answers') renderAnswers();
      }).catch(function (error) {
        var result = makeResultBox('导出答卷', false);
        fillApiErrorResult(result.body, error);
        if (error instanceof ApiError && error.status === 400 && /already exported/i.test(error.message)) {
          result.body.appendChild(el('div', 'error-hint', '该场次已导出过答卷；如确需重新导出，请到「答卷」页勾选 allow_partial 后重试。'));
        }
        pushOverviewResult(result.box);
        toast('err', '导出失败：' + apiErrorText(error));
      });
    });
  }

  function buildVerifyAnswerBox(title, verifyResult) {
    var ok = !!(verifyResult && verifyResult.data && verifyResult.data.ok === true);
    var result = makeResultBox(title, ok);
    if (verifyResult && verifyResult.error) {
      fillApiErrorResult(result.body, verifyResult.error);
      return result;
    }
    var data = (verifyResult && verifyResult.data) || {};
    var summary = el('div', 'verify-summary');
    summary.appendChild(badge(ok ? 'ok' : 'fail', ok ? '复核通过' : '复核未通过'));
    summary.appendChild(el('span', 'kv-inline', 'checked ' + (data.checked === undefined ? '?' : data.checked) + ' / expected ' + (data.expected === undefined ? '?' : data.expected)));
    var mismatches = Array.isArray(data.mismatches) ? data.mismatches : [];
    var missing = Array.isArray(data.missing) ? data.missing : [];
    summary.appendChild(el('span', 'kv-inline', 'mismatches ' + mismatches.length + ' · missing ' + missing.length));
    result.body.appendChild(summary);
    if (mismatches.length) {
      result.body.appendChild(el('div', 'block-title', 'mismatches（' + mismatches.length + '）'));
      for (var i = 0; i < mismatches.length; i += 1) {
        var mismatch = mismatches[i];
        var row = el('div', 'mismatch-row');
        var path = mismatch && typeof mismatch === 'object'
          ? (mismatch.path || mismatch.relative_path || mismatch.name || '(unknown path)')
          : String(mismatch);
        row.appendChild(el('div', 'mono', path));
        if (isObject(mismatch)) {
          var lines = [];
          if (mismatch.reason) lines.push('reason: ' + mismatch.reason);
          if (mismatch.expected) lines.push('expected: ' + mismatch.expected);
          if (mismatch.actual) lines.push('actual: ' + mismatch.actual);
          row.appendChild(el('div', 'dim small', lines.join(' · ')));
        }
        result.body.appendChild(row);
      }
    }
    if (missing.length) {
      result.body.appendChild(el('div', 'block-title', 'missing（' + missing.length + '）'));
      for (var j = 0; j < missing.length; j += 1) {
        var missingPath = typeof missing[j] === 'string' ? missing[j] : jsonText(missing[j]);
        result.body.appendChild(el('div', 'missing-row', missingPath));
      }
    }
    result.body.appendChild(jsonDetails(data, '响应 JSON'));
    return result;
  }

  function overviewActionVerify(btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '复核中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/verify-answers', {}).then(function (data) {
        pushOverviewResult(buildVerifyAnswerBox('复核答卷', { data: data }).box);
        var ok = data.ok === true;
        toast(ok ? 'ok' : 'err', ok
          ? '答卷复核通过：' + (data.checked === undefined ? '?' : data.checked) + '/' + (data.expected === undefined ? '?' : data.expected) + ' 文件一致'
          : '答卷复核未通过：mismatches ' + (Array.isArray(data.mismatches) ? data.mismatches.length : 0) + ' · missing ' + (Array.isArray(data.missing) ? data.missing.length : 0));
        state.answerVerify = { at: new Date(), data: data };
        reloadDetailQuietly();
      }).catch(function (error) {
        state.answerVerify = { at: new Date(), error: error };
        pushOverviewResult(buildVerifyAnswerBox('复核答卷', { error: error }).box);
        toast('err', '复核答卷请求失败：' + apiErrorText(error));
      });
    });
  }

  function overviewActionResidue(btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '校验中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/verify-residue', {}).then(function (data) {
        var result = makeResultBox('残留校验', true);
        fillSuccessResult(result.body, data, '未检测到残留。');
        pushOverviewResult(result.box);
        toast('ok', '残留校验通过：未检测到残留');
      }).catch(function (error) {
        var result = makeResultBox('残留校验', false);
        fillApiErrorResult(result.body, error);
        pushOverviewResult(result.box);
        toast('err', error instanceof ApiError && error.code === 'RESIDUE_DETECTED' ? '检测到残留：请查看结果面板的 checks' : '残留校验失败：' + apiErrorText(error));
      });
    });
  }

  function overviewActionRefresh(btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '刷新中…', function () {
      return loadSessionDetail(sessionId, { silent: true }).then(function () {
        if (!state.detail) {
          logOverviewError('刷新状态', state.detailError || new ApiError(0, 'EMPTY_DETAIL', '未取到场次详情', null, ''));
          toast('err', '刷新状态失败：' + apiErrorText(state.detailError));
          return;
        }
        var detail = state.detail;
        var result = makeResultBox('刷新状态', true);
        fillSuccessResult(result.body, detail.status || { status: detail.record ? detail.record.status : null }, '已重新拉取 GET /api/sessions/' + sessionId + '。');
        pushOverviewResult(result.box);
        toast('ok', '状态已刷新');
      });
    });
  }

  function openDestroyModal() {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    var detail = state.detail || {};
    var answer = detail.answer && typeof detail.answer === 'object' ? detail.answer : {};
    var exported = answer.exported === true;

    var wordBox = el('div', 'mono-box', sessionId);
    var input = el('input');
    input.type = 'text';
    input.spellcheck = false;
    input.autocomplete = 'off';
    input.placeholder = '输入完整 session_id 以确认';
    input.setAttribute('aria-label', '确认 session id');

    var reasonInput = el('input');
    reasonInput.type = 'text';
    reasonInput.spellcheck = false;
    reasonInput.autocomplete = 'off';
    reasonInput.placeholder = exported ? '答卷已导出，无需 force_reason' : '可选：写清强制销毁原因（会写入审计）';
    reasonInput.disabled = exported;

    var errorBox = el('div', 'modal-error');
    errorBox.hidden = true;

    var body = el('div');
    var warn = el('div', 'warn-block');
    warn.appendChild(textNode('销毁不可恢复：沙箱会被立即删除，未导出的答卷将永久丢失。'));
    body.appendChild(warn);
    body.appendChild(el('div', 'block-title', '确认对象'));
    body.appendChild(wordBox);
    var typedRow = el('div', 'typed-row');
    typedRow.appendChild(el('label', null, '请输入完整 session_id：'));
    typedRow.appendChild(input);
    body.appendChild(typedRow);

    var reasonRow = el('div', 'field-row');
    reasonRow.appendChild(el('label', null, 'force_reason（可选）'));
    reasonRow.appendChild(reasonInput);
    reasonRow.appendChild(el('div', 'form-note', exported
      ? '该场次答卷已导出，销毁闸门直接生效，force_reason 输入已禁用。'
      : '未导出答卷时，服务端要求提供 force_reason 才会放行；成功与原因都会写入审计。'));
    body.appendChild(reasonRow);
    body.appendChild(errorBox);
    if (detail.status_error) body.appendChild(el('div', 'form-note', 'status 调用失败：' + (detail.status_error.code || '')));

    var confirmBtn = button('确认销毁', 'btn-danger');
    confirmBtn.disabled = true;
    var cancelBtn = button('取消', '', function () { closeModal(); });
    var modal = openModal({
      title: '销毁沙箱',
      subtitle: 'DELETE /api/sessions/' + sessionId,
      size: 'narrow',
      body: body,
      footer: [cancelBtn, confirmBtn]
    });

    input.addEventListener('input', function () {
      confirmBtn.disabled = input.value !== sessionId;
    });

    confirmBtn.addEventListener('click', function () {
      if (input.value !== sessionId) {
        confirmBtn.disabled = true;
        return;
      }
      var payload = {};
      var reason = reasonInput.value.trim();
      if (!exported && reason) payload.force_reason = reason;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      confirmBtn.textContent = '销毁中…';
      errorBox.hidden = true;
      api('DELETE', '/api/sessions/' + enc(sessionId), payload).then(function (data) {
        var destroy = data.destroy && typeof data.destroy === 'object' ? data.destroy : {};
        closeModal();
        toast('ok', destroy.already_destroyed ? '已确认消失（该场次此前已销毁）' : '已确认消失：' + sessionId);
        loadSessions({ silent: true });
        loadSessionDetail(sessionId, { silent: true });
        if (state.activeTab === 'audit') loadAudit();
      }).catch(function (error) {
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        confirmBtn.textContent = '确认销毁';
        errorBox.hidden = false;
        clear(errorBox);
        errorBox.appendChild(textNode('销毁失败：' + apiErrorText(error)));
        if (error instanceof ApiError) {
          var hint = apiExtraHint(error);
          if (hint) errorBox.appendChild(el('div', 'error-hint', hint));
          if (error.detail) {
            var checks = extractChecks(error.detail);
            if (checks && checks.length) errorBox.appendChild(renderChecks(checks));
            errorBox.appendChild(jsonDetails(error.detail, 'detail JSON'));
          }
        }
        toast('err', '销毁失败：' + apiErrorText(error));
      });
    });
  }

  /* ======================================================================
   * 9. 终端
   * ==================================================================== */

  function resetTerminalForSession(sessionId) {
    if (!dom.termOutput) return;
    clear(dom.termOutput);
    var note = el('div', 'exec-note', '已切换到 ' + sessionId + '（输出仅属于当前场次）');
    dom.termOutput.appendChild(note);
  }

  function setExecMode(mode) {
    state.execMode = mode === 'argv' ? 'argv' : 'shell';
    var buttons = dom.termMode ? dom.termMode.querySelectorAll('[data-mode]') : [];
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].classList.toggle('active', buttons[i].getAttribute('data-mode') === state.execMode);
    }
    setText(dom.termModeHint, state.execMode === 'argv'
      ? 'argv：按单双引号与反斜杠转义分词后直接执行（不经过 shell）'
      : 'shell：整行作为 command 交给 /bin/sh -c');
  }

  function showTermHint(message) {
    setHidden(dom.termHint, false);
    setText(dom.termHint, message);
  }

  function hideTermHint() {
    setHidden(dom.termHint, true);
    setText(dom.termHint, '');
  }

  function tokenizeArgv(input) {
    var tokens = [];
    var current = '';
    var hasToken = false;
    var quote = null;
    var i = 0;
    while (i < input.length) {
      var ch = input.charAt(i);
      if (quote) {
        if (ch === quote) {
          quote = null;
        } else if (ch === '\\' && quote === '"') {
          i += 1;
          if (i >= input.length) throw new Error('反斜杠后缺少字符（在双引号内）');
          current += input.charAt(i);
        } else {
          current += ch;
        }
        hasToken = true;
      } else if (ch === ' ' || ch === '\t' || ch === '\n') {
        if (hasToken) {
          tokens.push(current);
          current = '';
          hasToken = false;
        }
      } else if (ch === '"' || ch === "'") {
        quote = ch;
        hasToken = true;
      } else if (ch === '\\') {
        i += 1;
        if (i >= input.length) throw new Error('反斜杠后缺少字符');
        current += input.charAt(i);
        hasToken = true;
      } else {
        current += ch;
        hasToken = true;
      }
      i += 1;
    }
    if (quote) throw new Error(quote === '"' ? '未闭合的双引号' : '未闭合的单引号');
    if (hasToken) tokens.push(current);
    if (!tokens.length) throw new Error('命令为空');
    return tokens;
  }

  function pushExecHistory(command) {
    var history = state.execHistory;
    if (!history.length || history[history.length - 1] !== command) history.push(command);
    if (history.length > 100) history.shift();
    state.execHistoryPos = history.length;
  }

  function historyStep(delta) {
    var history = state.execHistory;
    if (!history.length) return;
    var pos = state.execHistoryPos;
    if (pos < 0 || pos > history.length) pos = history.length;
    pos += delta;
    if (pos >= history.length) {
      state.execHistoryPos = history.length;
      dom.termInput.value = '';
      return;
    }
    if (pos < 0) pos = 0;
    state.execHistoryPos = pos;
    dom.termInput.value = history[pos];
    window.requestAnimationFrame(function () {
      var length = dom.termInput.value.length;
      try {
        dom.termInput.setSelectionRange(length, length);
      } catch (err) {
        /* 某些输入类型不支持 setSelectionRange，忽略 */
      }
    });
  }

  function scrollTerminal() {
    if (!dom.termOutput) return;
    dom.termOutput.scrollTop = dom.termOutput.scrollHeight;
  }

  function createExecBlock(command) {
    var block = el('div', 'exec-block');
    var head = el('div', 'exec-head');
    head.appendChild(el('span', 'exec-time', fmtClock(new Date())));
    head.appendChild(el('span', 'exec-cmd mono', command));
    var body = el('div', 'exec-body');
    body.appendChild(el('div', 'exec-note exec-running', '执行中…'));
    block.appendChild(head);
    block.appendChild(body);
    dom.termOutput.appendChild(block);
    scrollTerminal();
    return { block: block, head: head, body: body };
  }

  function normalizeExecResult(data) {
    if (data && typeof data === 'object') {
      if (data.exit_code !== undefined || data.stdout !== undefined || data.stderr !== undefined) return data;
      if (data.exec && typeof data.exec === 'object') return data.exec;
      if (data.result && typeof data.result === 'object') return data.result;
    }
    return {};
  }

  function completeExecBlock(handle, rawData) {
    var data = normalizeExecResult(rawData);
    var timedOut = data.timed_out === true || data.exit_code === 124;
    var exitCode = data.exit_code;
    var ok = !timedOut && exitCode === 0;
    var exitKind = timedOut ? 'timeout' : (ok ? 'ok' : 'fail');
    var exitText = timedOut ? '超时' + (exitCode === undefined ? '' : '（exit ' + exitCode + '）') : 'exit ' + (exitCode === undefined ? '?' : exitCode);
    handle.head.appendChild(el('span', 'exec-exit exec-exit-' + exitKind, exitText));
    if (data.duration_ms !== undefined) handle.head.appendChild(el('span', 'exec-duration', fmtMs(data.duration_ms)));
    if (data.exec_calls_used !== undefined) handle.head.appendChild(el('span', 'exec-duration', '累计 ' + data.exec_calls_used + ' 次'));
    clear(handle.body);
    var stdout = typeof data.stdout === 'string' ? data.stdout : '';
    var stderr = typeof data.stderr === 'string' ? data.stderr : '';
    if (stdout) handle.body.appendChild(el('pre', 'exec-pre exec-stdout', stdout));
    if (stderr) handle.body.appendChild(el('pre', 'exec-pre exec-stderr', stderr));
    if (!stdout && !stderr) handle.body.appendChild(el('div', 'exec-note exec-empty', '（无输出）'));
    if (timedOut) handle.body.appendChild(el('div', 'exec-note', '命令在超时时间内未结束，可能已被终止。'));
    scrollTerminal();
  }

  function failExecBlock(handle, error) {
    handle.head.appendChild(el('span', 'exec-exit exec-exit-fail', '请求失败'));
    clear(handle.body);
    var result = makeResultBox('exec 请求失败', false);
    fillApiErrorResult(result.body, error);
    handle.body.appendChild(result.box);
    scrollTerminal();
  }

  function submitExec() {
    if (state.execRunning) return;
    if (!ensureSessionSelected()) return;
    var raw = dom.termInput.value;
    if (!raw || !raw.trim()) {
      showTermHint('命令不能为空');
      return;
    }
    var cwd = (dom.termCwd.value || '').trim() || workspaceRoot();
    var timeout = Number(dom.termTimeout.value);
    if (!isFinite(timeout) || Math.floor(timeout) !== timeout || timeout < 1 || timeout > 120) {
      showTermHint('timeout 必须是 1-120 之间的整数');
      return;
    }
    hideTermHint();

    var sessionId = state.selectedId;
    var body = { cwd: cwd, timeout: timeout };
    var displayCommand = raw.trim();
    if (state.execMode === 'argv') {
      var argv;
      try {
        argv = tokenizeArgv(raw);
      } catch (err) {
        showTermHint('argv 解析失败：' + (err && err.message ? err.message : String(err)));
        return;
      }
      body.argv = argv;
      displayCommand = 'argv ' + JSON.stringify(argv);
    } else {
      body.command = raw.trim();
      body.shell = true;
    }

    pushExecHistory(raw.trim());
    dom.termInput.value = '';
    state.execRunning = true;
    dom.termRun.disabled = true;
    dom.termRun.textContent = '执行中…';
    var handle = createExecBlock(displayCommand);

    api('POST', '/api/sessions/' + enc(sessionId) + '/exec', body).then(function (data) {
      completeExecBlock(handle, data);
      if (state.selectedId === sessionId) {
        reloadDetailQuietly();
        loadSessions({ silent: true });
      }
    }).catch(function (error) {
      failExecBlock(handle, error);
      toast('err', 'exec 失败：' + apiErrorText(error));
    }).finally(function () {
      state.execRunning = false;
      dom.termRun.disabled = false;
      dom.termRun.textContent = '执行';
      if (state.activeTab === 'terminal') {
        try {
          dom.termInput.focus();
        } catch (err) {
          /* 忽略焦点错误 */
        }
      }
    });
  }

  function bindTerminal() {
    dom.termMode.addEventListener('click', function (event) {
      var target = event.target;
      if (!target || target.nodeType !== 1) return;
      var btn = target.closest('[data-mode]');
      if (!btn) return;
      setExecMode(btn.getAttribute('data-mode'));
    });
    dom.termChips.addEventListener('click', function (event) {
      var target = event.target;
      if (!target || target.nodeType !== 1) return;
      var btn = target.closest('[data-cmd]');
      if (!btn) return;
      dom.termInput.value = btn.getAttribute('data-cmd') || '';
      dom.termInput.focus();
    });
    dom.termRun.addEventListener('click', submitExec);
    dom.termInput.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        submitExec();
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        historyStep(-1);
        return;
      }
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        historyStep(1);
      }
    });
    setExecMode('shell');
  }

  /* ======================================================================
   * 10. 文件
   * ==================================================================== */

  function fileTypeLabel(type) {
    if (type === 'dir') return '目录';
    if (type === 'file') return '文件';
    if (type === 'link') return '链接';
    return type ? String(type) : '未知';
  }

  function loadFiles(path) {
    if (!state.selectedId) return Promise.resolve();
    var sessionId = state.selectedId;
    state.filesPath = path || workspaceRoot();
    state.filesLoading = true;
    state.filesError = null;
    renderFiles();
    return api('GET', '/api/sessions/' + enc(sessionId) + '/files?path=' + enc(state.filesPath)).then(function (data) {
      if (state.selectedId !== sessionId) return null;
      state.filesData = data;
      return data;
    }).catch(function (error) {
      if (state.selectedId !== sessionId) return null;
      state.filesData = null;
      state.filesError = error;
      toast('err', '读取目录失败：' + apiErrorText(error));
      return null;
    }).finally(function () {
      if (state.selectedId === sessionId) {
        state.filesLoading = false;
        renderFiles();
      }
    });
  }

  function renderCrumb(currentPath) {
    clear(dom.filesCrumb);
    var root = workspaceRoot();
    var relative = '';
    if (currentPath === root) relative = '';
    else if (currentPath.indexOf(root + '/') === 0) relative = currentPath.slice(root.length + 1);
    else relative = '';

    if (!relative) {
      dom.filesCrumb.appendChild(el('span', 'crumb-current', root));
    } else {
      dom.filesCrumb.appendChild(button(root, 'crumb', function () { loadFiles(root); }));
    }
    var segments = relative ? relative.split('/').filter(Boolean) : [];
    var accumulated = root;
    for (var i = 0; i < segments.length; i += 1) {
      accumulated += '/' + segments[i];
      dom.filesCrumb.appendChild(el('span', 'crumb-sep', '/'));
      if (i === segments.length - 1) {
        dom.filesCrumb.appendChild(el('span', 'crumb-current', segments[i]));
      } else {
        (function (targetPath, label) {
          dom.filesCrumb.appendChild(button(label, 'crumb', function () { loadFiles(targetPath); }));
        })(accumulated, segments[i]);
      }
    }
    dom.filesCrumb.appendChild(el('span', 'spacer'));
    var refreshBtn = button('刷新', 'btn-small', function () { loadFiles(currentPath); });
    dom.filesCrumb.appendChild(refreshBtn);
  }

  function renderFiles() {
    var hasSession = !!state.selectedId;
    setHidden(dom.filesPlaceholder, hasSession);
    if (!hasSession) {
      setHidden(dom.filesView, true);
      clear(dom.filesPlaceholder);
      dom.filesPlaceholder.appendChild(textNode('请先选择场次。'));
      return;
    }
    setHidden(dom.filesView, false);
    setHidden(dom.filesEmpty, true);
    setHidden(dom.filesHint, true);
    clear(dom.filesHint);
    clear(dom.filesTable);
    var path = state.filesPath || workspaceRoot();
    renderCrumb(path);

    if (state.filesLoading) {
      dom.filesTable.appendChild(el('div', 'table-empty', '读取中…'));
      return;
    }
    if (state.filesError) {
      setHidden(dom.filesHint, false);
      dom.filesHint.appendChild(textNode('读取 ' + path + ' 失败：' + apiErrorText(state.filesError)));
      dom.filesHint.appendChild(button('重试', 'btn-small', function () { loadFiles(path); }));
      return;
    }
    var data = state.filesData;
    var entries = data && Array.isArray(data.entries) ? data.entries : [];
    if (!entries.length) {
      setHidden(dom.filesEmpty, false);
      return;
    }
    var table = el('table', 'data-table');
    var thead = el('thead');
    var headRow = el('tr');
    var headers = ['名称', '类型', '大小', '权限 mode'];
    for (var h = 0; h < headers.length; h += 1) headRow.appendChild(el('th', null, headers[h]));
    thead.appendChild(headRow);
    table.appendChild(thead);
    var tbody = el('tbody');
    for (var i = 0; i < entries.length; i += 1) {
      var entry = entries[i] && typeof entries[i] === 'object' ? entries[i] : {};
      var name = entry.name === undefined || entry.name === null ? '' : String(entry.name);
      var type = entry.type || 'file';
      var entryPath = joinPath(path, name);
      var row = el('tr');

      var nameCell = el('td');
      var isDir = type === 'dir';
      var nameBtn = el('button', isDir ? 'dir-link' : 'file-link', name + (isDir ? '/' : ''));
      nameBtn.type = 'button';
      nameBtn.title = entryPath;
      (function (targetPath, directory) {
        nameBtn.addEventListener('click', function () {
          if (directory) loadFiles(targetPath);
          else openFileViewer(targetPath);
        });
      })(entryPath, isDir);
      nameCell.appendChild(nameBtn);
      row.appendChild(nameCell);

      row.appendChild(el('td', 'type-cell', fileTypeLabel(type)));
      row.appendChild(el('td', 'size-cell mono', fmtBytes(entry.size)));
      row.appendChild(el('td', 'mode-cell mono', entry.mode === undefined || entry.mode === null ? '—' : String(entry.mode)));
      tbody.appendChild(row);
    }
    table.appendChild(tbody);
    dom.filesTable.appendChild(table);
  }

  function openFileViewer(filePath) {
    if (!state.selectedId) return;
    var sessionId = state.selectedId;
    var modal = openModal({
      title: '文件',
      subtitle: filePath,
      size: 'wide',
      body: el('div', 'empty-note', '读取中…'),
      footer: []
    });

    var fileData = null;
    var editing = false;
    var errorNode = el('div', 'modal-error');
    errorNode.hidden = true;
    var saveError = null;

    function showModalError(message, detail) {
      errorNode.hidden = false;
      clear(errorNode);
      errorNode.appendChild(textNode(message));
      if (detail) errorNode.appendChild(jsonDetails(detail, 'detail JSON'));
      /* 重新挂载：renderViewer() 会清空 modal.body，错误节点必须回到可见容器。 */
      if (errorNode.parentNode !== modal.body) modal.body.appendChild(errorNode);
    }

    function hideModalError() {
      errorNode.hidden = true;
      clear(errorNode);
    }

    function closeButton() {
      return button('关闭', '', function () { closeModal(); });
    }

    function renderViewer() {
      clear(modal.body);
      hideModalError();
      if (saveError) showModalError(saveError.message, saveError.detail);

      if (!fileData) {
        modal.body.appendChild(el('div', 'empty-note', '（无数据）'));
        return;
      }
      var meta = el('div', 'file-meta');
      meta.appendChild(el('span', null, 'bytes: ' + (fileData.bytes === undefined ? '—' : fileData.bytes) + '（' + fmtBytes(fileData.bytes) + '）'));
      var shaNode = el('span', 'mono', fileData.sha256 ? String(fileData.sha256) : '—');
      meta.appendChild(shaNode);
      if (fileData.sha256) meta.appendChild(copyButton(String(fileData.sha256), shaNode));
      meta.appendChild(el('span', '', fileData.binary === true ? 'binary: true' : 'binary: false'));
      modal.body.appendChild(meta);

      if (fileData.binary === true) {
        modal.body.appendChild(el('div', 'binary-note', '二进制文件，' + (fileData.bytes === undefined ? '?' : fileData.bytes) + ' 字节，sha256 ' + (fileData.sha256 || '—')));
        clear(modal.foot);
        modal.foot.hidden = false;
        modal.foot.appendChild(closeButton());
        return;
      }

      if (editing) {
        var textarea = el('textarea', 'file-editor');
        textarea.value = typeof fileData.content === 'string' ? fileData.content : '';
        modal.body.appendChild(textarea);
        clear(modal.foot);
        modal.foot.hidden = false;
        var cancelEdit = button('取消编辑', '', function () {
          editing = false;
          saveError = null;
          renderViewer();
        });
        var saveBtn = button('保存', 'btn-primary', function () {
          var content = textarea.value;
          saveBtn.disabled = true;
          saveBtn.textContent = '保存中…';
          hideModalError();
          api('PUT', '/api/sessions/' + enc(sessionId) + '/file', { path: filePath, content: content }).then(function (saved) {
            toast('ok', '已写入 ' + fmtBytes(saved.bytes) + ' · sha256 ' + shortHash(saved.sha256));
            editing = false;
            saveError = null;
            return api('GET', '/api/sessions/' + enc(sessionId) + '/file?path=' + enc(filePath)).then(function (fresh) {
              fileData = fresh;
              renderViewer();
              if (state.selectedId === sessionId) loadFiles(state.filesPath);
            });
          }).catch(function (error) {
            saveError = { message: '保存失败：' + apiErrorText(error), detail: error.detail || null };
            renderViewer();
            toast('err', '保存文件失败：' + apiErrorText(error));
          });
        });
        modal.foot.appendChild(cancelEdit);
        modal.foot.appendChild(saveBtn);
        modal.foot.appendChild(closeButton());
        return;
      }

      var pre = el('pre', 'file-content');
      pre.textContent = typeof fileData.content === 'string' ? fileData.content : '';
      modal.body.appendChild(pre);
      clear(modal.foot);
      modal.foot.hidden = false;
      var editBtn = button('编辑', '', function () {
        editing = true;
        renderViewer();
      });
      modal.foot.appendChild(editBtn);
      modal.foot.appendChild(closeButton());
    }

    clear(modal.foot);
    modal.foot.hidden = false;
    modal.foot.appendChild(closeButton());
    modal.body.appendChild(errorNode);

    api('GET', '/api/sessions/' + enc(sessionId) + '/file?path=' + enc(filePath)).then(function (data) {
      fileData = data;
      renderViewer();
    }).catch(function (error) {
      clear(modal.body);
      var result = makeResultBox('读取文件', false);
      fillApiErrorResult(result.body, error);
      modal.body.appendChild(result.box);
    });
  }

  /* ======================================================================
   * 11. 题包
   * ==================================================================== */

  function loadPackages(options) {
    var opts = options || {};
    state.packagesLoading = true;
    state.packagesError = null;
    renderPackages();
    return api('GET', '/api/packages').then(function (data) {
      state.packages = data;
      return data;
    }).catch(function (error) {
      state.packages = null;
      state.packagesError = error;
      if (!opts.silent) toast('err', '加载题包失败：' + apiErrorText(error));
      return null;
    }).finally(function () {
      state.packagesLoading = false;
      renderPackages();
    });
  }

  function renderPackages() {
    if (!dom.pkList) return;
    clear(dom.pkList);
    setHidden(dom.pkNote, true);
    clear(dom.pkNote);
    setHidden(dom.pkHint, true);
    clear(dom.pkHint);
    setText(dom.pkRoot, '');

    if (state.packagesLoading && !state.packages) {
      dom.pkList.appendChild(el('div', 'placeholder', '加载题包中…'));
      return;
    }
    if (state.packagesError) {
      setHidden(dom.pkHint, false);
      dom.pkHint.appendChild(textNode('加载题包失败：' + apiErrorText(state.packagesError)));
      dom.pkHint.appendChild(button('重试', 'btn-small', function () { loadPackages(); }));
      return;
    }
    var data = state.packages;
    if (!data) {
      dom.pkList.appendChild(el('div', 'placeholder', '尚未加载题包列表。'));
      return;
    }
    setText(dom.pkRoot, data.root ? 'root: ' + data.root : '');
    if (data.exists === false) {
      setHidden(dom.pkNote, false);
      dom.pkNote.appendChild(textNode('packages/ 尚未创建，上传第一个题包即可创建。'));
    }
    var entries = Array.isArray(data.entries) ? data.entries : [];
    if (!entries.length) {
      dom.pkList.appendChild(el('div', 'empty-note', data.exists === false ? '（packages/ 尚未创建）' : '（空）'));
      return;
    }
    for (var i = 0; i < entries.length; i += 1) {
      var entry = entries[i] && typeof entries[i] === 'object' ? entries[i] : {};
      var name = entry.name ? String(entry.name) : '';
      if (!name) continue;
      var row = el('div', 'pkg-row');
      row.appendChild(el('span', 'pkg-name', name));
      row.appendChild(el('span', 'pkg-meta', fileTypeLabel(entry.type) + ' · ' + fmtBytes(entry.size)));
      var actions = el('div', 'pkg-actions');

      var importBtn = button('导入到当前场次', '', function () {
        importPackage(name, importBtn);
      });
      if (!state.selectedId) {
        importBtn.disabled = true;
        importBtn.title = '请先在左侧选择场次';
      }
      actions.appendChild(importBtn);

      var deleteBtn = button('删除', 'btn-danger btn-small', function () {
        openPackageDeleteModal(name);
      });
      actions.appendChild(deleteBtn);
      row.appendChild(actions);
      dom.pkList.appendChild(row);
    }
  }

  function importPackage(name, btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '导入中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/import', {
        package: name,
        include_hidden: false
      }).then(function (data) {
        toast('ok', '已导入 ' + (data.files === undefined ? '?' : data.files) + ' 个文件（' + fmtBytes(data.bytes) + '）到 ' + (data.dest || 'task 目录'));
        reloadDetailQuietly();
        if (state.activeTab === 'files') loadFiles(state.filesPath);
        if (state.activeTab === 'packages') loadPackages({ silent: true });
      }).catch(function (error) {
        toast('err', '导入题包失败：' + apiErrorText(error));
        setHidden(dom.pkHint, false);
        clear(dom.pkHint);
        dom.pkHint.appendChild(textNode('导入 ' + name + ' 失败：' + apiErrorText(error)));
        if (error && error.detail) dom.pkHint.appendChild(jsonDetails(error.detail, 'detail JSON'));
      });
    });
  }

  function packageNameValid(name) {
    if (!PACKAGE_NAME_RE.test(name)) return false;
    var lower = name.toLowerCase();
    for (var i = 0; i < PACKAGE_SUFFIXES.length; i += 1) {
      if (lower.endsWith(PACKAGE_SUFFIXES[i])) return true;
    }
    return false;
  }

  function uploadPackageBytes(name, buffer, overwrite) {
    var options = { rawBody: true };
    if (overwrite) options.headers = { 'X-Exam-Overwrite': '1' };
    return api('PUT', '/api/packages/' + enc(name), buffer, options);
  }

  function handlePackageUpload(file) {
    if (!file) return;
    var name = file.name ? String(file.name) : '';
    if (!packageNameValid(name)) {
      toast('err', '文件名不合法：需匹配 ^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$ 且以 .zip / .tar / .gz / .tgz 结尾');
      dom.pkFile.value = '';
      return;
    }
    if (file.size > MAX_REQUEST_BYTES) {
      toast('err', '文件 ' + fmtBytes(file.size) + ' 超过控制台请求体上限 64 MiB');
      dom.pkFile.value = '';
      return;
    }
    var buffer = null;
    setUploadBusy(true);
    file.arrayBuffer().then(function (data) {
      buffer = data;
      return uploadPackageBytes(name, buffer, false);
    }).then(function (data) {
      toast('ok', '题包已上传：' + name + '（' + fmtBytes(data.bytes) + '，sha256 ' + shortHash(data.sha256) + '）');
      state.packages = null;
      return loadPackages({ silent: true });
    }).catch(function (error) {
      if (error instanceof ApiError && error.status === 409) {
        var overwrite = false;
        try {
          overwrite = window.confirm('题包 ' + name + ' 已存在（新文件 ' + fmtBytes(file.size) + '）。\n确定覆盖吗？');
        } catch (err) {
          overwrite = false;
        }
        if (!overwrite) {
          toast('info', '已取消覆盖上传：' + name);
          return null;
        }
        if (!buffer) throw error;
        return uploadPackageBytes(name, buffer, true).then(function (data) {
          toast('ok', '题包已覆盖：' + name + '（' + fmtBytes(data.bytes) + '）');
          state.packages = null;
          return loadPackages({ silent: true });
        });
      }
      throw error;
    }).catch(function (error) {
      toast('err', '上传题包失败：' + apiErrorText(error));
    }).finally(function () {
      setUploadBusy(false);
      dom.pkFile.value = '';
    });
  }

  function setUploadBusy(busy) {
    if (!dom.pkUploadLabel) return;
    dom.pkUploadLabel.textContent = busy ? '上传中…' : '上传题包';
    dom.pkUploadLabel.classList.toggle('is-busy', !!busy);
    dom.pkFile.disabled = !!busy;
  }

  function openPackageDeleteModal(name) {
    var input = el('input');
    input.type = 'text';
    input.spellcheck = false;
    input.autocomplete = 'off';
    input.placeholder = '输入文件名以确认';
    input.setAttribute('aria-label', '确认文件名');

    var errorBox = el('div', 'modal-error');
    errorBox.hidden = true;
    var body = el('div');
    var warn = el('div', 'warn-block');
    warn.appendChild(textNode('删除题包不可恢复：packages/ 下的该条目会被直接从磁盘移除。'));
    body.appendChild(warn);
    body.appendChild(el('div', 'block-title', '确认对象'));
    body.appendChild(el('div', 'mono-box', name));
    var typedRow = el('div', 'typed-row');
    typedRow.appendChild(el('label', null, '请输入完整文件名：'));
    typedRow.appendChild(input);
    body.appendChild(typedRow);
    body.appendChild(errorBox);

    var confirmBtn = button('删除题包', 'btn-danger');
    confirmBtn.disabled = true;
    var cancelBtn = button('取消', '', function () { closeModal(); });
    var modal = openModal({
      title: '删除题包',
      subtitle: 'DELETE /api/packages/' + name,
      size: 'narrow',
      body: body,
      footer: [cancelBtn, confirmBtn]
    });

    input.addEventListener('input', function () {
      confirmBtn.disabled = input.value !== name;
    });

    confirmBtn.addEventListener('click', function () {
      if (input.value !== name) {
        confirmBtn.disabled = true;
        return;
      }
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      confirmBtn.textContent = '删除中…';
      errorBox.hidden = true;
      api('DELETE', '/api/packages/' + enc(name), { confirm: name }).then(function (data) {
        closeModal();
        toast('ok', '题包已删除：' + (data.removed || name));
        loadPackages({ silent: true });
      }).catch(function (error) {
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        confirmBtn.textContent = '删除题包';
        errorBox.hidden = false;
        clear(errorBox);
        errorBox.appendChild(textNode('删除失败：' + apiErrorText(error)));
        if (error && error.detail) errorBox.appendChild(jsonDetails(error.detail, 'detail JSON'));
        toast('err', '删除题包失败：' + apiErrorText(error));
      });
    });
  }

  /* ======================================================================
   * 12. 答卷
   * ==================================================================== */

  function renderAnswers() {
    var hasSession = !!state.selectedId;
    setHidden(dom.ansPlaceholder, hasSession);
    if (!hasSession) {
      setHidden(dom.ansView, true);
      clear(dom.ansPlaceholder);
      dom.ansPlaceholder.appendChild(textNode('请先选择场次。'));
      return;
    }
    var detail = state.detail;
    if (!detail) {
      setHidden(dom.ansView, true);
      setHidden(dom.ansPlaceholder, false);
      clear(dom.ansPlaceholder);
      dom.ansPlaceholder.appendChild(el('span', 'loading-text', state.detailError ? '无法加载场次详情：' + apiErrorText(state.detailError) : '正在加载答卷状态…'));
      return;
    }
    setHidden(dom.ansPlaceholder, true);
    setHidden(dom.ansView, false);
    var answer = detail.answer && typeof detail.answer === 'object' ? detail.answer : {};
    var exported = answer.exported === true;
    setText(dom.ansSummary, exported
      ? '已导出 · ' + (answer.file_count === undefined ? '?' : answer.file_count) + ' 个文件 · ' + fmtBytes(answer.bytes) + ' · complete=' + String(answer.complete)
      : '未导出');

    clear(dom.ansBody);
    if (!exported) {
      renderAnswerExportControls(dom.ansBody);
    } else {
      renderAnswerExported(dom.ansBody, answer);
    }
  }

  function renderAnswerExportControls(container) {
    var toolbar = el('div', 'answer-toolbar');
    var checkLabel = el('label', 'check-field');
    var allowPartial = el('input');
    allowPartial.type = 'checkbox';
    checkLabel.appendChild(allowPartial);
    checkLabel.appendChild(textNode(' 允许不完整导出（allow_partial）'));
    var warn = el('span', 'warn-text', '允许不完整导出仅用于已知原因（例如沙箱部分不可读、明确接受空答卷）。');
    var exportBtn = button('导出', 'btn-primary');
    exportBtn.addEventListener('click', function () {
      doExportAnswer(allowPartial.checked, exportBtn, container);
    });
    append(toolbar, checkLabel, warn, exportBtn);
    container.appendChild(toolbar);
    container.appendChild(el('div', 'form-note', '导出会把 /workspace 下的文件收集到 answers/<session_id>/ 并生成 manifest；/workspace/task（考题输入）被排除。'));
  }

  function doExportAnswer(allowPartial, btn, container) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '导出中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/export', { allow_partial: !!allowPartial }).then(function (data) {
        toast('ok', '答卷已导出：' + (data.file_count === undefined ? '?' : data.file_count) + ' 个文件 · ' + fmtBytes(data.bytes) + (data.complete === false ? '（不完整）' : ''));
        return loadSessionDetail(sessionId, { silent: true }).then(function () {
          state.answersData = null;
          state.answersFor = null;
          state.answerVerify = null;
          renderAnswers();
        });
      }).catch(function (error) {
        var result = makeResultBox('导出答卷', false);
        fillApiErrorResult(result.body, error);
        container.appendChild(result.box);
        toast('err', '导出失败：' + apiErrorText(error));
      });
    });
  }

  function renderAnswerExported(container, answer) {
    var toolbar = el('div', 'answer-toolbar');
    var verifyBtn = button('复核答卷', '');
    var refreshBtn = button('刷新 manifest', 'btn-small');
    refreshBtn.addEventListener('click', function () {
      state.answersData = null;
      state.answersFor = null;
      state.answersError = null;
      renderAnswers();
    });
    verifyBtn.addEventListener('click', function () {
      runVerifyAnswers(verifyBtn);
    });
    append(toolbar, verifyBtn, refreshBtn);
    container.appendChild(toolbar);

    if (answer.error) {
      container.appendChild(errorLikeBox('answer', '读取答案摘要时出错：' + String(answer.error)));
    }

    if (state.answerVerify) {
      container.appendChild(buildVerifyAnswerBox('复核答卷', state.answerVerify).box);
    }

    var manifestHost = el('div', 'manifest-host');
    container.appendChild(manifestHost);

    var sessionId = state.selectedId;
    var needsLoad = state.answersFor !== sessionId && !state.answersLoading && !state.answersError;
    if (needsLoad) {
      loadAnswersManifest(sessionId);
    }

    if (state.answersLoading) {
      manifestHost.appendChild(el('div', 'table-empty', '读取 manifest 中…'));
      return;
    }
    if (state.answersError) {
      var errorResult = makeResultBox('读取答卷 manifest', false);
      fillApiErrorResult(errorResult.body, state.answersError);
      manifestHost.appendChild(errorResult.box);
      manifestHost.appendChild(button('重试', 'btn-small', function () {
        state.answersError = null;
        renderAnswers();
      }));
      return;
    }
    if (!state.answersData) {
      manifestHost.appendChild(el('div', 'table-empty', '正在等待 manifest…'));
      return;
    }
    renderManifestTable(manifestHost, state.answersData, sessionId);
  }

  function loadAnswersManifest(sessionId) {
    state.answersLoading = true;
    state.answersError = null;
    return api('GET', '/api/sessions/' + enc(sessionId) + '/answers').then(function (data) {
      if (state.selectedId !== sessionId) return null;
      state.answersData = data;
      state.answersFor = sessionId;
      return data;
    }).catch(function (error) {
      if (state.selectedId !== sessionId) return null;
      state.answersData = null;
      state.answersError = error;
      return null;
    }).finally(function () {
      state.answersLoading = false;
      if (state.selectedId === sessionId) renderAnswers();
    });
  }

  function renderManifestTable(host, answersData, sessionId) {
    var manifest = answersData && answersData.manifest && typeof answersData.manifest === 'object' ? answersData.manifest : {};
    var files = Array.isArray(manifest.files) ? manifest.files : [];
    var summary = el('div', 'answer-summary-grid');
    function summaryItem(label, value) {
      var item = el('span', 'answer-summary-item');
      item.appendChild(textNode(label + ' '));
      item.appendChild(el('strong', null, value));
      summary.appendChild(item);
    }
    summaryItem('exported_at', manifest.exported_at ? fmtLocal(manifest.exported_at, true) : '—');
    summaryItem('file_count', manifest.file_count === undefined ? '?' : String(manifest.file_count));
    summaryItem('total_bytes', fmtBytes(manifest.total_bytes === undefined ? manifest.bytes : manifest.total_bytes));
    summaryItem('complete', String(manifest.complete));
    host.appendChild(summary);
    if (answersData.manifest_path) {
      host.appendChild(el('div', 'form-note', 'manifest: ' + String(answersData.manifest_path)));
    }

    if (!files.length) {
      host.appendChild(el('div', 'empty-note', '（manifest 的 files 为空）'));
    } else {
      var table = el('table', 'data-table');
      var thead = el('thead');
      var headRow = el('tr');
      var headers = ['相对路径', '大小', 'sha256', '下载'];
      for (var h = 0; h < headers.length; h += 1) headRow.appendChild(el('th', null, headers[h]));
      thead.appendChild(headRow);
      table.appendChild(thead);
      var tbody = el('tbody');
      for (var i = 0; i < files.length; i += 1) {
        var entry = files[i] && typeof files[i] === 'object' ? files[i] : {};
        var rel = entry.relative_path || entry.sandbox_path || entry.path || entry.name || '';
        var row = el('tr');
        row.appendChild(el('td', 'mono', rel));
        row.appendChild(el('td', 'size-cell mono', fmtBytes(entry.size)));
        var shaCell = el('td', 'sha-cell');
        var shaText = el('span', 'mono', entry.sha256 ? shortHash(entry.sha256) : '—');
        shaCell.appendChild(shaText);
        if (entry.sha256) shaCell.appendChild(copyButton(String(entry.sha256), shaText));
        row.appendChild(shaCell);
        var downloadCell = el('td', 'download-cell');
        if (rel) {
          var link = el('a', null, '下载');
          link.href = '/api/sessions/' + enc(sessionId) + '/answers/file?path=' + enc(rel);
          link.setAttribute('download', '');
          link.title = '下载 ' + rel;
          downloadCell.appendChild(link);
        } else {
          downloadCell.appendChild(textNode('—'));
        }
        row.appendChild(downloadCell);
        tbody.appendChild(row);
      }
      table.appendChild(tbody);
      host.appendChild(table);
    }

    if (Array.isArray(manifest.skipped) && manifest.skipped.length) {
      host.appendChild(jsonDetails(manifest.skipped, 'skipped（' + manifest.skipped.length + ' 项被跳过）'));
    }
    if (answersData && answersData.exported === false) {
      host.appendChild(el('div', 'empty-note', 'manifest 标记为未导出。'));
    }
  }

  function runVerifyAnswers(btn) {
    if (!ensureSessionSelected()) return;
    var sessionId = state.selectedId;
    withButtonLoading(btn, '复核中…', function () {
      return api('POST', '/api/sessions/' + enc(sessionId) + '/verify-answers', {}).then(function (data) {
        state.answerVerify = { at: new Date(), data: data };
        var ok = data.ok === true;
        toast(ok ? 'ok' : 'err', ok
          ? '答卷复核通过：' + (data.checked === undefined ? '?' : data.checked) + '/' + (data.expected === undefined ? '?' : data.expected) + ' 文件一致'
          : '答卷复核未通过：mismatches ' + (Array.isArray(data.mismatches) ? data.mismatches.length : 0) + ' · missing ' + (Array.isArray(data.missing) ? data.missing.length : 0));
        renderAnswers();
      }).catch(function (error) {
        state.answerVerify = { at: new Date(), error: error };
        renderAnswers();
        toast('err', '复核答卷请求失败：' + apiErrorText(error));
      });
    });
  }

  /* ======================================================================
   * 13. 审计
   * ==================================================================== */

  function loadAudit(options) {
    var opts = options || {};
    var globalView = state.auditGlobal;
    var sessionId = state.selectedId;
    if (!globalView && !sessionId) {
      state.auditEvents = [];
      state.auditError = null;
      state.auditLoading = false;
      renderAudit();
      return Promise.resolve(null);
    }
    var token = state.auditToken + 1;
    state.auditToken = token;
    state.auditLoading = true;
    state.auditError = null;
    renderAudit();
    var path = '/api/audit?limit=' + AUDIT_LIMIT;
    if (!globalView && sessionId) path += '&session=' + enc(sessionId);
    return api('GET', path).then(function (data) {
      if (token !== state.auditToken) return null;
      state.auditEvents = Array.isArray(data.events) ? data.events : [];
      state.auditTotal = data.total === undefined ? state.auditEvents.length : data.total;
      state.auditReturned = data.returned === undefined ? state.auditEvents.length : data.returned;
      return data;
    }).catch(function (error) {
      if (token !== state.auditToken) return null;
      state.auditEvents = [];
      state.auditError = error;
      if (!opts.silent) toast('err', '加载审计失败：' + apiErrorText(error));
      return null;
    }).finally(function () {
      if (token === state.auditToken) {
        state.auditLoading = false;
        renderAudit();
      }
    });
  }

  function renderAudit() {
    if (!dom.auditBody) return;
    clear(dom.auditBody);
    var globalView = state.auditGlobal;
    if (!globalView && !state.selectedId) {
      setText(dom.auditMeta, '');
      dom.auditBody.appendChild(el('div', 'placeholder', '请先选择场次，或勾选「显示全部场次最近事件」。'));
      return;
    }
    setText(dom.auditMeta, globalView
      ? '范围：全部场次 · limit ' + AUDIT_LIMIT + ' · 总事件 ' + state.auditTotal
      : '范围：' + state.selectedId + ' · limit ' + AUDIT_LIMIT + ' · 总事件 ' + state.auditTotal);
    if (state.auditLoading) {
      dom.auditBody.appendChild(el('div', 'table-empty', '读取审计中…'));
      return;
    }
    if (state.auditError) {
      var result = makeResultBox('加载审计', false);
      fillApiErrorResult(result.body, state.auditError);
      dom.auditBody.appendChild(result.box);
      dom.auditBody.appendChild(button('重试', 'btn-small', function () { loadAudit(); }));
      return;
    }
    var events = Array.isArray(state.auditEvents) ? state.auditEvents : [];
    if (!events.length) {
      dom.auditBody.appendChild(el('div', 'empty-note', '（没有审计事件）'));
      return;
    }
    var table = el('table', 'data-table audit-table');
    var thead = el('thead');
    var headRow = el('tr');
    var headers = ['时间', 'action', 'ok', '附加字段'];
    for (var h = 0; h < headers.length; h += 1) headRow.appendChild(el('th', null, headers[h]));
    thead.appendChild(headRow);
    table.appendChild(thead);
    var tbody = el('tbody');
    for (var i = 0; i < events.length; i += 1) {
      var event = events[i] && typeof events[i] === 'object' ? events[i] : {};
      var row = el('tr');
      row.appendChild(el('td', 'audit-ts', fmtLocal(event.ts, true)));
      row.appendChild(el('td', 'audit-action', event.action === undefined ? '—' : String(event.action)));
      var okCell = el('td');
      okCell.appendChild(okBadge(event.ok));
      row.appendChild(okCell);
      var extra = {};
      var keys = Object.keys(event);
      for (var k = 0; k < keys.length; k += 1) {
        if (keys[k] === 'ts' || keys[k] === 'action' || keys[k] === 'ok') continue;
        extra[keys[k]] = event[keys[k]];
      }
      var extraCell = el('td', 'audit-extra');
      if (Object.keys(extra).length) {
        extraCell.appendChild(jsonDetails(extra, 'JSON'));
      } else {
        extraCell.appendChild(textNode('—'));
      }
      row.appendChild(extraCell);
      tbody.appendChild(row);
    }
    table.appendChild(tbody);
    dom.auditBody.appendChild(table);
  }

  /* ======================================================================
   * 14. tab 切换与启动
   * ==================================================================== */

  function setActiveTab(name) {
    state.activeTab = name;
    var tabs = dom.tabButtons || [];
    for (var i = 0; i < tabs.length; i += 1) {
      var isActive = tabs[i].getAttribute('data-tab') === name;
      tabs[i].classList.toggle('active', isActive);
      tabs[i].setAttribute('aria-selected', isActive ? 'true' : 'false');
    }
    var panels = dom.tabPanels || [];
    for (var j = 0; j < panels.length; j += 1) {
      panels[j].classList.toggle('active', panels[j].id === 'panel-' + name);
    }
    onTabActivated(name);
  }

  function onTabActivated(name) {
    if (name === 'files') {
      if (state.selectedId) loadFiles(state.filesPath);
      else renderFiles();
      return;
    }
    if (name === 'answers') {
      renderAnswers();
      if (state.selectedId && state.detail && state.detail.answer && state.detail.answer.exported === true) {
        if (state.answersFor !== state.selectedId && !state.answersLoading && !state.answersError) {
          loadAnswersManifest(state.selectedId);
        }
      }
      return;
    }
    if (name === 'packages') {
      loadPackages({ silent: true });
      return;
    }
    if (name === 'audit') {
      loadAudit();
      return;
    }
    if (name === 'terminal') {
      updateSessionDependentViews();
      if (state.selectedId && dom.termInput) {
        try {
          dom.termInput.focus();
        } catch (err) {
          /* 忽略焦点错误 */
        }
      }
      return;
    }
    if (name === 'overview') {
      renderOverview();
    }
  }

  function refreshAll() {
    return Promise.resolve().then(function () {
      return Promise.all([loadHealth({ quiet: true }), loadSessions({ silent: true })]);
    }).then(function () {
      if (state.selectedId) {
        return loadSessionDetail(state.selectedId, { silent: true }).then(function () {
          onTabActivated(state.activeTab);
        });
      }
      onTabActivated(state.activeTab);
      return null;
    }).then(function () {
      toast('ok', '已刷新');
    });
  }

  function byId(id) {
    var node = document.getElementById(id);
    if (!node) throw new Error('页面缺少元素 #' + id);
    return node;
  }

  var dom = {};

  function cacheDom() {
    dom.healthDot = byId('health-dot');
    dom.healthServer = byId('health-server');
    dom.healthText = byId('health-text');
    dom.btnSelftest = byId('btn-selftest');
    dom.btnRefresh = byId('btn-refresh');
    dom.policyRow = byId('policy-row');
    dom.diskWarning = byId('disk-warning');
    dom.healthError = byId('health-error');
    dom.btnNewSession = byId('btn-new-session');
    dom.sessionSearch = byId('session-search');
    dom.sessionList = byId('session-list');
    dom.sessionFoot = byId('session-foot');
    dom.ovPlaceholder = byId('ov-placeholder');
    dom.ovView = byId('ov-view');
    dom.ovSessionLabel = byId('ov-session-label');
    dom.ovKpis = byId('ov-kpis');
    dom.ovLimits = byId('ov-limits');
    dom.ovMetrics = byId('ov-metrics');
    dom.ovActions = byId('ov-actions');
    dom.ovBtnRefresh = byId('ov-btn-refresh');
    dom.ovBtnIsolation = byId('ov-btn-isolation');
    dom.ovBtnExport = byId('ov-btn-export');
    dom.ovBtnVerify = byId('ov-btn-verify');
    dom.ovBtnResidue = byId('ov-btn-residue');
    dom.ovBtnDestroy = byId('ov-btn-destroy');
    dom.ovBtnClearResults = byId('ov-btn-clear-results');
    dom.ovResults = byId('ov-results');
    dom.termPlaceholder = byId('term-placeholder');
    dom.termView = byId('term-view');
    dom.termCwd = byId('term-cwd');
    dom.termTimeout = byId('term-timeout');
    dom.termMode = byId('term-mode');
    dom.termModeHint = byId('term-mode-hint');
    dom.termChips = byId('term-chips');
    dom.termInput = byId('term-input');
    dom.termRun = byId('term-run');
    dom.termHint = byId('term-hint');
    dom.termOutput = byId('term-output');
    dom.filesPlaceholder = byId('files-placeholder');
    dom.filesView = byId('files-view');
    dom.filesCrumb = byId('files-crumb');
    dom.filesTable = byId('files-table');
    dom.filesEmpty = byId('files-empty');
    dom.filesHint = byId('files-hint');
    dom.pkRoot = byId('pk-root');
    dom.pkRefresh = byId('pk-refresh');
    dom.pkUploadLabel = byId('pk-upload-label');
    dom.pkFile = byId('pk-file');
    dom.pkNote = byId('pk-note');
    dom.pkHint = byId('pk-hint');
    dom.pkList = byId('pk-list');
    dom.ansPlaceholder = byId('ans-placeholder');
    dom.ansView = byId('ans-view');
    dom.ansSummary = byId('ans-summary');
    dom.ansRefresh = byId('ans-refresh');
    dom.ansBody = byId('ans-body');
    dom.auditGlobal = byId('audit-global');
    dom.auditRefresh = byId('audit-refresh');
    dom.auditMeta = byId('audit-meta');
    dom.auditBody = byId('audit-body');
    dom.toastRegion = byId('toast-region');
    dom.modalRoot = byId('modal-root');
    dom.tabButtons = document.querySelectorAll('.tab');
    dom.tabPanels = document.querySelectorAll('.tab-panel');
  }

  function bindGlobalEvents() {
    dom.btnSelftest.addEventListener('click', openSelftestModal);
    dom.btnRefresh.addEventListener('click', function () {
      withButtonLoading(dom.btnRefresh, '刷新中…', refreshAll);
    });
    dom.btnNewSession.addEventListener('click', openNewSessionModal);
    dom.sessionSearch.addEventListener('input', function () {
      state.search = dom.sessionSearch.value || '';
      renderSessionList();
    });

    var tabs = dom.tabButtons;
    for (var i = 0; i < tabs.length; i += 1) {
      (function (tabButton) {
        tabButton.addEventListener('click', function () {
          var name = tabButton.getAttribute('data-tab');
          if (name) setActiveTab(name);
        });
      })(tabs[i]);
    }

    dom.ovBtnRefresh.addEventListener('click', function () { overviewActionRefresh(dom.ovBtnRefresh); });
    dom.ovBtnIsolation.addEventListener('click', function () { overviewActionIsolation(dom.ovBtnIsolation); });
    dom.ovBtnExport.addEventListener('click', function () { overviewActionExport(dom.ovBtnExport); });
    dom.ovBtnVerify.addEventListener('click', function () { overviewActionVerify(dom.ovBtnVerify); });
    dom.ovBtnResidue.addEventListener('click', function () { overviewActionResidue(dom.ovBtnResidue); });
    dom.ovBtnDestroy.addEventListener('click', openDestroyModal);
    dom.ovBtnClearResults.addEventListener('click', function () {
      clear(dom.ovResults);
    });

    dom.pkRefresh.addEventListener('click', function () { loadPackages(); });
    dom.pkFile.addEventListener('change', function () {
      var file = dom.pkFile.files && dom.pkFile.files.length ? dom.pkFile.files[0] : null;
      handlePackageUpload(file);
    });

    dom.ansRefresh.addEventListener('click', function () {
      if (!ensureSessionSelected()) return;
      var sessionId = state.selectedId;
      state.answersData = null;
      state.answersFor = null;
      state.answersError = null;
      state.answerVerify = null;
      loadSessionDetail(sessionId, { silent: true });
      renderAnswers();
    });

    dom.auditGlobal.addEventListener('change', function () {
      state.auditGlobal = dom.auditGlobal.checked;
      loadAudit();
    });
    dom.auditRefresh.addEventListener('click', function () {
      loadAudit();
    });

    document.addEventListener('visibilitychange', handleVisibilityChange);
    window.addEventListener('unhandledrejection', function (event) {
      var reason = event && event.reason ? event.reason : null;
      var message = reason instanceof Error ? reason.message : String(reason);
      if (dom && dom.toastRegion) toast('err', '未处理的错误：' + message);
    });
  }

  function init() {
    cacheDom();
    bindGlobalEvents();
    bindTerminal();
    setExecMode('shell');
    setActiveTab('overview');
    startHealthPolling();
    loadHealth({ quiet: true });
    loadSessions();
    updateSessionDependentViews();
    renderAnswers();
    renderAudit();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
