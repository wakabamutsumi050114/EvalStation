/* Exam control room (batch) - prepare, observe, collect.
 *
 * Kept out of app.js on purpose: the single-session console stays untouched and
 * this page only talks to /api/batch. All dynamic text is rendered with
 * textContent / createElement (candidate-controlled strings never become HTML).
 */
(function () {
  'use strict';

  var POLL_MS = 5000;
  var JOB_POLL_MS = 1000;

  var state = {
    snap: null,
    error: null,
    loading: false,
    pollTimer: null,
    job: null,
    jobId: null,
    jobTimer: null,
    handoff: false,
    confirmHandoff: false,
    packages: null,
    packagesError: null,
    form: {
      count: 3,
      pkg: '',
      autoCut: true,
      basePort: 56299,
      ids: []
    }
  };

  /* --------------------------------------------------------------- utils */
  function byId(id) {
    var node = document.getElementById(id);
    if (!node) throw new Error('missing #' + id);
    return node;
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function pad2(n) {
    return (n < 10 ? '0' : '') + n;
  }

  function genId() {
    var d = new Date();
    var bytes = new Uint8Array(2);
    if (window.crypto && window.crypto.getRandomValues) {
      window.crypto.getRandomValues(bytes);
    } else {
      bytes[0] = Math.floor(Math.random() * 256);
      bytes[1] = Math.floor(Math.random() * 256);
    }
    var suffix = '';
    for (var i = 0; i < bytes.length; i += 1) {
      var hex = bytes[i].toString(16);
      suffix += hex.length < 2 ? '0' + hex : hex;
    }
    return 'exam-' + d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) +
      '-' + pad2(d.getHours()) + pad2(d.getMinutes()) + '-' + suffix;
  }

  function fmtRemaining(seconds) {
    if (seconds === null || seconds === undefined) return '—';
    var s = Math.max(0, Number(seconds));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    return h + 'h' + pad2(m) + 'm';
  }

  function shortTs(ts) {
    if (!ts) return '';
    var text = String(ts);
    var match = text.match(/T(\d{2}:\d{2}:\d{2})/);
    return match ? match[1] : text.slice(0, 19);
  }

  function aliveText(value) {
    if (value === null || value === undefined) return '未知';
    return value ? '在' : '不在';
  }

  function sevClass(sev) {
    if (sev === 'blocker') return 'sev-blocker';
    if (sev === 'high') return 'sev-high';
    if (sev === 'suspect') return 'sev-suspect';
    return 'sev-info';
  }

  /* ----------------------------------------------------------------- api */
  function request(method, path, body) {
    var opts = { method: method, credentials: 'same-origin', headers: {} };
    if (method !== 'GET') {
      opts.headers['X-Exam-Console'] = '1';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body || {});
    }
    return fetch(path, opts).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        if (text) {
          try { data = JSON.parse(text); } catch (err) { data = null; }
        }
        if (!res.ok) {
          var info = (data && data.error) || {};
          var error = new Error(info.message || ('HTTP ' + res.status));
          error.code = info.code || ('HTTP_' + res.status);
          error.status = res.status;
          throw error;
        }
        return data;
      });
    });
  }

  function busyTyping() {
    var node = document.activeElement;
    if (!node) return false;
    var tag = node.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
  }

  /* --------------------------------------------------------------- data */
  function pollOnce() {
    if (state.handoff) return Promise.resolve();
    state.loading = true;
    return request('GET', '/api/batch').then(function (data) {
      state.snap = data;
      state.error = null;
      state.loading = false;
      render();
      return data;
    }).catch(function (err) {
      state.loading = false;
      state.error = err.message;
      render();
      throw err;
    });
  }

  function loadPackages() {
    if (state.packages) return Promise.resolve(state.packages);
    return request('GET', '/api/packages').then(function (data) {
      state.packages = (data.entries || []).filter(function (entry) {
        if (entry.type === 'dir') return true;
        return /\.(zip|tar|gz|tgz)$/i.test(entry.name || '');
      });
      if (!state.form.pkg && state.packages.length) {
        var preferred = null;
        for (var i = 0; i < state.packages.length; i += 1) {
          if (state.packages[i].name === 'proctor-run-2026') preferred = 'proctor-run-2026';
        }
        state.form.pkg = preferred || state.packages[0].name;
      }
      return state.packages;
    }).catch(function (err) {
      state.packagesError = err.message;
      state.packages = [];
      return [];
    });
  }

  function regenIds() {
    var ids = [];
    var seen = {};
    while (ids.length < state.form.count) {
      var id = genId();
      if (seen[id]) continue;
      seen[id] = true;
      ids.push(id);
    }
    state.form.ids = ids;
  }

  function trackJob(jobId) {
    state.jobId = jobId;
    state.job = null;
    if (state.jobTimer) clearInterval(state.jobTimer);
    state.jobTimer = setInterval(fetchJob, JOB_POLL_MS);
    fetchJob();
  }

  function fetchJob() {
    if (!state.jobId) return;
    request('GET', '/api/batch/jobs/' + encodeURIComponent(state.jobId)).then(function (data) {
      state.job = data.job;
      if (data.job.status !== 'running') {
        clearInterval(state.jobTimer);
        state.jobTimer = null;
        if (data.job.kind === 'teardown' || data.job.kind === 'prepare') pollOnce().catch(function () {});
      }
      render();
    }).catch(function (err) {
      state.job = { id: state.jobId, status: 'failed', error: err.message, lines: [], steps: [] };
      clearInterval(state.jobTimer);
      state.jobTimer = null;
      render();
    });
  }

  /* ------------------------------------------------------------- actions */
  function runPreflight() {
    state.error = null;
    request('POST', '/api/batch/preflight', {}).then(function (data) {
      trackJob(data.job_id);
    }).catch(function (err) {
      state.error = err.message;
      render();
    });
  }

  function runPrepare() {
    if (!state.form.pkg) {
      state.error = '先选择题包';
      render();
      return;
    }
    if (state.form.ids.length !== state.form.count) regenIds();
    state.error = null;
    request('POST', '/api/batch/prepare', {
      sessions: state.form.ids,
      package: 'packages/' + state.form.pkg,
      auto_cut: state.form.autoCut,
      base_port: Number(state.form.basePort)
    }).then(function (data) {
      trackJob(data.job_id);
    }).catch(function (err) {
      state.error = err.message;
      render();
    });
  }

  function runHandoff() {
    state.error = null;
    request('POST', '/api/batch/handoff', {}).then(function () {
      state.handoff = true;
      render();
    }).catch(function (err) {
      state.error = err.message;
      render();
    });
  }

  function runTeardown(input) {
    var value = input ? String(input.value || '') : '';
    if (value !== 'TEARDOWN') {
      state.error = '请输入 TEARDOWN 确认收卷';
      render();
      return;
    }
    state.error = null;
    request('POST', '/api/batch/teardown', { confirm: value }).then(function (data) {
      trackJob(data.job_id);
    }).catch(function (err) {
      state.error = err.message;
      render();
    });
  }

  /* ---------------------------------------------------------------- view */
  function banner(kind, text) {
    return el('div', 'exam-banner exam-banner-' + kind, text);
  }

  function chip(label, value, dotKind) {
    var node = el('span', 'chip');
    if (dotKind) node.appendChild(el('span', 'dot dot-' + dotKind));
    node.appendChild(el('span', null, label + '：'));
    node.appendChild(el('strong', null, value));
    return node;
  }

  function kv(label, value) {
    var row = el('div', 'exam-kv');
    row.appendChild(el('span', null, label));
    row.appendChild(el('b', null, value));
    return row;
  }

  function render() {
    var root = byId('exam-root');
    clear(root);
    if (state.handoff) {
      renderClosed(root);
      return;
    }
    var snap = state.snap;
    if (state.error) root.appendChild(banner('danger', state.error));
    if (!snap) {
      root.appendChild(el('p', 'exam-muted', '加载中…'));
      return;
    }
    root.appendChild(renderHead(snap));
    if (snap.batch_error) root.appendChild(banner('danger', snap.batch_error));
    if (snap.active) renderLive(root, snap);
    else renderPrepare(root, snap);
    if (state.job) root.appendChild(renderJob(state.job));
    if (!snap.active) root.appendChild(renderPostcheck(snap.postcheck));
  }

  function renderHead(snap) {
    var head = el('div', 'exam-head');
    head.appendChild(chip('批次', snap.active ? '进行中' : '无', snap.active ? 'warn' : 'ok'));
    head.appendChild(chip('锁', snap.active ? '单场写已锁' : '未锁', snap.active ? 'warn' : 'ok'));
    if (snap.sys) {
      var mem = snap.sys.free_mb;
      head.appendChild(chip('可用内存', mem === null || mem === undefined ? '未知' : (Math.round(mem) + ' MB'),
        mem !== null && mem !== undefined && mem < 2048 ? 'warn' : 'ok'));
      head.appendChild(chip('WSL→Win', snap.sys.interop ? '可用' : '不可用', snap.sys.interop ? 'ok' : 'bad'));
    }
    return head;
  }

  function renderPrepare(root, snap) {
    var block = el('section', 'block');
    block.appendChild(el('div', 'block-head', '准备本波'));
    var note = el('p', 'exam-muted');
    note.textContent = '生成全新场次 id → create/import → 起考官与考生会话。准备完成不会关闭操作台；开考前请点“开始考试”。';
    block.appendChild(note);

    var row = el('div', 'exam-form-row');
    var countLabel = el('label', null, '人数 ');
    var count = el('select');
    [1, 2, 3, 5].forEach(function (n) {
      var opt = el('option', null, String(n));
      opt.value = String(n);
      if (state.form.count === n) opt.selected = true;
      count.appendChild(opt);
    });
    count.addEventListener('change', function () {
      state.form.count = Number(count.value);
      regenIds();
      render();
    });
    countLabel.appendChild(count);
    row.appendChild(countLabel);

    var pkgLabel = el('label', null, '题包 ');
    var pkg = el('select');
    if (!state.packages) loadPackages().then(render);
    (state.packages || []).forEach(function (entry) {
      var opt = el('option', null, entry.name);
      opt.value = entry.name;
      if (state.form.pkg === entry.name) opt.selected = true;
      pkg.appendChild(opt);
    });
    pkg.addEventListener('change', function () {
      state.form.pkg = pkg.value;
    });
    pkgLabel.appendChild(pkg);
    row.appendChild(pkgLabel);

    var portLabel = el('label', null, '起始端口 ');
    var port = el('input');
    port.type = 'number';
    port.min = '1024';
    port.max = '65000';
    port.value = String(state.form.basePort);
    port.addEventListener('change', function () {
      state.form.basePort = Number(port.value);
    });
    portLabel.appendChild(port);
    row.appendChild(portLabel);

    var autoLabel = el('label', null, 'AutoCut ');
    var auto = el('input');
    auto.type = 'checkbox';
    auto.checked = state.form.autoCut;
    auto.addEventListener('change', function () {
      state.form.autoCut = auto.checked;
    });
    autoLabel.appendChild(auto);
    row.appendChild(autoLabel);

    var regen = el('button', 'btn btn-small', '重新生成 id');
    regen.type = 'button';
    regen.addEventListener('click', function () {
      regenIds();
      render();
    });
    row.appendChild(regen);
    block.appendChild(row);

    if (state.form.ids.length !== state.form.count) regenIds();
    var ids = el('div', 'exam-ids');
    state.form.ids.forEach(function (id) { ids.appendChild(el('span', 'exam-id-chip', id)); });
    block.appendChild(ids);

    var actions = el('div', 'exam-actions');
    var preflight = el('button', 'btn', '开考前自检');
    preflight.type = 'button';
    preflight.addEventListener('click', runPreflight);
    actions.appendChild(preflight);

    var prepare = el('button', 'btn btn-primary', '准备本波');
    prepare.type = 'button';
    prepare.addEventListener('click', runPrepare);
    actions.appendChild(prepare);
    block.appendChild(actions);

    if (!state.packagesError && state.packages && state.packages.length === 0) {
      block.appendChild(banner('warn', 'packages/ 下没有题包；先放一个题包再准备。'));
    }
    root.appendChild(block);
  }

  function renderLive(root, snap) {
    var batch = snap.batch || {};
    root.appendChild(banner('warn',
      '批次进行中：单场 create/import/exec/write/export/destroy 已锁定。考生页面已打开——开考前点“开始考试（关闭操作台）”。'));

    var head = el('div', 'exam-head');
    if (batch.package) head.appendChild(chip('题包', batch.package));
    if (batch.auto_cut !== undefined) head.appendChild(chip('AutoCut', batch.auto_cut ? '开' : '关', batch.auto_cut ? 'warn' : 'ok'));
    if (batch.started_at) head.appendChild(chip('开始', shortTs(batch.started_at)));
    root.appendChild(head);

    var grid = el('div', 'exam-grid');
    (batch.sessions || []).forEach(function (candidate) {
      grid.appendChild(renderCandidate(candidate));
    });
    root.appendChild(grid);
    root.appendChild(renderProctor(batch.proctor || {}));

    var actions = el('div', 'exam-actions');
    var refresh = el('button', 'btn', '刷新');
    refresh.type = 'button';
    refresh.addEventListener('click', function () { pollOnce().catch(function () {}); });
    actions.appendChild(refresh);

    if (!state.confirmHandoff) {
      var handoff = el('button', 'btn btn-primary', '开始考试（关闭操作台）');
      handoff.type = 'button';
      handoff.addEventListener('click', function () {
        state.confirmHandoff = true;
        render();
      });
      actions.appendChild(handoff);
    } else {
      actions.appendChild(el('span', 'exam-muted', '确认关闭操作台？考生页面会保留。'));
      var yes = el('button', 'btn btn-danger', '确认，关闭');
      yes.type = 'button';
      yes.addEventListener('click', runHandoff);
      actions.appendChild(yes);
      var no = el('button', 'btn', '取消');
      no.type = 'button';
      no.addEventListener('click', function () {
        state.confirmHandoff = false;
        render();
      });
      actions.appendChild(no);
    }
    root.appendChild(actions);

    var teardownRow = el('div', 'exam-actions');
    var input = el('input', 'exam-confirm-input');
    input.type = 'text';
    input.placeholder = '输入 TEARDOWN';
    teardownRow.appendChild(input);
    var teardown = el('button', 'btn btn-danger', '收卷并销毁本波');
    teardown.type = 'button';
    teardown.addEventListener('click', function () { runTeardown(input); });
    teardownRow.appendChild(teardown);
    root.appendChild(teardownRow);
  }

  function renderCandidate(candidate) {
    var card = el('div', 'exam-card');
    var head = el('div', 'exam-card-head');
    var alive = candidate.candidate_alive;
    head.appendChild(el('span', 'dot ' + (alive === false ? 'dot-bad' : (alive ? 'dot-ok' : 'dot-unknown'))));
    head.appendChild(el('code', 'exam-card-id', candidate.id));
    card.appendChild(head);
    card.appendChild(kv('端口', String(candidate.port || '—')));
    card.appendChild(kv('沙箱', (candidate.sandbox || '').slice(0, 8) || '—'));
    card.appendChild(kv('考生进程', aliveText(candidate.candidate_alive)));
    card.appendChild(kv('浏览器', aliveText(candidate.browser_alive)));
    card.appendChild(kv('端口监听', candidate.port_listening === null ? '未知' : (candidate.port_listening ? '是' : '否')));
    card.appendChild(kv('剩余', fmtRemaining(candidate.remaining_seconds)));
    card.appendChild(kv('exec', candidate.exec_calls === null || candidate.exec_calls === undefined ? '—' : String(candidate.exec_calls)));
    if (candidate.last_audit) {
      card.appendChild(kv('最近', (candidate.last_audit.action || '') + ' ' + shortTs(candidate.last_audit.ts)));
    }
    var flags = candidate.flags || {};
    var flagRow = el('div', 'exam-flags');
    flagRow.appendChild(el('span', 'dot ' + (flags.count ? 'dot-warn' : 'dot-ok')));
    flagRow.appendChild(el('span', 'exam-muted', (flags.count || 0) + ' 条标注'));
    if (flags.max_severity) flagRow.appendChild(el('span', sevClass(flags.max_severity), flags.max_severity));
    card.appendChild(flagRow);
    if (flags.last) {
      card.appendChild(el('div', 'exam-flag-note', (flags.last.code || '') + ' · ' + (flags.last.note || '')));
    }
    return card;
  }

  function renderProctor(proctor) {
    var card = el('div', 'exam-card');
    var head = el('div', 'exam-card-head');
    head.appendChild(el('span', 'dot ' + (proctor.alive === false ? 'dot-bad' : (proctor.alive ? 'dot-ok' : 'dot-unknown'))));
    head.appendChild(el('strong', null, 'AI 考官'));
    card.appendChild(head);
    card.appendChild(kv('考官进程', aliveText(proctor.alive)));
    card.appendChild(kv('tick 进程', aliveText(proctor.tick_alive)));
    if (proctor.tick_last) card.appendChild(kv('最近 tick', proctor.tick_last));
    var monitors = (proctor.monitors || []).filter(function (m) { return m.alive !== false; }).length;
    card.appendChild(kv('监考进程', monitors + ' 个在跑'));
    if (proctor.last_flag) {
      var line = el('div', 'exam-flag-note');
      line.textContent = '最近标注 ' + (proctor.last_flag.code || '') + ' · ' + (proctor.last_flag.session || '');
      card.appendChild(line);
    }
    return card;
  }

  function renderJob(job) {
    var block = el('section', 'block');
    var title = '作业 ' + job.kind + ' · ' + job.status;
    block.appendChild(el('div', 'block-head', title));
    if (job.error) block.appendChild(banner('danger', job.error));
    if (job.steps && job.steps.length) {
      var steps = el('div', 'exam-steps');
      job.steps.forEach(function (step) {
        var cls = 'exam-step exam-step-' + (step.status === 'ok' ? 'ok' : (step.status === 'warn' ? 'warn' : 'running'));
        var node = el('span', cls);
        node.appendChild(el('span', 'dot ' + (step.status === 'ok' ? 'dot-ok' : (step.status === 'warn' ? 'dot-warn' : 'dot-unknown'))));
        node.appendChild(el('span', null, step.name));
        if (step.detail) node.title = step.detail;
        steps.appendChild(node);
      });
      block.appendChild(steps);
    }
    var pre = el('pre', 'exam-log');
    pre.textContent = (job.lines || []).join('\n');
    block.appendChild(pre);
    return block;
  }

  function renderPostcheck(postcheck) {
    var block = el('section', 'block');
    block.appendChild(el('div', 'block-head', '收尾清单'));
    if (!postcheck) {
      block.appendChild(el('p', 'exam-muted', '暂无'));
      return block;
    }
    var head = el('div', 'exam-head');
    head.appendChild(chip('answers/', String(postcheck.answers_dirs), postcheck.answers_dirs === 0 ? 'ok' : 'bad'));
    head.appendChild(chip('candidates/', String(postcheck.candidates_dirs), postcheck.candidates_dirs === 0 ? 'ok' : 'bad'));
    var ports = postcheck.ports_in_use || [];
    head.appendChild(chip('端口', postcheck.ports_known ? (ports.length ? ports.join(',') : '空闲') : '未知',
      !postcheck.ports_known ? 'unknown' : (ports.length ? 'bad' : 'ok')));
    head.appendChild(chip('审计', postcheck.log_full_argv ? '开' : '关', postcheck.log_full_argv ? 'bad' : 'ok'));
    block.appendChild(head);
    if (postcheck.evidence && postcheck.evidence.length) {
      var latest = postcheck.evidence[0];
      block.appendChild(el('p', 'exam-muted', '最近证据：reports/evidence/' + latest.name + '（' + latest.files + ' 个文件）'));
    }
    return block;
  }

  function renderClosed(root) {
    var box = el('div', 'exam-closed');
    box.appendChild(el('strong', null, '考试进行中：操作台已按规则关闭。'));
    box.appendChild(el('div', null, '考生/考官页面仍在原生 DSH 中；本页不再轮询。'));
    box.appendChild(el('div', null, '考后重新打开操作台（scripts\\run-console.ps1），再回来点“收卷”。'));
    if (state.snap && state.snap.batch) {
      var ports = (state.snap.batch.sessions || []).map(function (s) { return s.id + '@' + s.port; });
      if (ports.length) box.appendChild(el('div', 'exam-muted', '本波：' + ports.join('  ')));
    }
    root.appendChild(box);
  }

  /* ----------------------------------------------------------------- init */
  function init() {
    regenIds();
    loadPackages().then(function () { render(); });
    pollOnce().catch(function () {});
    if (location.hash === '#exam') {
      var tab = document.querySelector('.tab[data-tab="exam"]');
      if (tab) tab.click();
    }
    state.pollTimer = setInterval(function () {
      if (document.visibilityState === 'hidden') return;
      if (busyTyping()) return;
      pollOnce().catch(function () {});
    }, POLL_MS);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
