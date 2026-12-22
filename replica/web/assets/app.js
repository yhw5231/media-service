/* =============================================================================
 * 视频接口后台管理 · 前端
 *
 * 单文件 SPA（无构建步骤）：hash 路由 + 原生 DOM，配套 index.html / style.css。
 *
 * 页面归属（三层账号模型，详见 docs/46_后台三层账号模型.md）：
 *   后台系统账号  admins                        → 「账号管理」
 *   服务用户      app_users / app_devices / …   → 「服务用户」「设备授权」
 *   网关账号池    accounts + api_keys           → 「网关与账号池」「扫码登录」
 * 三条链路互不自动创建：扫码只写账号池，注册只写服务用户，建管理员只写 admins。
 * ========================================================================== */
(function () {
  'use strict';

  var TOKEN_KEY = 'tvk_admin_token';
  var USER_KEY = 'tvk_admin_user';
  var API_TIMEOUT = 30000;

  var DEFN_OPTIONS = [
    { v: 'sd', label: '流畅 270P/360P' },
    { v: 'hd', label: '标清 480P' },
    { v: 'shd', label: '高清 720P' },
    { v: 'fhd', label: '蓝光 1080P' },
    { v: 'uhd', label: '臻彩 4K' }
  ];
  var PARSE_SAMPLES = [
    { title: '1080P 会员验证', vid: 'i0032qxbi2v', defn: 'fhd' },
    { title: '免费片源验证', vid: 'l337760t1ka', defn: 'shd' }
  ];

  var state = {
    token: '',
    username: '',
    route: '',
    overview: null,
    users: { keyword: '', total: 0, items: [] },
    members: { page: 1, size: 10, keyword: '', total: 0, items: [], stats: null },
    appDevices: { page: 1, size: 10, keyword: '', status: '', total: 0, items: [], stats: null },
    tokens: { page: 1, size: 10, total: 0, items: [] },
    logs: { tag: '', limit: 100, items: [] },
    parseRecords: { page: 1, size: 20, keyword: '', status: '', cache_hit: '' },
    trace: [],
    debugHistory: [],
    debugPrefill: null,
    cleaner: [],
    renderSeq: 0
  };

  /* --------------------------------------------------------------------- *
   * 图标（全部内联 SVG，不使用 emoji / 外链图标库）
   * --------------------------------------------------------------------- */
  var ICON = {
    dashboard: '<rect x="3" y="3" width="7" height="7" rx="1.6"/><rect x="14" y="3" width="7" height="7" rx="1.6"/><rect x="3" y="14" width="7" height="7" rx="1.6"/><rect x="14" y="14" width="7" height="7" rx="1.6"/>',
    users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    key: '<circle cx="7.5" cy="15.5" r="4.5"/><path d="m10.7 12.3 9.3-9.3"/><path d="M17 4h4v4"/><path d="m14.5 8.5 2 2"/>',
    film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
    play: '<circle cx="12" cy="12" r="9"/><path d="m10 8.5 6 3.5-6 3.5z"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13"/><path d="M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>',
    terminal: '<rect x="2.5" y="4" width="19" height="16" rx="2"/><path d="m6 9 3 3-3 3M12.5 15h5.5"/>',
    logs: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>',
    logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.8-3.8"/>',
    alert: '<path d="M12 3 2.5 20h19z"/><path d="M12 9v5M12 17h.01"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v4h1"/>',
    check: '<path d="m5 12 5 5 9-10"/>',
    x: '<path d="m6 6 12 12M18 6 6 18"/>',
    arrowLeft: '<path d="m15 6-6 6 6 6"/>',
    arrowRight: '<path d="m9 6 6 6-6 6"/>',
    trash: '<path d="M4 7h16M10 11v6M14 11v6"/><path d="M6 7l1 13h10l1-13"/><path d="M9 7V4h6v3"/>',
    activity: '<path d="M3 12h4l3 8 4-16 3 8h4"/>',
    zap: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
    heart: '<path d="M20.8 4.9a5.5 5.5 0 0 0-7.8 0L12 6l-1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.3a5.5 5.5 0 0 0 0-7.8z"/>',
    cast: '<path d="M2 8V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-6"/><path d="M2 12a9 9 0 0 1 9 9M2 16a5 5 0 0 1 5 5M2 20h.01"/>',
    qr: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 14h3v3h-3zM19 19h2v2h-2zM14 19h2v2h-2zM19 14h2v2h-2z"/>',
    gateway: '<rect x="2.5" y="5" width="7" height="14" rx="2"/><path d="M14 12h7"/><path d="m18 8.5 3.5 3.5-3.5 3.5"/><path d="M10 12h4"/>',
    link: '<path d="M10 13a5 5 0 0 0 7 0l2-2a5 5 0 0 0-7-7l-1 1"/><path d="M14 11a5 5 0 0 0-7 0l-2 2a5 5 0 0 0 7 7l1-1"/>',
    shield: '<path d="M12 3 5 6v6c0 4 3 7 7 9 4-2 7-5 7-9V6z"/><path d="m9 12 2 2 4-4"/>',
    database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    clip: '<rect x="8" y="3" width="8" height="4" rx="1.5"/><path d="M16 5h2a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2"/><path d="M9 13h6M9 17h4"/>',
    wifi: '<path d="M5 12.5a10 10 0 0 1 14 0"/><path d="M8.2 15.7a5.5 5.5 0 0 1 7.6 0"/><path d="M12 19h.01"/>',
    inbox: '<path d="M3 12h5l2 3h4l2-3h5"/><path d="M5.5 5h13l2.5 7v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5z"/>',
    download: '<path d="M12 3v12"/><path d="m7 11 5 5 5-5"/><path d="M4 21h16"/>',
    upload: '<path d="M12 21V9"/><path d="m7 13 5-5 5 5"/><path d="M4 3h16"/>',
    chevron: '<path d="m6 9 6 6 6-6"/>'
  };

  function icon(name, cls) {
    var body = ICON[name] || ICON.info;
    return '<svg class="ico ' + (cls || '') + '" viewBox="0 0 24 24" aria-hidden="true">' + body + '</svg>';
  }

  /* --------------------------------------------------------------------- *
   * 页面清单
   *
   * 三层概念必须分清（详见 docs/46_后台三层账号模型.md）：
   *   1. 后台系统账号（admins）      → 「账号管理」：谁可以登录本管理后台
   *   2. 服务用户与设备（app_users / app_devices）→ 「服务用户」「设备授权」：
   *      终端客户端注册的账号，以及它们被授权的设备
   *   3. 网关账号池（accounts）      → 「网关与账号池」（含「扫码登录」）：
   *      扫码登录得到的腾讯账号，用来向上游请求播放地址
   * --------------------------------------------------------------------- */
  var PAGES = [
    { route: 'dashboard', title: '概览', desc: '服务运行状态与关键指标', icon: 'dashboard', group: '运行', render: renderDashboard },
    { route: 'users', title: '账号管理', desc: '后台系统账号：谁能登录本管理后台', icon: 'shield', group: '后台', render: renderUsers },
    { route: 'settings', title: '系统设置', desc: '默认设备授权数、解析次数与各类服务开关', icon: 'database', group: '后台', render: renderSettings },
    { route: 'client-updates', title: '客户端更新', desc: '按客户端配置最新版本、构建号和更新地址', icon: 'download', group: '后台', render: renderClientUpdates },
    { route: 'setup', title: '初始化与配额', desc: '缓存存储配置与用户解析配额', icon: 'database', group: '后台', render: renderSetup },
    { route: 'members', title: '服务用户', desc: '终端用户注册、账号状态与设备配额', icon: 'users', group: '服务用户', render: renderMembers },
    { route: 'membership', title: '积分与套餐', desc: '订阅套餐、兑换码及积分流水', icon: 'key', group: '服务用户', render: renderMembership },
    { route: 'devices', title: '设备授权', desc: '按用户查看已授权设备并撤销/恢复', icon: 'wifi', group: '服务用户', render: renderDevices },
    { route: 'bind', title: '用户设备绑定', desc: '使用服务用户账号与客户端匹配码绑定设备', icon: 'link', group: '服务用户', render: renderBinding },
    { route: 'qrlogin', title: '账号登录', desc: '扫码 / 验证码登录 → 账号入池', icon: 'qr', group: '网关', render: renderQrLogin },
    { route: 'gateway', title: '网关与账号池', desc: '账号池、API Key 与网关调用', icon: 'gateway', group: '网关', render: renderGateway },
    { route: 'tokens', title: '令牌与保活', desc: '账号池真实票据生命周期与续期节奏', icon: 'key', group: '网关', render: renderTokens },
    { route: 'parse', title: '视频解析', desc: '分享文本 → cid/vid → 全清晰度直链', icon: 'film', group: '能力', render: renderParse },
    { route: 'parse-records', title: '解析记录', desc: '按用户、设备、剧集、解析链接、结果与缓存筛选解析记录', icon: 'logs', group: '能力', render: renderParseRecords },
    { route: 'play', title: '播放测试', desc: '调用 getvinfo，验证清晰度与 cKey 策略', icon: 'play', group: '能力', render: renderPlay },
    { route: 'endpoints', title: '接口清单', desc: '已接入的腾讯接口与原始来源', icon: 'list', group: '能力', render: renderEndpoints },
    { route: 'debug', title: '在线调试', desc: '以服务端身份调用任意接口', icon: 'terminal', group: '能力', render: renderDebug },
    { route: 'logs', title: '请求日志', desc: '全量请求/响应流水，按标签过滤', icon: 'logs', group: '运行', render: renderLogs }
  ];

  /* --------------------------------------------------------------------- *
   * 通用工具
   * --------------------------------------------------------------------- */
  var ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(v) {
    return String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, function (c) { return ESC_MAP[c]; });
  }
  function pad2(n) { return n < 10 ? '0' + n : '' + n; }

  function fmtTime(ts) {
    if (!ts) return '—';
    var d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
    if (isNaN(d.getTime())) return '—';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function fmtClock(d) {
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function fmtBeijingTime(ts) {
    if (!ts) return '—';
    return new Date(ts * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
  }

  function fmtNum(n) {
    var v = Number(n || 0);
    if (!isFinite(v)) v = 0;
    return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  function humanDur(sec) {
    var s = Number(sec || 0);
    if (!isFinite(s) || s <= 0) return '0 秒';
    if (s >= 86400) return Math.floor(s / 86400) + ' 天 ' + Math.floor((s % 86400) / 3600) + ' 小时';
    if (s >= 3600) return Math.floor(s / 3600) + ' 小时 ' + Math.floor((s % 3600) / 60) + ' 分';
    if (s >= 60) return Math.floor(s / 60) + ' 分 ' + Math.floor(s % 60) + ' 秒';
    return Math.floor(s) + ' 秒';
  }

  function assetUrl(p) {
    if (!p) return '';
    var s = String(p);
    if (/^https?:\/\//i.test(s) || s.indexOf('data:') === 0) return s;
    return s.charAt(0) === '/' ? s : '/' + s;
  }

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function disableAdminAutofill(root) {
    var selector = 'form,input,select,textarea';
    var fields = root.matches(selector) ? [root] : [];
    var maskPasswords = state.route === 'users' || state.route === 'members';
    fields.concat($$(selector, root)).forEach(function (field) {
      var isPassword = field.type === 'password' || field.getAttribute('data-secret-field') === 'true';
      field.setAttribute('autocomplete', isPassword ? 'new-password' : 'off');
      field.setAttribute('data-lpignore', 'true');
      field.setAttribute('data-1p-ignore', 'true');
      field.setAttribute('data-bwignore', 'true');
      field.setAttribute('data-form-type', 'other');
      if (isPassword && maskPasswords) {
        // 浏览器和密码管理器会优先识别 type=password 并回填；改成文本输入后
        // 用 CSS 遮蔽显示，既保留密码外观，也避免表单被当作登录表单。
        field.setAttribute('type', 'text');
        field.setAttribute('data-secret-field', 'true');
        field.classList.add('secret-masked');
        field.setAttribute('autocapitalize', 'off');
        field.setAttribute('autocorrect', 'off');
        field.setAttribute('spellcheck', 'false');
      }
    });
  }

  function watchAdminAutofill() {
    [$('#view'), $('#modal-root')].forEach(function (root) {
      if (!root) return;
      disableAdminAutofill(root);
      new MutationObserver(function (records) {
        records.forEach(function (record) {
          Array.prototype.forEach.call(record.addedNodes, function (node) {
            if (node.nodeType === 1) disableAdminAutofill(node);
          });
        });
      }).observe(root, {childList: true, subtree: true});
    });
  }

  function debounce(fn, ms) {
    var t = null;
    return function () {
      var args = arguments;
      var self = this;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(self, args); }, ms || 300);
    };
  }

  function isAdminToken(t) { return /^[A-Za-z0-9_-]{16,}$/.test(String(t || '')); }
  function isAppToken(t) { return /^app_/.test(String(t || '')); }

  function redirectToLogin() {
    logout();
    toast('管理员会话已过期，请重新登录', 'warn');
  }

  /* --------------------------------------------------------------------- *
   * 提示 / 弹窗
   * --------------------------------------------------------------------- */
  function toast(msg, type, title) {
    var root = $('#toasts');
    if (!root) return;
    var kind = type || 'info';
    var titles = { success: '操作成功', error: '操作失败', warn: '请注意', info: '提示' };
    var el = document.createElement('div');
    el.className = 'toast toast-' + kind;
    el.innerHTML = '<span class="toast-bar"></span><div class="toast-body"><div class="toast-title">' +
      esc(title || titles[kind] || '提示') + '</div><div class="toast-msg">' + esc(msg) + '</div></div>' +
      '<button class="toast-close" aria-label="关闭">×</button>';
    root.appendChild(el);
    var timer = setTimeout(close, kind === 'error' ? 6000 : 3600);
    function close() {
      clearTimeout(timer);
      if (!el.parentNode) return;
      el.classList.add('out');
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 220);
    }
    el.querySelector('.toast-close').addEventListener('click', close);
  }

  function confirmDialog(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var root = $('#modal-root');
      var wrap = document.createElement('div');
      wrap.className = 'modal-overlay';
      wrap.innerHTML = '<div class="modal" role="dialog" aria-modal="true">' +
        '<h3>' + esc(opts.title || '确认操作') + '</h3>' +
        '<p>' + esc(opts.message || '确定要执行该操作吗？') + '</p>' +
        '<div class="modal-actions"><button class="btn" data-no>' + esc(opts.cancelText || '取消') + '</button>' +
        '<button class="btn ' + (opts.danger ? 'btn-danger' : 'btn-primary') + '" data-yes>' + esc(opts.confirmText || '确定') + '</button></div></div>';
      root.appendChild(wrap);
      var done = false;
      function finish(v) {
        if (done) return;
        done = true;
        wrap.remove();
        document.removeEventListener('keydown', onKey);
        resolve(v);
      }
      function onKey(e) { if (e.key === 'Escape') finish(false); if (e.key === 'Enter') finish(true); }
      wrap.querySelector('[data-no]').addEventListener('click', function () { finish(false); });
      wrap.querySelector('[data-yes]').addEventListener('click', function () { finish(true); });
      wrap.addEventListener('click', function (e) { if (e.target === wrap) finish(false); });
      document.addEventListener('keydown', onKey);
      setTimeout(function () { var b = wrap.querySelector('[data-yes]'); if (b) b.focus(); }, 30);
    });
  }

  function promptDialog(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var root = $('#modal-root');
      var wrap = document.createElement('div');
      wrap.className = 'modal-overlay';
      var type = opts.type || 'text';
      wrap.innerHTML = '<div class="modal" role="dialog" aria-modal="true">' +
        '<h3>' + esc(opts.title || '请输入') + '</h3>' +
        '<p>' + esc(opts.message || '') + '</p>' +
        '<input class="input" id="prompt-input" type="' + esc(type) + '" value="' + esc(opts.value == null ? '' : opts.value) + '" placeholder="' + esc(opts.placeholder || '') + '"' +
        (opts.min != null ? ' min="' + esc(opts.min) + '"' : '') + ' autocomplete="' + (type === 'password' ? 'new-password' : 'off') + '">' +
        '<div class="modal-actions" style="margin-top:16px"><button class="btn" data-no>' + esc(opts.cancelText || '取消') + '</button>' +
        '<button class="btn btn-primary" data-yes>' + esc(opts.confirmText || '确定') + '</button></div></div>';
      disableAdminAutofill(wrap);
      root.appendChild(wrap);
      var input = wrap.querySelector('#prompt-input');
      var done = false;
      function finish(v) {
        if (done) return;
        done = true;
        wrap.remove();
        document.removeEventListener('keydown', onKey);
        resolve(v);
      }
      function onKey(e) {
        if (e.key === 'Escape') finish(null);
        if (e.key === 'Enter') finish(input.value);
      }
      wrap.querySelector('[data-no]').addEventListener('click', function () { finish(null); });
      wrap.querySelector('[data-yes]').addEventListener('click', function () { finish(input.value); });
      wrap.addEventListener('click', function (e) { if (e.target === wrap) finish(null); });
      document.addEventListener('keydown', onKey);
      setTimeout(function () { input.focus(); input.select(); }, 30);
    });
  }

  function formDialog(opts) {
    return new Promise(function (resolve) {
      var wrap = document.createElement('div');
      wrap.className = 'modal-overlay';
      wrap.innerHTML = '<form class="modal membership-modal" autocomplete="off" role="dialog" aria-modal="true" aria-label="' + esc(opts.title) + '">' +
        '<h3>' + esc(opts.title) + '</h3><p>' + esc(opts.message || '') + '</p>' + opts.html +
        '<p class="form-error" role="alert" hidden></p><div class="modal-actions"><button class="btn" type="button" data-cancel>取消</button>' +
        '<button class="btn btn-primary" type="submit">' + esc(opts.confirmText || '保存') + '</button></div></form>';
      disableAdminAutofill(wrap);
      $('#modal-root').appendChild(wrap);
      var form = wrap.querySelector('form'), pending = false;
      var previous = document.activeElement;
      function close(value) {
        if (pending) return;
        document.removeEventListener('keydown', key);
        window.removeEventListener('hashchange', cancel);
        wrap.remove();
        if (previous && previous.isConnected) previous.focus();
        resolve(value);
      }
      function cancel() { close(false); }
      function key(e) {
        if (e.key === 'Escape') { e.preventDefault(); cancel(); }
        if (e.key === 'Tab') {
          var inputs = form.querySelectorAll('input:not(:disabled),select:not(:disabled),textarea:not(:disabled),button:not(:disabled)');
          if (!inputs.length) return;
          if (e.shiftKey && document.activeElement === inputs[0]) { e.preventDefault(); inputs[inputs.length - 1].focus(); }
          else if (!e.shiftKey && document.activeElement === inputs[inputs.length - 1]) { e.preventDefault(); inputs[0].focus(); }
        }
      }
      document.addEventListener('keydown', key);
      window.addEventListener('hashchange', cancel);
      form.querySelector('[data-cancel]').addEventListener('click', cancel);
      wrap.addEventListener('click', function (e) { if (e.target === wrap) cancel(); });
      form.addEventListener('submit', async function (e) {
        e.preventDefault();
        if (pending) return;
        var data = Object.fromEntries(new FormData(form));
        pending = true;
        var buttons = form.querySelectorAll('button');
        buttons.forEach(function (b) { b.disabled = true; });
        var error = form.querySelector('[role=alert]');
        error.hidden = true;
        try { await opts.save(data); pending = false; close(true); }
        catch (err) { error.textContent = err.message || '保存失败'; error.hidden = false; }
        finally { pending = false; buttons.forEach(function (b) { b.disabled = false; }); }
      });
      if (opts.mount) opts.mount(form);
      var first = form.querySelector('input:not(:disabled),select:not(:disabled),textarea:not(:disabled)');
      if (first) first.focus();
    });
  }

  function inputField(name, label, value, attrs) {
    return '<label class="field"><span class="label">' + esc(label) + '</span><input class="input" name="' + name + '" value="' + esc(value) + '" ' + (attrs || '') + '></label>';
  }

  function resetField(value) {
    return '<label class="field"><span class="label">重置周期（北京时间 00:00）</span><select class="select" name="quota_reset">' +
      [['daily', '每天'], ['weekly', '每周一'], ['monthly', '每月一日']].map(function (item) {
        return '<option value="' + item[0] + '"' + (item[0] === value ? ' selected' : '') + '>' + item[1] + '</option>';
      }).join('') + '</select></label>';
  }

  function operationId() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), function (n) { return n.toString(16).padStart(2, '0'); }).join('');
  }

  function copyText(text) {
    text = String(text == null ? '' : text);
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return legacyCopy(text); });
    }
    return Promise.resolve(legacyCopy(text));
  }

  function legacyCopy(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.top = '-2000px';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return ok;
    } catch (e) { return false; }
  }

  /* --------------------------------------------------------------------- *
   * 统一 API 封装
   * --------------------------------------------------------------------- */
  function ApiError(message, status, body, path) {
    this.name = 'ApiError';
    this.message = message;
    this.status = status || 0;
    this.body = body;
    this.path = path;
  }
  ApiError.prototype = Object.create(Error.prototype);

  function api(path, opts) {
    opts = opts || {};
    var method = (opts.method || 'GET').toUpperCase();
    var auth = opts.auth !== false;
    var timeout = opts.timeout || API_TIMEOUT;
    var headers = {};
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
    if (opts.headers) {
      Object.keys(opts.headers).forEach(function (k) { headers[k] = opts.headers[k]; });
    }
    var tk = opts.bearer !== undefined ? opts.bearer : (auth ? state.token : '');
    if (tk) headers['Authorization'] = 'Bearer ' + tk;

    var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () { if (controller) controller.abort(); }, timeout);

    return fetch(path, {
      method: method,
      headers: headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: controller ? controller.signal : undefined
    }).then(function (res) {
      clearTimeout(timer);
      return res.text().then(function (text) {
        var data = null;
        if (text) {
          try { data = JSON.parse(text); } catch (e) { data = text; }
        }
        if (!res.ok) {
          var msg = (data && (data.msg || data.detail || data.message)) || ('HTTP ' + res.status);
          if (typeof msg !== 'string') msg = JSON.stringify(msg);
          var apiError = new ApiError(msg, res.status, data, path);
          // 只处理当前管理员会话；旧请求的 401 不得清除重新登录后的会话。
          if (res.status === 401 && auth && tk && tk === state.token) redirectToLogin();
          throw apiError;
        }
        return data;
      });
    }).catch(function (err) {
      clearTimeout(timer);
      if (err instanceof ApiError) throw err;
      if (err && err.name === 'AbortError') throw new ApiError('请求超时（' + Math.round(timeout / 1000) + 's）', 0, null, path);
      throw new ApiError('网络异常：' + (err && err.message ? err.message : err), 0, null, path);
    });
  }

  /* --------------------------------------------------------------------- *
   * 通用 UI 片段
   * --------------------------------------------------------------------- */
  function pageHead(title, desc, actions) {
    return '<div class="page-head"><div class="page-title"><h1>' + esc(title) + '</h1><p>' + esc(desc) + '</p></div>' +
      (actions ? '<div class="page-actions">' + actions + '</div>' : '') + '</div>';
  }

  function emptyState(iconName, title, hint, actionHtml) {
    return '<div class="empty"><div class="empty-icon">' + icon(iconName || 'inbox') + '</div>' +
      '<h3>' + esc(title) + '</h3><p>' + esc(hint) + '</p>' + (actionHtml || '') + '</div>';
  }

  function emptyCard(iconName, title, hint, actionHtml) {
    return '<div class="card">' + emptyState(iconName, title, hint, actionHtml) + '</div>';
  }

  function skeletonTable(rows) {
    rows = rows || 6;
    var html = '<div class="card">';
    for (var i = 0; i < rows; i++) {
      html += '<div class="sk-row"><div class="skeleton sk-line w1"></div><div class="skeleton sk-line w2"></div>' +
        '<div class="skeleton sk-line w3"></div><div class="skeleton sk-line w4"></div></div>';
    }
    return html + '</div>';
  }

  function skeletonCard(title) {
    return '<div class="card"><div class="card-head"><h2>' + esc(title) + '</h2></div><div class="card-body">' +
      '<div class="skeleton sk-line w4" style="margin-bottom:10px"></div>' +
      '<div class="skeleton sk-line w3" style="margin-bottom:10px"></div>' +
      '<div class="skeleton sk-line w2"></div></div></div>';
  }

  function errorNotice(err, withRetry) {
    return '<div class="notice err">' + icon('alert') + '<div><strong>请求失败：' + esc(err && err.message ? err.message : err) +
      '</strong>' + (err && err.status ? '（HTTP ' + err.status + '）' : '') +
      (withRetry ? '<div style="margin-top:8px"><button class="btn btn-sm btn-ghost" id="retry-btn">' + icon('refresh', 'sm') + '重试</button></div>' : '') +
      '</div></div>';
  }

  function pagerMarkup(total, page, size) {
    var pages = Math.max(1, Math.ceil(total / size));
    page = Math.min(Math.max(1, page), pages);
    var items = [];
    var from = Math.max(1, Math.min(page - 2, Math.max(1, pages - 4)));
    var to = Math.min(pages, from + 4);
    if (from > 1) {
      items.push(1);
      if (from > 2) items.push('...');
    }
    for (var i = from; i <= to; i++) items.push(i);
    if (to < pages) {
      if (to < pages - 1) items.push('...');
      items.push(pages);
    }
    var nums = items.map(function (it) {
      if (it === '...') return '<span class="pager-gap">…</span>';
      return '<button class="pager-btn' + (it === page ? ' active' : '') + '" data-page="' + it + '">' + it + '</button>';
    }).join('');
    return '<div class="pager">' +
      '<div class="pager-info">共 <b>' + fmtNum(total) + '</b> 条 · 第 <b>' + page + '</b>/<b>' + pages + '</b> 页</div>' +
      '<div class="pager-btns">' +
      '<button class="pager-btn" data-page="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + ' aria-label="上一页">' + icon('arrowLeft', 'sm') + '</button>' +
      nums +
      '<button class="pager-btn" data-page="' + (page + 1) + '"' + (page >= pages ? ' disabled' : '') + ' aria-label="下一页">' + icon('arrowRight', 'sm') + '</button>' +
      '</div>' +
      '<div class="pager-size"><span>每页</span><select class="select">' +
      [5, 10, 20, 50].map(function (s) { return '<option value="' + s + '"' + (s === size ? ' selected' : '') + '>' + s + '</option>'; }).join('') +
      '</select><span>条</span></div></div>';
  }

  function bindPager(scope, total, size, onChange) {
    $$('.pager-btn[data-page]', scope).forEach(function (btn) {
      btn.addEventListener('click', function () {
        var p = Number(btn.getAttribute('data-page'));
        var pages = Math.max(1, Math.ceil(total / size));
        if (!p || p < 1 || p > pages || btn.disabled) return;
        onChange(p, size);
      });
    });
    var sel = $('.pager-size select', scope);
    if (sel) sel.addEventListener('change', function () { onChange(1, Number(sel.value)); });
  }

  var LOGIN_TYPES = {
    1: { text: 'QQ', cls: 'blue' },
    2: { text: '微信', cls: 'green' },
    3: { text: '手机', cls: 'amber' }
  };
  var TOKEN_STATES = {
    valid: { text: '有效', cls: 'green' },
    access_expired: { text: 'Access 过期', cls: 'amber' },
    refresh_expired: { text: 'Refresh 过期', cls: 'red' },
    expired: { text: '已过期', cls: 'red' },
    revoked: { text: '已吊销', cls: 'gray' },
    unknown: { text: '未知', cls: 'gray' }
  };

  function badge(text, cls, noDot) {
    return '<span class="badge ' + (cls || 'gray') + (noDot ? ' no-dot' : '') + '">' + esc(text) + '</span>';
  }

  function methodBadge(m) {
    var up = String(m || 'GET').toUpperCase();
    return '<span class="method method-' + esc(up) + '">' + esc(up) + '</span>';
  }

  /* ===================================================================== *
   * 登录 / 登出 / 启动
   * ===================================================================== */
  function showLogin(keepUser) {
    var app = $('#app');
    var login = $('#login');
    if (app) app.hidden = true;
    if (login) login.hidden = false;
    var err = $('#login-error');
    if (err) err.hidden = true;
    var pass = $('#login-pass');
    if (pass) pass.value = '';
    if (!keepUser) {
      var userEl = $('#login-user');
      if (userEl && !userEl.value) userEl.value = 'admin';
    }
    checkService();
    setTimeout(function () { var el = $('#login-user'); if (el) el.focus(); }, 60);
  }

  function enterApp() {
    var login = $('#login');
    var app = $('#app');
    if (login) login.hidden = true;
    if (app) app.hidden = false;
    var nameEl = $('#admin-name');
    if (nameEl) nameEl.textContent = state.username || 'admin';
    var av = $('#admin-avatar');
    if (av) av.textContent = (state.username || 'admin').slice(0, 1).toUpperCase();
    refreshVersion();
    handleRoute();
  }

  function logout() {
    cleanupPage();
    ++state.renderSeq;
    state.token = '';
    state.username = '';
    try {
      localStorage.removeItem(TOKEN_KEY);
      localStorage.removeItem(USER_KEY);
    } catch (e) { /* ignore */ }
    showLogin();
  }

  function checkService() {
    var dot = $('#login-status-dot');
    var text = $('#login-status-text');
    api('/api/health', { auth: false, timeout: 8000 }).then(function (d) {
      var ok = d && (d.code === 0 || d.msg === 'ok');
      if (dot) dot.className = 'status-dot ' + (ok ? 'ok' : 'bad');
      if (text) text.textContent = ok ? '服务正常' : ('服务异常：' + (d && d.msg));
    }).catch(function (e) {
      if (dot) dot.className = 'status-dot bad';
      if (text) text.textContent = '服务不可达：' + (e.message || '');
    });
  }

  function refreshVersion() {
    api('/api/health', { auth: false, timeout: 8000 }).then(function (d) {
      // 这里展示的是运行中的 GitHub 代码版本；模拟的 App 版本在系统设置中维护。
      var v = (d && (d.code_version || d.version)) || 'unknown';
      var pill = $('#svc-version');
      if (pill) {
        pill.textContent = 'v' + v;
        pill.title = 'GitHub 代码版本 @' + (d.code_version_full || v);
      }
      if ($('#side-version')) $('#side-version').textContent = '代码版本 ' + v;
    }).catch(function () { /* ignore */ });
  }

  function submitLogin(ev) {
    if (ev) ev.preventDefault();
    var user = $('#login-user').value.trim();
    var pass = $('#login-pass').value;
    var errBox = $('#login-error');
    var btn = $('#login-submit');
    if (errBox) errBox.hidden = true;
    if (!user || !pass) {
      if (errBox) { errBox.textContent = '请输入用户名与密码'; errBox.hidden = false; }
      return;
    }
    if (btn) btn.disabled = true;
    api('/admin/api/login', { method: 'POST', auth: false, body: { username: user, password: pass } })
      .then(function (d) {
        if (btn) btn.disabled = false;
        if (!d || !d.token) throw new ApiError('登录响应缺少 token', 0, d, '/admin/api/login');
        state.token = d.token;
        state.username = d.username || user;
        try {
          localStorage.setItem(TOKEN_KEY, d.token);
          localStorage.setItem(USER_KEY, state.username);
        } catch (e) { /* ignore */ }
        toast('欢迎回来，' + state.username, 'success', '登录成功');
        enterApp();
      })
      .catch(function (e) {
        if (btn) btn.disabled = false;
        if (errBox) { errBox.textContent = e.message || '登录失败'; errBox.hidden = false; }
      });
  }

  function startClock() {
    var el = $('#clock');
    function tick() { if (el) el.textContent = fmtClock(new Date()); }
    tick();
    setInterval(tick, 1000);
  }

  function buildNav() {
    var nav = $('#nav');
    if (!nav) return;
    var groups = [];
    PAGES.forEach(function (p) {
      var g = p.group || '';
      var last = groups[groups.length - 1];
      if (!last || last.name !== g) { groups.push({ name: g, pages: [] }); }
      groups[groups.length - 1].pages.push(p);
    });
    nav.innerHTML = groups.map(function (g) {
      return (g.name ? '<div class="nav-group">' + esc(g.name) + '</div>' : '') +
        g.pages.map(function (p) {
          return '<a class="nav-item" href="#/' + p.route + '" data-route="' + p.route + '" title="' + esc(p.title + ' · ' + p.desc) + '">' +
            icon(p.icon) + '<span class="nav-label">' + esc(p.title) + '</span></a>';
        }).join('');
    }).join('');
  }

  function cleanupPage() {
    state.cleaner.forEach(function (fn) { try { fn(); } catch (e) { /* ignore */ } });
    state.cleaner = [];
  }

  function handleRoute() {
    if (!state.token) {
      showLogin(true);
      return;
    }
    var raw = (location.hash || '').replace(/^#\/?/, '');
    var name = raw.split('?')[0] || 'dashboard';
    var page = PAGES.filter(function (p) { return p.route === name; })[0] || PAGES[0];
    cleanupPage();
    state.route = page.route;
    $$('.nav-item').forEach(function (a) {
      a.classList.toggle('active', a.getAttribute('data-route') === page.route);
      if (a.getAttribute('data-route') === page.route) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    var crumb = $('#crumb-current');
    if (crumb) crumb.textContent = page.title;
    var view = $('#view');
    if (!view) return;
    // 每个页面渲染进独立容器：切换页面后旧请求的回写会被丢弃（避免竞态串页）
    view.innerHTML = '';
    var stage = document.createElement('div');
    view.appendChild(stage);
    var seq = ++state.renderSeq;
    window.scrollTo(0, 0);
    try {
      var ret = page.render(stage, seq);
      disableAdminAutofill(stage);
      if (ret && typeof ret.then === 'function') {
        ret.catch(function (err) { onRenderError(stage, seq, err); });
      }
    } catch (err) {
      onRenderError(stage, seq, err);
    }
  }

  function onRenderError(stage, seq, err) {
    if (seq !== state.renderSeq) return;
    stage.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
    var retry = $('#retry-btn');
    if (retry) retry.addEventListener('click', function () { handleRoute(); });
  }

  function isLive(seq) { return seq === state.renderSeq; }

  function wireGlobal() {
    var form = $('#login-form');
    if (form) form.addEventListener('submit', submitLogin);
    var fill = $('#fill-default');
    if (fill) fill.addEventListener('click', function () {
      if ($('#login-user')) $('#login-user').value = 'admin';
      if ($('#login-pass')) $('#login-pass').value = 'admin888';
    });
    var out = $('#logout-btn');
    if (out) out.addEventListener('click', function () { logout(); });
    window.addEventListener('hashchange', handleRoute);
    // 头像加载失败时回落到首字母
    document.addEventListener('error', function (ev) {
      var img = ev.target;
      if (img && img.tagName === 'IMG' && img.getAttribute && img.getAttribute('data-fallback') !== null) {
        var span = document.createElement('span');
        span.className = 'avatar avatar-fallback';
        span.textContent = img.getAttribute('data-fallback') || '?';
        if (img.parentNode) img.parentNode.replaceChild(span, img);
      }
    }, true);
  }

  /* ===================================================================== *
   * 页面 1：概览
   * ===================================================================== */
  function kpiCard(label, value, sub, iconName, accent) {
    return '<div class="kpi" style="--accent:' + esc(accent || '#4f8cff') + '">' +
      '<div class="kpi-top"><span class="kpi-label">' + esc(label) + '</span>' +
      '<span class="kpi-icon">' + icon(iconName || 'activity') + '</span></div>' +
      '<div class="kpi-value">' + esc(value) + '</div>' +
      (sub ? '<div class="kpi-sub">' + sub + '</div>' : '') + '</div>';
  }

  function kv(label, value) {
    return '<div class="kv"><dt>' + esc(label) + '</dt><dd>' + esc(value) + '</dd></div>';
  }

  function cfgRow(label, value, hint) {
    return '<div class="kv-row"><dt>' + esc(label) + (hint ? '<small>' + esc(hint) + '</small>' : '') + '</dt>' +
      '<dd>' + esc(value) + '</dd></div>';
  }

  async function renderDashboard(view, seq) {
    view.innerHTML = pageHead('概览', '服务运行状态与关键指标',
      '<button class="btn btn-sm btn-ghost" id="dash-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="dash-grid"><div class="dash-main"><div id="dash-kpis" class="kpi-grid">' +
      [0, 0, 0, 0, 0, 0].map(function () { return '<div class="skeleton sk-kpi"></div>'; }).join('') + '</div>' +
      '<div class="card"><div class="card-head"><div><h2>解析量趋势</h2><p class="card-sub">近 12 个两小时桶</p></div></div>' +
      '<div class="chart-wrap"><canvas id="dash-chart"></canvas><div class="chart-tooltip" id="dash-tip" hidden></div></div>' +
      '<div class="chart-legend"><span><i class="legend-swatch"></i>解析次数</span></div></div>' +
      '<div class="card"><div class="card-head"><div><h2>最近解析</h2><p class="card-sub">最近 8 条解析任务</p></div>' +
      '<div class="card-tools"><a class="btn btn-sm btn-ghost" href="#/parse">去解析</a></div></div><div id="dash-parses">' +
      skeletonTable(3) + '</div></div></div>' +
      '<div class="dash-side"><div class="card"><div class="card-head"><div><h2>运行配置</h2><p class="card-sub">来自 /admin/api/overview</p></div></div>' +
      '<div class="card-body"><dl class="kv-list" id="dash-config"><div class="skeleton sk-line w4"></div></dl></div></div>' +
      '<div class="card"><div class="card-head"><div><h2>最近播放</h2><p class="card-sub">getvinfo 调用记录</p></div></div>' +
      '<div id="dash-plays"></div></div></div></div>';

    $('#dash-refresh').addEventListener('click', function () { loadDashboard(seq, true); });
    await loadDashboard(seq);
  }

  async function loadDashboard(seq, withToast) {
    var d;
    try {
      d = await api('/admin/api/overview');
    } catch (err) {
      if (!isLive(seq)) return;
      var kp = $('#dash-kpis');
      if (kp) kp.innerHTML = '<div class="card" style="grid-column:1/-1"><div class="card-body">' + errorNotice(err, true) + '</div></div>';
      var rb = $('#retry-btn');
      if (rb) rb.addEventListener('click', function () { loadDashboard(seq); });
      return;
    }
    if (!isLive(seq)) return;
    state.overview = d;
    if (withToast) toast('概览已刷新', 'success');
    var st = d.stat || {};
    var cfg = d.config || {};
    $('#dash-kpis').innerHTML =
      kpiCard('网关账号池', fmtNum(st.accounts_total == null ? (cfg.pool_total || 0) : st.accounts_total), '可用 <b>' + fmtNum(st.accounts_ready || 0) + '</b>', 'gateway', '#4f8cff') +
      kpiCard('服务用户', fmtNum(st.app_users || 0), '正常 <b>' + fmtNum(st.app_users_active || 0) + '</b>', 'users', '#22d3ee') +
      kpiCard('已授权设备', fmtNum(st.app_devices_authorized || 0), '总计 <b>' + fmtNum(st.app_devices || 0) + '</b>', 'wifi', '#22c55e') +
      kpiCard('今日解析', fmtNum(st.parse_today || 0), '总 <b>' + fmtNum(st.parse_total || 0) + '</b> · 平均 <b>' + fmtNum(st.parse_avg_ms || 0) + 'ms</b>', 'film', '#a855f7') +
      kpiCard('解析缓存', fmtNum(st.cache_active || 0), '命中 <b>' + fmtNum(st.cache_hits || 0) + '</b>', 'database', '#f5a524') +
      kpiCard('请求日志', fmtNum(st.logs || 0), '播放记录 <b>' + fmtNum(st.play_total || 0) + '</b>', 'logs', '#64748b');

    $('#dash-config').innerHTML =
      cfgRow('GitHub 代码版本', cfg.code_version || 'unknown') +
      cfgRow('模拟 App 版本', cfg.app_version || '—') +
      cfgRow('App 构建号', cfg.app_version_code || '—') +
      cfgRow('平台 / sdtfrom', (cfg.platform || '—') + ' / ' + (cfg.sdtfrom || '—')) +
      cfgRow('ckey 版本', cfg.ckey_version || '—') +
      cfgRow('Access Token TTL', humanDur(cfg.access_token_ttl)) +
      cfgRow('Refresh Token TTL', humanDur(cfg.refresh_token_ttl)) +
      cfgRow('解析缓存 TTL', humanDur(cfg.parse_cache_ttl)) +
      cfgRow('直链有效期', humanDur(cfg.stream_url_ttl)) +
      cfgRow('服务用户默认设备数', cfg.app_default_max_devices == null ? '—' : cfg.app_default_max_devices + ' 台');

    var parses = d.recent_parses || [];
    $('#dash-parses').innerHTML = parses.length
      ? '<div class="table-scroll"><table class="table"><thead><tr><th>时间</th><th>标题 / vid</th><th>状态</th><th>耗时</th></tr></thead><tbody>' +
      parses.map(function (p) {
        return '<tr><td class="num dim nowrap">' + fmtTime(p.created_at) + '</td>' +
          '<td><div class="cell-user-text"><strong>' + esc(p.title || '—') + '</strong><em>' + esc(p.vid || '') + '</em></div></td>' +
          '<td>' + (p.status === 'success' ? badge('成功', 'green', true) : badge('失败', 'red', true)) + '</td>' +
          '<td class="num dim">' + fmtNum(p.cost_ms) + 'ms</td></tr>';
      }).join('') + '</tbody></table></div>'
      : emptyState('film', '还没有解析记录', '到「视频解析」页粘贴分享链接试试。');

    var plays = d.recent_plays || [];
    $('#dash-plays').innerHTML = plays.length
      ? '<div class="table-scroll"><table class="table"><tbody>' + plays.map(function (p) {
        return '<tr><td class="dim nowrap">' + fmtTime(p.created_at) + '</td>' +
          '<td class="cell-strong">' + esc(p.title || p.vid) + '</td>' +
          '<td>' + badge(p.defn || '—', 'blue', true) + '</td></tr>';
      }).join('') + '</tbody></table></div>'
      : '<div class="empty"><p>暂无播放记录</p></div>';

    drawTrend($('#dash-chart'), d.parse_trend || []);
  }

  function drawTrend(canvas, points) {
    if (!canvas) return;
    var tip = $('#dash-tip');
    var hovered = -1;
    var ctx = canvas.getContext('2d');
    var dpr = window.devicePixelRatio || 1;

    function draw() {
      var rect = canvas.getBoundingClientRect();
      var W = Math.max(120, rect.width);
      var H = Math.max(80, rect.height);
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      var pad = { l: 30, r: 10, t: 12, b: 20 };
      var plotW = Math.max(10, W - pad.l - pad.r);
      var plotH = Math.max(10, H - pad.t - pad.b);
      var max = 1;
      points.forEach(function (p) { if (Number(p.value) > max) max = Number(p.value); });
      ctx.strokeStyle = 'rgba(126,154,204,0.14)';
      ctx.lineWidth = 1;
      for (var g = 0; g <= 3; g++) {
        var y = pad.t + plotH * g / 3;
        ctx.beginPath();
        ctx.moveTo(pad.l, y);
        ctx.lineTo(W - pad.r, y);
        ctx.stroke();
      }
      if (!points.length) return;
      var step = plotW / points.length;
      var pts = points.map(function (p, i) {
        return {
          x: pad.l + step * (i + 0.5),
          y: pad.t + plotH - (Number(p.value) || 0) / max * plotH,
          label: p.label,
          value: p.value
        };
      });
      var grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + plotH);
      grad.addColorStop(0, 'rgba(109,157,255,0.38)');
      grad.addColorStop(1, 'rgba(109,157,255,0.02)');
      ctx.beginPath();
      pts.forEach(function (p, i) { if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y); });
      ctx.lineTo(pts[pts.length - 1].x, pad.t + plotH);
      ctx.lineTo(pts[0].x, pad.t + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();
      ctx.beginPath();
      pts.forEach(function (p, i) { if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y); });
      ctx.strokeStyle = '#6d9dff';
      ctx.lineWidth = 2;
      ctx.lineJoin = 'round';
      ctx.stroke();
      pts.forEach(function (p, i) {
        if (i !== hovered) return;
        ctx.beginPath();
        ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
        ctx.fillStyle = '#4f8cff';
        ctx.fill();
        ctx.strokeStyle = 'rgba(255,255,255,0.85)';
        ctx.lineWidth = 1.5;
        ctx.stroke();
      });
    }

    function onMove(ev) {
      if (!points.length) return;
      var rect = canvas.getBoundingClientRect();
      var W = rect.width;
      var pad = { l: 30, r: 10 };
      var plotW = Math.max(10, W - pad.l - pad.r);
      var x = ev.clientX - rect.left;
      var idx = Math.floor((x - pad.l) / (plotW / points.length));
      if (x < pad.l || x > W - pad.r) idx = -1;
      if (idx !== hovered) { hovered = idx; draw(); }
      if (idx < 0) { if (tip) tip.hidden = true; return; }
      var p = points[idx] || {};
      if (tip) {
        tip.innerHTML = esc(p.label || '') + '<br><b>' + fmtNum(p.value) + '</b> 次解析';
        tip.hidden = false;
        tip.style.left = Math.min(Math.max(8, x + 12), W - 100) + 'px';
        tip.style.top = '6px';
        tip.classList.add('show');
      }
    }

    function onLeave() {
      if (hovered !== -1) { hovered = -1; draw(); }
      if (tip) { tip.hidden = true; tip.classList.remove('show'); }
    }

    canvas.addEventListener('mousemove', onMove);
    canvas.addEventListener('mouseleave', onLeave);

    var ro = null;
    if (window.ResizeObserver) {
      ro = new ResizeObserver(function () { draw(); });
      ro.observe(canvas.parentNode);
    }
    var onResize = function () { draw(); };
    window.addEventListener('resize', onResize);
    draw();
    setTimeout(draw, 60);

    state.cleaner.push(function () {
      canvas.removeEventListener('mousemove', onMove);
      canvas.removeEventListener('mouseleave', onLeave);
      window.removeEventListener('resize', onResize);
      if (ro) ro.disconnect();
    });
  }

  /* ===================================================================== *
   * 页面 2：账号管理（后台系统账号 / 管理员）
   *
   * 这里只管「谁能登录本管理后台」，数据来自 admins 表。
   * 它**不是**腾讯账号池（那是「网关与账号池」加「扫码登录」），也**不是**终端服务用户
   * （那是「服务用户」/「设备授权」）。三者的关系见页面顶部的说明卡。
   * ===================================================================== */
  var LAYERS = [
    {
      key: 'admin', title: '后台系统账号', table: 'admins', route: 'users',
      desc: '管理员登录本管理后台用的账号。只有这里允许“创建账号”。'
    },
    {
      key: 'appuser', title: '服务用户', table: 'app_users', route: 'members',
      desc: '终端客户端注册的账号，按配额授权若干台设备，带 Bearer 令牌调用网关。'
    },
    {
      key: 'device', title: '设备授权', table: 'app_devices', route: 'devices',
      desc: '服务用户的设备白名单：登录时自动绑定，管理员可撤销/恢复或手动加设备。'
    },
    {
      key: 'pool', title: '网关账号池', table: 'accounts', route: 'gateway',
      desc: '扫码登录得到的腾讯账号，网关代终端向上游请求播放地址，由「扫码登录」写入。'
    }
  ];

  function layersCard() {
    return '<div class="card"><div class="card-head"><div><h2>三层账号模型</h2>' +
      '<p class="card-sub">后台账号 / 服务用户与设备 / 网关账号池，三者互不自动创建</p></div>' +
      badge('docs/46', 'blue', true) + '</div><div class="card-body"><div class="flow">' +
      LAYERS.map(function (l) {
        var here = l.route === 'users';
        return '<div class="flow-item">' +
          '<span class="flow-dot ' + (here ? 'green' : 'purple') + '">' + esc(l.title.slice(0, 1)) + '</span>' +
          '<div><strong>' + esc(l.title) + '</strong> <code class="mono">' + esc(l.table) + '</code> ' +
          (here ? badge('当前页', 'green', true) : '<a href="#/' + l.route + '">前往</a>') +
          '<p>' + esc(l.desc) + '</p></div></div>';
      }).join('') +
      '</div><div class="hint" style="margin-top:12px">' + icon('info', 'sm') +
      '<span>扫码/导入只写<b>账号池</b>，客户端注册只写<b>服务用户</b>，新建管理员只写<b>后台账号</b>；' +
      '任何一条链路都不会凭空生成另一层的账号，也不会自动灌入演示数据。</span></div>' +
      '</div></div>';
  }

  async function renderUsers(view) {
    view.innerHTML = pageHead('账号管理', '后台系统账号：谁能登录本管理后台、重置口令',
      '<button class="btn btn-sm btn-ghost" id="users-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="section-grid">' +
      layersCard() +
      '<div class="grid-2">' +
      '<div class="card"><div class="card-head"><div><h2>新建后台账号</h2>' +
      '<p class="card-sub">用于登录本管理后台；与腾讯账号、服务用户都无关</p></div>' +
      badge('POST /admin/api/admin-users', 'blue', true) + '</div><form class="card-body" id="a-create-form" autocomplete="off">' +
      '<div class="form-grid c2">' +
      '<label class="field"><span class="label">用户名 *</span><input class="input" id="a-username" name="admin-create-username" placeholder="3-32 位字母/数字/_.-" autocomplete="off"></label>' +
      '<label class="field"><span class="label">密码 *</span><input class="input secret-masked" id="a-password" name="admin-create-password" type="text" placeholder="至少 8 位" autocomplete="new-password" data-secret-field="true" autocapitalize="off" autocorrect="off" spellcheck="false"></label>' +
      '<label class="field" style="grid-column:1/-1"><span class="label">备注</span><input class="input" id="a-remark" placeholder="可选：用途 / 负责人"></label>' +
      '</div>' +
      '<div class="card-tools" style="margin-top:12px"><button class="btn btn-primary" type="submit" id="a-create">' + icon('shield', 'sm') + '创建账号</button>' +
      '<span class="hint">' + icon('info', 'sm') + '口令以加盐哈希保存，创建后不会再显示明文。</span></div>' +
      '</form></div>' +
      '<div class="card"><div class="card-head"><div><h2>后台账号概况</h2><p class="card-sub">来自 admins 表</p></div></div>' +
      '<div class="card-body"><div class="kpi-grid" id="users-kpis" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-bottom:0">' +
      [0, 0].map(function () { return '<div class="skeleton sk-kpi"></div>'; }).join('') + '</div>' +
      '<div class="notice" style="margin-top:12px">' + icon('shield') +
      '<div><strong>后台账号 ≠ 网关账号池</strong><div class="hint" style="margin-top:5px">' +
      '账号池里的腾讯账号不会出现在这里，也不需要在这里维护；要增删账号池请到 ' +
      '<a href="#/qrlogin">扫码登录</a> 或 <a href="#/gateway">网关与账号池</a>。</div></div></div>' +
      '</div></div></div>' +
      '<div class="card"><div class="card-body" style="padding:14px 16px"><div class="form-row" style="max-width:560px">' +
      '<input class="input" id="users-keyword" placeholder="搜索用户名 / 备注" value="' + esc(state.users.keyword) + '">' +
      '<button class="btn btn-primary" id="users-search">' + icon('search', 'sm') + '搜索</button>' +
      '<button class="btn btn-ghost" id="users-reset">重置</button></div>' +
      '<div class="hint" style="margin-top:9px">' + icon('info', 'sm') + '本页只列出 admins 表里的后台账号。</div>' +
      '</div></div>' +
      '<div id="users-host"></div></div>';

    $('#users-refresh').addEventListener('click', function () { loadUsers(true); });
    $('#users-search').addEventListener('click', function () {
      state.users.keyword = $('#users-keyword').value.trim();
      loadUsers();
    });
    $('#users-keyword').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { $('#users-search').click(); }
    });
    $('#users-reset').addEventListener('click', function () {
      state.users.keyword = '';
      $('#users-keyword').value = '';
      loadUsers();
    });
    $('#a-create-form').addEventListener('submit', function (event) { event.preventDefault(); createAdminUser(); });
    await loadUsers();
  }

  async function loadUsers(withToast) {
    var host = $('#users-host');
    if (!host) return;
    host.innerHTML = skeletonTable(4);
    var d;
    try {
      d = await api('/admin/api/admin-users');
    } catch (err) {
      host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
      return;
    }
    var items = d.items || [];
    state.users.total = d.total == null ? items.length : d.total;
    state.users.items = items;
    if (withToast) toast('后台账号已刷新', 'success');
    var kpis = $('#users-kpis');
    if (kpis && d.stats) {
      kpis.innerHTML = kpiCard('后台账号', fmtNum(d.stats.total || 0), '可登录本管理后台', 'shield', '#4f8cff') +
        kpiCard('登录过', fmtNum(d.stats.logged_in || 0), '密码至少 <b>' + esc(d.stats.min_password || 8) + '</b> 位', 'key', '#a855f7');
    }
    var kw = String(state.users.keyword || '').toLowerCase();
    var shown = kw ? items.filter(function (u) {
      return String(u.username || '').toLowerCase().indexOf(kw) >= 0 ||
        String(u.remark || '').toLowerCase().indexOf(kw) >= 0;
    }) : items;
    if (!shown.length) {
      host.innerHTML = emptyCard('shield', kw ? '没有匹配的后台账号' : '还没有后台账号',
        kw ? '当前关键词「' + state.users.keyword + '」无结果，请更换关键词或重置。'
          : '空库时会用 TVK_ADMIN_USER / TVK_ADMIN_PASS 初始化一个管理员；也可以在上方新建。');
      return;
    }
    var me = state.username || '';
    host.innerHTML = '<div class="card"><div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>ID</th><th>用户名</th><th>角色</th><th>最近登录</th><th>创建时间</th><th>备注</th><th class="w-act">操作</th>' +
      '</tr></thead><tbody>' + shown.map(function (u) { return adminUserRow(u, me); }).join('') + '</tbody></table></div></div>';
    if (!host.getAttribute('data-bound')) {
      host.setAttribute('data-bound', '1');
      host.addEventListener('click', onUsersClick);
    }
  }

  function adminUserRow(u, me) {
    var isMe = String(u.username) === String(me);
    var initial = String(u.username || '?').slice(0, 1).toUpperCase();
    return '<tr>' +
      '<td class="num dim">#' + esc(u.id) + '</td>' +
      '<td><div class="cell-user"><span class="avatar avatar-fallback">' + esc(initial) + '</span>' +
      '<div class="cell-user-text"><strong>' + esc(u.username) + '</strong>' +
      '<em>' + (isMe ? '当前登录账号' : '管理员') + '</em></div></div></td>' +
      '<td>' + badge('管理员', 'blue', true) + '</td>' +
      '<td class="num dim nowrap">' + (u.last_login ? fmtTime(u.last_login) : '<span class="dim">从未登录</span>') + '</td>' +
      '<td class="num dim nowrap">' + fmtTime(u.created_at) + '</td>' +
      '<td class="dim">' + (u.remark ? esc(u.remark) : '—') + '</td>' +
      '<td class="w-act nowrap">' +
      '<button class="btn btn-xs btn-ghost" data-act="password" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '">' + icon('key', 'sm') + '重置密码</button> ' +
      '<button class="btn btn-xs btn-ghost" data-act="remark" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '" data-remark="' + esc(u.remark || '') + '">备注</button> ' +
      '<button class="btn btn-xs btn-danger" data-act="delete" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '"' +
      (isMe ? ' title="不能删除当前登录的账号"' : '') + '>' + icon('trash', 'sm') + '</button>' +
      '</td></tr>';
  }

  async function createAdminUser() {
    var username = $('#a-username').value.trim();
    var password = $('#a-password').value;
    if (!username || !password) { toast('用户名与密码不能为空', 'warn'); return; }
    if (String(password).length < 8) { toast('密码至少 8 位', 'warn'); return; }
    var btn = $('#a-create');
    btn.disabled = true;
    try {
      await api('/admin/api/admin-users', {
        method: 'POST',
        body: { username: username, password: password, remark: $('#a-remark').value.trim() }
      });
      toast('后台账号「' + username + '」已创建', 'success');
      $('#a-username').value = '';
      $('#a-password').value = '';
      $('#a-remark').value = '';
      await loadUsers();
    } catch (err) {
      toast(err.message || '创建失败', 'error');
    }
    btn.disabled = false;
  }

  async function onUsersClick(ev) {
    var btn = ev.target.closest ? ev.target.closest('button[data-act]') : null;
    if (!btn) return;
    ev.stopPropagation();
    var id = btn.getAttribute('data-id');
    var name = btn.getAttribute('data-name');
    var act = btn.getAttribute('data-act');
    btn.disabled = true;
    try {
      if (act === 'password') {
        var pwd = await promptDialog({
          title: '重置后台密码',
          message: '为「' + name + '」设置新密码（至少 8 位）。旧密码立即失效。',
          type: 'password', confirmText: '重置'
        });
        if (pwd === null) { btn.disabled = false; return; }
        if (String(pwd).length < 8) { toast('密码至少 8 位', 'warn'); btn.disabled = false; return; }
        await api('/admin/api/admin-users/' + id + '/password', { method: 'POST', body: { password: pwd } });
        toast('「' + name + '」的密码已重置', 'success');
      } else if (act === 'remark') {
        var rm = await promptDialog({
          title: '修改备注', message: '给「' + name + '」写一条备注（用途 / 负责人）。',
          value: btn.getAttribute('data-remark') || '', confirmText: '保存'
        });
        if (rm === null) { btn.disabled = false; return; }
        await api('/admin/api/admin-users/' + id, { method: 'PATCH', body: { remark: rm } });
        toast('备注已更新', 'success');
        await loadUsers();
      } else if (act === 'delete') {
        if (String(name) === String(state.username || '')) {
          toast('不能删除当前登录的账号', 'warn');
          btn.disabled = false;
          return;
        }
        var ok = await confirmDialog({
          title: '删除后台账号',
          message: '删除「' + name + '」后将无法再用该账号登录后台，不可恢复。确认？',
          confirmText: '删除', danger: true
        });
        if (!ok) { btn.disabled = false; return; }
        await api('/admin/api/admin-users/' + id, { method: 'DELETE' });
        toast('已删除后台账号：' + name, 'success');
        await loadUsers();
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    }
    btn.disabled = false;
  }

  /* ===================================================================== *
   * 页面 3：服务用户（终端注册用户 / 设备配额 / 强制下线）
   * ===================================================================== */
  function memberState(u) {
    if (u.state === 'disabled') return { text: '停用', cls: 'red' };
    if (u.state === 'expired') return { text: '已到期', cls: 'amber' };
    return { text: '正常', cls: 'green' };
  }

  function memberStatsHtml(st) {
    st = st || {};
    return kpiCard('服务用户', fmtNum(st.users || 0), '正常 <b>' + fmtNum(st.users_active || 0) + '</b> · 停用 <b>' + fmtNum(st.users_disabled || 0) + '</b>', 'users', '#4f8cff') +
      kpiCard('已授权设备', fmtNum(st.devices_authorized || 0), '总设备 <b>' + fmtNum(st.devices || 0) + '</b> · 在线 <b>' + fmtNum(st.devices_online || 0) + '</b>', 'wifi', '#22c55e') +
      kpiCard('活跃会话', fmtNum(st.sessions_active || 0), '默认配额 <b>' + esc(st.default_max_devices == null ? '—' : st.default_max_devices + ' 台') + '</b>', 'key', '#a855f7') +
      kpiCard('设备配额', '按用户设置', '0 = 不限；超限需先解绑', 'shield', '#f5a524');
  }

  function defnLabel(v) {
    var hit = DEFN_OPTIONS.filter(function (o) { return o.v === v; })[0];
    return hit ? hit.label : (v || '');
  }

  function defnOptionsHtml(cur, allowFollow) {
    var html = allowFollow
      ? '<option value=""' + (!cur ? ' selected' : '') + '>跟随客户端</option>'
      : '';
    html += DEFN_OPTIONS.map(function (o) {
      return '<option value="' + o.v + '"' + (o.v === cur ? ' selected' : '') + '>' + esc(o.label) + '</option>';
    }).join('');
    return html;
  }

  function planSelect(plans, label) {
    return '<label class="field"><span class="label">' + esc(label || '订阅套餐') + '</span><select class="select" name="plan_id" required>' + plans.map(function (p) {
      return '<option value="' + p.id + '">' + esc(p.name) + (p.status === 0 ? '（已下架）' : '') + ' · ' + p.duration_days + ' 天 · ' + p.price_points + ' 积分 · ' +
        (p.max_devices || '不限') + ' 台 · ' + p.parse_limit + ' 次/' + ({daily:'天',weekly:'周',monthly:'月'})[p.quota_reset] + '</option>';
    }).join('') + '</select></label>';
  }

  function syncCodeKind(form) {
    var select = form.querySelector('[name=kind]');
    function sync() {
      form.querySelectorAll('[data-code-fields]').forEach(function (section) {
        section.hidden = section.dataset.codeFields !== select.value;
        section.querySelectorAll('input,select').forEach(function (el) { el.disabled = section.hidden; });
      });
    }
    select.addEventListener('change', sync); sync();
  }

  function quotaCodeFields(devices, parses) {
    return '<div data-code-fields="quota"><div class="form-grid c3">' +
      inputField('add_devices', '增加设备授权数（0 不加）', devices, 'type="number" min="0" max="10000" required') +
      inputField('add_parse_limit', '增加解析次数（0 不加）', parses, 'type="number" min="0" max="1000000" required') +
      '<label class="field"><span class="label">解析增量周期</span><select class="select" name="parse_period"><option value="daily">每天（日解析）</option><option value="weekly">每周（周解析）</option><option value="monthly">每月（月解析）</option></select></label>' +
      '</div><p class="hint">设备和解析增量均独立叠加在注册免费额度或当前套餐上，不改变到期时间、积分或重置周期；设备数不限的账号不再累加设备，两项至少填写一项正数。解析增量按所选日 / 周 / 月周期重置，扣减顺序为日 → 周 → 月；实际上限受「系统设置 → 用户配额上限」约束，将超出时只提升到上限并提示，已达上限不可继续兑换。</p></div>';
  }

  async function renderMembership(view) {
    var seq = state.renderSeq, plans = [], codePage = 1, ledgerPage = 1, subscriptionPage = 1, sizes = {};
    view.innerHTML = pageHead('积分与套餐', '套餐权益、兑换码生成与导入、积分流水与开通记录',
      '<button class="btn btn-sm btn-ghost" id="membership-refresh">刷新</button>') +
      '<div class="stack"><section class="card"><div class="card-head"><h2>订阅套餐</h2><button class="btn btn-primary" id="plan-create">新建套餐</button></div>' +
      '<div class="card-body"><p class="hint">购买 / 开通后套餐设备与解析分别替换注册免费基础额度并清零套餐基础解析用量；兑换码设备 / 多周期解析增量继续叠加且保留各自用量。有效期在原到期时间上叠加；已到期从当前时间起算。永久账号转为套餐有效期。修改套餐不追溯已开通权益与已发行兑换码。</p></div><div id="membership-plans"></div></section>' +
      '<section class="card"><div class="card-head"><h2>兑换码</h2><div class="card-tools"><button class="btn btn-ghost" id="code-import">批量导入兑换码</button><button class="btn btn-primary" id="code-create">批量生成兑换码</button></div></div>' +
      '<div class="card-body"><p class="hint">支持积分充值码、套餐开通码、注册码和设备 / 解析增量码；每码可配置使用次数，同一账号只能使用一次。完整码仅生成时显示一次。用户在 <a href="/bind" target="_blank" rel="noopener">用户中心</a> 注册或兑换。</p>' +
      '<div id="code-output" hidden><p class="hint" id="code-batch-label"></p><textarea class="input membership-codes" id="code-values" readonly aria-label="本次生成的兑换码"></textarea>' +
      '<button class="btn btn-sm" id="code-copy">复制本批兑换码</button></div>' +
      '<div class="notice membership-import-result" id="code-import-result" role="status" hidden></div></div><div id="membership-codes"></div></section>' +
      '<section class="card"><div class="card-head"><h2>积分流水 / 开通记录</h2></div><form class="card-body form-row" id="membership-filter">' +
      '<input class="input" type="number" min="1" step="1" id="membership-user" placeholder="用户 ID（空为全部）" aria-label="筛选用户 ID">' +
      '<button class="btn btn-primary">查询</button></form><div class="card-body"><h3>积分流水</h3></div><div id="membership-ledger"></div>' +
      '<div class="card-body"><h3>套餐开通记录</h3></div><div id="membership-subscriptions"></div></section></div>';
    function alive() { return isLive(seq); }
    function table(headers, rows) {
      return '<div class="table-scroll"><table class="table"><thead><tr>' + headers.map(function (h) { return '<th>' + esc(h) + '</th>'; }).join('') +
        '</tr></thead><tbody>' + (rows || '<tr><td colspan="' + headers.length + '" class="dim">暂无记录</td></tr>') + '</tbody></table></div>';
    }
    async function paged(id, endpoint, page, headers, row, change) {
      var host = view.querySelector('#' + id);
      try {
        var size = sizes[id] || 10;
        var d = await api(endpoint + (endpoint.indexOf('?') < 0 ? '?' : '&') + 'page=' + page + '&size=' + size);
        if (!alive()) return;
        host.innerHTML = table(headers, d.items.map(row).join('')) + pagerMarkup(d.total, d.page, size);
        bindPager(host, d.total, size, function (p, s) { sizes[id] = s; change(p); });
      } catch (err) { if (alive()) host.innerHTML = '<div class="card-body">' + errorNotice(err) + '</div>'; }
    }
    async function loadPlans() {
      var d = await api('/admin/api/subscription-plans');
      if (!alive()) return;
      plans = d.items;
      view.querySelector('#membership-plans').innerHTML = table(['ID', '套餐', '积分价格', '有效天数', '设备数', '解析配额', '状态', '操作'], plans.map(function (p) {
        return '<tr><td>#' + p.id + '</td><td><strong>' + esc(p.name) + '</strong><div class="hint">' + esc(p.description) + '</div></td><td>' + fmtNum(p.price_points) + '</td><td>' + p.duration_days + '</td><td>' + (p.max_devices || '不限') + '</td>' +
          '<td>' + p.parse_limit + ' / ' + ({daily:'天',weekly:'周',monthly:'月'})[p.quota_reset] + '</td><td>' + badge(p.status ? '上架' : '下架', p.status ? 'green' : 'gray', true) + '</td>' +
          '<td class="nowrap"><button class="btn btn-xs" data-plan-edit="' + p.id + '">编辑</button> <button class="btn btn-xs" data-plan-toggle="' + p.id + '">' + (p.status ? '下架' : '上架') + '</button></td></tr>';
      }).join(''));
    }
    function codeContent(c) {
      if (c.kind === 'registration') return '注册码';
      if (c.kind === 'points') return c.points + ' 积分';
      if (c.kind === 'plan') return c.plan ? c.plan.name + ' · ' + c.plan.duration_days + ' 天' : '套餐开通码';
      var parts = [];
      if (c.add_devices) parts.push('设备 +' + c.add_devices + ' 台');
      if (c.add_parse_limit) parts.push('解析 +' + c.add_parse_limit + ' 次/' + ({daily:'日',weekly:'周',monthly:'月'}[c.parse_period] || '日'));
      return '设备 / 解析增量' + (parts.length ? ' · ' + parts.join(' · ') : '');
    }
    function loadCodes() {
      return paged('membership-codes', '/admin/api/redemption-codes', codePage, ['尾号', '兑换内容', '批次', '状态', '已用 / 可用次数', '兑换截止', '最近使用用户', '操作'], function (c) {
        var label = ({unused:'未使用',partial:'使用中',redeemed:'次数已用完',disabled:'已停用',expired:'已过期'})[c.state];
        return '<tr><td class="mono">****' + esc(c.code_hint) + '</td><td>' + esc(codeContent(c)) + '</td>' +
          '<td class="mono">' + esc(c.batch) + '</td><td>' + esc(label) + '</td><td>' + c.used_count + ' / ' + c.max_uses + '（剩余 ' + c.remaining_uses + '）</td><td class="nowrap">' + (c.expires_at ? fmtTime(c.expires_at) : '不限') + '</td><td>' + esc(c.redeemed_username || '—') + '</td><td>' +
          (c.state === 'unused' || c.state === 'partial' || c.state === 'disabled' ? '<button class="btn btn-xs" data-code-id="' + c.id + '" data-status="' + (c.status ? 0 : 1) + '">' + (c.status ? '停用' : '恢复') + '</button>' : '—') + '</td></tr>';
      }, function (p) { codePage = p; loadCodes(); });
    }
    function userFilter() { var id = view.querySelector('#membership-user').value.trim(); return id ? '?user_id=' + encodeURIComponent(id) : ''; }
    function loadLedger() {
      return paged('membership-ledger', '/admin/api/point-ledger' + userFilter(), ledgerPage, ['用户', '变动', '变动后余额', '类型', '原因', '操作人', '时间'], function (r) {
        return '<tr><td>' + esc(r.username) + '</td><td>' + (r.amount > 0 ? '+' : '') + r.amount + '</td><td>' + r.balance + '</td><td>' + esc(({admin:'管理员调整',purchase:'购买套餐',redeem:'兑换充值'})[r.kind] || r.kind) + '</td><td>' + esc(r.remark) + '</td><td>' + esc(r.actor) + '</td><td class="nowrap">' + fmtTime(r.created_at) + '</td></tr>';
      }, function (p) { ledgerPage = p; loadLedger(); });
    }
    function loadSubscriptions() {
      return paged('membership-subscriptions', '/admin/api/subscriptions' + userFilter(), subscriptionPage, ['用户', '套餐', '来源', '实付积分', '开通时间', '开通后到期'], function (r) {
        return '<tr><td>' + esc(r.username) + '</td><td>' + esc(r.plan.name) + '</td><td>' + esc(({admin:'管理员开通',points:'积分购买',code:'兑换码'})[r.source]) + '</td><td>' + r.points_paid + '</td><td class="nowrap">' + fmtTime(r.start_at) + '</td><td class="nowrap">' + fmtTime(r.expire_at) + '</td></tr>';
      }, function (p) { subscriptionPage = p; loadSubscriptions(); });
    }
    async function editPlan(plan) {
      var p = plan || {name:'',description:'',price_points:100,duration_days:30,max_devices:3,parse_limit:300,quota_reset:'daily'};
      await formDialog({ title: plan ? '编辑订阅套餐' : '新建订阅套餐', message: '设备数 0 表示不限；解析次数 0 表示禁止解析。价格为 0 时可免费领取。',
        html: inputField('name', '套餐名称', p.name, 'maxlength="80" required') + inputField('description', '套餐说明', p.description, 'maxlength="500"') +
          '<div class="form-grid c2">' + inputField('price_points', '积分价格', p.price_points, 'type="number" min="0" max="1000000000" required') +
          inputField('duration_days', '有效天数', p.duration_days, 'type="number" min="1" max="36500" required') +
          inputField('max_devices', '设备授权数（0 不限）', p.max_devices, 'type="number" min="0" max="10000" required') +
          inputField('parse_limit', '每周期解析次数', p.parse_limit, 'type="number" min="0" max="1000000" required') + resetField(p.quota_reset) + '</div>',
        save: async function (data) {
          await api('/admin/api/subscription-plans' + (plan ? '/' + plan.id : ''), {method:plan ? 'PATCH' : 'POST',body:data});
          await loadPlans(); toast('套餐已保存', 'success');
        }
      });
    }
    view.querySelector('#plan-create').addEventListener('click', function () { editPlan(); });
    view.querySelector('#membership-refresh').addEventListener('click', function () { refreshAll().catch(function (err) { toast(err.message, 'error'); }); });
    view.querySelector('#membership-filter').addEventListener('submit', function (e) { e.preventDefault(); ledgerPage = subscriptionPage = 1; loadLedger(); loadSubscriptions(); });
    view.querySelector('#code-copy').addEventListener('click', async function () { toast(await copyText(view.querySelector('#code-values').value) ? '本批兑换码已复制' : '复制失败，请手动选择文本复制', 'info'); });
    view.querySelector('#code-create').addEventListener('click', async function () {
      await formDialog({title:'批量生成兑换码', message:'注册码仅用于建号；积分码、套餐码、设备 / 解析增量码也可在注册时使用并领取权益。每个账号对同一码只能使用一次，完整码仅本次显示。',
        html:'<label class="field"><span class="label">类型</span><select class="select" name="kind"><option value="points">积分充值码</option><option value="plan">套餐开通码</option><option value="registration">注册码</option><option value="quota">设备 / 解析增量码</option></select></label>' +
          '<div data-code-fields="points">' + inputField('points', '每个积分码的积分', 100, 'type="number" min="1" max="1000000000" required') + '</div>' +
          '<div data-code-fields="plan">' + planSelect(plans.filter(function (p) { return p.status === 1; })) + '</div>' +
          quotaCodeFields(1, 100) +
          '<div class="form-grid c2">' + inputField('count', '生成数量（1-100）', 1, 'type="number" min="1" max="100" required') +
          inputField('max_uses', '每码可用次数', 1, 'type="number" min="1" max="1000000" required') +
          inputField('expire_days', '兑换码有效天数（0 不限）', 0, 'type="number" min="0" max="36500" required') + '</div>',
        mount: syncCodeKind,
        save: async function (data) {
          var result = await api('/admin/api/redemption-codes', {method:'POST',body:data});
          if (!alive()) return;
          view.querySelector('#code-output').hidden = false;
          view.querySelector('#code-values').value = result.batch.codes.join('\n');
          view.querySelector('#code-batch-label').textContent = '批次 ' + result.batch.batch + ' · 请复制保存后再离开页面';
          codePage = 1; await loadCodes(); toast(result.msg, 'success');
        }
      });
    });
    view.querySelector('#code-import').addEventListener('click', async function () {
      await formDialog({title:'批量导入兑换码', confirmText:'确认导入',
        message:'用于数据丢失时恢复已保存的兑换码。请选择原兑换码类型并填写丢失的权益配置；每码可用次数和有效期从导入时重新计算。已存在的码会跳过，不会覆盖其类型、次数或使用记录。',
        html:'<label class="field"><span class="label">兑换码类型</span><select class="select" name="kind"><option value="points">积分充值码</option><option value="plan">套餐开通码</option><option value="registration">注册码</option><option value="quota">设备 / 解析增量码</option></select></label>' +
          '<div data-code-fields="points">' + inputField('points', '每个积分码的积分', 100, 'type="number" min="1" max="1000000000" required') + '</div>' +
          '<div data-code-fields="plan">' + planSelect(plans, '套餐（按当前配置生成权益快照）') + (plans.length ? '' : '<p class="hint">暂无套餐，请先创建套餐再导入套餐码。</p>') + '</div>' +
          quotaCodeFields(1, 100) +
          '<div class="form-grid c2">' + inputField('max_uses', '每码可用次数', 1, 'type="number" min="1" max="1000000" required') +
          inputField('expire_days', '兑换码有效天数（0 不限）', 0, 'type="number" min="0" max="36500" required') + '</div>' +
          '<label class="field"><span class="label">兑换码（每行一个）</span><textarea class="textarea mono membership-import-codes" name="codes" rows="7" maxlength="500000" autocomplete="off" spellcheck="false" placeholder="XXXXXX-XXXXXX-XXXXXX-XXXXXX" required></textarea></label>' +
          '<p class="hint">支持换行、逗号或分号分隔；不区分大小写，可带或不带短横线。单次最多 5000 个，仅保存摘要，不保存或回显完整兑换码。</p>',
        mount: syncCodeKind,
        save: async function (data) {
          var result = await api('/admin/api/redemption-codes/import', {method:'POST',body:data});
          if (!alive()) return;
          var info = result.import || {};
          var summary = '导入结果：新增 ' + (info.imported || 0) + ' 个';
          if (info.skipped_existing) summary += '，已存在跳过 ' + info.skipped_existing + ' 个';
          if (info.skipped_duplicate) summary += '，本次重复跳过 ' + info.skipped_duplicate + ' 个';
          if (info.imported && info.batch) summary += '；恢复批次 ' + info.batch;
          var notice = view.querySelector('#code-import-result');
          notice.textContent = summary + '。';
          notice.hidden = false;
          if (info.imported) { codePage = 1; await loadCodes(); }
          toast(result.msg || '导入完成', info.imported ? 'success' : 'info');
        }
      });
    });
    view.addEventListener('click', async function (e) {
      var b = e.target.closest('[data-plan-edit],[data-plan-toggle],[data-code-id]');
      if (!b || b.disabled) return;
      b.disabled = true;
      try {
        if (b.hasAttribute('data-plan-edit')) await editPlan(plans.find(function (p) { return p.id === Number(b.dataset.planEdit); }));
        else if (b.hasAttribute('data-plan-toggle')) {
          var p = plans.find(function (item) { return item.id === Number(b.dataset.planToggle); });
          await api('/admin/api/subscription-plans/' + p.id, {method:'PATCH',body:{status:p.status ? 0 : 1}}); await loadPlans();
        } else {
          await api('/admin/api/redemption-codes/' + b.dataset.codeId, {method:'PATCH',body:{status:Number(b.dataset.status)}}); await loadCodes();
        }
      } catch (err) { toast(err.message, 'error'); }
      finally { b.disabled = false; }
    });
    async function refreshAll() { await Promise.all([loadPlans(), loadCodes(), loadLedger(), loadSubscriptions()]); }
    await refreshAll();
  }

  async function renderMembers(view) {
    view.innerHTML = pageHead('服务用户', '终端用户配额、有效期、积分与订阅管理',
      '<button class="btn btn-sm btn-ghost" id="members-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="section-grid">' +
      '<div class="grid-2">' +
      '<div class="card"><div class="card-head"><div><h2>新建服务用户</h2><p class="card-sub">用户名 + 密码注册；默认 3 台设备、每天 300 次解析</p></div>' +
      badge('POST /admin/api/app-users', 'blue', true) + '</div><form class="card-body" id="m-create-form" autocomplete="off">' +
      '<div class="form-grid c2">' +
      '<label class="field"><span class="label">用户名 *</span><input class="input" id="m-username" name="member-create-username" placeholder="3-32 位字母/数字/_.-" autocomplete="off"></label>' +
      '<label class="field"><span class="label">密码 *</span><input class="input secret-masked" id="m-password" name="member-create-password" type="text" placeholder="至少 6 位" autocomplete="new-password" data-secret-field="true" autocapitalize="off" autocorrect="off" spellcheck="false"></label>' +
      '<label class="field"><span class="label">昵称</span><input class="input" id="m-nick" placeholder="留空则使用用户名"></label>' +
      '<label class="field"><span class="label">手机号</span><input class="input" id="m-phone" placeholder="可选"></label>' +
      '<label class="field"><span class="label">设备授权数</span><input class="input" id="m-maxdev" type="number" min="0" value="3" title="0 表示不限；默认值可在「系统设置」改"></label>' +
      '<label class="field"><span class="label">有效天数</span><input class="input" id="m-days" type="number" min="0" value="0" title="0 表示永久"></label>' +
      '<label class="field"><span class="label">每周期解析次数（0 禁止解析）</span><input class="input" id="m-parse-limit" type="number" min="0" value="300"></label>' +
      '<label class="field"><span class="label">解析额度重置规则</span><select class="select" id="m-quota-reset"><option value="daily">每天重置</option><option value="weekly">每周重置</option><option value="monthly">每月重置</option></select></label>' +
      '</div>' +
      '<div class="card-tools" style="margin-top:12px"><button class="btn btn-primary" type="submit" id="m-create">' + icon('users', 'sm') + '创建用户</button>' +
      '<span class="hint">' + icon('info', 'sm') + '用户登录后自动绑定设备；超过配额会被拒绝，需先解绑旧设备。</span></div>' +
      '</form></div>' +
      '<div class="card"><div class="card-head"><div><h2>用户与设备概览</h2><p class="card-sub">来自 app_users / app_devices / app_sessions</p></div></div>' +
      '<div class="card-body"><div class="kpi-grid" id="m-kpis" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-bottom:0">' +
      [0, 0, 0, 0].map(function () { return '<div class="skeleton sk-kpi"></div>'; }).join('') +
      '</div><div class="notice" style="margin-top:12px">' + icon('shield') +
      '<div><strong>设备授权规则</strong><div class="hint" style="margin-top:5px">默认每用户 3 台；管理员可把 <code>max_devices</code> 调大或设为 0（不限）。' +
      '用户登录时带 <code>device_id</code>，网关取流时用 <code>X-Device-Id</code> 校验。</div></div></div>' +
      '</div></div></div>' +
      '<div class="card"><div class="card-body" style="padding:14px 16px"><div class="form-row" style="max-width:620px">' +
      '<input class="input" id="members-keyword" placeholder="搜索用户名 / 昵称 / 手机号 / 邮箱" value="' + esc(state.members.keyword) + '">' +
      '<button class="btn btn-primary" id="members-search">' + icon('search', 'sm') + '搜索</button>' +
      '<button class="btn btn-ghost" id="members-reset">重置</button></div>' +
      '<div class="hint" style="margin-top:9px">' + icon('info', 'sm') + '服务用户是平台接口的终端用户，与「账号管理」里的后台账号、「网关与账号池」里的腾讯账号都完全独立。' +
      '要按用户看设备，到 <a href="#/devices">设备授权</a>。</div>' +
      '</div></div>' +
      '<div id="members-host"></div></div>';

    $('#members-refresh').addEventListener('click', function () { loadMembers(true); });
    $('#members-search').addEventListener('click', function () {
      state.members.keyword = $('#members-keyword').value.trim();
      state.members.page = 1;
      loadMembers();
    });
    $('#members-keyword').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') $('#members-search').click();
    });
    $('#members-reset').addEventListener('click', function () {
      state.members.keyword = '';
      state.members.page = 1;
      $('#members-keyword').value = '';
      loadMembers();
    });
    $('#m-create-form').addEventListener('submit', function (event) { event.preventDefault(); createMember(); });
    await Promise.all([loadMembers(), applyAppDefaults()]);
  }

  /** 新建服务用户表单的默认值来自「系统设置」（设备数/解析次数/重置规则/有效期天数）。 */
  async function applyAppDefaults() {
    var d;
    try {
      d = await api('/admin/api/app-defaults');
    } catch (err) {
      return;   // 拿不到就保留表单上的兜底值，不阻断创建
    }
    var v = d.defaults || {};
    if ($('#m-maxdev') && v.max_devices != null) $('#m-maxdev').value = v.max_devices;
    if ($('#m-parse-limit') && v.parse_limit != null) $('#m-parse-limit').value = v.parse_limit;
    if ($('#m-days') && v.expire_days != null) $('#m-days').value = v.expire_days;
    if ($('#m-quota-reset') && v.quota_reset) $('#m-quota-reset').value = v.quota_reset;
  }

  async function loadMembers(withToast) {
    var host = $('#members-host');
    if (!host) return;
    host.innerHTML = skeletonTable(5);
    var qs = new URLSearchParams({ keyword: state.members.keyword, page: state.members.page, size: state.members.size });
    var d;
    try {
      d = await api('/admin/api/app-users?' + qs.toString());
    } catch (err) {
      host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
      return;
    }
    state.members.total = d.total || 0;
    state.members.items = d.items || [];
    state.members.stats = d.stats || null;
    var kpis = $('#m-kpis');
    if (kpis && d.stats) kpis.innerHTML = memberStatsHtml(d.stats);
    if (withToast) toast('服务用户已刷新', 'success');
    if (!state.members.items.length) {
      host.innerHTML = emptyCard('users', '暂无服务用户',
        state.members.keyword ? '当前关键词「' + state.members.keyword + '」无结果。' : '在上方创建第一个服务用户，或让客户端调用 /api/v1/app/register 注册。');
      return;
    }
    host.innerHTML = '<div class="card"><div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>ID</th><th>用户</th><th>状态</th><th>设备</th><th>解析配额</th><th>积分 / 套餐</th><th>账号到期</th><th class="w-act">操作</th>' +
      '</tr></thead><tbody>' + state.members.items.map(memberRow).join('') + '</tbody></table></div>' +
      pagerMarkup(state.members.total, state.members.page, state.members.size) + '</div>';
    bindPager(host, state.members.total, state.members.size, function (p, s) {
      state.members.page = p;
      state.members.size = s;
      loadMembers();
    });
    if (!host.getAttribute('data-bound')) {
      host.setAttribute('data-bound', '1');
      host.addEventListener('click', onMembersClick);
    }
  }

  function memberRow(u) {
    var st = memberState(u);
    var initial = (u.nick || u.username || '?').slice(0, 1).toUpperCase();
    var quota = u.max_devices == 0 ? '不限' : (u.max_devices || 0) + ' 台';
    var dev = '<span class="mono">' + esc(u.device_count || 0) + '</span><span class="dim"> / ' + esc(quota) + '</span>';
    if (u.max_devices > 0 && (u.device_count || 0) > u.max_devices) {
      dev += '<div class="hint">已超限：已有设备仍可用，暂不能新增</div>';
    }
    var bucketLabels = {daily:'日', weekly:'周', monthly:'月'};
    var buckets = (u.quota && u.quota.buckets) || [];
    var parseDetail = buckets.filter(function (b) { return b.limit || b.used; }).map(function (b) {
      return bucketLabels[b.period] + ' ' + fmtNum(b.remaining) + '/' + fmtNum(b.limit);
    }).join(' · ') || '暂无解析额度';
    var baseSource = u.base_source === 'plan' ? '当前套餐基础' : '注册免费基础';
    var deviceParts = (u.base_source === 'plan' ? '套餐基础 ' : '免费基础 ') + (u.base_max_devices == 0 ? '不限' : (u.base_max_devices || 0) + ' 台') +
      ' + 兑换增量 ' + (u.bonus_devices || 0) + ' 台';
    var detail = '<div class="kv-grid">' +
      kv('username', u.username || '—') + kv('nick', u.nick || '—') +
      kv('phone', u.phone || '—') + kv('email', u.email || '—') +
      kv('注册方式', u.registration ? ({normal:'普通注册',yaohuo:'妖火授权',legacy:'历史账号'})[u.registration.source] || u.registration.source : '管理员创建') +
      kv('注册 IP', u.registration && u.registration.ip || '—') + kv('注册设备标识', u.registration && u.registration.device_id || '—') +
      kv('有效设备数', quota + '（' + deviceParts + '）') + kv('已授权设备', u.device_count_all == null ? '—' : u.device_count_all) +
      kv('解析剩余 / 总量', u.quota.remaining + ' / ' + u.quota.limit) + kv('解析分桶（日→周→月）', parseDetail) +
      kv('基础配额来源', baseSource) + kv('基础重置（北京时间）', fmtBeijingTime(u.quota.next_reset_at)) +
      kv('request_count', u.request_count || 0) + kv('created_at', fmtTime(u.created_at)) +
      kv('updated_at', fmtTime(u.updated_at)) + kv('remark', u.remark || '—') +
      '</div>' +
      '<div class="card-tools" style="margin-top:12px">' +
      '<a class="btn btn-sm btn-ghost" href="#/devices" data-devices-for="' + esc(u.id) + '">' + icon('wifi', 'sm') + '查看该用户的设备</a>' +
      '</div>';
    return '<tr class="row-click">' +
      '<td class="num dim">#' + esc(u.id) + '</td>' +
      '<td><div class="cell-user"><span class="avatar avatar-fallback">' + esc(initial) + '</span>' +
      '<div class="cell-user-text"><strong>' + esc(u.nick || u.username) + '</strong><em>' + esc(u.username) + '</em></div></div></td>' +
      '<td>' + badge(st.text, st.cls, true) + '</td>' +
      '<td>' + dev + '</td>' +
      '<td class="nowrap">' + fmtNum(u.quota.remaining) + ' / ' + fmtNum(u.quota.limit) + '<div class="hint">' + esc(parseDetail) + ' · 已用 ' + fmtNum(u.quota.used) + '</div></td>' +
      '<td class="nowrap">' + fmtNum(u.points) + ' 积分<div class="hint">' + esc(u.subscription ? u.subscription.plan.name : '未订阅套餐') + '</div></td>' +
      '<td class="num nowrap">' + (u.expire_at ? fmtTime(u.expire_at) : '<span class="dim">永久</span>') + '</td>' +
      '<td class="w-act nowrap">' +
      '<button class="btn btn-xs" data-act="quota" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '" title="编辑设备数、解析次数、重置周期和有效天数">编辑</button> ' +
      '<button class="btn btn-xs" data-act="points" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '">积分</button> ' +
      '<button class="btn btn-xs" data-act="plan" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '">套餐</button> ' +
      '<button class="btn btn-xs ' + (u.state === 'disabled' ? 'btn-green' : 'btn-amber') + '" data-act="status" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '" data-status="' + (u.state === 'disabled' ? 0 : 1) + '">' + (u.state === 'disabled' ? '启用' : '停用') + '</button> ' +
      '<button class="btn btn-xs btn-ghost" data-act="password" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '">密码</button> ' +
      '<button class="btn btn-xs btn-ghost" data-act="revoke" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '">' + icon('logout', 'sm') + '下线</button> ' +
      '<button class="btn btn-xs btn-danger" data-act="delete" data-id="' + esc(u.id) + '" data-name="' + esc(u.username) + '">' + icon('trash', 'sm') + '</button>' +
      '</td></tr>' +
      '<tr class="expand-row" hidden><td colspan="8"><div class="expand-inner">' + detail + '</div></td></tr>';
  }

  async function onMembersClick(ev) {
    var btn = ev.target.closest ? ev.target.closest('button[data-act]') : null;
    if (!btn) {
      var tr = ev.target.closest ? ev.target.closest('tr.row-click') : null;
      if (tr) {
        var exp = tr.nextElementSibling;
        if (exp && exp.classList.contains('expand-row')) {
          exp.hidden = !exp.hidden;
          tr.classList.toggle('open', !exp.hidden);
        }
      }
      return;
    }
    ev.stopPropagation();
    var id = btn.getAttribute('data-id');
    var name = btn.getAttribute('data-name');
    var act = btn.getAttribute('data-act');
    btn.disabled = true;
    try {
      if (act === 'quota') {
        var user = state.members.items.find(function (item) { return String(item.id) === id; });
        var baseDevices = user.base_max_devices == null ? user.max_devices : user.base_max_devices;
        var baseParse = user.base_parse_limit == null ? user.parse_limit : user.base_parse_limit;
        await formDialog({
          title: '编辑服务用户 · ' + name,
          message: '此处编辑基础设备数和基础解析次数（注册免费或当前套餐，兑换码增量独立叠加、不会在此扣除）。有效天数留空保留当前到期时间；填写后从保存时起算，0 表示永久。当前到期：' + (user.expire_at ? fmtTime(user.expire_at) : '永久'),
          html: '<div class="form-grid c2">' +
            inputField('max_devices', '基础设备授权数（0 不限）', baseDevices, 'type="number" min="0" max="10000" required') +
            inputField('parse_limit', '基础每周期解析次数（0 禁用）', baseParse, 'type="number" min="0" max="1000000" required') + resetField(user.quota_reset) +
            inputField('expire_days', '重新设置有效天数（空 保持 / 0 永久）', '', 'type="number" min="0" max="36500"') + '</div>' +
            inputField('remark', '备注', user.remark || '', 'maxlength="500"'),
          save: async function (data) {
            if (data.expire_days === '') delete data.expire_days;
            await api('/admin/api/app-users/' + id, { method: 'PATCH', body: data });
            toast('用户配额与有效期已更新', 'success');
            await loadMembers();
          }
        });
      } else if (act === 'points') {
        var adjustId = operationId();
        await formDialog({ title: '调整积分 · ' + name, message: '正数增加、负数扣减；余额不可低于 0。每次调整均记录原因与操作人。',
          html: inputField('amount', '调整数量', '', 'type="number" min="-1000000000" max="1000000000" required') + inputField('remark', '调整原因', '', 'maxlength="500" required'),
          save: async function (data) {
            data.request_id = adjustId;
            await api('/admin/api/app-users/' + id + '/points', { method: 'POST', body: data });
            await loadMembers(); toast('积分已调整', 'success');
          }
        });
      } else if (act === 'plan') {
        var plans = (await api('/admin/api/subscription-plans')).items.filter(function (p) { return p.status === 1; });
        if (!plans.length) { toast('请先在「积分与套餐」创建并上架套餐', 'warn'); return; }
        var grantId = operationId();
        await formDialog({ title: '开通 / 续期套餐 · ' + name,
          message: '管理员开通不扣积分。套餐设备数和解析次数分别替换注册免费基础额度，套餐基础解析用量重置；兑换码增量继续叠加并保留各周期用量。有效期从原到期日与当前时间的较晚者叠加。永久账号将转为套餐有效期。',
          html: planSelect(plans), save: async function (data) {
            data.request_id = grantId;
            await api('/admin/api/app-users/' + id + '/subscriptions', { method: 'POST', body: data });
            await loadMembers(); toast('套餐已开通 / 续期', 'success');
          }
        });
      } else if (act === 'status') {
        var toDisable = Number(btn.getAttribute('data-status')) === 1;
        var ok = await confirmDialog({
          title: toDisable ? '停用服务用户' : '启用服务用户',
          message: toDisable ? '停用后「' + name + '」将无法登录，已在线会话也会失效。确认？' : '确认恢复「' + name + '」的登录权限？',
          confirmText: toDisable ? '停用' : '启用', danger: toDisable
        });
        if (!ok) { btn.disabled = false; return; }
        await api('/admin/api/app-users/' + id, { method: 'PATCH', body: { status: toDisable ? 0 : 1 } });
        if (toDisable) await api('/admin/api/app-users/' + id + '/revoke', { method: 'POST' });
        toast((toDisable ? '已停用：' : '已启用：') + name, 'success');
        await loadMembers();
      } else if (act === 'password') {
        var pwd = await promptDialog({
          title: '重置密码', message: '为「' + name + '」设置新密码（至少 6 位）。重置后该用户全部会话下线。',
          type: 'password', confirmText: '重置'
        });
        if (pwd === null) { btn.disabled = false; return; }
        if (String(pwd).length < 6) { toast('密码至少 6 位', 'warn'); btn.disabled = false; return; }
        await api('/admin/api/app-users/' + id + '/password', { method: 'POST', body: { password: pwd } });
        toast('「' + name + '」的密码已重置', 'success');
      } else if (act === 'revoke') {
        var ok2 = await confirmDialog({
          title: '强制下线',
          message: '将吊销「' + name + '」的全部用户会话，客户端需重新登录。确认？',
          confirmText: '强制下线', danger: true
        });
        if (!ok2) { btn.disabled = false; return; }
        var r = await api('/admin/api/app-users/' + id + '/revoke', { method: 'POST' });
        toast(r.msg || '已强制下线', 'success');
        await loadMembers();
      } else if (act === 'delete') {
        var ok3 = await confirmDialog({
          title: '删除服务用户',
          message: '删除「' + name + '」会同时删除其全部设备授权与会话，不可恢复。确认？',
          confirmText: '删除', danger: true
        });
        if (!ok3) { btn.disabled = false; return; }
        await api('/admin/api/app-users/' + id, { method: 'DELETE' });
        toast('已删除：' + name, 'success');
        await loadMembers();
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    } finally {
      btn.disabled = false;
    }
  }

  async function createMember() {
    var username = $('#m-username').value.trim();
    var password = $('#m-password').value;
    if (!username || !password) { toast('用户名与密码不能为空', 'warn'); return; }
    var days = Number($('#m-days').value || 0);
    var body = {
      username: username,
      password: password,
      nick: $('#m-nick').value.trim(),
      phone: $('#m-phone').value.trim(),
      max_devices: Number($('#m-maxdev').value || 0),
      parse_limit: Number($('#m-parse-limit').value || 0),
      quota_reset: $('#m-quota-reset').value,
      expire_days: days
    };
    var btn = $('#m-create');
    btn.disabled = true;
    try {
      await api('/admin/api/app-users', { method: 'POST', body: body });
      toast('服务用户「' + username + '」已创建', 'success');
      $('#m-username').value = '';
      $('#m-password').value = '';
      $('#m-nick').value = '';
      $('#m-phone').value = '';
      state.members.page = 1;
      await loadMembers();
    } catch (err) {
      toast(err.message || '创建失败', 'error');
    }
    btn.disabled = false;
  }

  /* ===================================================================== *
   * 页面 4：设备授权
   *
   * 用户（app_users）↔ 设备（app_devices）的关联就在这里：
   *   * 客户端登录/注册带 device_id → 自动落到该用户名下（受 max_devices 约束）；
   *   * 管理员可「撤销」（status=0，网关拒绝 40303）/「恢复」（重新占用配额）/
   *     「删除」（彻底释放配额）；也可以手动为指定用户加一台设备（可忽略配额）；
   *   * 设备上还能改「默认清晰度 / 上限」，网关按它决定 defn。
   * ===================================================================== */
  async function renderDevices(view, seq) {
    view.innerHTML = pageHead('设备授权', '按用户查看已授权设备，撤销 / 恢复授权，或手动为指定用户加设备',
      '<button class="btn btn-sm btn-ghost" id="devices-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="section-grid">' +
      '<div class="grid-2">' +
      '<div class="card"><div class="card-head"><div><h2>手动授权设备</h2><p class="card-sub">管理员直接为用户添加设备（可忽略配额）</p></div>' +
      badge('POST /admin/api/app-users/{id}/devices', 'blue', true) + '</div><div class="card-body">' +
      '<div class="form-grid c2">' +
      '<label class="field"><span class="label">服务用户 *</span><select class="select" id="d-user"><option value="">先选用户…</option></select></label>' +
      '<label class="field"><span class="label">设备标识 *</span><input class="input mono" id="d-device" placeholder="guid / 安装 id / 设备序列号"></label>' +
      '<label class="field"><span class="label">设备名称</span><input class="input" id="d-name" placeholder="客厅电视"></label>' +
      '<label class="field"><span class="label">型号 / 平台</span><input class="input" id="d-model" placeholder="TV Box / android"></label>' +
      '<label class="field"><span class="label">默认清晰度</span><select class="select" id="d-defn">' + defnOptionsHtml('', true) + '</select></label>' +
      '</div><label class="hint" style="display:flex;align-items:center;gap:7px;margin-top:9px"><input type="checkbox" id="d-force" checked> 忽略设备配额（force）</label>' +
      '<div class="card-tools" style="margin-top:12px"><button class="btn btn-primary" id="d-add">' + icon('wifi', 'sm') + '授权设备</button></div>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><div><h2>授权概览</h2><p class="card-sub">app_devices 全量统计</p></div></div>' +
      '<div class="card-body"><div class="kpi-grid" id="d-kpis" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-bottom:0">' +
      [0, 0, 0, 0].map(function () { return '<div class="skeleton sk-kpi"></div>'; }).join('') + '</div></div></div></div>' +
      '<div class="card"><div class="card-body" style="padding:14px 16px"><div class="form-row" style="max-width:900px;flex-wrap:wrap">' +
      '<input class="input" id="devices-keyword" placeholder="搜索设备 ID / 名称 / 型号 / 用户名" value="' + esc(state.appDevices.keyword) + '" style="min-width:240px">' +
      '<select class="select" id="devices-user" style="max-width:220px"><option value="">全部用户</option></select>' +
      '<select class="select" id="devices-status" style="max-width:150px">' +
      '<option value="">全部状态</option><option value="authorized"' + (state.appDevices.status === 'authorized' ? ' selected' : '') + '>已授权</option>' +
      '<option value="revoked"' + (state.appDevices.status === 'revoked' ? ' selected' : '') + '>已撤销</option></select>' +
      '<button class="btn btn-primary" id="devices-search">' + icon('search', 'sm') + '搜索</button>' +
      '<button class="btn btn-ghost" id="devices-reset">重置</button></div>' +
      '<div class="hint" style="margin-top:9px">' + icon('info', 'sm') +
      '<span>撤销授权后该设备再请求网关会被拒绝（40303）；恢复授权会重新占用配额；删除则彻底释放配额。' +
      '设备「默认清晰度」只在客户端未指定 defn 时生效，用户手动切换仍以请求里的 defn 为准（受「上限」约束）。</span></div>' +
      '</div></div>' +
      '<div id="devices-host"></div></div>';

    $('#devices-refresh').addEventListener('click', function () { loadAppDevices(seq, true); });
    $('#devices-search').addEventListener('click', function () {
      state.appDevices.keyword = $('#devices-keyword').value.trim();
      state.appDevices.status = $('#devices-status').value;
      state.appDevices.userId = $('#devices-user').value;
      state.appDevices.page = 1;
      loadAppDevices(seq);
    });
    $('#devices-keyword').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') $('#devices-search').click();
    });
    $('#devices-user').addEventListener('change', function () { $('#devices-search').click(); });
    $('#devices-reset').addEventListener('click', function () {
      state.appDevices.keyword = '';
      state.appDevices.status = '';
      state.appDevices.userId = '';
      state.appDevices.page = 1;
      $('#devices-keyword').value = '';
      $('#devices-status').value = '';
      $('#devices-user').value = '';
      loadAppDevices(seq);
    });
    $('#d-add').addEventListener('click', function () { addAppDevice(seq); });
    await Promise.all([loadAppDevices(seq), fillMemberOptions()]);
  }

  /** 用户下拉：手动授权与筛选共用（数据来自服务用户列表）。 */
  async function fillMemberOptions() {
    var opts = [];
    try {
      var d = await api('/admin/api/app-users?page=1&size=100');
      opts = (d.items || []).map(function (u) {
        return { id: u.id, label: '#' + u.id + ' ' + (u.nick || u.username) + '（' + u.username + '）' };
      });
    } catch (err) {
      opts = (state.members.items || []).map(function (u) {
        return { id: u.id, label: '#' + u.id + ' ' + (u.nick || u.username) };
      });
    }
    var sel = $('#d-user');
    if (sel) {
      var cur = sel.value;
      sel.innerHTML = '<option value="">先选用户…</option>' + opts.map(function (o) {
        return '<option value="' + o.id + '">' + esc(o.label) + '</option>';
      }).join('');
      if (cur) sel.value = cur;
    }
    var filter = $('#devices-user');
    if (filter) {
      filter.innerHTML = '<option value="">全部用户</option>' + opts.map(function (o) {
        return '<option value="' + o.id + '">' + esc(o.label) + '</option>';
      }).join('');
      if (state.appDevices.userId) filter.value = state.appDevices.userId;
    }
    // 从「服务用户」页点了「查看该用户的设备」：自动把筛选切到该用户
    if (state.appDevices.pendingUser) {
      var uid = String(state.appDevices.pendingUser);
      state.appDevices.pendingUser = '';
      state.appDevices.userId = uid;
      if (filter) filter.value = uid;
      $('#devices-search').click();
    }
  }

  async function loadAppDevices(seq, withToast) {
    var host = $('#devices-host');
    if (!host) return;
    host.innerHTML = skeletonTable(6);
    var qs = new URLSearchParams({
      keyword: state.appDevices.keyword,
      status: state.appDevices.status,
      page: state.appDevices.page,
      size: state.appDevices.size
    });
    var d;
    try {
      d = await api('/admin/api/app-devices?' + qs.toString());
    } catch (err) {
      if (seq != null && !isLive(seq)) return;
      host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
      return;
    }
    if (seq != null && !isLive(seq)) return;
    var items = d.items || [];
    // 用户筛选在本地做（列表接口按关键词/状态分页，用户维度由前端收窄）
    if (state.appDevices.userId) {
      items = items.filter(function (x) { return String(x.user_id) === String(state.appDevices.userId); });
    }
    state.appDevices.total = d.total || 0;
    state.appDevices.items = items;
    state.appDevices.stats = d.stats || null;
    var kpis = $('#d-kpis');
    if (kpis && d.stats) kpis.innerHTML = memberStatsHtml(d.stats);
    if (withToast) toast('设备列表已刷新', 'success');
    if (!items.length) {
      host.innerHTML = emptyCard('wifi', '暂无授权设备',
        state.appDevices.keyword || state.appDevices.userId ? '当前条件没有匹配设备。' : '用户登录后会自动授权设备，也可以在上方手动授权。');
      return;
    }
    host.innerHTML = '<div class="card"><div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>ID</th><th>用户</th><th>设备</th><th>型号 / 平台</th><th>默认清晰度</th><th>上限</th><th>状态</th><th>首次授权</th><th>最近在线</th><th class="w-act">操作</th>' +
      '</tr></thead><tbody>' + items.map(appDeviceRow).join('') + '</tbody></table></div>' +
      pagerMarkup(state.appDevices.total, state.appDevices.page, state.appDevices.size) + '</div>';
    bindPager(host, state.appDevices.total, state.appDevices.size, function (p, s) {
      state.appDevices.page = p;
      state.appDevices.size = s;
      loadAppDevices(seq);
    });
    if (!host.getAttribute('data-bound')) {
      host.setAttribute('data-bound', '1');
      host.addEventListener('click', function (ev) { onAppDevicesClick(ev, seq); });
    }
    if (!host.getAttribute('data-defn-bound')) {
      host.setAttribute('data-defn-bound', '1');
      host.addEventListener('change', function (ev) { onAppDevicesChange(ev, seq); });
    }
  }

  function deviceDefnSelect(d) {
    var cur = d.default_defn || '';
    return '<select class="select input-sm" data-act="defn" data-id="' + esc(d.id) + '" data-prev="' + esc(cur) + '"' +
      ' style="min-width:132px;max-width:156px" title="客户端未指定 defn 时使用">' +
      defnOptionsHtml(cur, true) + '</select>';
  }

  function deviceMaxSelect(d) {
    var cur = d.max_defn || '';
    var html = '<option value=""' + (!cur ? ' selected' : '') + '>不限制</option>' +
      DEFN_OPTIONS.map(function (o) {
        return '<option value="' + o.v + '"' + (o.v === cur ? ' selected' : '') + '>' + esc(o.label) + '</option>';
      }).join('');
    return '<select class="select input-sm" data-act="maxdefn" data-id="' + esc(d.id) + '" data-prev="' + esc(cur) + '"' +
      ' style="min-width:120px;max-width:150px" title="该设备允许的最高清晰度">' + html + '</select>';
  }

  function appDeviceRow(d) {
    var authorized = d.status === 1;
    return '<tr>' +
      '<td class="num dim">#' + esc(d.id) + '</td>' +
      '<td><div class="cell-user-text"><strong>' + esc(d.user_nick || d.username || ('用户 #' + d.user_id)) + '</strong>' +
      '<em>' + esc(d.username || '') + ' · uid ' + esc(d.user_id) + '</em></div></td>' +
      '<td><div class="cell-user-text"><strong>' + esc(d.name || '未命名设备') + '</strong>' +
      '<em>' + esc(d.device_id || '—') + '</em></div></td>' +
      '<td class="dim">' + esc([d.model, d.platform].filter(Boolean).join(' / ') || '—') + '</td>' +
      '<td>' + deviceDefnSelect(d) + '</td>' +
      '<td>' + deviceMaxSelect(d) + '</td>' +
      '<td>' + (authorized ? badge('已授权', 'green', true) : badge('已撤销', 'red', true)) +
      (d.online ? ' ' + badge('在线', 'cyan', true) : '') + '</td>' +
      '<td class="num dim nowrap">' + fmtTime(d.first_seen) + '</td>' +
      '<td class="num dim nowrap">' + fmtTime(d.last_seen) + '</td>' +
      '<td class="w-act nowrap">' +
      '<button class="btn btn-xs ' + (authorized ? 'btn-danger' : 'btn-green') + '" data-act="toggle" data-id="' + esc(d.id) + '" data-status="' + (authorized ? 1 : 0) + '" data-name="' + esc(d.name || d.device_id) + '">' + (authorized ? '撤销' : '恢复') + '</button> ' +
      '<button class="btn btn-xs btn-ghost" data-act="delete" data-id="' + esc(d.id) + '" data-name="' + esc(d.name || d.device_id) + '">' + icon('trash', 'sm') + '</button>' +
      '</td></tr>';
  }

  async function onAppDevicesChange(ev, seq) {
    var sel = ev.target && ev.target.closest ? ev.target.closest('select[data-act="defn"], select[data-act="maxdefn"]') : null;
    if (!sel) return;
    var id = sel.getAttribute('data-id');
    var act = sel.getAttribute('data-act');
    var prev = sel.getAttribute('data-prev') || '';
    var next = sel.value || '';
    sel.disabled = true;
    try {
      var body = {};
      body[act === 'maxdefn' ? 'max_defn' : 'default_defn'] = next;
      var d = await api('/admin/api/app-devices/' + id, { method: 'PATCH', body: body });
      var saved = ((d || {}).device || {})[act === 'maxdefn' ? 'max_defn' : 'default_defn'] || '';
      sel.value = saved;
      sel.setAttribute('data-prev', saved);
      toast(saved ? (act === 'maxdefn' ? '清晰度上限已改为 ' : '默认清晰度已改为 ') + defnLabel(saved)
        : (act === 'maxdefn' ? '已取消清晰度上限' : '已改为跟随客户端'), 'success');
    } catch (err) {
      sel.value = prev;
      toast(err.message || '更新失败', 'error');
    }
    sel.disabled = false;
  }

  async function onAppDevicesClick(ev, seq) {
    var btn = ev.target.closest ? ev.target.closest('button[data-act]') : null;
    if (!btn) return;
    ev.stopPropagation();
    var id = btn.getAttribute('data-id');
    var name = btn.getAttribute('data-name');
    var act = btn.getAttribute('data-act');
    btn.disabled = true;
    try {
      if (act === 'toggle') {
        var authorized = Number(btn.getAttribute('data-status')) === 1;
        var ok = await confirmDialog({
          title: authorized ? '撤销设备授权' : '恢复设备授权',
          message: authorized ? '撤销「' + name + '」后，该设备再请求网关会被拒绝（40303）。确认？' : '恢复「' + name + '」的设备授权？会重新占用配额。',
          confirmText: authorized ? '撤销' : '恢复', danger: authorized
        });
        if (!ok) { btn.disabled = false; return; }
        await api('/admin/api/app-devices/' + id, { method: 'PATCH', body: { status: authorized ? 0 : 1 } });
        toast((authorized ? '已撤销：' : '已恢复：') + name, 'success');
        await loadAppDevices(seq);
      } else if (act === 'delete') {
        var ok2 = await confirmDialog({
          title: '删除设备',
          message: '删除「' + name + '」会释放该用户的设备配额，且不可恢复。确认？',
          confirmText: '删除', danger: true
        });
        if (!ok2) { btn.disabled = false; return; }
        await api('/admin/api/app-devices/' + id, { method: 'DELETE' });
        toast('已删除设备：' + name, 'success');
        await loadAppDevices(seq);
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    }
    btn.disabled = false;
  }

  async function addAppDevice(seq) {
    var uid = Number($('#d-user').value || 0);
    var deviceId = $('#d-device').value.trim();
    if (!uid || !deviceId) { toast('服务用户与设备标识不能为空', 'warn'); return; }
    var btn = $('#d-add');
    btn.disabled = true;
    try {
      var res = await api('/admin/api/app-users/' + uid + '/devices', {
        method: 'POST',
        body: {
          device_id: deviceId,
          device_name: $('#d-name').value.trim(),
          device_model: $('#d-model').value.trim(),
          default_defn: $('#d-defn').value,
          force: $('#d-force').checked
        }
      });
      var stateTxt = { created: '已新增', reactivated: '已重新授权', ok: '原本就已授权' }[res && res.state] || '已授权';
      toast('设备「' + deviceId + '」' + stateTxt + '（用户 #' + uid + '）', 'success');
      $('#d-device').value = '';
      $('#d-name').value = '';
      $('#d-model').value = '';
      $('#d-defn').value = '';
      await loadAppDevices(seq);
    } catch (err) {
      toast(err.message || '授权失败', 'error');
    }
    btn.disabled = false;
  }

  /* ===================================================================== *
   * 页面 5：扫码登录
   * ===================================================================== */
  function renderQrLogin(view, seq) {
    var params = {};
    var query = (location.hash || '').split('?')[1] || '';
    query.split('&').forEach(function (part) {
      if (!part) return;
      var pair = part.split('=');
      try { params[decodeURIComponent(pair[0])] = decodeURIComponent((pair[1] || '').replace(/\+/g, ' ')); }
      catch (e) { params[pair[0]] = pair[1] || ''; }
    });
    var reloginId = Number(params.relogin || params.account_id || 0) || 0;
    var initialMode = params.mode === 'phone' ? 'phone' : 'qr';
    view.innerHTML = pageHead('账号登录', '扫码或手机验证码登录 → 腾讯账号写入「网关与账号池」',
      '<a class="btn btn-sm btn-ghost" href="#/gateway">' + icon('gateway', 'sm') + '去网关与账号池</a>') +
      '<div class="grid-2-8-4">' +
      '<div class="stack">' +
      '<div class="card"><div class="card-body">' +
      '<div class="seg" id="login-method" role="tablist" aria-label="账号登录方式">' +
      '<button type="button" data-method="qr" class="active">扫码登录</button>' +
      '<button type="button" data-method="phone">验证码登录</button></div>' +
      '<div id="login-target-banner" style="margin-top:12px"></div>' +
      '<div id="qr-panel" style="margin-top:12px"><div class="form-grid c2">' +
      '<label class="field"><span class="label">登录方式（选择账号平台）</span><select class="select" id="qr-kind"><option value="qq">QQ</option><option value="wx">微信</option></select></label>' +
      '<label class="field"><span class="label">设备码（可选）</span><input class="input mono" id="qr-device-code" maxlength="32" autocomplete="off" spellcheck="false" placeholder="留空由系统生成"></label>' +
      '</div><div class="hint" id="qr-device-hint" style="margin-top:8px">' + icon('info', 'sm') + '<span>不指定设备码时由系统生成；指定后本次登录与入池都使用该设备身份。</span></div>' +
      '<div class="card-tools" style="margin-top:12px">' +
      '<button class="btn btn-primary" id="qr-create">' + icon('qr', 'sm') + '生成二维码</button>' +
      '</div></div>' +
      '<div id="phone-panel" style="margin-top:12px" hidden><div class="form-grid c3">' +
      '<label class="field"><span class="label">手机号</span><input class="input" id="ph-phone" type="tel" inputmode="numeric" maxlength="11" autocomplete="tel" placeholder="11 位手机号"></label>' +
      '<label class="field"><span class="label">区号</span><input class="input mono" id="ph-area" inputmode="numeric" maxlength="6" value="86" autocomplete="off"></label>' +
      '<label class="field"><span class="label">设备码（可选）</span><input class="input mono" id="ph-device-code" maxlength="32" autocomplete="off" spellcheck="false" placeholder="留空由系统生成"></label>' +
      '</div><div class="hint" id="ph-device-hint" style="margin-top:8px">' + icon('info', 'sm') + '<span>不指定设备码时由系统生成；发送验证码、换票和入池共用同一组设备信息。</span></div>' +
      '<div class="form-row" style="margin-top:12px;max-width:520px">' +
      '<input class="input" id="ph-code" inputmode="numeric" maxlength="8" autocomplete="one-time-code" placeholder="短信验证码">' +
      '<button class="btn btn-ghost" id="ph-send" type="button">获取验证码</button>' +
      '<button class="btn btn-primary" id="ph-login" type="button">登录并保存</button></div>' +
      '<div id="ph-result" style="margin-top:12px" role="status"></div>' +
      '</div></div></div>' +
      '<div class="card" id="qr-card"><div class="card-body">' +
      emptyState('qr', '还没有二维码', '选择 QQ 或微信后生成腾讯真实登录二维码；手机确认后，腾讯视频账号票据会写入账号池。') +
      '</div></div>' +
      '<div class="card"><div class="card-head"><div><h2>登录链路</h2><p class="card-sub">/admin/api/qr/* · /admin/api/accounts/login/phone/* + anywhere_door</p></div></div>' +
      '<div class="card-body"><div class="flow">' +
      '<div class="flow-item"><span class="flow-dot green">1</span><div><strong>确定设备身份</strong><p>扫码或验证码登录均可指定 32 位设备码；不指定由系统生成。重新登录过期/失效账号时固定沿用原设备信息。</p></div></div>' +
      '<div class="flow-item"><span class="flow-dot amber">2</span><div><strong>手机授权 / 短信验证码</strong><p>QQ、微信使用真实扫码授权；手机号账号由腾讯下发短信验证码。</p></div></div>' +
      '<div class="flow-item"><span class="flow-dot green">3</span><div><strong>换票入池</strong><p>code / 验证码 → <code class="mono">anywhere_door.Account/Login</code> → vusession + vurefresh，连同 guid/qimei 写进账号池。</p></div></div>' +
      '<div class="flow-item"><span class="flow-dot purple">4</span><div><strong>自动保活 + 网关代取</strong><p>后台定时检查续期（真实票 2 小时过期）；客户端带 API Key 调网关，由账号池里的账号代为请求上游。</p></div></div>' +
      '</div></div></div>' +
      '</div>' +
      '<div class="stack"><div class="card" id="qr-pool"><div class="card-head"><div><h2>账号池</h2><p class="card-sub">扫码、验证码登录与导入的账号都会出现在这里</p></div></div>' +
      '<div class="card-body"><div id="qr-pool-body" class="skeleton sk-line w4"></div></div></div></div></div>';

    stopQrPoll();
    stopPhoneCountdown();
    QR.seq = seq;
    QR.session = null;
    QR.reloginId = reloginId;
    QR.target = null;
    QR.mode = initialMode;
    QR.challenge = null;
    QR.provider = 'qq';
    $('#qr-create').addEventListener('click', function () { createQr(seq); });
    $('#ph-send').addEventListener('click', function () { sendPhoneCode(seq); });
    $('#ph-login').addEventListener('click', function () { loginWithPhoneCode(seq); });
    $('#login-method').addEventListener('click', function (ev) {
      var b = ev.target.closest ? ev.target.closest('button[data-method]') : null;
      if (!b) return;
      var want = b.getAttribute('data-method');
      if (QR.target) {
        var allowed = Number(QR.target.login_type) === 3 ? 'phone' : 'qr';
        if (want !== allowed) {
          toast(allowed === 'phone' ? '手机号账号请使用验证码登录' : '该账号请使用扫码登录', 'warn');
          return;
        }
      }
      applyLoginMode(want);
    });
    $('#qr-device-code').addEventListener('input', updateLoginDeviceHints);
    $('#ph-device-code').addEventListener('input', function () {
      var inp = $('#ph-device-code');
      if (inp) inp.setAttribute('data-auto', '0');
      invalidatePhoneChallenge(false);
      updateLoginDeviceHints();
    });
    $('#ph-phone').addEventListener('input', function () { invalidatePhoneChallenge(true); });
    applyLoginMode(initialMode);
    loadQrPool();
    if (reloginId) loadQrTarget(seq);
  }

  var QR = { seq: 0, session: null, timer: null, provider: 'qq', mode: 'qr', reloginId: 0,
    target: null, challenge: null, phoneTimer: null };
  // 官方登录页发短信前强制做腾讯图形验证码（防水墙策略 iRet=103 / TWW_VERIFY）。
  // VftShield 内部就是加载 t.captcha.qcloud.com/Captcha.js 并 new Captcha(appid, cb).show()，
  // 成功回调返回 {ret:0, ticket, randstr}；后端原样放进 captcha_ticket / captcha_code Cookie。
  var PHONE_CAPTCHA_APPID = '2056554487';
  var PHONE_CAPTCHA_SDK = 'https://t.captcha.qcloud.com/Captcha.js';
  var phoneCaptchaLoading = null;

  function loadPhoneCaptchaSdk() {
    if (window.Captcha) return Promise.resolve(window.Captcha);
    if (phoneCaptchaLoading) return phoneCaptchaLoading;
    phoneCaptchaLoading = new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = PHONE_CAPTCHA_SDK;
      s.async = true;
      s.onload = function () {
        if (window.Captcha) resolve(window.Captcha);
        else { phoneCaptchaLoading = null; reject(new Error('图形验证码组件初始化失败，请刷新后重试')); }
      };
      s.onerror = function () {
        phoneCaptchaLoading = null;
        if (s.parentNode) s.parentNode.removeChild(s);
        reject(new Error('图形验证码加载失败，请检查网络后重试'));
      };
      document.head.appendChild(s);
    });
    return phoneCaptchaLoading;
  }

  // 打开官方滑块拼图；只有腾讯回调 ret=0 且同时给出 ticket/randstr 才继续发短信。
  function acquirePhoneCaptcha() {
    return loadPhoneCaptchaSdk().then(function (Captcha) {
      return new Promise(function (resolve, reject) {
        var settled = false;
        function fail(msg) {
          if (settled) return;
          settled = true;
          QR.phoneCaptcha = null;
          reject(new Error(msg));
        }
        try {
          var obj = new Captcha(PHONE_CAPTCHA_APPID, function (res) {
            if (settled) return;
            if (res && Number(res.ret) === 0 && res.ticket && res.randstr) {
              settled = true;
              QR.phoneCaptcha = null;
              resolve({ ticket: String(res.ticket), code: String(res.randstr) });
            } else if (res && Number(res.ret) === 2) {
              fail('已取消图形验证码，未发送短信');
            } else if (res && (Number(res.ret) === 12 || Number(res.ret) === 21)) {
              fail('图形验证码操作过于频繁，请稍后再试');
            } else {
              fail('图形验证未通过，请重试');
            }
          });
          QR.phoneCaptcha = obj;
          obj.show();
        } catch (e) {
          fail('图形验证码打开失败：' + (e && e.message ? e.message : e));
        }
      });
    });
  }

  function applyLoginMode(mode) {
    QR.mode = mode === 'phone' ? 'phone' : 'qr';
    $$('#login-method button[data-method]').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-method') === QR.mode);
    });
    var qrPanel = $('#qr-panel');
    var phonePanel = $('#phone-panel');
    if (qrPanel) qrPanel.hidden = QR.mode !== 'qr';
    if (phonePanel) phonePanel.hidden = QR.mode !== 'phone';
    var create = $('#qr-create');
    if (create) create.innerHTML = icon('qr', 'sm') + (QR.target ? '为 ' + esc(QR.target.nick || ('#' + QR.target.id)) + ' 重新生成二维码' : '生成二维码');
    updateLoginDeviceHints();
  }

  function updateLoginDeviceHints() {
    var qrInp = $('#qr-device-code');
    var qrHint = $('#qr-device-hint');
    if (qrInp && qrHint) {
      if (QR.target) qrHint.innerHTML = icon('info', 'sm') + '<span>重新登录固定使用原账号设备信息（guid / devid / qimei 等），不可更换设备码。</span>';
      else if (qrInp.value.trim()) qrHint.innerHTML = icon('info', 'sm') + '<span>将使用指定设备码 <code class="mono">' + esc(qrInp.value.trim().toLowerCase()) + '</code>；若身份已存在会复用其整组设备信息。</span>';
      else qrHint.innerHTML = icon('info', 'sm') + '<span>未指定设备码：系统将生成新的 32 位十六进制设备码。</span>';
    }
    var phInp = $('#ph-device-code');
    var phHint = $('#ph-device-hint');
    if (phInp && phHint) {
      if (QR.target) phHint.innerHTML = icon('info', 'sm') + '<span>重新登录固定使用原账号设备信息（guid / devid / qimei 等）；发送验证码、换票与落库保持同一设备。</span>';
      else if (QR.challenge) phHint.innerHTML = icon('info', 'sm') + '<span>本次验证码登录已固定设备码 <code class="mono">' + esc((phInp.value || '').toLowerCase()) + '</code>；修改手机号会重新生成。</span>';
      else if (phInp.value.trim()) phHint.innerHTML = icon('info', 'sm') + '<span>将使用指定设备码 <code class="mono">' + esc(phInp.value.trim().toLowerCase()) + '</code>；发送验证码与登录共用该设备。</span>';
      else phHint.innerHTML = icon('info', 'sm') + '<span>未指定设备码：发送验证码时由系统生成，登录沿用同一设备。</span>';
    }
  }

  async function loadQrTarget(seq) {
    var banner = $('#login-target-banner');
    try {
      var d = await api('/admin/api/accounts');
      if (!isLive(seq) || !QR.reloginId) return;
      var acc = (d.items || []).filter(function (a) { return Number(a.id) === Number(QR.reloginId); })[0];
      if (!acc) {
        QR.reloginId = 0;
        if (banner) banner.innerHTML = '<div class="notice err">' + icon('alert') + '<div><strong>待重新登录的账号已不存在</strong></div></div>';
        return;
      }
      QR.target = acc;
      var isPhone = Number(acc.login_type) === 3;
      if (isPhone) {
        $('#ph-phone').value = acc.phone || '';
        $('#ph-phone').readOnly = true;
        $('#ph-device-code').value = acc.guid || '';
        $('#ph-device-code').readOnly = true;
        applyLoginMode('phone');
      } else {
        $('#qr-kind').value = Number(acc.login_type) === 2 ? 'wx' : 'qq';
        $('#qr-kind').disabled = true;
        $('#qr-device-code').value = acc.guid || '';
        $('#qr-device-code').readOnly = true;
        applyLoginMode('qr');
      }
      var stateBadge = gwStateBadge(acc.state, acc.state_label, acc.state_tone);
      if (banner) banner.innerHTML = '<div class="notice">' + icon('refresh') + '<div><strong>正在重新登录：' + esc(acc.nick || ('账号 #' + acc.id)) + '</strong> ' + stateBadge +
        '<p class="card-sub" style="margin:4px 0 0">原账号 #' + esc(acc.id) + ' · ' + esc(isPhone ? ('手机号 ' + (acc.phone || '—')) : gwLoginType(acc.login_type)) +
        ' · 设备码 <code class="mono">' + esc(acc.guid || '—') + '</code>。' + (isPhone ? '验证码登录' : '扫码确认') + '后将恢复同一账号，并沿用原设备信息换票。</p></div></div>';
      updateLoginDeviceHints();
    } catch (err) {
      if (banner) banner.innerHTML = errorNotice(err);
    }
  }

  function invalidatePhoneChallenge(clearAuto) {
    if (!QR.challenge) return;
    QR.challenge = null;
    var inp = $('#ph-device-code');
    if (clearAuto && inp && inp.getAttribute('data-auto') === '1') {
      inp.value = '';
      inp.readOnly = false;
      inp.setAttribute('data-auto', '0');
    }
    var code = $('#ph-code');
    if (code) code.value = '';
    updateLoginDeviceHints();
  }

  function stopPhoneCountdown() {
    if (QR.phoneTimer) { clearInterval(QR.phoneTimer); QR.phoneTimer = null; }
  }

  function startPhoneCountdown(seconds) {
    stopPhoneCountdown();
    var left = Math.max(1, Number(seconds) || 60);
    var btn = $('#ph-send');
    function paint() {
      if (!btn) return;
      if (left > 0) {
        btn.disabled = true;
        btn.textContent = '重新获取（' + left + 's）';
      } else {
        btn.disabled = false;
        btn.textContent = '重新获取验证码';
      }
    }
    paint();
    QR.phoneTimer = setInterval(function () {
      left -= 1;
      if (left <= 0) { stopPhoneCountdown(); left = 0; }
      paint();
    }, 1000);
    state.cleaner.push(stopPhoneCountdown);
  }

  function phoneResultNotice(ok, title, detail, tone) {
    var box = $('#ph-result');
    if (!box) return;
    var cls = tone === 'warn' ? ' warn' : (ok ? '' : ' err');
    box.innerHTML = '<div class="notice' + cls + '">' + icon(tone === 'warn' ? 'alert' : (ok ? 'check' : 'alert')) +
      '<div><strong>' + esc(title) + '</strong>' + (detail ? '<p class="card-sub" style="margin:4px 0 0">' + detail + '</p>' : '') + '</div></div>';
  }

  async function sendPhoneCode(seq) {
    var phone = ($('#ph-phone') ? $('#ph-phone').value : '').replace(/\D/g, '');
    var area = ($('#ph-area') ? $('#ph-area').value : '86').replace(/\D/g, '') || '86';
    var devInp = $('#ph-device-code');
    var code = devInp ? devInp.value.trim() : '';
    if (!/^1\d{10}$/.test(phone) || area !== '86') {
      phoneResultNotice(false, '请输入正确的手机号', '当前支持中国大陆 +86 的 11 位手机号。');
      toast('请输入正确的 11 位手机号', 'warn');
      return;
    }
    var body = { phone: phone, area_code: area };
    if (code) body.device_code = code;
    if (QR.reloginId) body.account_id = QR.reloginId;
    var btn = $('#ph-send');
    if (btn) btn.disabled = true;
    phoneResultNotice(true, '请完成图形验证码…', '按提示拖动滑块完成拼图，验证通过后腾讯才会下发短信验证码。');
    try {
      var captcha = await acquirePhoneCaptcha();
      if (!isLive(seq)) return;
      // 官方 y3.d()：captcha_ticket = SDK ticket，captcha_code = SDK randstr。
      body.captcha_ticket = captcha.ticket;
      body.captcha_code = captcha.code;
      phoneResultNotice(true, '正在请求腾讯发送验证码…', '图形验证已通过，验证码由腾讯短信服务发送，请稍候。');
      var d = await api('/admin/api/accounts/login/phone/send-code', { method: 'POST', body: body });
      if (!isLive(seq)) return;
      QR.challenge = d.challenge_id;
      if (devInp) {
        var wasAuto = !code;
        devInp.value = d.device_code || '';
        devInp.readOnly = true;
        devInp.setAttribute('data-auto', wasAuto ? '1' : '0');
      }
      var result = $('#ph-result');
      if (result) {
        var unconfirmed = d.delivery_status === 'unconfirmed';
        result.innerHTML = '<div class="notice' + (unconfirmed ? ' warn' : '') + '">' + icon(unconfirmed ? 'alert' : 'check') + '<div><strong>' + esc(d.msg || '验证码已发送') + '</strong>' +
          '<p class="card-sub" style="margin:4px 0 0">手机号 <span class="mono">' + esc((d.phone || phone).replace(/^(\d{3})\d{4}(\d+)$/, '$1****$2')) + '</span> · ' +
          (d.device_source === 'original' ? '沿用原设备码' : (d.device_source === 'specified' ? '使用指定设备码' : '系统已生成设备码')) +
          ' <code class="mono">' + esc(d.device_code || '') + '</code> · ' + Math.round((d.expires_in || 300) / 60) + ' 分钟内有效</p>' +
          (unconfirmed && d.delivery_notice ? '<p class="card-sub" style="margin:6px 0 0">' + esc(d.delivery_notice) + '</p>' : '') + '</div></div>';
      }
      updateLoginDeviceHints();
      startPhoneCountdown(60);
      toast(d.delivery_status === 'unconfirmed' ? '验证码请求已受理，请直接查收短信' : '验证码已发送，请查收短信',
        d.delivery_status === 'unconfirmed' ? 'warn' : 'success');
      var codeInp = $('#ph-code');
      if (codeInp) codeInp.focus();
    } catch (err) {
      if (isLive(seq)) {
        var why = (err && err.message) ? err.message : '请稍后重试';
        // 图形验证码自身的失败不是“短信发送失败”，避免误导管理员去排查短信通道。
        var canceled = /图形验证|取消图形/.test(why);
        phoneResultNotice(false, canceled ? '图形验证未完成' : '验证码发送失败', esc(why));
        toast(why, 'error');
      }
    }
    if (btn && !QR.phoneTimer) btn.disabled = false;
  }

  async function loginWithPhoneCode(seq) {
    var phone = ($('#ph-phone') ? $('#ph-phone').value : '').replace(/\D/g, '');
    var area = ($('#ph-area') ? $('#ph-area').value : '86').replace(/\D/g, '') || '86';
    var vcode = ($('#ph-code') ? $('#ph-code').value : '').replace(/\s+/g, '');
    if (!QR.challenge) { toast('请先获取短信验证码', 'warn'); return; }
    if (!vcode) { toast('请输入短信验证码', 'warn'); return; }
    var body = { phone: phone, area_code: area, verify_code: vcode, challenge_id: QR.challenge };
    if (QR.reloginId) body.account_id = QR.reloginId;
    var devInp = $('#ph-device-code');
    if (devInp && devInp.value.trim()) body.device_code = devInp.value.trim();
    var btn = $('#ph-login');
    if (btn) btn.disabled = true;
    phoneResultNotice(true, '正在验证并换取腾讯视频账号票据…', '验证码正确后会自动写入账号池。');
    try {
      var d = await api('/admin/api/accounts/login/phone', { method: 'POST', body: body });
      if (!isLive(seq)) return;
      QR.challenge = null;
      stopPhoneCountdown();
      var sendBtn = $('#ph-send');
      if (sendBtn) { sendBtn.disabled = false; sendBtn.textContent = '重新获取验证码'; }
      if ($('#ph-code')) $('#ph-code').value = '';
      var a = d.account || {};
      phoneResultNotice(true, (d.relogin ? '重新登录成功：' : '登录成功：') + (a.nick || '—'),
        esc(a.vip_label || '普通') + ' · ' + esc(a.state_label || '可用') + ' · 设备码 <code class="mono">' + esc(d.device_code || '') + '</code>');
      toast(d.msg || '登录成功，账号已保存到账号池', 'success');
      updateLoginDeviceHints();
      await loadQrPool();
    } catch (err) {
      if (isLive(seq)) {
        phoneResultNotice(false, '验证码登录失败', esc(err.message || '请检查验证码后重试'));
        toast(err.message || '验证码登录失败', 'error');
      }
    }
    if (btn) btn.disabled = false;
  }

  async function createQr(seq) {
    stopQrPoll();
    var kind = QR.target ? (Number(QR.target.login_type) === 2 ? 'wx' : 'qq') : $('#qr-kind').value;
    QR.provider = kind;
    QR.session = null;
    var deviceInp = $('#qr-device-code');
    var deviceCode = deviceInp ? deviceInp.value.trim() : '';
    var body = {};
    if (deviceCode) body.device_code = deviceCode;
    if (QR.reloginId) body.account_id = QR.reloginId;
    var btn = $('#qr-create');
    btn.disabled = true;
    var qrCard = $('#qr-card');
    if (qrCard) qrCard.innerHTML = '<div class="card-body"><div class="skeleton sk-line w4"></div></div>';
    try {
      var endpoint = kind === 'qq' ? '/admin/api/qr/qq/start' : '/admin/api/qr/create';
      var d = await api(endpoint, { method: 'POST', body: kind === 'qq' ? body : Object.assign({ kind: kind }, body) });
      QR.session = d.session;
      renderQrCard(d);
      startQrPoll(seq);
      toast(QR.reloginId ? '二维码已生成，请用原账号扫码' : '二维码已生成，请用手机扫码', 'success');
    } catch (err) {
      if (qrCard) qrCard.innerHTML = '<div class="card-body">' + emptyState('qr', '真实二维码生成失败', esc(err.message || '请检查登录配置后重试。')) + '</div>';
      toast(err.message || '生成失败', 'error');
    }
    btn.disabled = false;
  }

  function renderQrCard(d) {
    var s = d.session || {};
    var card = $('#qr-card');
    if (!card) return;
    var reloginTip = s.relogin_account_id
      ? '正在为「' + ((s.target_account && s.target_account.nick) || ('账号 #' + s.relogin_account_id)) + '」重新登录：必须用原账号扫码，并沿用原设备信息换票。'
      : '';
    var modeTip = s.kind === 'wx'
      ? '微信开放平台真实授权：扫码后在微信中确认，授权码将换取腾讯视频账号票据。'
      : '腾讯 QQ 真实扫码：请使用手机 QQ 扫码并确认，腾讯视频账号票据会自动入池。';
    var img = s.qr_image
      ? '<img class="qr-img" src="' + esc(s.qr_image) + '" alt="二维码">'
      : '<div class="empty"><p>二维码图片暂不可用，请重新生成。</p></div>';
    card.innerHTML = '<div class="card-head"><div><h2>' + (s.kind === 'wx' ? '微信' : 'QQ') + (s.relogin_account_id ? ' 重新扫码登录' : ' 扫码登录') + '</h2>' +
      '<p class="card-sub">' + esc(reloginTip || modeTip) + '</p></div>' +
      badge(s.state_label || s.state || '—', s.state === 'confirmed' ? 'green' : (s.state === 'scanned' || s.state === 'failed' ? 'amber' : 'blue'), true) + '</div>' +
      '<div class="card-body"><div class="grid-2"><div>' +
      '<div class="qr-frame' + (s.state === 'scanned' ? ' is-scanned' : '') + '">' + img + '</div>' +
      '<div class="qr-meta" style="margin-top:10px">' + badge(s.kind === 'wx' ? '微信' : 'QQ', 'blue', true) +
      ' ' + badge(s.mode || '腾讯真实扫码', 'gray', true) + ' ' +
      '<span class="dim">剩余 ' + esc(humanDur(s.expire_in)) + '</span></div>' +
      (s.device_code ? '<div class="hint" style="margin-top:8px">' + icon('info', 'sm') + '<span>设备码：<code class="mono">' + esc(s.device_code) + '</code> · ' +
        (s.device_source === 'original' ? '沿用原设备信息' : (s.device_source === 'specified' ? '指定设备' : '系统生成')) + '</span></div>' : '') +
      '<div class="qr-tip">' + icon('info') + '<span>' + esc(modeTip) + (s.payload ? ' 链接：<code class="mono">' + esc(s.payload) + '</code>' : '') + '</span></div>' +
      '</div><div>' +
      '<div class="qr-stats">' +
      '<div><span>状态</span><b>' + esc(s.state || '—') + '</b></div>' +
      '<div><span>会话</span><b class="mono">' + esc((s.id || '').slice(0, 10)) + '</b></div>' +
      '<div><span>账号平台</span><b>' + (s.kind === 'wx' ? '微信' : 'QQ') + '</b></div>' +
      '<div><span>剩余</span><b>' + esc(humanDur(s.expire_in)) + '</b></div>' +
      '</div>' +
      (s.account
        ? '<div class="qr-done">' + icon('check') + '<strong>' + (s.relogin_account_id ? '重新登录成功：' : '登录成功：') + esc(s.account.nick || '—') + '</strong>' +
        '<p>' + esc(s.account.vip_label || '') + ' · 状态 ' + esc(s.account.state_label || s.account.state || '') + '</p>' +
        '<div class="card-tools" style="margin-top:10px"><button class="btn btn-sm btn-ghost" id="qr-goto-gateway">去网关看账号池</button></div></div>'
        : (s.state === 'failed'
          ? '<div class="hint"><span>' + esc(s.error || '腾讯视频未签发账号票据，请重新扫码。') + '</span></div>'
          : '<div class="hint">' + icon('info', 'sm') + '<span>手机扫码确认后，账号票据会写入账号池，并由定时保活续期。</span></div>')) +
      '</div></div></div>';
    var go = $('#qr-goto-gateway');
    if (go) go.addEventListener('click', function () { location.hash = '#/gateway'; });
    loadQrPool();
  }

  function startQrPoll(seq) {
    stopQrPoll();
    QR.timer = setInterval(function () {
      if (seq !== state.renderSeq || !QR.session) { stopQrPoll(); return; }
      var statusUrl = QR.provider === 'qq'
        ? '/admin/api/qr/qq/' + QR.session.id
        : '/admin/api/qr/' + QR.session.id;
      api(statusUrl).then(function (d) {
        if (seq !== state.renderSeq) { stopQrPoll(); return; }
        QR.session = d.session;
        renderQrCard(d);
        if (['confirmed', 'canceled', 'expired', 'failed'].indexOf(d.session.state) >= 0) {
          stopQrPoll();
          if (d.session.state === 'confirmed') toast('登录成功，账号已保存到账号池', 'success');
        }
      }).catch(function () { stopQrPoll(); });
    }, 2000);
    state.cleaner.push(stopQrPoll);
  }

  function stopQrPoll() {
    if (QR.timer) { clearInterval(QR.timer); QR.timer = null; }
  }

  async function loadQrPool() {
    var body = $('#qr-pool-body');
    if (!body) return;
    var d;
    try {
      d = await api('/admin/api/accounts');
    } catch (err) {
      body.className = '';
      body.innerHTML = errorNotice(err);
      return;
    }
    body.className = '';
    var items = (d.items || []).slice(0, 8);
    var st = d.stats || {};
    body.innerHTML = '<div class="qr-stats">' +
      '<div><span>总数</span><b>' + fmtNum(st.total || 0) + '</b></div>' +
      '<div><span>可用</span><b>' + fmtNum(st.ready || 0) + '</b></div>' +
      '<div><span>待续期</span><b>' + fmtNum(st.due || 0) + '</b></div>' +
      '<div><span>需重新登录</span><b>' + fmtNum(st.refresh_expired == null ? st.expired : st.refresh_expired) + '</b></div>' +
      '</div>' +
      (items.length
        ? '<div class="flow">' + items.map(function (a) {
          return '<div class="flow-item"><span class="flow-dot ' + (a.state === 'ready' ? 'green' : (a.state === 'disabled' ? 'amber' : 'purple')) + '">' +
            esc((a.nick || 'T').slice(0, 1)) + '</span><div><strong>' + esc(a.nick || '—') +
            ' ' + gwStateBadge(a.state, a.state_label, a.state_tone) + '</strong><p>' + esc(a.vip_label || '普通') + ' · ' +
            esc(a.state_detail || '') + '</p>' +
            '<button class="btn btn-sm ' + (a.state === 'refresh_expired' ? 'btn-primary' : 'btn-ghost') + '" style="margin-top:6px" data-qr-relogin="' + a.id + '" data-relogin-mode="' + (Number(a.login_type) === 3 ? 'phone' : 'qr') + '">' +
            (Number(a.login_type) === 3 ? (a.state === 'refresh_expired' ? '验证码重新登录' : '验证码登录') : (a.state === 'refresh_expired' ? '重新扫码登录' : '重新扫码')) + '</button>' +
            '</div></div>';
        }).join('') + '</div>' +
        '<button class="btn btn-ghost btn-block" id="qr-pool-more" style="margin-top:12px">查看完整账号池</button>'
        : '<div class="hint">' + icon('info', 'sm') + '<span>账号池还是空的：扫码确认后会自动出现。</span></div>');
    var more = $('#qr-pool-more');
    if (more) more.addEventListener('click', function () { location.hash = '#/gateway'; });
    $$('[data-qr-relogin]', body).forEach(function (btn) {
      btn.addEventListener('click', function () {
        var mode = btn.getAttribute('data-relogin-mode') === 'phone' ? '&mode=phone' : '';
        location.hash = '#/qrlogin?relogin=' + encodeURIComponent(btn.getAttribute('data-qr-relogin')) + mode;
      });
    });
  }

  /* ===================================================================== *
   * 页面 6：网关与账号池
   *
   * 账号池（accounts）是**腾讯账号**：扫码登录得到，网关按策略挑一个号，
   * 携带它的令牌与 ckey 代终端请求上游。这里不是"后台系统账号"（「账号管理」）,
   * 也不是"服务用户"（「服务用户」/「设备授权」）。
   * ===================================================================== */
  var GW = { strategy: 'vip_first', lang: 'curl', importResult: null, importText: '', trap: null };

  async function renderGateway(view, seq) {
    view.innerHTML = pageHead('网关与账号池', '账号池里的腾讯账号代终端向上游取流',
      '<button class="btn btn-sm btn-ghost" id="gw-head-qr">' + icon('qr', 'sm') + '扫码添加账号</button>' +
      '<button class="btn btn-sm btn-ghost" id="gw-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div id="gw-body">' + skeletonTable(6) + '</div>';
    var hq = $('#gw-head-qr');
    if (hq) hq.addEventListener('click', function () { location.hash = '#/qrlogin'; });
    var rf = $('#gw-refresh');
    if (rf) rf.addEventListener('click', function () { gwLoad(seq, true); });
    await gwLoad(seq);
  }

  async function gwLoad(seq, withToast) {
    var body = $('#gw-body');
    if (!body) return;
    var results;
    try {
      results = await Promise.all([
        api('/admin/api/accounts'),
        api('/admin/api/apikeys').catch(function () { return { items: [] }; }),
        api('/admin/api/gateway/logs?limit=20').catch(function () { return { items: [], stats: null }; }),
        api('/admin/api/keepalive').catch(function () { return { keepalive: null }; }),
        api('/admin/api/gateway/accounts-options').catch(function () { return { strategies: [] }; })
      ]);
    } catch (err) {
      if (!isLive(seq)) return;
      body.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err, true) + '</div></div>';
      var rb = $('#retry-btn');
      if (rb) rb.addEventListener('click', function () { gwLoad(seq); });
      return;
    }
    if (!isLive(seq)) return;
    var pool = results[0] || {};
    var keys = (results[1] || {}).items || [];
    var logs = results[2] || {};
    var ka = (results[3] || {}).keepalive;
    var opts = results[4] || {};
    GW.strategies = opts.strategies || [];
    GW.defns = opts.defns || DEFN_OPTIONS;
    if (withToast) toast('账号池已刷新', 'success');

    var st = pool.stats || {};
    var items = pool.items || [];
    var logItems = logs.items || [];
    var okRate = logs.stats && logs.stats.total
      ? Math.round((logs.stats.success / logs.stats.total) * 1000) / 10
      : 100;

    body.innerHTML =
      '<div class="kpi-grid">' +
      kpiCard('账号池', fmtNum(st.total || 0), '可用 <b>' + fmtNum(st.ready || 0) + '</b> · 待续期 <b>' + fmtNum(st.due || 0) + '</b>', 'gateway', '#4f8cff') +
      kpiCard('需重新登录', fmtNum(st.refresh_expired == null ? st.expired : st.refresh_expired), '已停用 <b>' + fmtNum(st.disabled || 0) + '</b>', 'alert', '#ef4444') +
      kpiCard('网关调用', fmtNum((logs.stats || {}).total || 0), '成功率 <b>' + okRate + '%</b>', 'activity', '#22c55e') +
      kpiCard('自动保活', ka ? (ka.enabled ? '已开启' : '已关闭') : '—', ka ? ('每 ' + Math.round(ka.interval / 60) + ' 分钟 · 提前 ' + Math.round(ka.lead / 60) + ' 分钟') : '—', 'heart', '#a855f7') +
      '</div>' +
      '<div class="section-grid">' +
      '<div class="card"><div class="card-head"><div><h2>账号池</h2>' +
      '<p class="card-sub">网关按策略挑选账号；测活使用真实视频 l337760t1ka 验证取流</p>' +
      '<div class="gw-rate-legend"><span>最近 24 小时 · 每条 1 小时</span>' +
      '<span><i class="gw-hour ok"></i>&gt;90%</span><span><i class="gw-hour warn"></i>50%～90%</span>' +
      '<span><i class="gw-hour bad"></i>&lt;50%</span><span><i class="gw-hour muted"></i>无有效样本</span></div>' +
      '<p class="card-sub">成功率 = 成功 ÷（成功 + 帐号原因失败）；IP、网络、片源及原因不明的失败不计入。</p>' +
      '<p class="card-sub">解析选号：账号等级优先，同级选近 24 小时成功率高的；无有效样本按 100% 参与选号（界面仍显示「无有效样本」），低于 30% 不参与解析，但不会自动停用。</p></div>' +
      '<div class="card-tools">' +
      '<button class="btn btn-sm btn-ghost" id="gw-purge-demo" title="清理历史版本自动灌入的演示账号">' + icon('trash', 'sm') + '清理演示账号</button>' +
      '<button class="btn btn-sm btn-ghost" id="gw-refresh-all">' + icon('refresh', 'sm') + '全部续令牌</button>' +
      '<button class="btn btn-sm btn-ghost" id="gw-export-all">' + icon('download', 'sm') + '导出</button>' +
      '<button class="btn btn-sm btn-ghost" id="gw-import-toggle">' + icon('upload', 'sm') + '导入</button>' +
      '</div></div><div class="card-body tight" id="gw-pool">' + gwAccountsTable(items) + '</div></div>' +
      '<div class="card" id="gw-import-card" hidden><div class="card-head"><div><h2>账号池迁移</h2>' +
      '<p class="card-sub">换机时整包带走凭证与设备身份（guid/qimei 不能变）</p></div></div><div class="card-body">' +
      '<div class="form-grid c2">' +
      '<label class="field"><span class="label">选择迁移包文件</span><input class="input" type="file" id="gw-import-file" accept=".json,application/json"></label>' +
      '<label class="field"><span class="label">&nbsp;</span>' +
      '<button class="btn btn-primary btn-block" id="gw-import-run">' + icon('upload', 'sm') + '开始导入</button></label>' +
      '</div>' +
      '<label class="field"><span class="label">或直接粘贴迁移包 JSON</span>' +
      '<textarea class="textarea mono" id="gw-import-text" rows="4" placeholder=\'{"kind":"tvk-account-pool","accounts":[...]}\'>' +
      esc(GW.importText || '') + '</textarea></label>' +
      '<div class="form-grid c2">' +
      '<label class="field"><span class="label">同账号冲突处理</span><select class="select" id="gw-import-mode">' +
      '<option value="merge">跳过已存在（推荐）</option><option value="overwrite">覆盖同账号凭证</option>' +
      '<option value="duplicate">保留两份</option></select></label>' +
      '<label class="field"><span class="label">&nbsp;</span></label>' +
      '</div>' +
      '<div id="gw-import-result">' + gwImportResultHtml() + '</div></div></div>' +
      '<div class="grid-2">' +
      '<div class="card"><div class="card-head"><div><h2>API Key</h2><p class="card-sub">客户端凭 Key 调用网关</p></div></div>' +
      '<div class="card-body"><div class="form-row" style="max-width:460px">' +
      '<input class="input" id="gw-key-name" placeholder="Key 名称，例如 客厅电视">' +
      '<input class="input" id="gw-key-quota" type="number" min="0" placeholder="配额 0=不限" style="max-width:150px">' +
      '<button class="btn btn-primary" id="gw-key-create">' + icon('key', 'sm') + '新建</button></div>' +
      '<div id="gw-keys" style="margin-top:12px">' + gwKeysTable(keys) + '</div></div></div>' +
      '<div class="card"><div class="card-head"><div><h2>客户端接入</h2><p class="card-sub">示例代码与账号池健康度</p></div>' +
      '<div class="card-tools"><div class="seg" id="gw-lang">' +
      '<button data-lang="curl" class="active">cURL</button><button data-lang="py">Python</button></div></div></div>' +
      '<div class="card-body">' +
      '<div class="key-picker"><select class="select" id="gw-key"><option value="">选择一个 API Key…</option>' +
      keys.filter(function (k) { return k.key; }).map(function (k) {
        return '<option value="' + esc(k.key) + '">' + esc(k.name) + ' · ' + esc(k.masked) + (k.status ? '' : '（停用）') + '</option>';
      }).join('') + '</select>' +
      '<button class="btn btn-sm btn-ghost" id="gw-key-copy">' + icon('copy', 'sm') + '复制</button></div>' +
      '<div class="code-block small" id="gw-snippet" style="margin-top:10px">' + esc(gwSnippet('')) + '</div>' +
      '<div class="hint" style="margin-top:8px">' + icon('info', 'sm') +
      '<span>所有请求都会记录到下方「网关调用日志」；设备授权来自「设备授权」页，与本页账号池相互独立。</span></div>' +
      '</div></div></div>' +
      '<div class="card"><div class="card-head"><div><h2>网关调用日志</h2><p class="card-sub">最近 20 条 · 账号、耗时与错误一目了然</p></div>' +
      '<div class="card-tools"><a class="btn btn-sm btn-ghost" href="#/tokens">保活控制台</a></div></div>' +
      '<div class="card-body tight">' + gwLogsTable(logItems) + '</div></div>' +
      '</div>';

    gwWire(seq, items);
  }

  function gwWire(seq, items) {
    var pool = $('#gw-pool');
    if (pool && !pool.getAttribute('data-bound')) {
      pool.setAttribute('data-bound', '1');
      pool.addEventListener('click', function (ev) { gwPoolAction(ev, seq, items); });
    }
    var keys = $('#gw-keys');
    if (keys && !keys.getAttribute('data-bound')) {
      keys.setAttribute('data-bound', '1');
      keys.addEventListener('click', function (ev) { gwKeyAction(ev, seq); });
    }
    var create = $('#gw-key-create');
    if (create) create.addEventListener('click', function () { gwCreateKey(seq); });
    var seg = $('#gw-lang');
    if (seg) seg.addEventListener('click', function (ev) {
      var b = ev.target.closest('button[data-lang]');
      if (!b) return;
      GW.lang = b.getAttribute('data-lang');
      $$('#gw-lang button').forEach(function (x) { x.classList.toggle('active', x === b); });
      var sel = $('#gw-key');
      var box = $('#gw-snippet');
      if (box) box.textContent = gwSnippet(sel ? sel.value : '');
    });
    var sel2 = $('#gw-key');
    if (sel2) sel2.addEventListener('change', function () {
      var box = $('#gw-snippet');
      if (box) box.textContent = gwSnippet(sel2.value);
    });
    var cp = $('#gw-key-copy');
    if (cp) cp.addEventListener('click', function () {
      var v = $('#gw-key') ? $('#gw-key').value : '';
      if (!v) { toast('请先选择一个 API Key', 'warn'); return; }
      copyText(v).then(function (ok) { toast(ok ? 'Key 已复制' : '复制失败', ok ? 'success' : 'error'); });
    });
    var ra = $('#gw-refresh-all');
    if (ra) ra.addEventListener('click', function () { gwRefreshAll(seq); });
    var ex = $('#gw-export-all');
    if (ex) ex.addEventListener('click', function () { gwExport(null, false); });
    var it = $('#gw-import-toggle');
    if (it) it.addEventListener('click', function () {
      var card = $('#gw-import-card');
      if (card) card.hidden = !card.hidden;
    });
    var run = $('#gw-import-run');
    if (run) run.addEventListener('click', function () { gwImportRun(seq); });
    var file = $('#gw-import-file');
    if (file) file.addEventListener('change', function () { gwImportFile(); });
    var pd = $('#gw-purge-demo');
    if (pd) pd.addEventListener('click', function () { gwPurgeDemo(seq); });
    var toQr = $('#gw-to-qr');
    if (toQr) toQr.addEventListener('click', function () { location.hash = '#/qrlogin'; });
    var box = $('#gw-snippet');
    if (box) box.textContent = gwSnippet($('#gw-key') ? $('#gw-key').value : '');
  }

  /* ---------- 账号池状态：与网关真实行为一致 ---------- */
  var GW_STATE_TONE = { ok: 'green', warn: 'amber', bad: 'red', muted: 'gray' };
  function gwStateBadge(state, label, tone) {
    var map = {
      ready: ['可用', 'ok'],
      disabled: ['已停用', 'muted'],
      refresh_expired: ['需重新登录', 'bad'],
      access_expired: ['可用', 'ok'],
      invalid: ['需重新登录', 'bad']
    };
    var v = map[state] || [state || '未知', 'muted'];
    return badge(label || v[0], GW_STATE_TONE[tone || v[1]] || 'gray', true);
  }

  function gwTokenCell(a) {
    // 到期 ≠ 不可用：网关取流前会先 ensure_token 续期，定时保活也会提前续。
    if (a.state === 'ready' && a.expire_in > 0) {
      return '<span class="dot-live"></span><span class="mono">' + humanDur(a.expire_in) + '</span>';
    }
    if (a.state === 'ready') {
      return '<span class="mono dim" title="访问票已到期，网关取流前会自动续期">已到期 · 取流时续期</span>';
    }
    if (a.state === 'refresh_expired') return '<span class="mono dim">需重新登录</span>';
    return '<span class="mono dim">—</span>';
  }

  function gwLoginType(t) { return t === 2 ? '微信' : (t === 3 ? '手机号' : 'QQ'); }

  // 列表和 datetime-local 统一使用北京时间，不受浏览器所在时区影响。
  function gwVipDate(ts) {
    return ts > 1 ? new Date((ts + 8 * 3600) * 1000).toISOString().slice(0, 19) : '';
  }

  function gwVipCell(a) {
    var ts = a.vip_expire_at;
    var expired = ts > 1 && ts * 1000 <= Date.now();
    var level = a.vip_label || '普通';
    var text = ts === 1 ? '长期有效' : (ts ? gwVipDate(ts).replace('T', ' ') : '到期未知 · 补录');
    var probe = a.last_profile_at ? '权益更新于 ' + fmtTime(a.last_profile_at) : '点击「刷新权益」查询会员等级和到期时间';
    return '<td class="nowrap" title="' + esc(probe) + '">' + badge(level, level === '普通' ? 'gray' : 'amber', true) +
      (expired ? ' ' + badge('已到期', 'red', true) : '') +
      '<button type="button" class="link-btn gw-vip-expiry' + (expired ? ' expired' : '') + '" data-act="vip-expiry" data-id="' + a.id +
      '" title="编辑权益到期时间（北京时间）">' + esc(text) + '</button></td>';
  }

  async function gwEditVipExpiry(a) {
    return formDialog({
      title: '权益到期时间 · ' + (a.nick || '#' + a.id),
      message: '可先点击「刷新权益」自动查询到期时间。手动填写时以腾讯视频会员页面为准，留空可清除记录。',
      html: inputField('vip_expire_at', '到期时间（北京时间）', gwVipDate(a.vip_expire_at),
        'type="datetime-local" step="1" min="2000-01-01T00:00" max="9999-12-31T23:59:59"') +
        '<label class="gw-vip-permanent"><input type="checkbox" name="permanent"' + (a.vip_expire_at === 1 ? ' checked' : '') + '> 长期有效</label>',
      mount: function (form) {
        var permanent = form.elements.permanent;
        function sync() { form.elements.vip_expire_at.disabled = permanent.checked; }
        permanent.addEventListener('change', sync);
        sync();
      },
      save: async function (data) {
        var ts = data.permanent ? 1 : (data.vip_expire_at ? Date.parse(data.vip_expire_at + '+08:00') / 1000 : null);
        if (ts !== null && !Number.isInteger(ts)) throw new Error('请填写有效的到期时间');
        await api('/admin/api/accounts/' + a.id, { method: 'PATCH', body: { vip_expire_at: ts } });
      }
    });
  }

  function gwHourlySuccess(playback) {
    var p = playback || {};
    var hours = p.hours || [];
    if (!hours.length) return '<span class="dim">暂无统计</span>';
    var html = '<div class="gw-hourly" role="group" aria-label="最近 24 小时帐号取流成功率，从左到右由旧到新">';
    hours.forEach(function (h, i) {
      var rate = h.total ? h.success_count * 100 / h.total : null;
      var tone = rate == null ? 'muted' : (rate > 90 ? 'ok' : (rate >= 50 ? 'warn' : 'bad'));
      var start = new Date(h.hour_start * 1000);
      var end = new Date((h.hour_start + 3600) * 1000);
      var label = start.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' }) + ' ' +
        start.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) + '～' +
        end.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) +
        (i === hours.length - 1 ? '（当前小时，统计中）' : '') + '：' +
        (rate == null ? '无有效样本' : '成功率 ' + h.success_rate + '%') +
        '；成功 ' + h.success_count + '，帐号失败 ' + h.fail_count + '，已排除 ' + h.excluded_count;
      html += '<span class="gw-hour ' + tone + '" tabindex="0" role="img" aria-label="' + esc(label) +
        '" title="' + esc(label) + '"></span>';
    });
    return html + '</div><div class="gw-hourly-caption"><span>23 小时前</span><span>当前小时</span></div>';
  }

  function gwSnippet(key) {
    var origin = location.origin;
    var k = key || '<YOUR_API_KEY>';
    if (GW.lang === 'py') {
      return 'import requests\n' +
        'r = requests.post("' + origin + '/api/v1/gateway/vinfo",\n' +
        '    headers={"X-API-Key": "' + k + '"},\n' +
        '    json={"vid": "i0032qxbi2v", "defn": "shd"})\n' +
        'print(r.json()["data"]["playurl"])';
    }
    return 'curl -X POST ' + origin + '/api/v1/gateway/vinfo \\\n' +
      '  -H "X-API-Key: ' + k + '" \\\n' +
      '  -H "Content-Type: application/json" \\\n' +
      '  -d \'{"vid":"i0032qxbi2v","defn":"shd","strategy":"vip_first"}\'';
  }

  function gwAccountsTable(items) {
    if (!items.length) {
      return emptyState('gateway', '账号池是空的', '先到「扫码登录」页用手机扫码确认，账号会自动保存到这里。',
        '<button class="btn btn-primary" id="gw-to-qr">' + icon('qr', 'sm') + '去扫码登录</button>');
    }
    var html = '<div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>账号</th><th>类型</th><th>会员 / 到期（北京时间）</th><th>状态</th><th>每小时成功率</th><th>令牌</th><th>最近使用</th><th class="w-act">操作</th>' +
      '</tr></thead><tbody>';
    items.forEach(function (a) {
      var tok = gwTokenCell(a);
      var stateBadge = gwStateBadge(a.state, a.state_label, a.state_tone) +
        (a.state_detail ? '<div class="dim" style="font-size:10.5px;margin-top:2px">' + esc(a.state_detail) + '</div>' : '');
      html += '<tr>' +
        '<td><div class="cell-user"><img class="avatar" src="' + esc(assetUrl(a.avatar) || '/static/assets/avatar/5.png') +
        '" alt="" data-fallback="' + esc((a.nick || 'T').slice(0, 1)) + '">' +
        '<div class="cell-user-text"><strong>' + esc(a.nick || '—') + '</strong><em>' +
        esc(a.phone || a.uin || a.openid || a.vuserid || '') + '</em></div></div></td>' +
        '<td>' + badge(gwLoginType(a.login_type), 'blue', true) + '</td>' +
        gwVipCell(a) +
        '<td>' + stateBadge + '</td>' +
        '<td class="nowrap">' + gwHourlySuccess(a.playback) + '</td>' +
        '<td class="nowrap">' + tok + '</td>' +
        '<td class="nowrap dim">' + (a.last_used_at ? fmtTime(a.last_used_at) : '—') + '</td>' +
        '<td class="w-act nowrap">' +
        (Number(a.login_type) === 3
          ? '<button class="btn btn-sm ' + (a.state === 'refresh_expired' ? 'btn-primary' : 'btn-ghost') + '" data-act="relogin-phone" data-id="' + a.id + '" title="使用原手机号和原设备信息重新进行验证码登录">验证码登录</button>'
          : '<button class="btn btn-sm ' + (a.state === 'refresh_expired' ? 'btn-primary' : 'btn-ghost') + '" data-act="relogin-qr" data-id="' + a.id + '" title="使用原设备信息重新扫码登录">重新扫码</button>') +
        '<button class="btn btn-sm btn-ghost" data-act="test" data-id="' + a.id + '" title="使用真实视频 l337760t1ka 验证播放地址">测活</button>' +
        '<button class="btn btn-sm btn-ghost" data-act="profile" data-id="' + a.id + '" title="使用已保存的登录态重新查询会员等级和到期时间">刷新权益</button>' +
        '<button class="btn btn-sm btn-ghost" data-act="refresh" data-id="' + a.id + '" title="刷新登录凭证的有效期">续令牌</button>' +
        '<button class="btn btn-sm btn-ghost" data-act="toggle" data-id="' + a.id + '">' + (a.status === 1 ? '停用' : '启用') + '</button>' +
        '<button class="btn btn-sm btn-ghost" data-act="export" data-id="' + a.id + '" title="导出该账号（凭证+设备身份）">' + icon('download', 'sm') + '</button>' +
        '<button class="btn btn-sm btn-ghost" data-act="delete" data-id="' + a.id + '">' + icon('trash', 'sm') + '</button>' +
        '</td></tr>';
    });
    return html + '</tbody></table></div>';
  }

  function gwKeysTable(keys) {
    if (!keys.length) return emptyState('key', '还没有 API Key', '创建一个 Key 给客户端使用。');
    var html = '<div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>名称</th><th>Key</th><th>状态</th><th>调用次数</th><th>最近使用</th><th class="w-act">操作</th></tr></thead><tbody>';
    keys.forEach(function (k) {
      var copyBtn = k.key
        ? '<button class="btn btn-sm btn-ghost" data-kact="copy" data-id="' + k.id + '" data-key="' + esc(k.key) + '" title="复制完整 Key">' + icon('copy', 'sm') + '</button>'
        : '';
      html += '<tr><td><strong class="cell-strong">' + esc(k.name) + '</strong></td>' +
        '<td class="mono dim">' + esc(k.masked || '') + '</td>' +
        '<td>' + (k.status ? badge('启用', 'green', true) : badge('停用', 'gray', true)) + '</td>' +
        '<td class="mono">' + fmtNum(k.used) + (k.quota ? ' / ' + fmtNum(k.quota) : '') + '</td>' +
        '<td class="dim nowrap">' + (k.last_used_at ? fmtTime(k.last_used_at) : '—') + '</td>' +
        '<td class="w-act nowrap">' + copyBtn +
        '<button class="btn btn-sm btn-ghost" data-kact="toggle" data-id="' + k.id + '">' + (k.status ? '停用' : '启用') + '</button>' +
        '<button class="btn btn-sm btn-ghost" data-kact="delete" data-id="' + k.id + '">' + icon('trash', 'sm') + '</button>' +
        '</td></tr>';
    });
    return html + '</tbody></table></div>';
  }

  function gwLogsTable(items) {
    if (!items.length) {
      return emptyState('activity', '还没有网关调用', '客户端调用 /api/v1/gateway/* 后，这里会出现调用流水。');
    }
    return '<div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>时间</th><th>接口</th><th>账号</th><th>状态</th><th>耗时</th><th>错误</th></tr></thead><tbody>' +
      items.map(function (l) {
        var ok = l.status === 'success';
        return '<tr><td class="num dim nowrap">' + fmtTime(l.ts) + '</td>' +
          '<td class="mono">' + esc(l.path || l.tag || '—') + '</td>' +
          '<td class="num dim">' + (l.account_id ? '#' + esc(l.account_id) : '—') + '</td>' +
          '<td>' + (ok ? badge('成功', 'green', true) : badge(l.status || '失败', 'red', true)) + '</td>' +
          '<td class="num dim">' + fmtNum(l.cost_ms) + 'ms</td>' +
          '<td class="dim" style="max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' +
          esc(l.error || '') + '">' + esc(l.error || '—') + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  /* ---------- 账号池操作 ---------- */
  async function gwPoolAction(ev, seq, items) {
    var btn = ev.target.closest ? ev.target.closest('button[data-act]') : null;
    if (!btn) return;
    ev.stopPropagation();
    var id = btn.getAttribute('data-id');
    var act = btn.getAttribute('data-act');
    btn.disabled = true;
    try {
      if (act === 'relogin-qr') {
        location.hash = '#/qrlogin?relogin=' + encodeURIComponent(id);
        return;
      } else if (act === 'relogin-phone') {
        location.hash = '#/qrlogin?relogin=' + encodeURIComponent(id) + '&mode=phone';
        return;
      } else if (act === 'refresh') {
        var d = await api('/admin/api/accounts/' + id + '/refresh', { method: 'POST', body: {} });
        toast(d.msg || '已续期', d.ok ? 'success' : 'warn');
        if (d.error) toast(d.error, 'warn', '续期详情');
        await gwLoad(seq);
      } else if (act === 'test') {
        var t = await api('/admin/api/accounts/' + id + '/test', { method: 'POST', body: {} });
        toast(t.msg || '测活完成', t.code === 0 ? 'success' : 'error');
        await gwLoad(seq);
      } else if (act === 'profile') {
        var p = await api('/admin/api/accounts/' + id + '/profile', { method: 'POST', body: {} });
        toast(p.msg || '权益刷新完成', p.ok ? (p.result && p.result.expiry_updated ? 'success' : 'warn') : 'error');
        await gwLoad(seq);
      } else if (act === 'vip-expiry') {
        var account = items.find(function (item) { return String(item.id) === id; });
        if (account && await gwEditVipExpiry(account)) {
          toast('权益到期时间已更新', 'success');
          await gwLoad(seq);
        }
      } else if (act === 'toggle') {
        var refreshRes = await api('/admin/api/accounts');
        var acc = (refreshRes.items || []).filter(function (x) { return String(x.id) === String(id); })[0];
        var next = acc && acc.status === 1 ? 0 : 1;
        await api('/admin/api/accounts/' + id, { method: 'PATCH', body: { status: next } });
        toast(next ? '账号已启用' : '账号已停用', 'success');
        await gwLoad(seq);
      } else if (act === 'export') {
        await gwExport([Number(id)], false);
      } else if (act === 'delete') {
        var ok = await confirmDialog({
          title: '移出账号池', message: '该账号的令牌会一并从网关中移除，确定继续？',
          confirmText: '移出', danger: true
        });
        if (!ok) { btn.disabled = false; return; }
        await api('/admin/api/accounts/' + id, { method: 'DELETE' });
        toast('已移出账号池', 'success');
        await gwLoad(seq);
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    }
    btn.disabled = false;
  }

  async function gwKeyAction(ev, seq) {
    var btn = ev.target.closest ? ev.target.closest('button[data-kact]') : null;
    if (!btn) return;
    ev.stopPropagation();
    var id = btn.getAttribute('data-id');
    var act = btn.getAttribute('data-kact');
    btn.disabled = true;
    try {
      if (act === 'copy') {
        var okCopy = await copyText(btn.getAttribute('data-key') || '');
        toast(okCopy ? 'Key 已复制' : '复制失败', okCopy ? 'success' : 'error');
      } else if (act === 'toggle') {
        var d = await api('/admin/api/apikeys/' + id + '/toggle', { method: 'POST', body: {} });
        toast(d.msg || '已切换', 'success');
        await gwLoad(seq);
      } else if (act === 'delete') {
        var ok = await confirmDialog({
          title: '删除 API Key', message: '删除后使用该 Key 的客户端将无法调用网关。确认？',
          confirmText: '删除', danger: true
        });
        if (!ok) { btn.disabled = false; return; }
        await api('/admin/api/apikeys/' + id, { method: 'DELETE' });
        toast('Key 已删除', 'success');
        await gwLoad(seq);
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    }
    btn.disabled = false;
  }

  async function gwCreateKey(seq) {
    var name = ($('#gw-key-name') && $('#gw-key-name').value.trim()) || '未命名 Key';
    var quota = Number(($('#gw-key-quota') && $('#gw-key-quota').value) || 0);
    try {
      var d = await api('/admin/api/apikeys', { method: 'POST', body: { name: name, quota: quota } });
      toast('API Key 已生成，完整 Key 只显示这一次', 'success');
      if (d.key) copyText(d.key);
      await gwLoad(seq);
      var sel = $('#gw-key');
      if (sel && d.key) {
        var opt = document.createElement('option');
        opt.value = d.key;
        opt.textContent = name + ' · 新建';
        sel.appendChild(opt);
        sel.value = d.key;
        var box = $('#gw-snippet');
        if (box) box.textContent = gwSnippet(d.key);
      }
    } catch (err) {
      toast(err.message || '创建失败', 'error');
    }
  }

  async function gwRefreshAll(seq) {
    var btn = $('#gw-refresh-all');
    if (btn) btn.disabled = true;
    toast('正在批量续期账号池，请稍候…', 'info');
    try {
      var d = await api('/admin/api/accounts/refresh-all', { method: 'POST', body: {} });
      var r = d.result || {};
      toast('续期完成：成功 ' + (r.refreshed || 0) + '，正常 ' + (r.ok || 0) + '，失败 ' + (r.failed || 0) + '，过期 ' + (r.expired || 0),
        (r.failed || r.expired) ? 'warn' : 'success');
      await gwLoad(seq);
    } catch (err) {
      toast(err.message || '批量续期失败', 'error');
    }
    if (btn) btn.disabled = false;
  }

  function gwExport(ids, enabledOnly) {
    var body = {};
    if (ids && ids.length) body.ids = ids;
    if (enabledOnly) body.include_disabled = false;
    return api('/admin/api/accounts/export', { method: 'POST', body: body }).then(function (d) {
      var ok = downloadJson(d.filename, JSON.stringify(d.bundle, null, 2));
      toast(ok ? ('已导出 ' + d.count + ' 个账号（含凭证与设备身份）') : '浏览器拒绝了下载',
        ok ? 'success' : 'error');
      return d;
    }).catch(function (e) { toast(e.message, 'error'); });
  }

  function downloadJson(filename, text) {
    try {
      var blob = new Blob([text], { type: 'application/json;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var link = document.createElement('a');
      link.href = url;
      link.download = filename || 'tvk-accounts.json';
      document.body.appendChild(link);
      link.click();
      setTimeout(function () {
        URL.revokeObjectURL(url);
        if (link.parentNode) link.parentNode.removeChild(link);
      }, 400);
      return true;
    } catch (e) { return false; }
  }

  function gwImportResultHtml() {
    var r = GW.importResult;
    if (!r) return '';
    if (!r.ok) {
      return '<div class="notice err">' + icon('alert') + '<div><strong>' + esc(r.msg) + '</strong></div></div>';
    }
    var map = { imported: ['新增', 'green'], updated: ['覆盖', 'blue'], skipped: ['跳过', 'gray'], failed: ['失败', 'red'] };
    var lines = (r.items || []).slice(0, 8).map(function (it) {
      var m = map[it.result] || [it.result || '—', 'gray'];
      return '<li>' + badge(m[0], m[1], true) + ' ' + esc(it.nick || it.uin || ('#' + it.index)) +
        (it.error ? ' <span class="dim">' + esc(it.error) + '</span>' : '') + '</li>';
    }).join('');
    return '<div class="notice">' + icon('check') + '<div><strong>' + esc(r.msg || '导入完成') + '</strong>' +
      '<ul class="plain-list" style="margin-top:6px">' + lines + '</ul></div></div>';
  }

  function gwImportFile() {
    var input = $('#gw-import-file');
    var f = input && input.files && input.files[0];
    if (!f) return;
    if (f.size > 8 * 1024 * 1024) { toast('文件过大（>8MB），请确认是账号池迁移包', 'error'); return; }
    var reader = new FileReader();
    reader.onload = function () {
      GW.importText = String(reader.result || '');
      var ta = $('#gw-import-text');
      if (ta) ta.value = GW.importText;
      toast('迁移包已载入，点「开始导入」执行', 'success');
    };
    reader.onerror = function () { toast('读取文件失败', 'error'); };
    reader.readAsText(f);
  }

  async function gwImportRun(seq) {
    var ta = $('#gw-import-text');
    var text = ta ? ta.value.trim() : GW.importText;
    var mode = $('#gw-import-mode') ? $('#gw-import-mode').value : 'merge';
    var box = $('#gw-import-result');
    if (!text) {
      if (box) box.innerHTML = '<div class="notice warn">' + icon('alert') + '<div>请选择文件或粘贴迁移包 JSON</div></div>';
      return;
    }
    var bundle;
    try {
      bundle = JSON.parse(text);
    } catch (e) {
      if (box) box.innerHTML = '<div class="notice err">' + icon('alert') + '<div>不是合法的 JSON：' + esc(e.message) + '</div></div>';
      return;
    }
    GW.importText = text;
    try {
      var d = await api('/admin/api/accounts/import-bundle', { method: 'POST', body: { bundle: bundle, mode: mode } });
      GW.importResult = Object.assign({ ok: true }, d.result || {}, { msg: d.msg });
      toast(d.msg || '导入完成', 'success');
    } catch (err) {
      GW.importResult = { ok: false, msg: err.message || '导入失败' };
      toast(err.message || '导入失败', 'error');
    }
    var box2 = $('#gw-import-result');
    if (box2) box2.innerHTML = gwImportResultHtml();
    await gwLoad(seq);
  }

  async function gwPurgeDemo(seq) {
    var dry;
    try {
      dry = await api('/admin/api/accounts/purge-demo', { method: 'POST', body: {} });
    } catch (err) {
      toast(err.message || '查询失败', 'error');
      return;
    }
    if (!dry.matched) {
      toast('账号池里没有历史演示账号', 'info');
      return;
    }
    var names = (dry.items || []).slice(0, 5).map(function (x) { return x.nick || x.uin || ('#' + x.id); }).join('、');
    var ok = await confirmDialog({
      title: '清理演示账号',
      message: '发现 ' + dry.matched + ' 个历史自动灌入的演示账号（' + names + (dry.matched > 5 ? ' 等' : '') +
        '）。删除后不可恢复，真实扫码账号不受影响。确认清理？',
      confirmText: '清理', danger: true
    });
    if (!ok) return;
    try {
      var d = await api('/admin/api/accounts/purge-demo', { method: 'POST', body: { confirm: true } });
      toast('已清理 ' + (d.deleted || 0) + ' 个演示账号', 'success');
      await gwLoad(seq);
    } catch (err) {
      toast(err.message || '清理失败', 'error');
    }
  }

  /* ===================================================================== *
   * 初始化与配额 / 用户设备绑定 / 解析记录：统一使用后台主框架
   * ===================================================================== */
  async function renderSetup(view, seq) {
    view.innerHTML = pageHead('初始化与配额', '配置缓存存储与用户解析额度，重置时间以北京时间为准',
      '<a class="btn btn-sm btn-ghost" href="#/parse-records">' + icon('logs', 'sm') + '查看解析记录</a>' +
      '<button class="btn btn-sm btn-ghost" id="setup-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="stack">' +
      '<section class="card"><div class="card-head"><div><h2>缓存存储</h2><p class="card-sub">解析缓存可使用 SQLite 或 Redis</p></div></div>' +
      '<form class="card-body" id="setup-storage"><p class="hint">用户、配额、设备绑定和解析记录持久保存在 SQLite 中。</p>' +
      '<div class="form-grid c2"><label class="field"><span class="label">缓存后端</span><select class="select" id="setup-backend">' +
      '<option value="sqlite">SQLite（无需外部服务）</option><option value="redis">Redis</option></select></label>' +
      '<label class="field"><span class="label">Redis 连接地址</span><input class="input" id="setup-redis-url" type="password" autocomplete="off" placeholder="redis://:密码@容器名:6379/0"></label></div>' +
      '<p class="hint">保存前会验证 Redis 连接。请先将 Redis 接入应用容器网络，地址中的特殊字符需要 URL 编码。</p>' +
      '<div id="setup-storage-status" role="status" class="hint">正在加载配置…</div>' +
      '<div class="card-tools" style="margin-top:14px"><button class="btn btn-primary" id="setup-storage-save" disabled>验证并保存配置</button></div></form></section>' +
      '<section class="card"><div class="card-head"><div><h2>用户解析配额</h2><p class="card-sub">修改指定用户的额度和重置规则</p></div>' +
      '<a class="btn btn-sm btn-ghost" href="#/members">管理服务用户</a></div>' +
      '<form class="card-body" id="setup-quota"><p class="hint">北京时间每日、每周一或每月一日 00:00 重置，余额不累计。0 表示禁止解析；缓存命中和失败均扣一次，绑定不扣额度。</p>' +
      '<div class="form-grid c3"><label class="field"><span class="label">服务用户</span><select class="select" id="setup-user" required></select></label>' +
      '<label class="field"><span class="label">基础每周期解析次数</span><input class="input" id="setup-limit" type="number" min="0" step="1" required></label>' +
      '<label class="field"><span class="label">重置规则</span><select class="select" id="setup-reset"><option value="daily">每天重置</option><option value="weekly">每周重置</option><option value="monthly">每月重置</option></select></label></div>' +
      '<div id="setup-quota-status" class="hint" role="status">正在加载用户…</div>' +
      '<div class="card-tools" style="margin-top:14px"><button class="btn btn-primary" id="setup-quota-save" disabled>保存配额</button>' +
      '<button class="btn btn-ghost" id="setup-reset-now" type="button" disabled>立即重置本期用量</button>' +
      '<button class="btn btn-ghost" id="setup-more-users" type="button" hidden>加载更多用户</button></div></form></section></div>';

    var q = function (selector) { return $(selector, view); };
    var users = [];
    var userPage = 0;
    var redisFromEnv = false;
    function quotaView() {
      var user = users.filter(function (u) { return String(u.id) === q('#setup-user').value; })[0];
      q('#setup-quota-save').disabled = !user;
      q('#setup-reset-now').disabled = !user;
      q('#setup-limit').disabled = !user;
      q('#setup-reset').disabled = !user;
      if (!user) {
        q('#setup-quota-status').textContent = '暂无服务用户，请先到「服务用户」创建账号。';
        return;
      }
      var quota = user.quota;
      q('#setup-limit').value = user.base_parse_limit == null ? user.parse_limit : user.base_parse_limit;
      q('#setup-reset').value = user.quota_reset;
      var bucketText = (quota.buckets || []).filter(function (b) { return b.limit || b.used; }).map(function (b) {
        return b.label + ' ' + b.remaining + '/' + b.limit;
      }).join(' · ');
      q('#setup-quota-status').textContent = '各周期合计已用 ' + quota.used + ' / ' + quota.limit + '，剩余 ' + quota.remaining +
        (bucketText ? '；' + bucketText : '') + '（北京时间）';
    }
    async function loadUsers(append) {
      var nextPage = append ? userPage + 1 : 1;
      var data = await api('/admin/api/app-users?size=100&page=' + nextPage);
      if (!isLive(seq)) return;
      var old = q('#setup-user').value;
      userPage = nextPage;
      users = append ? users.concat(data.items) : data.items;
      q('#setup-user').innerHTML = users.map(function (u) {
        return '<option value="' + esc(u.id) + '">' + esc(u.username + (u.nick ? '（' + u.nick + '）' : '')) + '</option>';
      }).join('');
      if (users.some(function (u) { return String(u.id) === old; })) q('#setup-user').value = old;
      q('#setup-more-users').hidden = users.length >= data.total;
      quotaView();
    }
    async function loadStorage() {
      var data = await api('/admin/api/storage');
      if (!isLive(seq)) return;
      redisFromEnv = data.redis_from_env;
      q('#setup-backend').value = data.cache_backend;
      q('#setup-backend').disabled = redisFromEnv;
      q('#setup-redis-url').disabled = redisFromEnv;
      q('#setup-storage-save').disabled = redisFromEnv;
      q('#setup-storage-status').textContent = '当前 ' + data.cache_backend + '；有效缓存 ' + data.cache.active +
        (data.cache.error ? '；连接错误 ' + data.cache.error : '') +
        (data.redis_host ? '；Redis ' + data.redis_host + ':' + data.redis_port : '') +
        (redisFromEnv ? '；由部署环境配置，请在部署环境中修改。' : '');
    }
    function action(selector, event, fn) {
      q(selector).addEventListener(event, async function (e) {
        e.preventDefault();
        var button = e.submitter || (event === 'click' ? e.currentTarget : null);
        if (button) button.disabled = true;
        try { await fn(); } catch (err) { if (isLive(seq)) toast(err.message, 'error'); }
        finally {
          if (button && isLive(seq)) button.disabled = selector === '#setup-storage' && redisFromEnv;
        }
      });
    }
    q('#setup-refresh').addEventListener('click', handleRoute);
    q('#setup-user').addEventListener('change', quotaView);
    action('#setup-storage', 'submit', async function () {
      await api('/admin/api/storage', { method: 'POST', body: {
        cache_backend: q('#setup-backend').value, redis_url: q('#setup-redis-url').value
      } });
      if (!isLive(seq)) return;
      q('#setup-redis-url').value = '';
      toast('缓存配置已保存', 'success');
      await loadStorage();
    });
    action('#setup-quota', 'submit', async function () {
      var id = q('#setup-user').value;
      if (!id) return;
      await api('/admin/api/app-users/' + id, { method: 'PATCH', body: {
        parse_limit: Number(q('#setup-limit').value), quota_reset: q('#setup-reset').value
      } });
      if (!isLive(seq)) return;
      toast('配额已保存', 'success');
      await loadUsers();
    });
    action('#setup-reset-now', 'click', async function () {
      var id = q('#setup-user').value;
      if (!id) return;
      var ok = await confirmDialog({ title: '重置本期用量', message: '确认清零该用户本期解析用量？', confirmText: '重置' });
      if (!ok || !isLive(seq)) return;
      await api('/admin/api/app-users/' + id + '/quota-reset', { method: 'POST', body: {} });
      if (!isLive(seq)) return;
      toast('本期用量已重置', 'success');
      await loadUsers();
    });
    action('#setup-more-users', 'click', function () { return loadUsers(true); });
    await Promise.all([
      loadStorage().catch(function (err) { if (isLive(seq)) q('#setup-storage-status').innerHTML = errorNotice(err); }),
      loadUsers().catch(function (err) { if (isLive(seq)) q('#setup-quota-status').innerHTML = errorNotice(err); })
    ]);
  }

  function renderBinding(view) {
    view.innerHTML = pageHead('用户设备绑定', '登录服务用户账号，输入客户端的 8 位匹配码完成绑定',
      '<a class="btn btn-sm btn-ghost" href="/bind" target="_blank" rel="noopener">打开独立绑定页</a>') +
      '<div class="binding-panel" data-device-binding></div>';
    state.cleaner.push(window.TVKDeviceBinding.mount($('[data-device-binding]', view)));
  }

  async function renderParseRecords(view, seq) {
    var records = state.parseRecords;
    var requestSeq = 0;
    view.innerHTML = pageHead('解析记录', '查看全部解析结果，展示剧集名称与解析出的地址链接；支持搜索、筛选和分页，时间以北京时间显示',
      '<button class="btn btn-sm btn-ghost" id="records-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="stack"><form class="card card-body" id="records-filter"><div class="form-grid c3">' +
      '<label class="field"><span class="label">搜索用户、设备、剧集、解析链接或错误</span><input class="input" id="records-keyword" placeholder="用户名 / 设备 / VID / 剧集名称 / 解析链接 / 错误原因" value="' + esc(records.keyword) + '"></label>' +
      '<label class="field"><span class="label">解析结果</span><select class="select" id="records-status"><option value="">全部结果</option><option value="success">成功</option><option value="failed">失败</option><option value="pending">处理中</option></select></label>' +
      '<label class="field"><span class="label">缓存</span><select class="select" id="records-cached"><option value="">全部</option><option value="1">使用缓存</option><option value="0">未使用缓存</option></select></label></div>' +
      '<div class="card-tools"><button class="btn btn-primary" type="submit">' + icon('search', 'sm') + '查询记录</button>' +
      '<button class="btn btn-ghost" type="button" id="records-reset">重置筛选</button></div>' +
      '<div class="hint records-retention" id="records-retention">' + icon('info', 'sm') + '<span>解析记录按创建时间自动清理，默认保留 30 天。</span></div></form>' +
      '<div id="records-host" aria-live="polite"></div></div>';
    var q = function (selector) { return $(selector, view); };
    var host = q('#records-host');
    q('#records-status').value = records.status;
    q('#records-cached').value = records.cache_hit;
    function search() {
      records.keyword = q('#records-keyword').value.trim();
      records.status = q('#records-status').value;
      records.cache_hit = q('#records-cached').value;
      records.page = 1;
      load();
    }
    async function load() {
      var request = ++requestSeq;
      host.innerHTML = skeletonTable(5);
      var data;
      try { data = await api('/admin/api/parse-records?' + new URLSearchParams(records).toString()); }
      catch (err) {
        if (!isLive(seq) || request !== requestSeq) return;
        host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err, true) + '</div></div>';
        $('#retry-btn', host).addEventListener('click', load);
        return;
      }
      if (!isLive(seq) || request !== requestSeq) return;
      var pages = Math.max(1, Math.ceil(data.total / records.size));
      if (records.page > pages) { records.page = pages; return load(); }
      if (data.retention_days) {
        q('#records-retention span').textContent = '解析记录按创建时间自动清理，当前保留 ' + data.retention_days + ' 天（默认 30 天，可在「系统设置 → 服务开关」调整）。';
      }
      function recordLinksHtml(links) {
        links = Array.isArray(links) ? links : [];
        if (!links.length) return '<span class="dim">—</span>';
        return '<div class="record-links">' + links.map(function (link) {
          var url = typeof link === 'string' ? link : (link && link.url) || '';
          if (!url) return '';
          var defn = link && typeof link === 'object' ? (link.defn || '') : '';
          var label = link && typeof link === 'object' ? (link.label || '') : '';
          var tip = label ? label + ' · ' + url : url;
          var safe = /^https?:\/\//i.test(url);
          return '<div class="record-link">' +
            (defn ? '<span class="record-link-tag" title="' + esc(label || defn) + '">' + esc(defn) + '</span>' : '') +
            (safe
              ? '<a class="record-url mono" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer" title="' + esc(tip) + '">' + esc(url) + '</a>'
              : '<span class="record-url mono" title="' + esc(tip) + '">' + esc(url) + '</span>') +
            '<button class="btn btn-xs btn-ghost record-copy" type="button" data-copy-url="' + esc(url) + '" title="复制解析地址">复制</button>' +
            '</div>';
        }).join('') + '</div>';
      }
      var content = data.items.length ? '<div class="table-scroll" tabindex="0" aria-label="解析记录表格"><table class="table records-table"><thead><tr>' +
        '<th>时间（北京时间）</th><th>用户</th><th>设备</th><th>剧集名称 / VID</th><th>解析出的地址链接</th><th>缓存</th><th>结果</th><th>扣次 / 耗时</th><th>错误原因</th></tr></thead><tbody>' +
        data.items.map(function (r) {
          var status = { success: ['成功', 'green'], failed: ['失败', 'red'], pending: ['处理中', 'amber'] }[r.status] || [r.status || '未知', 'gray'];
          return '<tr><td class="num nowrap">' + esc(fmtBeijingTime(r.created_at)) + '</td>' +
            '<td class="record-text">' + esc(r.username || '—') + '</td><td class="mono record-text">' + esc(r.device_id || '—') + '</td>' +
            '<td class="record-text"><strong>' + esc(r.title || '—') + '</strong><div class="mono dim">' + esc(r.vid || '—') + '</div></td>' +
            '<td class="record-links-cell">' + recordLinksHtml(r.links) + '</td>' +
            '<td>' + badge(r.cache_hit ? '缓存' : '未使用', r.cache_hit ? 'blue' : 'gray', true) + '</td>' +
            '<td>' + badge(status[0], status[1], true) + '</td>' +
            '<td class="num nowrap">' + (r.charged ? '1 次' : '0 次') + '<div class="dim">' + (r.cost_ms == null ? '—' : fmtNum(r.cost_ms) + ' ms') + '</div></td>' +
            '<td class="record-error">' + esc(r.error || '—') + '</td></tr>';
        }).join('') + '</tbody></table></div>' : emptyState('logs', '没有解析记录',
          records.keyword || records.status || records.cache_hit ? '当前筛选没有匹配的记录，可调整条件后重试。' : '客户端或后台发起解析后，记录会出现在这里。');
      host.innerHTML = '<div class="card">' + content + pagerMarkup(data.total, records.page, records.size) + '</div>';
      $$('button[data-copy-url]', host).forEach(function (button) {
        button.addEventListener('click', function () {
          copyText(button.getAttribute('data-copy-url')).then(function (ok) {
            toast(ok ? '解析地址已复制' : '复制失败', ok ? 'success' : 'error');
          });
        });
      });
      bindPager(host, data.total, records.size, function (page, size) { records.page = page; records.size = size; load(); });
    }
    q('#records-filter').addEventListener('submit', function (e) { e.preventDefault(); search(); });
    q('#records-status').addEventListener('change', search);
    q('#records-cached').addEventListener('change', search);
    q('#records-refresh').addEventListener('click', load);
    q('#records-reset').addEventListener('click', function () {
      q('#records-keyword').value = '';
      q('#records-status').value = '';
      q('#records-cached').value = '';
      search();
    });
    await load();
  }

  /* ===================================================================== *
   * 页面 7：视频解析
   * ===================================================================== */
  async function renderParse(view, seq) {
    view.innerHTML = pageHead('视频解析', '分享文本 → cid/vid → 指定清晰度直链',
      '<a class="btn btn-sm btn-ghost" href="#/parse-records">' + icon('logs', 'sm') + '查看解析记录</a>' +
      '<button class="btn btn-sm btn-ghost" id="parse-history-refresh">' + icon('refresh', 'sm') + '刷新记录</button>') +
      '<div class="grid-2-8-4">' +
      '<div class="stack">' +
      '<div class="card"><div class="card-head"><div><h2>解析</h2><p class="card-sub">POST /api/v1/parse/link</p></div>' +
      badge('需管理员登录', 'blue', true) + '</div><div class="card-body">' +
      '<label class="field"><span class="label">分享文本 / 链接 / vid</span>' +
      '<textarea class="textarea mono" id="parse-text" rows="3" placeholder="https://v.qq.com/x/page/i0032qxbi2v.html 或直接贴 11 位 vid"></textarea></label>' +
      '<div class="parse-samples"><span class="label">示例链接</span>' + PARSE_SAMPLES.map(function (sample, i) {
        var url = 'https://v.qq.com/x/page/' + sample.vid + '.html';
        return '<div class="parse-sample"><a href="' + url + '" target="_blank" rel="noopener">' + esc(sample.title) +
          '</a><span class="mono dim">' + esc(url) + '</span>' +
          '<button class="btn btn-xs btn-ghost" data-parse-sample="' + i + '">填入</button></div>';
      }).join('') + '</div>' +
      '<div class="form-grid c3">' +
      '<label class="field"><span class="label">清晰度</span><select class="select" id="parse-defn">' + defnOptionsHtml('fhd', false) + '</select></label>' +
      '<label class="field"><span class="label">vid（可选）</span><input class="input mono" id="parse-vid" placeholder="留空则从文本识别"></label>' +
      '<label class="field"><span class="label">cid（可选）</span><input class="input mono" id="parse-cid" placeholder="留空则从文本识别"></label>' +
      '</div><div class="hint">默认仅解析所选清晰度，不可用时逐级回退；客户端切换清晰度时按需重新解析。</div>' +
      '<label class="hint" style="display:flex;align-items:center;gap:7px"><input type="checkbox" id="parse-force"> 绕过缓存（force）</label>' +
      '<div class="card-tools" style="margin-top:12px"><button class="btn btn-primary" id="parse-run">' + icon('zap', 'sm') + '开始解析</button>' +
      '<button class="btn btn-ghost" id="parse-from-clip"' + (navigator.clipboard && navigator.clipboard.readText ? '' : ' disabled') + ' title="浏览器不允许读取剪贴板时请手动粘贴">剪贴板识别</button></div>' +
      '</div></div>' +
      '<div id="parse-result"></div>' +
      '</div>' +
      '<div class="stack">' +
      '<div class="card"><div class="card-head"><div><h2>解析缓存</h2><p class="card-sub">命中即复用，可手动清理</p></div></div>' +
      '<div class="card-body"><div id="cache-stats"><div class="skeleton sk-line w4"></div></div>' +
      '<div class="card-tools" style="margin-top:12px">' +
      '<button class="btn btn-sm btn-ghost" id="cache-purge-expired">' + icon('trash', 'sm') + '清理过期</button>' +
      '<button class="btn btn-sm btn-ghost" id="cache-purge-all">清空全部</button></div></div></div>' +
      '<div class="card"><div class="card-head"><div><h2>最近解析</h2><p class="card-sub">最近 10 条</p></div>' +
      '<a class="btn btn-sm btn-ghost" href="#/parse-records">查看全部</a></div>' +
      '<div class="card-body tight"><div id="parse-history"><div class="skeleton sk-line w4" style="margin:16px"></div></div></div></div>' +
      '</div></div>';

    $('#parse-run').addEventListener('click', function () { runParse(seq); });
    $('#parse-from-clip').addEventListener('click', function () { parseFromClip(seq); });
    $('#parse-history-refresh').addEventListener('click', function () { loadParseHistory(); loadCacheStats(); });
    $('#cache-purge-expired').addEventListener('click', function () { purgeCache(false); });
    $('#cache-purge-all').addEventListener('click', function () { purgeCache(true); });
    $$('[data-parse-sample]', view).forEach(function (button) {
      button.addEventListener('click', function () {
        var sample = PARSE_SAMPLES[Number(button.getAttribute('data-parse-sample'))];
        $('#parse-text').value = 'https://v.qq.com/x/page/' + sample.vid + '.html';
        $('#parse-vid').value = '';
        $('#parse-cid').value = '';
        $('#parse-defn').value = sample.defn;
        $('#parse-text').focus();
      });
    });
    await Promise.all([loadParseHistory(), loadCacheStats()]);
  }

  async function runParse(seq) {
    var text = $('#parse-text').value.trim();
    var vid = $('#parse-vid').value.trim();
    var cid = $('#parse-cid').value.trim();
    if (!text && !vid && !cid) { toast('请粘贴分享文本，或填写 vid / cid', 'warn'); return; }
    var host = $('#parse-result');
    var btn = $('#parse-run');
    btn.disabled = true;
    host.innerHTML = skeletonCard('解析中…');
    try {
      var d = await api('/api/v1/parse/link', {
        method: 'POST',
        timeout: 90000,
        body: {
          share_text: text,
          vid: vid,
          cid: cid,
          defn: $('#parse-defn').value,
          force: $('#parse-force').checked
        }
      });
      if (!isLive(seq) || !host.isConnected) return;
      host.innerHTML = parseResultHtml(d);
      walkthroughAfterParse(host);
      toast(d.code !== 0 ? (d.msg || '解析失败') : d.partial ? '部分档位请求失败，可重新解析重试' : '解析完成' + (d.cached ? '（缓存命中）' : ''), d.code !== 0 ? 'error' : d.partial ? 'warn' : 'success');
      loadParseHistory();
      loadCacheStats();
    } catch (err) {
      host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
    } finally {
      btn.disabled = false;
    }
  }

  async function parseFromClip(seq) {
    var text = '';
    try {
      text = await navigator.clipboard.readText();
    } catch (e) {
      toast('浏览器不允许读取剪贴板，请手动粘贴到文本框', 'warn');
      return;
    }
    if (!text) { toast('剪贴板为空', 'warn'); return; }
    if (!isLive(seq)) return;
    $('#parse-text').value = text;
    $('#parse-vid').value = '';
    $('#parse-cid').value = '';
    await runParse(seq);
  }

  function parseResultHtml(d) {
    if (!d || d.code !== 0) {
      return '<div class="card"><div class="card-body"><div class="notice err">' + icon('alert') +
        '<div><strong>解析失败：' + esc((d && d.msg) || '未知错误') + '</strong>' +
        (d && d.extract ? '<div class="hint" style="margin-top:6px">识别结果：' + esc(JSON.stringify(d.extract)) + '</div>' : '') +
        '</div></div></div></div>';
    }
    var media = d.media || {};
    var urls = d.playurls || [];
    var cover = assetUrl(media.cover);
    var head = '<div class="card"><div class="card-body"><div class="media-card"><div class="media-cover">' +
      (cover ? '<img src="' + esc(cover) + '" alt="">' : '<span class="cover-fallback">' + icon('film') + '</span>') +
      '</div><div><h3 class="media-title">' + esc(media.title || '—') + '</h3>' +
      '<div class="media-meta">' +
      '<span>vid <b>' + esc(media.vid || '') + '</b></span>' +
      '<span>cid <b>' + esc(media.cid || '') + '</b></span>' +
      '<span>时长 <b>' + esc(humanDur(media.duration || 0)) + '</b></span>' +
      '<span>实际下发 <b>' + esc(d.served_defn || d.defn || '—') + '</b></span>' +
      '<span>请求档位 <b>' + esc(d.requested_defn || '—') + '</b></span>' +
      '<span>来源 <b>' + esc(d.upstream || '—') + '</b></span>' +
      (d.account_id ? '<span>账号池 <b>#' + esc(d.account_id) + '</b></span>' : '') +
      '<span>耗时 <b>' + fmtNum(d.cost_ms) + 'ms</b></span>' +
      (d.cached ? '<span>' + badge('缓存命中', 'blue', true) + '</span>' : '') +
      '</div><div class="hint">' + icon('info', 'sm') + '<span>直链剩余有效期约 ' + esc(humanDur(d.expire_in)) +
      '；过期后重新解析或由网关自动续期。</span></div></div></div></div></div>';
    var list = urls.length ? urls.map(function (u) {
      var canPlay = u.available && u.url;
      return '<div class="defn-card"><div class="defn-head">' +
        badge(u.defn || '—', 'blue') + '<span class="cname">' + esc(u.label || defnLabel(u.defn)) + '</span>' +
        (u.vip ? badge('会员', 'amber', true) : '') +
        (canPlay ? badge('可用', 'green', true) : badge('不可用', 'red', true)) +
        (u.br ? '<span class="dim mono">' + fmtNum(u.br) + ' kbps</span>' : '') +
        '</div>' +
        (canPlay
          ? '<div class="copy-line"><span class="url-text" title="' + esc(u.url) + '">' + esc(u.url) + '</span>' +
          '<button class="btn btn-sm btn-ghost" data-copy="' + esc(u.url) + '">' + icon('copy', 'sm') + '</button>' +
          '<a class="btn btn-sm btn-ghost" href="' + esc(u.url) + '" target="_blank" rel="noopener">' + icon('play', 'sm') + '打开</a></div>'
          : '<div class="hint">' + icon('info', 'sm') + '<span>' + esc(u.reason || '上游未返回该档位的可用直链。') + '</span></div>') +
        '</div>';
    }).join('') : emptyState('film', '没有清晰度信息', '上游没有返回 playurls。');
    return head + '<div class="card" style="margin-top:16px"><div class="card-head"><div><h2>清晰度</h2>' +
      '<p class="card-sub">按档位列出直链，点复制可直接给播放器</p></div></div><div class="card-body">' + list + '</div></div>';
  }

  function walkthroughAfterParse(host) {
    $$('button[data-copy]', host).forEach(function (b) {
      b.addEventListener('click', function () {
        copyText(b.getAttribute('data-copy')).then(function (ok) { toast(ok ? '直链已复制' : '复制失败', ok ? 'success' : 'error'); });
      });
    });
  }

  async function loadCacheStats() {
    var box = $('#cache-stats');
    if (!box) return;
    try {
      var d = await api('/admin/api/parse-cache?page=1&size=1');
      var st = d.stats || {};
      box.innerHTML = '<div class="kv-list">' +
        cfgRow('启用', st.enabled ? '是' : '否') +
        cfgRow('有效条数', fmtNum(st.active || 0)) +
        cfgRow('总条数', fmtNum(st.total || 0)) +
        cfgRow('TTL', humanDur(st.ttl || 0)) +
        (st.backend ? cfgRow('后端', st.backend) : '') +
        '</div>';
    } catch (err) {
      box.innerHTML = errorNotice(err);
    }
  }

  async function purgeCache(all) {
    var ok = await confirmDialog({
      title: all ? '清空全部缓存' : '清理过期缓存',
      message: all ? '将删除 parse_cache 的全部记录，之后所有视频都会重新解析。确认？' : '只删除已过期的缓存记录，未过期的保留。确认？',
      confirmText: all ? '清空' : '清理', danger: all
    });
    if (!ok) return;
    try {
      var d = await api('/admin/api/parse-cache/purge', { method: 'POST', body: { expired_only: !all } });
      toast(d.msg || '已清理', 'success');
      loadCacheStats();
    } catch (err) {
      toast(err.message || '清理失败', 'error');
    }
  }

  async function loadParseHistory() {
    var host = $('#parse-history');
    if (!host) return;
    var d;
    try {
      d = await api('/api/v1/parse/history?limit=10');
    } catch (err) {
      host.innerHTML = errorNotice(err);
      return;
    }
    var items = d.items || [];
    if (!items.length) {
      host.innerHTML = emptyState('film', '还没有解析记录', '解析一次后这里会出现历史。');
      return;
    }
    host.innerHTML = '<div class="table-scroll"><table class="table"><tbody>' +
      items.map(function (p) {
        return '<tr><td class="num dim nowrap">' + fmtTime(p.created_at) + '</td>' +
          '<td><div class="cell-user-text"><strong>' + esc(p.title || '—') + '</strong><em>' + esc(p.vid || '') + '</em></div></td>' +
          '<td>' + (p.status === 'success' ? badge('成功', 'green', true) : badge('失败', 'red', true)) + '</td>' +
          '<td class="num dim">' + fmtNum(p.cost_ms) + 'ms</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  /* ===================================================================== *
   * 页面 8：播放测试
   * ===================================================================== */
  async function renderPlay(view) {
    view.innerHTML = pageHead('播放测试', '调用 getvinfo，验证清晰度与 cKey 策略',
      '<a class="btn btn-sm btn-ghost" href="/docs" target="_blank" rel="noopener">' + icon('list', 'sm') + '接口文档</a>') +
      '<div class="grid-2-8-4"><div class="stack">' +
      '<div class="card"><div class="card-head"><div><h2>getvinfo</h2><p class="card-sub">GET /getvinfo（对客户端） · JSON / XML</p></div></div>' +
      '<div class="card-body"><div class="form-grid c2">' +
      '<label class="field"><span class="label">vid *</span><input class="input mono" id="play-vid" value="i0032qxbi2v"></label>' +
      '<label class="field"><span class="label">defn</span><select class="select" id="play-defn">' + defnOptionsHtml('shd', false) + '</select></label>' +
      '<label class="field"><span class="label">charge（1=付费内容）</span><select class="select" id="play-charge"><option value="0">0</option><option value="1">1</option></select></label>' +
      '<label class="field"><span class="label">otype</span><select class="select" id="play-otype"><option value="json">json</option><option value="xml">xml</option></select></label>' +
      '</div><div class="card-tools" style="margin-top:12px"><button class="btn btn-primary" id="play-run">' + icon('play', 'sm') + '请求 getvinfo</button>' +
      '<button class="btn btn-ghost" id="play-checktime">checktime</button>' +
      '<button class="btn btn-ghost" id="play-definitions">清晰度表</button></div>' +
      '<div id="play-result" style="margin-top:14px"></div>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><div><h2>cKey 生成</h2><p class="card-sub">按 encryptVer 选择算法；版本参数跟随系统设置中的模拟 App 版本</p></div></div>' +
      '<div class="card-body"><div class="form-grid c2">' +
      '<label class="field"><span class="label">guid</span><input class="input mono" id="ck-guid" placeholder="留空自动随机"></label>' +
      '<label class="field"><span class="label">uin</span><input class="input mono" id="ck-uin" placeholder="可选"></label>' +
      '<label class="field"><span class="label">vid</span><input class="input mono" id="ck-vid" placeholder="可选"></label>' +
      '<label class="field"><span class="label">encrypt_ver</span><input class="input mono" id="ck-ver" value="2.0"></label>' +
      '</div><div class="card-tools" style="margin-top:12px"><button class="btn btn-primary" id="ck-run">' + icon('key', 'sm') + '生成 cKey</button></div>' +
      '<div id="ck-result" style="margin-top:12px"></div></div></div>' +
      '</div><div class="stack"><div class="card"><div class="card-head"><div><h2>清晰度档位</h2><p class="card-sub">/api/v1/play/definitions</p></div></div>' +
      '<div class="card-body tight" id="defs-host"><div class="skeleton sk-line w4" style="padding:16px"></div></div></div></div></div>';

    $('#play-run').addEventListener('click', runGetvinfo);
    $('#play-checktime').addEventListener('click', runChecktime);
    $('#play-definitions').addEventListener('click', function () { loadDefinitions(true); });
    $('#ck-run').addEventListener('click', runCkey);
    await loadDefinitions(false);
  }

  async function runGetvinfo() {
    var vid = $('#play-vid').value.trim();
    if (!vid) { toast('vid 不能为空', 'warn'); return; }
    var host = $('#play-result');
    host.innerHTML = '<div class="skeleton sk-line w4"></div>';
    var qs = new URLSearchParams({
      vid: vid,
      defn: $('#play-defn').value,
      charge: $('#play-charge').value,
      otype: $('#play-otype').value
    });
    try {
      var res = await fetch('/getvinfo?' + qs.toString(), { headers: { Accept: $('#play-otype').value } });
      var text = await res.text();
      var isXml = ($('#play-otype').value === 'xml');
      var body = text;
      if (!isXml) {
        try { body = JSON.stringify(JSON.parse(text), null, 2); } catch (e) { /* keep raw */ }
      }
      host.innerHTML = '<div class="hint" style="margin-bottom:8px">' + icon('info', 'sm') + '<span>HTTP ' + res.status + ' · ' +
        esc(res.headers.get('content-type') || '') + '</span></div>' +
        '<pre class="code-block small">' + esc(body) + '</pre>' +
        '<div class="card-tools" style="margin-top:8px"><button class="btn btn-sm btn-ghost" id="play-copy">' + icon('copy', 'sm') + '复制响应</button></div>';
      var cp = $('#play-copy');
      if (cp) cp.addEventListener('click', function () {
        copyText(body).then(function (ok) { toast(ok ? '已复制' : '复制失败', ok ? 'success' : 'error'); });
      });
      // 顺手把 JSON 里的 vi 字段提出来，便于肉眼核对
      if (!isXml) {
        try {
          var j = JSON.parse(text);
          var vi = j.vi || {};
          if (vi && vi.fn) {
            host.innerHTML += '<div class="defn-card"><div class="defn-head">' + badge(j.defn || '—', 'blue') +
              '<span class="cname">' + esc(vi.cname || '') + '</span>' + badge('sb=' + esc(vi.sb), vi.sb ? 'green' : 'gray', true) + '</div>' +
              '<div class="copy-line"><span class="url-text" title="' + esc(vi.playurl || vi.url || '') + '">' +
              esc(vi.playurl || vi.url || '') + '</span></div>' +
              '<div class="defn-grid" style="margin-top:8px">' +
              kv('fn', vi.fn || '—') + kv('fvkey', vi.fvkey || '—') + kv('br', vi.br || '—') + kv('vh', vi.vh || '—') + '</div></div>';
          }
        } catch (e) { /* ignore */ }
      }
    } catch (err) {
      host.innerHTML = errorNotice(err);
    }
  }

  async function runChecktime() {
    var host = $('#play-result');
    try {
      var d = await api('/getvinfo?vid=i0032qxbi2v&otype=json', { auth: false });
      host.innerHTML = '<div class="notice">' + icon('info') + '<div>服务端当前可用（getvinfo 返回 s=' + esc(d.s || '?') + '）</div></div>';
    } catch (err) {
      host.innerHTML = errorNotice(err);
    }
  }

  async function loadDefinitions(withToast) {
    var host = $('#defs-host');
    if (!host) return;
    try {
      var d = await api('/api/v1/play/definitions', { auth: false });
      var items = d.items || [];
      host.innerHTML = '<div class="table-scroll"><table class="table"><thead><tr><th>defn</th><th>defnid</th><th>码率</th><th>会员</th></tr></thead><tbody>' +
        items.map(function (x) {
          return '<tr><td>' + badge(x.defn, 'blue', true) + ' <span class="dim">' + esc(x.label) + '</span></td>' +
            '<td class="num dim">' + esc(x.defnid) + '</td><td class="num dim">' + fmtNum(x.br) + '</td>' +
            '<td>' + (x.vip ? badge('会员', 'amber', true) : badge('免费', 'gray', true)) + '</td></tr>';
        }).join('') + '</tbody></table></div>';
      if (withToast) toast('清晰度表已刷新', 'success');
    } catch (err) {
      host.innerHTML = errorNotice(err);
    }
  }

  async function runCkey() {
    var host = $('#ck-result');
    try {
      var d = await api('/admin/api/ckey', {
        method: 'POST',
        body: {
          guid: $('#ck-guid').value.trim(),
          uin: $('#ck-uin').value.trim(),
          vid: $('#ck-vid').value.trim(),
          encrypt_ver: $('#ck-ver').value.trim() || '2.0'
        }
      });
      host.innerHTML = '<div class="mono-box">' + esc(d.ckey) + '</div>' +
        '<div class="hint" style="margin-top:8px">' + icon('info', 'sm') + '<span>后端：' + esc(d.backend || '—') +
        ' · cKey 库版本 ' + esc(d.version || '—') + ' · App 版本 ' + esc(d.app_version || '—') +
        ' · encryptVer ' + esc(d.encrypt_ver || '—') + ' · TTL ' + esc(d.ttl || '—') + 's · guid ' + esc(d.guid || '') + '</span></div>' +
        '<div class="card-tools" style="margin-top:8px"><button class="btn btn-sm btn-ghost" id="ck-copy">' + icon('copy', 'sm') + '复制</button></div>';
      var cp = $('#ck-copy');
      if (cp) cp.addEventListener('click', function () {
        copyText(d.ckey).then(function (ok) { toast(ok ? 'ckey 已复制' : '复制失败', ok ? 'success' : 'error'); });
      });
    } catch (err) {
      host.innerHTML = errorNotice(err);
    }
  }

  /* ===================================================================== *
   * 页面 9：接口清单
   * ===================================================================== */
  async function renderEndpoints(view) {
    view.innerHTML = pageHead('接口清单', '已接入的腾讯接口与原始来源（/admin/api/endpoints）',
      '<button class="btn btn-sm btn-ghost" id="ep-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div id="ep-host">' + skeletonTable(6) + '</div>';
    $('#ep-refresh').addEventListener('click', function () { loadEndpoints(); });
    await loadEndpoints();
  }

  async function loadEndpoints() {
    var host = $('#ep-host');
    if (!host) return;
    var d;
    try {
      d = await api('/admin/api/endpoints');
    } catch (err) {
      host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
      return;
    }
    var groups = d.groups || [];
    host.innerHTML = groups.map(function (g) {
      return '<div class="card ep-group"><div class="ep-group-head"><span class="ep-group-dot" style="color:' + esc(g.color || '#4f8cff') + ';background:' + esc(g.color || '#4f8cff') + '"></span>' +
        '<h3>' + esc(g.group) + '</h3><span class="count">' + (g.items || []).length + '</span></div>' +
        (g.items || []).map(function (it) {
          return '<div class="ep-row">' + methodBadge(it.method) +
            '<div class="ep-path">' + esc(it.path) + '</div>' +
            '<div class="ep-origin">' + esc(it.origin || '—') + '</div>' +
            '<div class="ep-desc">' + esc(it.desc || '') + '</div>' +
            '<div class="ep-action"><button class="btn btn-xs btn-ghost" data-ep="' + esc(JSON.stringify(it)) + '">调试</button></div></div>';
        }).join('') +
        '</div>';
    }).join('');
    $$('button[data-ep]', host).forEach(function (b) {
      b.addEventListener('click', function () {
        try { state.debugPrefill = JSON.parse(b.getAttribute('data-ep')); } catch (e) { return; }
        location.hash = '#/debug';
      });
    });
  }

  /* ===================================================================== *
   * 页面 10：在线调试
   * ===================================================================== */
  async function renderDebug(view) {
    var pre = state.debugPrefill;
    view.innerHTML = pageHead('在线调试', '以服务端身份调用本服务的任意接口（/admin/api/debug/call）',
      '<button class="btn btn-sm btn-ghost" id="dbg-clear">' + icon('trash', 'sm') + '清空历史</button>') +
      '<div class="grid-2-8-4"><div class="stack">' +
      '<div class="card"><div class="card-head"><div><h2>请求</h2><p class="card-sub">路径需以 / 开头</p></div></div>' +
      '<div class="card-body"><div class="form-grid c3">' +
      '<label class="field"><span class="label">方法</span><select class="select" id="dbg-method">' +
      ['GET', 'POST', 'PATCH', 'DELETE'].map(function (m) {
        return '<option value="' + m + '"' + (pre && (pre.method || '').toUpperCase() === m ? ' selected' : '') + '>' + m + '</option>';
      }).join('') + '</select></label>' +
      '<label class="field" style="grid-column:2/-1"><span class="label">路径</span><input class="input mono" id="dbg-path" placeholder="/admin/api/overview" value="' + esc(pre ? pre.path : '') + '"></label>' +
      '</div>' +
      '<label class="field"><span class="label">请求体（JSON）</span><textarea class="textarea mono" id="dbg-body" rows="6" placeholder="{}">' +
      esc(pre && pre.body ? JSON.stringify(pre.body, null, 2) : '') + '</textarea></label>' +
      '<div class="card-tools"><button class="btn btn-primary" id="dbg-run">' + icon('zap', 'sm') + '发送</button>' +
      '<span class="hint">' + icon('info', 'sm') + '进程内 ASGI 调用，不经过外网。</span></div>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><div><h2>响应</h2><p class="card-sub">状态码 / 耗时 / 响应体</p></div></div>' +
      '<div class="card-body" id="dbg-result"><div class="hint">' + icon('info', 'sm') + '<span>还没有发送请求。</span></div></div></div>' +
      '</div><div class="stack"><div class="card"><div class="card-head"><div><h2>历史</h2><p class="card-sub">本次会话</p></div></div>' +
      '<div class="card-body" id="dbg-history"></div></div></div></div>';

    state.debugPrefill = null;
    $('#dbg-run').addEventListener('click', runDebug);
    $('#dbg-clear').addEventListener('click', function () {
      state.debugHistory = [];
      renderDebugHistory();
    });
    renderDebugHistory();
  }

  function renderDebugHistory() {
    var host = $('#dbg-history');
    if (!host) return;
    if (!state.debugHistory.length) {
      host.innerHTML = '<div class="hint">' + icon('info', 'sm') + '<span>发送过的请求会出现在这里。</span></div>';
      return;
    }
    host.innerHTML = '<div class="trace-list">' + state.debugHistory.map(function (h, i) {
      return '<details class="trace-item"><summary>' + methodBadge(h.method) +
        '<span class="t-api">' + esc(h.path) + '</span>' +
        '<span class="t-time">' + esc(h.status ? 'HTTP ' + h.status : '—') + ' · ' + fmtNum(h.elapsed) + 'ms</span></summary>' +
        '<div class="trace-body"><div class="t-label">body</div><pre class="code-block small">' + esc(h.body || '{}') + '</pre>' +
        '<div class="t-label">response</div><pre class="code-block small">' + esc(h.response || '') + '</pre></div></details>';
    }).join('') + '</div>';
  }

  async function runDebug() {
    var method = $('#dbg-method').value;
    var path = $('#dbg-path').value.trim();
    var raw = $('#dbg-body').value.trim();
    var host = $('#dbg-result');
    if (!path) { toast('路径不能为空', 'warn'); return; }
    var body = {};
    if (raw) {
      try { body = JSON.parse(raw); } catch (e) { toast('请求体不是合法 JSON：' + e.message, 'error'); return; }
    }
    var btn = $('#dbg-run');
    btn.disabled = true;
    host.innerHTML = '<div class="skeleton sk-line w4"></div>';
    try {
      var d = await api('/admin/api/debug/call', { method: 'POST', body: { method: method, path: path, body: body } });
      var text = typeof d.data === 'string' ? d.data : JSON.stringify(d.data, null, 2);
      host.innerHTML = '<div class="hint" style="margin-bottom:8px">' + icon('info', 'sm') +
        '<span>HTTP ' + esc(d.status) + ' · ' + fmtNum(d.elapsed_ms) + 'ms · ' + esc(d.content_type || '') + '</span></div>' +
        '<pre class="code-block">' + esc(text) + '</pre>';
      state.debugHistory.unshift({
        method: method, path: path, body: raw, status: d.status,
        elapsed: d.elapsed_ms, response: text
      });
      state.debugHistory = state.debugHistory.slice(0, 20);
      renderDebugHistory();
    } catch (err) {
      host.innerHTML = errorNotice(err);
    }
    btn.disabled = false;
  }

  /* ===================================================================== *
   * 页面 11：请求日志
   * ===================================================================== */
  async function renderLogs(view) {
    view.innerHTML = pageHead('请求日志', '全量请求 / 响应流水，按标签过滤（/admin/api/logs）；IP 列在配置 TVK_TRUSTED_PROXIES 后显示反代背后的真实客户端地址',
      '<button class="btn btn-sm btn-ghost" id="logs-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="section-grid"><div class="card">' +
      '<div class="filter-bar">' +
      '<input class="input" id="logs-tag" placeholder="标签过滤，例如 gateway / parse" value="' + esc(state.logs.tag) + '" style="max-width:260px">' +
      '<select class="select" id="logs-limit" style="max-width:130px">' +
      [50, 100, 200, 300].map(function (n) {
        return '<option value="' + n + '"' + (n === state.logs.limit ? ' selected' : '') + '>最近 ' + n + ' 条</option>';
      }).join('') + '</select>' +
      '<button class="btn btn-primary" id="logs-search">' + icon('search', 'sm') + '查询</button>' +
      '</div><div id="logs-host"></div></div></div>';
    $('#logs-search').addEventListener('click', function () {
      state.logs.tag = $('#logs-tag').value.trim();
      state.logs.limit = Number($('#logs-limit').value);
      loadLogs();
    });
    $('#logs-tag').addEventListener('keydown', function (e) { if (e.key === 'Enter') $('#logs-search').click(); });
    $('#logs-limit').addEventListener('change', function () { $('#logs-search').click(); });
    $('#logs-refresh').addEventListener('click', function () { loadLogs(); });
    await loadLogs();
  }

  async function loadLogs() {
    var host = $('#logs-host');
    if (!host) return;
    host.innerHTML = skeletonTable(5);
    var qs = new URLSearchParams({ limit: state.logs.limit, tag: state.logs.tag });
    var d;
    try {
      d = await api('/admin/api/logs?' + qs.toString());
    } catch (err) {
      host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
      return;
    }
    var items = d.items || [];
    state.logs.items = items;
    if (!items.length) {
      host.innerHTML = emptyState('logs', '没有日志', state.logs.tag ? '当前标签没有记录。' : '调用接口后这里会出现流水。');
      return;
    }
    host.innerHTML = '<div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>时间</th><th>标签</th><th>方法</th><th>路径</th><th>IP</th><th>状态</th><th>耗时</th><th>失败详情</th></tr></thead><tbody>' +
      items.map(function (l) {
        var ok = !l.status || l.status === 200 || l.status === 'success';
        var detail = '';
        if (!ok) {
          detail = '<details class="log-error-detail"><summary>请求 / 响应全文</summary>' +
            '<div class="log-payload-label">请求内容（完整）</div><pre class="log-payload">' + esc(l.req || '（无正文）') + '</pre>' +
            '<div class="log-payload-label">响应内容（完整）</div><pre class="log-payload">' + esc(l.resp || '（无正文）') + '</pre></details>';
        }
        return '<tr><td class="num dim nowrap">' + fmtTime(l.created_at || l.ts) + '</td>' +
          '<td>' + badge(l.tag || '—', 'blue', true) + '</td>' +
          '<td>' + methodBadge(l.method) + '</td>' +
          '<td class="mono" style="max-width:380px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(l.path || '—') + '</td>' +
          '<td class="mono dim nowrap" title="客户端 IP（反代后为真实来源地址）">' + esc(l.ip || '—') + '</td>' +
          '<td>' + (ok ? badge(String(l.status || 'ok'), 'green', true) : badge(String(l.status), 'red', true)) + '</td>' +
          '<td class="num dim">' + (l.cost_ms == null ? '—' : fmtNum(l.cost_ms) + 'ms') + '</td>' +
          '<td style="min-width:220px;max-width:520px">' + detail + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  /* ===================================================================== *
   * 页面 12：令牌与保活
   *
   * 这里有两套完全不同的东西，以前混在一张表里显示，所以"和账号池对不上"：
   *
   *   ① 账号池票据：scan 登录得到的真实腾讯票（accounts.vusession / vurefresh），
   *      **网关取流用的就是它**，自动保活续期的也是它；续期只改 accounts，不回写 tokens。
   *   ② 本机客户端令牌：`tokens` 表里 /api/v1/auth/* 模拟客户端登录签发的票，
   *      其中 vqq_at_* 是本机自签的假票，网关永远不会使用。
   *
   * 所以主表按账号池展开（一账号一行），tokens 单独分区，并支持一键核对/清理。
   * ===================================================================== */
  var KA = { items: [], lastRun: null };

  async function renderTokens(view) {
    view.innerHTML = pageHead('令牌与保活', '账号池真实票据的生命周期、自动续期节奏，以及本机客户端令牌',
      '<button class="btn btn-sm btn-ghost" id="tokens-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div class="section-grid">' +
      '<div class="card"><div class="card-head"><div><h2>自动保活</h2>' +
      '<p class="card-sub">定时续期<b>账号池真实票据</b>（真实票只有 2 小时有效期）</p></div>' +
      '<div class="card-tools">' +
      '<a class="btn btn-sm btn-ghost" href="#/settings">' + icon('shield', 'sm') + '改节奏</a>' +
      '<button class="btn btn-sm btn-ghost" id="ka-run">' + icon('refresh', 'sm') + '立即跑一轮</button></div></div>' +
      '<div class="card-body" id="ka-host"><div class="skeleton sk-line w4"></div></div></div>' +
      '<div class="card"><div class="card-head"><div><h2>账号池票据</h2>' +
      '<p class="card-sub">一个腾讯账号一行：当前票是否可续、续期次数、上一次保活结果</p></div>' +
      '<div class="card-tools">' +
      '<button class="btn btn-sm btn-ghost" id="pool-sync" title="把账号池当前票同步进本机令牌表，并清理轮换旧票与孤儿令牌">' +
      icon('refresh', 'sm') + '核对并清理</button>' +
      '<button class="btn btn-sm btn-ghost" id="tokens-toggle">' + icon('clip', 'sm') + '本机客户端令牌</button>' +
      '</div></div><div class="card-body tight" id="pool-host">' + skeletonTable(3) + '</div></div>' +
      '<div class="card" id="tokens-card" hidden><div class="card-head"><div><h2>本机客户端令牌</h2>' +
      '<p class="card-sub">/api/v1/auth/* 签发的票；<b>vqq_at_* 是本机自签假票，网关不会使用</b></p></div></div>' +
      '<div class="card-body tight" id="tokens-host">' + skeletonTable(3) + '</div></div>' +
      '<div class="card"><div class="card-head"><div><h2>链路联调</h2>' +
      '<p class="card-sub">token state / heartbeat / RefreshToken / 静默续期 / 投屏，打的是本机模拟接口</p></div></div>' +
      '<div class="card-body">' +
      '<label class="field"><span class="label">refresh_token 或 access_token</span>' +
      '<div class="form-row"><input class="input mono" id="ka-token" placeholder="从上面的账号池票据行点「填入」" autocomplete="off">' +
      '<button class="btn btn-sm btn-ghost" id="ka-fill">填入第一个账号</button></div></label>' +
      '<div class="form-grid c2">' +
      '<label class="field"><span class="label">devid（心跳参数）</span><input class="input mono" id="ka-devid" placeholder="取账号的 devid"></label>' +
      '<label class="field"><span class="label">guid（投屏参数）</span><input class="input mono" id="ka-guid" placeholder="取账号的 guid"></label>' +
      '</div>' +
      '<div class="card-tools">' +
      '<button class="btn btn-green" data-ka="state">' + icon('activity', 'sm') + '查询状态</button>' +
      '<button class="btn" data-ka="heartbeat">心跳</button>' +
      '<button class="btn" data-ka="refresh">RefreshToken</button>' +
      '<button class="btn" data-ka="autologin">静默续期</button>' +
      '<button class="btn" data-ka="cast">投屏票据</button>' +
      '</div>' +
      '<div class="notice" style="margin-top:12px">' + icon('info') +
      '<div><strong>这些接口只认本机 <code>tokens</code> 表里的票</strong>' +
      '<div class="hint" style="margin-top:5px">账号池的真实腾讯票不在 tokens 表里（续期只写 accounts），' +
      '所以拿账号池票据点上面几个按钮会返回 1401。要联调模拟客户端登录链路，请先用 /api/v1/auth/qq/login 等接口签一张票。</div></div></div>' +
      '<div id="ka-result" style="margin-top:14px"><div class="hint">' + icon('info', 'sm') + '<span>选一条链路后点按钮，结果会显示在这里。</span></div></div>' +
      '</div></div></div>';

    $('#tokens-refresh').addEventListener('click', function () { loadPoolTokens(true); loadTokens(); });
    $('#ka-run').addEventListener('click', runKeepaliveNow);
    $('#ka-fill').addEventListener('click', fillTokenFromPool);
    $('#pool-sync').addEventListener('click', runPoolSync);
    $('#tokens-toggle').addEventListener('click', function () {
      var card = $('#tokens-card');
      if (card) card.hidden = !card.hidden;
      if (card && !card.hidden) loadTokens();
    });
    $$('button[data-ka]').forEach(function (b) {
      b.addEventListener('click', function () { runKeepaliveAction(b.getAttribute('data-ka')); });
    });
    await Promise.all([loadPoolTokens(), loadTokens()]);
  }

  /* ---------- 账号池票据主表 ---------- */
  async function loadPoolTokens(withToast) {
    var host = $('#pool-host');
    if (!host) return;
    var d;
    try {
      d = await api('/admin/api/pool-tokens');
    } catch (err) {
      host.innerHTML = '<div class="card-body">' + errorNotice(err) + '</div>';
      return;
    }
    KA.items = d.items || [];
    KA.keepalive = d.keepalive || {};
    renderKeepaliveCard(d);
    if (withToast) toast('账号池票据已刷新', 'success');
    if (!KA.items.length) {
      host.innerHTML = emptyState('key', '账号池是空的', '先到「扫码登录」用手机扫码，账号的真实票据会出现在这里。',
        '<a class="btn btn-primary" href="#/qrlogin">' + icon('qr', 'sm') + '去扫码登录</a>');
      return;
    }
    host.innerHTML = '<div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>账号</th><th>状态</th><th>访问票</th><th>刷新票</th><th>续期</th><th>最近保活</th><th class="w-act">操作</th>' +
      '</tr></thead><tbody>' + KA.items.map(poolTokenRow).join('') + '</tbody></table></div>';
    if (!host.getAttribute('data-bound')) {
      host.setAttribute('data-bound', '1');
      host.addEventListener('click', onPoolTokenClick);
    }
  }

  function poolTokenRow(a) {
    var tone = { ok: 'green', warn: 'amber', bad: 'red', muted: 'gray' }[a.state_tone] || 'gray';
    var stateCell = '<div>' + badge(a.state_label || a.state, tone, true) +
      (a.due ? ' ' + badge('待续期', 'amber', true) : '') + '</div>' +
      (a.state_detail ? '<div class="dim" style="font-size:10.5px;margin-top:2px">' + esc(a.state_detail) + '</div>' : '');
    var accessCell = '<span class="mono dim" style="font-size:11px">' + esc(a.access_token_masked || '—') + '</span>' +
      '<div class="dim" style="font-size:10.5px">剩余 ' + esc(humanDur(a.expire_in)) + '</div>';
    var refreshCell = '<span class="mono dim" style="font-size:11px">' + esc(a.refresh_token_masked || '—') + '</span>' +
      '<div class="dim" style="font-size:10.5px">剩余 ' + esc(humanDur(a.refresh_in)) + '</div>';
    var refreshInfo = '<span class="mono">' + esc(a.refresh_count == null ? '—' : a.refresh_count) + '</span>' +
      '<div class="dim" style="font-size:10.5px">' +
      (a.last_refresh_at ? fmtTime(a.last_refresh_at) : '从未') +
      (a.refresh_via ? ' · ' + esc(a.refresh_via) : '') + '</div>';
    var lastErr = a.last_error
      ? '<div class="dim" style="font-size:10.5px;max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' +
      esc(a.last_error) + '">' + esc(a.last_error) + '</div>'
      : '';
    return '<tr>' +
      '<td><div class="cell-user-text"><strong>' + esc(a.nick || '—') + '</strong>' +
      '<em>#' + esc(a.id) + ' · ' + esc(a.uin || a.openid || '') + ' · ' + esc(a.vip_label || '') + '</em></div></td>' +
      '<td>' + stateCell + lastErr + '</td>' +
      '<td>' + accessCell + '</td>' +
      '<td>' + refreshCell + '</td>' +
      '<td>' + refreshInfo + '</td>' +
      '<td class="num dim nowrap">' + (a.last_used_at ? fmtTime(a.last_used_at) : '—') + '</td>' +
      '<td class="w-act nowrap">' +
      '<button class="btn btn-xs btn-ghost" data-pact="fill" data-id="' + esc(a.id) + '">填入</button>' +
      '<button class="btn btn-xs btn-ghost" data-pact="refresh" data-id="' + esc(a.id) + '">续期</button>' +
      '<button class="btn btn-xs btn-ghost" data-pact="keepalive" data-id="' + esc(a.id) + '">测活</button>' +
      '</td></tr>';
  }

  function renderKeepaliveCard(d) {
    var host = $('#ka-host');
    if (!host) return;
    var k = (d && d.keepalive) || KA.keepalive || {};
    var last = k.last_result || {};
    var stats = (d && d.stats) || {};
    host.innerHTML = '<div class="kpi-grid" style="grid-template-columns:repeat(4,minmax(0,1fr));margin-bottom:12px">' +
      kpiCard('保活状态', k.enabled ? '已开启' : '已关闭',
        '每 <b>' + Math.round((k.interval || 0) / 60) + '</b> 分钟 · 提前 <b>' + Math.round((k.lead || 0) / 60) + '</b> 分钟', 'heart', k.enabled ? '#22c55e' : '#64748b') +
      kpiCard('待续期', fmtNum(k.due || 0), '下一轮 ' + humanDur(k.next_run_in || 0) + '后', 'refresh', '#f5a524') +
      kpiCard('上轮结果', last.checked == null ? '—' : (last.refreshed + ' 续期 / ' + (last.failed || 0) + ' 失败'),
        last.started_at ? fmtTime(last.started_at) : '—', 'activity', '#4f8cff') +
      kpiCard('可用账号', fmtNum(stats.ready || 0) + ' / ' + fmtNum(stats.total || 0),
        '需重扫码 <b>' + fmtNum(stats.refresh_expired || 0) + '</b>', 'gateway', '#a855f7') +
      '</div>' +
      '<div class="hint">' + icon('info', 'sm') + '<span>' +
      (k.worker_running ? '守护线程运行中' : '守护线程未运行') +
      (k.last_run ? ' · 上次执行 ' + fmtTime(k.last_run) : '') +
      '</span></div>';
  }

  async function onPoolTokenClick(ev) {
    var btn = ev.target.closest ? ev.target.closest('button[data-pact]') : null;
    if (!btn) return;
    ev.stopPropagation();
    var id = btn.getAttribute('data-id');
    var act = btn.getAttribute('data-pact');
    var acc = KA.items.filter(function (x) { return String(x.id) === String(id); })[0] || {};
    btn.disabled = true;
    try {
      if (act === 'fill') {
        if ($('#ka-token')) $('#ka-token').value = '';
        toast('账号池真实票据不在 tokens 表里，链路联调请用本机客户端令牌（见下方分区）', 'warn');
        locatePoolRow(id);
      } else if (act === 'refresh') {
        var d = await api('/admin/api/accounts/' + id + '/refresh', { method: 'POST', body: {} });
        toast(d.msg || '已续期', d.ok ? 'success' : 'warn');
        if (d.error) toast(d.error, 'warn', '续期详情');
        await loadPoolTokens();
      } else if (act === 'keepalive') {
        var t = await api('/admin/api/accounts/' + id + '/test', { method: 'POST', body: {} });
        toast(t.msg || '测活完成', t.code === 0 ? 'success' : 'error');
        await loadPoolTokens();
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    }
    btn.disabled = false;
  }

  function locatePoolRow(id) {
    var row = KA.items.filter(function (x) { return String(x.id) === String(id); })[0];
    if (!row) return;
    if ($('#ka-guid') && row) $('#ka-guid').value = row.guid || $('#ka-guid').value;
  }

  function fillTokenFromPool() {
    var first = KA.items[0];
    if (!first) { toast('账号池是空的', 'warn'); return; }
    toast('账号池真实票据不在本机 tokens 表里，无法用于这几个联调接口；请展开「本机客户端令牌」并填入其中一张', 'warn');
  }

  async function runPoolSync() {
    var ok = await confirmDialog({
      title: '核对并清理令牌',
      message: '会把账号池当前票同步进本机令牌表，并删除「孤儿令牌」与「已被轮换的旧票」。' +
        '本机自签的 vqq_at_* 票不受影响。确认继续？',
      confirmText: '开始核对'
    });
    if (!ok) return;
    try {
      var d = await api('/admin/api/pool-tokens/sync', { method: 'POST', body: { prune_orphans: true } });
      toast(d.msg || '已核对', 'success');
      await Promise.all([loadPoolTokens(), loadTokens()]);
    } catch (err) {
      toast(err.message || '核对失败', 'error');
    }
  }

  async function runKeepaliveNow() {
    var ok = await confirmDialog({
      title: '立即跑一轮保活', message: '只处理"该续期"的账号（剩余有效期低于提前量）。确认？',
      confirmText: '开始'
    });
    if (!ok) return;
    try {
      var d = await api('/admin/api/keepalive/run', { method: 'POST', body: {} });
      var r = d.result || {};
      toast('保活完成：续期 ' + (r.refreshed || 0) + '，正常 ' + (r.ok || 0) + '，失败 ' + (r.failed || 0), 'success');
      await loadPoolTokens();
    } catch (err) {
      toast(err.message || '保活失败', 'error');
    }
  }

  /* ---------- 本机客户端令牌（tokens 表） ---------- */
  async function loadTokens(withToast) {
    var host = $('#tokens-host');
    if (!host) return;
    if (host.getAttribute('data-loaded') !== '1') host.innerHTML = skeletonTable(4);
    var qs = new URLSearchParams({ page: state.tokens.page, size: state.tokens.size });
    var d;
    try {
      d = await api('/admin/api/tokens?' + qs.toString());
    } catch (err) {
      host.innerHTML = '<div class="card-body">' + errorNotice(err) + '</div>';
      return;
    }
    host.setAttribute('data-loaded', '1');
    state.tokens.total = d.total || 0;
    state.tokens.items = d.items || [];
    if (withToast) toast('令牌列表已刷新', 'success');
    if (!state.tokens.items.length) {
      host.innerHTML = emptyState('key', '还没有本机客户端令牌', '调用 /api/v1/auth/* 登录接口后会在这里出现。');
      return;
    }
    host.innerHTML = '<div class="card-body" style="padding:10px 16px">' +
      '<div class="hint">' + icon('info', 'sm') + '<span>共 <b>' + fmtNum(state.tokens.total) +
      '</b> 条；标记「账号池当前票」的才是网关在用的那张，其余是本机签票或已被轮换的历史票。</span></div></div>' +
      '<div class="table-scroll"><table class="table"><thead><tr>' +
      '<th>ID</th><th>账号</th><th>access_token</th><th>归属</th><th>状态</th><th>剩余</th><th class="w-act">操作</th>' +
      '</tr></thead><tbody>' + state.tokens.items.map(tokenRow).join('') + '</tbody></table></div>' +
      pagerMarkup(state.tokens.total, state.tokens.page, state.tokens.size);
    bindPager(host, state.tokens.total, state.tokens.size, function (p, s) {
      state.tokens.page = p;
      state.tokens.size = s;
      loadTokens();
    });
    if (!host.getAttribute('data-bound')) {
      host.setAttribute('data-bound', '1');
      host.addEventListener('click', onTokenClick);
    }
  }

  function tokenRow(t) {
    var st = TOKEN_STATES[t.state] || { text: t.state, cls: 'gray' };
    var owner;
    if (t.local_signed) {
      owner = badge('本机签票', 'gray', true);
    } else if (t.account) {
      owner = badge('账号池 #' + t.account.id, 'green', true);
    } else {
      owner = badge('无对应账号', 'amber', true);
    }
    return '<tr><td class="num dim">#' + esc(t.id) + '</td>' +
      '<td><div class="cell-user-text"><strong>' + esc(t.nick || '—') + '</strong><em>' + esc(t.uin || t.openid || '') + '</em></div></td>' +
      '<td class="mono dim" style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + esc(t.access_token) + '">' +
      esc(t.access_token) + '</td>' +
      '<td>' + owner + '</td>' +
      '<td>' + badge(st.text, st.cls, true) + '</td>' +
      '<td class="num dim nowrap">' + humanDur(t.expire_in) + '</td>' +
      '<td class="w-act nowrap">' +
      '<button class="btn btn-xs btn-ghost" data-tid="' + esc(t.id) + '" data-fill="' + esc(t.refresh_token || t.access_token) + '">填入</button>' +
      '<button class="btn btn-xs btn-danger" data-tid="' + esc(t.id) + '">吊销</button>' +
      '</td></tr>';
  }

  async function onTokenClick(ev) {
    var btn = ev.target.closest ? ev.target.closest('button[data-tid]') : null;
    if (!btn) return;
    ev.stopPropagation();
    var tok = btn.getAttribute('data-fill');
    if (tok) {
      if ($('#ka-token')) $('#ka-token').value = tok;
      toast('已填入联调输入框', 'success');
      return;
    }
    btn.disabled = true;
    try {
      await api('/admin/api/tokens/' + btn.getAttribute('data-tid') + '/revoke', { method: 'POST', body: {} });
      toast('令牌已吊销', 'success');
      loadTokens();
    } catch (err) {
      toast(err.message || '吊销失败', 'error');
      btn.disabled = false;
    }
  }

  async function runKeepaliveAction(kind) {
    var token = $('#ka-token').value.trim();
    var host = $('#ka-result');
    var headers = token ? { Authorization: 'Bearer ' + token } : {};
    var res;
    try {
      if (kind === 'state') {
        res = await api('/api/v1/auth/token/state' + (token ? '?refresh_token=' + encodeURIComponent(token) : ''), { auth: false, headers: headers });
      } else if (kind === 'heartbeat') {
        res = await api('/api/v1/auth/heartbeat', { method: 'POST', auth: false, headers: headers, body: { devid: $('#ka-devid').value.trim(), refresh_token: token } });
      } else if (kind === 'refresh') {
        res = await api('/trpc.video_ucenter.auth_center.AuthCenter/RefreshToken', {
          method: 'POST', auth: false, headers: headers,
          body: { refresh_token: token, source: 0, refreshtype_mask: 3, refresh_type: 0, user_quick_login: false }
        });
      } else if (kind === 'autologin') {
        res = await api('/api/v1/auth/autologin', { method: 'POST', auth: false, headers: headers, body: { refresh_token: token } });
      } else if (kind === 'cast') {
        res = await api('/trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken?source_sence=cast&guid=' +
          encodeURIComponent($('#ka-guid').value.trim()), { auth: false, headers: headers });
      }
      host.innerHTML = '<pre class="code-block small">' + esc(JSON.stringify(res, null, 2)) + '</pre>';
    } catch (err) {
      host.innerHTML = errorNotice(err);
    }
  }

  /* ===================================================================== *
   * 页面 13：系统设置
   *
   * 所有默认值（新服务用户的设备数/解析次数/重置规则/有效期、后台账号口令策略、
   * 保活节奏、网关模式）都在这里，写库优先、环境变量兜底。
   * ===================================================================== */
  async function renderClientUpdates(view) {
    var seq = state.renderSeq, items = [], types = {};
    view.innerHTML = pageHead('客户端更新', '按客户端独立发布最新版本，保存后更新检测接口立即生效',
      '<button class="btn btn-sm btn-ghost" id="updates-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<section class="card"><div class="card-head"><div><h2>版本与更新地址</h2><p class="card-sub">支持 Android 手机、TV、iOS、桌面端、Web 及自定义客户端类型</p></div>' +
      '<button class="btn btn-primary" id="updates-create">新增客户端配置</button></div><div id="updates-host"></div></section>' +
      '<div class="notice" style="margin-top:16px">' + icon('info') + '<div>客户端检测接口：<code>GET /api/v1/app/update/check?client_type=android&amp;version=1.0.0&amp;version_code=1</code>' +
      '<p class="hint">未配置或已关闭的客户端返回无更新。版本号按数字分段比较；同版本下用构建号识别更新，不提示降级。</p></div></div>' ;
    var host = view.querySelector('#updates-host');
    async function load() {
      try {
        var data = await api('/admin/api/client-updates');
        if (!isLive(seq)) return;
        items = data.items; types = data.client_types;
        host.innerHTML = items.length ? '<div class="table-scroll"><table class="table"><thead><tr><th>客户端</th><th>最新版本</th><th>构建号</th><th>更新地址</th><th>状态</th><th>更新时间</th><th>操作</th></tr></thead><tbody>' +
          items.map(function (item) {
            return '<tr><td><strong>' + esc(item.client_name) + '</strong><div class="hint mono">' + esc(item.client_type) + '</div></td><td class="mono">' + esc(item.latest_version || '—') + '</td><td>' +
              (item.latest_version_code || '按版本号') + '</td><td>' + (item.update_url ? '<a href="' + esc(item.update_url) + '" target="_blank" rel="noopener noreferrer" style="display:block;max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + esc(item.update_url) + '">' + esc(item.update_url) + '</a>' : '—') +
              '</td><td>' + badge(item.enabled ? '已开启' : '已关闭', item.enabled ? 'green' : 'gray', true) + '</td><td class="nowrap">' + fmtTime(item.updated_at) + '</td><td class="nowrap">' +
              '<button class="btn btn-xs" data-update-edit="' + esc(item.client_type) + '">编辑</button> ' +
              '<button class="btn btn-xs" data-update-toggle="' + esc(item.client_type) + '">' + (item.enabled ? '关闭' : '开启') + '</button> ' +
              '<button class="btn btn-xs btn-danger" data-update-delete="' + esc(item.client_type) + '">删除</button></td></tr>';
          }).join('') + '</tbody></table></div>' : '<div class="card-body"><p class="hint">暂无配置。新增客户端版本和更新地址后，该客户端即可通过接口检测更新。</p></div>';
      } catch (err) { if (isLive(seq)) host.innerHTML = '<div class="card-body">' + errorNotice(err) + '</div>'; }
    }
    async function edit(item) {
      var value = item || {client_type:'android',latest_version:'',latest_version_code:0,update_url:'',release_notes:'',enabled:true};
      await formDialog({ title:item ? '编辑客户端更新' : '新增客户端更新',
        message:'客户端标识支持 android、tv、ios、windows、macos、linux、web 或自定义英文标识。版本号示例 1.2.3、1.2.3+18，更新地址支持下载链接或商店页面。',
        html:inputField('client_type', '客户端标识', value.client_type, 'list="update-client-types" pattern="[a-zA-Z][a-zA-Z0-9_-]{0,31}" maxlength="32" required' + (item ? ' disabled' : '')) +
          '<datalist id="update-client-types">' + Object.keys(types).map(function (key) { return '<option value="' + esc(key) + '">' + esc(types[key]) + '</option>'; }).join('') + '</datalist>' +
          '<div class="form-grid c2">' + inputField('latest_version', '最新版本号', value.latest_version, 'maxlength="80" placeholder="例如 1.2.3"') +
          inputField('latest_version_code', '最新构建号（0 按版本号）', value.latest_version_code, 'type="number" min="0" max="2147483647"') + '</div>' +
          inputField('update_url', '更新地址', value.update_url, 'type="url" maxlength="2000" placeholder="https://..."') +
          '<label class="field"><span class="label">更新说明（选填）</span><textarea class="input" name="release_notes" rows="3" maxlength="5000">' + esc(value.release_notes) + '</textarea></label>' +
          '<label class="field"><span class="label">更新检测开关</span><select class="select" name="enabled"><option value="1"' + (value.enabled ? ' selected' : '') + '>开启</option><option value="0"' + (!value.enabled ? ' selected' : '') + '>关闭</option></select></label>',
        save:async function (data) {
          var kind = item ? item.client_type : data.client_type; delete data.client_type;
          data.latest_version_code = data.latest_version_code || 0;
          await api('/admin/api/client-updates/' + encodeURIComponent(kind), {method:'PUT',body:data});
          await load(); toast('客户端更新配置已保存', 'success');
        }
      });
    }
    view.querySelector('#updates-create').addEventListener('click', function () { edit(); });
    view.querySelector('#updates-refresh').addEventListener('click', load);
    host.addEventListener('click', async function (event) {
      var button = event.target.closest('[data-update-edit],[data-update-toggle],[data-update-delete]');
      if (!button || button.disabled) return;
      var kind = button.dataset.updateEdit || button.dataset.updateToggle || button.dataset.updateDelete;
      var item = items.find(function (entry) { return entry.client_type === kind; });
      if (!item) return;
      button.disabled = true;
      try {
        if (button.hasAttribute('data-update-edit')) await edit(item);
        else if (button.hasAttribute('data-update-toggle')) {
          await api('/admin/api/client-updates/' + encodeURIComponent(kind), {method:'PATCH',body:{enabled:item.enabled ? 0 : 1}}); await load();
        } else if (await confirmDialog({title:'删除客户端更新配置',message:'删除 ' + item.client_name + ' 的更新配置后，此客户端将返回无更新。',confirmText:'删除',danger:true})) {
          await api('/admin/api/client-updates/' + encodeURIComponent(kind), {method:'DELETE'}); await load();
        }
      } catch (err) { toast(err.message, 'error'); }
      finally { button.disabled = false; }
    });
    await load();
  }

  function settingsField(item) {
    var id = 'set-' + item.key;
    if (item.type === 'select') {
      var opts = item.choices.map(function (c) {
        return '<option value="' + esc(c) + '"' + (c === item.value ? ' selected' : '') + '>' + esc(settingsChoiceLabel(item.key, c, item)) + '</option>';
      }).join('');
      return '<label class="field"><span class="label">' + esc(item.label) +
        (item.restart ? ' ' + badge('需重启', 'amber', true) : '') + '</span>' +
        '<select class="select" id="' + id + '" data-key="' + esc(item.key) + '" data-setting-type="select">' + opts + '</select>' +
        settingsMeta(item) + '</label>';
    }
    return '<label class="field"><span class="label">' + esc(item.label) +
      (item.restart ? ' ' + badge('需重启', 'amber', true) : '') + '</span>' +
      '<input class="input" id="' + id + '" type="' + (item.type === 'int' ? 'number' : item.type === 'password' ? 'password' : 'text') + '"' +
      (item.type === 'int' ? ' min="' + (item.minimum == null ? 0 : item.minimum) + '"' + (item.maximum == null ? '' : ' max="' + item.maximum + '"') : ' autocomplete="off"') +
      (item.max_length ? ' maxlength="' + item.max_length + '"' : '') +
      ' data-key="' + esc(item.key) + '" data-setting-type="' + esc(item.type) + '" value="' + esc(item.value) + '">' +
      settingsMeta(item) + '</label>';
  }

  function settingsChoiceLabel(key, value, item) {
    var map = {
      app_default_quota_reset: { daily: '每天重置', weekly: '每周重置', monthly: '每月重置' },
      app_oauth_default_quota_reset: { daily: '每天重置', weekly: '每周重置', monthly: '每月重置' },
      gateway_mode: {
        vip_only: 'vip_only（免费内容+免费清晰度直连；会员内容与会员清晰度走后台）',
        all: 'all（全部走后台，连不上就什么都看不了）'
      },
    };
    // 服务端下发的 choice_labels 优先（文案以接口为准，前端只兜底）
    var fromApi = (item && item.choice_labels) || {};
    return fromApi[value] || (map[key] || {})[value] || value;
  }

  function settingsMeta(item) {
    var src = item.source === 'override'
      ? badge('已自定义', 'blue', true)
      : badge('默认', 'gray', true);
    return '<span class="hint" style="margin-top:6px">' + src + ' <span>' + esc(item.hint || '') +
      '（默认 ' + esc(item.default === '' ? '未设置' : item.default) + '）</span></span>';
  }

  async function renderSettings(view) {
    view.innerHTML = pageHead('系统设置', '按功能切换标签，各类设置单独保存',
      '<button class="btn btn-sm btn-ghost" id="set-refresh">' + icon('refresh', 'sm') + '刷新</button>') +
      '<div id="set-host">' + skeletonTable(4) + '</div>';
    $('#set-refresh').addEventListener('click', function () { loadSettings(true); });
    await loadSettings();
  }

  async function loadSettings(withToast, drafts) {
    var host = $('#set-host');
    if (!host) return;
    var seq = state.renderSeq;
    var d;
    try {
      d = await api('/admin/api/system-settings');
    } catch (err) {
      if (host.isConnected && isLive(seq)) host.innerHTML = '<div class="card"><div class="card-body">' + errorNotice(err) + '</div></div>';
      return;
    }
    if (!host.isConnected || !isLive(seq)) return;
    SETTINGS = d;
    if (withToast) toast('设置已刷新', 'success');
    var eff = d.effective || {};
    host.innerHTML =
      '<div class="notice" style="margin-bottom:14px">' + icon('info') +
      '<div><strong>生效中：网关模式 <code>' + esc(eff.gateway_mode || '—') + '</code> · 自动保活 <code>' +
      (eff.keepalive_enabled ? '开启' : '关闭') + '</code> · 模拟 App 版本 <code>' +
      esc(eff.app_version || '—') + '</code></strong>' +
      '<div class="hint" style="margin-top:5px">设置写库优先、环境变量兜底；容器重建不会丢，改完立即生效（标「需重启」的除外）。</div></div></div>' +
      '<div class="settings-tabs" role="tablist" aria-label="系统设置分类">' +
      (d.groups || []).map(function (g, index) {
        return '<button class="settings-tab" type="button" role="tab" id="set-tab-' + index + '" aria-controls="set-panel-' + index +
          '" aria-selected="false" tabindex="-1" data-settings-tab="' + esc(g.name) + '">' + esc(settingsTabLabel(g.name)) + '</button>';
      }).join('') + '</div>' +
      (d.groups || []).map(function (g, index) {
        return '<section class="card settings-panel" role="tabpanel" tabindex="0" id="set-panel-' + index + '" aria-labelledby="set-tab-' + index +
          '" data-settings-panel="' + esc(g.name) + '" hidden><div class="card-head"><div><h2>' + esc(g.name) + '</h2>' +
          '<p class="card-sub">' + esc(g.desc) + '</p></div></div><div class="card-body">' +
          settingsGroupFields(g) +
          '<div class="card-tools" style="margin-top:4px">' +
          '<button class="btn btn-sm btn-ghost" data-group-reset="' + esc(g.name) + '" data-keys="' +
          esc(g.items.map(function (i) { return i.key; }).join(',')) + '">恢复本组默认</button>' +
          '</div></div></section>';
      }).join('') +
      '<div class="card" style="margin-top:16px"><div class="card-body">' +
      '<div class="card-tools">' +
      '<button class="btn btn-primary" id="set-save">' + icon('check', 'sm') + '保存当前标签</button>' +
      '<button class="btn btn-ghost" id="set-reset-all">全部恢复默认</button>' +
      '<span class="hint">' + icon('info', 'sm') + '<span>仅保存当前标签；切换标签会保留尚未保存的填写内容。</span></span>' +
      '</div></div></div>';
    $('#set-save').addEventListener('click', function () { saveSettings(false); });
    $('#set-reset-all').addEventListener('click', function () { resetSettings(null); });
    $$('button[data-keys]', host).forEach(function (b) {
      b.addEventListener('click', function () {
        resetSettings(b.getAttribute('data-keys').split(','));
      });
    });
    var tabs = $$('[role="tab"]', host);
    tabs.forEach(function (button, index) {
      button.addEventListener('click', function () { activateSettingsTab(button.dataset.settingsTab, true); });
      button.addEventListener('keydown', function (event) {
        var next = event.key === 'ArrowRight' ? (index + 1) % tabs.length : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length :
          event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : -1;
        if (next < 0) return;
        event.preventDefault(); activateSettingsTab(tabs[next].dataset.settingsTab, true);
      });
    });
    Object.keys(drafts || {}).forEach(function (key) {
      var el = host.querySelector('#set-' + key);
      if (el) el.value = drafts[key];
    });
    var oauthSwitch = host.querySelector('#set-app_oauth_enabled');
    if (oauthSwitch) oauthSwitch.addEventListener('change', syncOAuthFields);
    var proxyTest = host.querySelector('#set-proxy-test');
    if (proxyTest) {
      proxyTest.addEventListener('click', testUpstreamProxy);
      host.querySelector('#set-upstream_proxy_type').addEventListener('change', syncUpstreamFields);
      host.querySelector('#set-relay-generate').addEventListener('click', function () {
        var bytes = new Uint8Array(32); crypto.getRandomValues(bytes);
        host.querySelector('#set-upstream_relay_token').value = Array.from(bytes, function (b) { return b.toString(16).padStart(2, '0'); }).join('');
        host.querySelector('#set-proxy-result').textContent = '新配对密钥已生成，请保存。仅新客户端配对需要使用，已配对客户端不受影响。';
      });
      host.querySelector('#set-relay-copy').addEventListener('click', async function () {
        var field = host.querySelector('#set-upstream_relay_token');
        if (!field.value) { toast('请先填写或生成配对密钥', 'warn'); return; }
        if (field.value === '********') { toast('请刷新页面后复制配对密钥', 'warn'); return; }
        try {
          await navigator.clipboard.writeText(field.value);
          toast('配对密钥已复制，请用于新客户端首次配对', 'success');
        } catch (err) { field.focus(); field.select(); toast('请按 Ctrl+C 复制密钥', 'info'); }
      });
      host.querySelector('#set-relay-status-refresh').addEventListener('click', refreshRelayStatus);
      host.querySelectorAll('[data-relay-platform]').forEach(function (button) {
        button.addEventListener('click', function () { downloadRelayPackage(button); });
      });
      host.querySelector('#set-upstream_proxy').addEventListener('input', function () {
        host.querySelector('#set-proxy-result').textContent = '';
      });
      syncUpstreamFields();
    }
    syncOAuthFields();
    activateSettingsTab(SETTINGS_TAB);
  }

  var SETTINGS = null;
  var SETTINGS_TAB = '';

  function settingsTabLabel(name) {
    return ({'注册方式与防重复注册':'注册限制', '妖火第三方授权登录':'第三方授权', '服务用户默认值':'用户默认配额',
      '用户配额上限':'配额上限', '后台账号策略':'后台账号', '账号池保活':'账号池保活', '服务开关':'网关服务'})[name] || name;
  }

  function settingsGroupFields(group) {
    if (group.items.some(function (item) { return item.key === 'upstream_proxy'; })) {
      return '<div class="form-grid">' + group.items.map(settingsField).join('') + '</div>' +
        '<div id="set-relay-tools" hidden><div class="card-tools">' +
        '<button class="btn btn-sm" type="button" id="set-relay-generate">生成配对密钥</button>' +
        '<button class="btn btn-sm" type="button" id="set-relay-copy">复制配对密钥</button>' +
        '<button class="btn btn-sm" type="button" data-relay-platform="windows-x64">下载 Windows x64 图形版</button>' +
        '<button class="btn btn-sm" type="button" data-relay-platform="linux-x64">下载 Linux x64 版</button>' +
        '<button class="btn btn-sm btn-ghost" type="button" id="set-relay-status-refresh">刷新节点状态</button></div>' +
        '<p class="hint">按系统下载并解压，无需安装 Python，当前访问域名和配对密钥自动写入配置。Windows 双击 tvk-relay.exe 后自动连接并驻留托盘；最小化和关闭窗口都进入托盘，右键托盘图标打开界面或退出。Linux x64 运行 sh start.sh。配对后自动保存独立认证，修改配对密钥不影响已有客户端。</p>' +
        '<details style="margin:12px 0"><summary>服务器反代如何修改（Nginx / 宝塔 / Docker）</summary>' +
        '<p class="hint">已有 HTTPS 反代到后台 18710 时，需在该域名的 HTTPS server { } 内另加以下 location，不要替换原有 location /。宝塔在该网站的配置文件中加入，保存后检查配置并重载。</p>' +
        '<pre>' + esc('location = /upstream-relay {\n    proxy_pass http://127.0.0.1:18711;\n    proxy_http_version 1.1;\n    proxy_set_header Upgrade $http_upgrade;\n    proxy_set_header Connection "upgrade";\n    proxy_set_header Host $host;\n    proxy_connect_timeout 10s;\n    proxy_read_timeout 120s;\n    proxy_send_timeout 120s;\n    proxy_buffering off;\n    proxy_cache off;\n}') + '</pre>' +
        '<p class="hint">宿主机 Nginx：Docker 转发端口需映射为 127.0.0.1:18711:18711，并重建容器。Nginx 也在 Docker 且同一网络时，将 proxy_pass 改为 http://tvk-replica:18711。端口已改过时使用实际端口。</p>' +
        '<p class="hint">检查并重载：nginx -t &amp;&amp; nginx -s reload。下载配置默认 WSS，客户端只填域名（默认 HTTPS/443），路径自动补齐。无 TLS 直连独立端口可明确填 ws://IP:18711；所有转发内容仍由程序加密，WSS 失败不自动降级。</p>' +
        '<p class="hint">Cloudflare 橙云使用 443，开启 WebSockets；此路径不要使用交互验证、登录跳转或缓存。默认每 15 秒心跳，断线自动重连；心跳不能延长普通业务 HTTP 请求的等待时间。</p></details>' +
        '<p class="hint" id="set-relay-status" role="status" aria-live="polite"></p><div id="set-relay-clients"></div></div>' +
        '<div class="card-tools"><button class="btn btn-sm" type="button" id="set-proxy-test">测试所选连接</button>' +
        '<span class="hint">测试当前所选路径，无需先保存，不使用失败回退；最长约 10 秒。</span></div>' +
        '<p class="hint" id="set-proxy-result" role="status" aria-live="polite"></p>';
    }
    var oauthSwitch = group.items.find(function (item) { return item.key === 'app_oauth_enabled'; });
    if (!oauthSwitch) return '<div class="form-grid c2">' + group.items.map(settingsField).join('') + '</div>';
    return settingsField(oauthSwitch) + '<p class="hint" data-oauth-status></p>' +
      '<fieldset class="settings-options" data-oauth-options aria-label="妖火授权配置"><div class="form-grid c2">' +
      group.items.filter(function (item) { return item !== oauthSwitch; }).map(settingsField).join('') + '</div></fieldset>';
  }

  function syncOAuthFields() {
    var host = $('#set-host');
    if (!host) return;
    var toggle = host.querySelector('#set-app_oauth_enabled');
    var options = host.querySelector('[data-oauth-options]');
    if (!toggle || !options) return;
    var enabled = toggle.value === '1';
    options.hidden = !enabled; options.disabled = !enabled;
    ['app_oauth_client_id', 'app_oauth_client_secret', 'app_oauth_redirect_uri'].forEach(function (key) {
      host.querySelector('#set-' + key).required = enabled;
    });
    host.querySelector('[data-oauth-status]').textContent = enabled ? '开启授权登录需填写 Client ID、Client Secret 和 HTTPS 回调地址。' :
      '授权登录已关闭，无需填写应用凭据。开启后可配置应用信息和授权用户默认配额。';
  }

  function activateSettingsTab(name, focus) {
    var host = $('#set-host');
    var tabs = host ? $$('[data-settings-tab]', host) : [];
    if (!tabs.length) return;
    var selected = tabs.find(function (button) { return button.dataset.settingsTab === name; }) || tabs[0];
    SETTINGS_TAB = selected.dataset.settingsTab;
    tabs.forEach(function (button) {
      var active = button === selected;
      button.setAttribute('aria-selected', active ? 'true' : 'false'); button.tabIndex = active ? 0 : -1;
      host.querySelector('#' + button.getAttribute('aria-controls')).hidden = !active;
    });
    if (focus) { selected.focus(); selected.scrollIntoView({block:'nearest',inline:'nearest'}); }
  }

  function collectSettings(scope) {
    var out = {};
    $$('[data-key]', scope).forEach(function (el) {
      if (el.matches(':disabled')) return;
      var key = el.getAttribute('data-key');
      var raw = el.value;
      out[key] = el.dataset.settingType === 'int' && raw !== '' ? Number(raw) : raw;
    });
    return out;
  }

  function syncUpstreamFields() {
    var kind = $('#set-upstream_proxy_type').value;
    ['upstream_proxy_mode', 'upstream_proxy', 'upstream_relay_token'].forEach(function (key) {
      var field = $('#set-' + key);
      var visible = key === 'upstream_proxy_mode' ? kind !== 'direct' : key === 'upstream_proxy' ? kind === 'ordinary' : kind === 'relay';
      field.closest('label').hidden = !visible;
      field.disabled = !visible;
      field.required = key === 'upstream_proxy' && kind === 'ordinary';
    });
    $('#set-relay-tools').hidden = kind !== 'relay';
    $('#set-proxy-result').textContent = '';
    if (kind === 'relay') refreshRelayStatus();
  }

  async function refreshRelayStatus() {
    var result = $('#set-relay-status');
    if (!result) return;
    result.textContent = '正在读取转发节点状态…';
    try {
      var d = await api('/admin/api/upstream-relay/status');
      if (!result.isConnected) return;
      var selected = d.selected_agent;
      var agent = (d.agents || []).find(function (item) { return item.agent_id === selected; });
      result.textContent = !d.listening ? '服务器转发监听未启动，请检查服务日志。' : agent ?
        selected + ' 在线 · ' + (agent.encryption ? agent.encryption + ' 加密 · ' : '') + '当前任务 ' + agent.pending + ' · WebSocket 会话 ' + agent.websockets +
        ' · 最近通信 ' + new Date(agent.last_seen * 1000).toLocaleTimeString('zh-CN', {hour12:false}) :
        '暂无在线程序 · 服务器监听端口 ' + d.port + '，请在云电脑界面填写服务器地址和配对密钥后连接。';
      var clientsHost = $('#set-relay-clients');
      var online = new Set((d.agents || []).map(function (item) { return item.agent_id; }));
      clientsHost.innerHTML = (d.clients || []).map(function (client) {
        return '<div class="card-tools"><span>' + esc(client.agent_id) + ' · ' +
          (client.revoked_at ? '已撤销' : online.has(client.agent_id) ? '已配对 · 在线' : '已配对 · 离线') + '</span>' +
          (client.revoked_at ? '<button class="btn btn-sm btn-danger" type="button" data-delete-client="' + esc(client.agent_id) + '">删除记录</button>' :
            '<button class="btn btn-sm btn-ghost" type="button" data-revoke-client="' + esc(client.agent_id) + '">撤销认证</button>') + '</div>';
      }).join('');
      clientsHost.querySelectorAll('[data-revoke-client]').forEach(function (button) {
        button.addEventListener('click', async function () {
          if (!confirm('撤销此客户端认证并断开连接？重新连接需使用当前配对密钥重新配对。')) return;
          button.disabled = true;
          try {
            await api('/admin/api/upstream-relay/clients/' + encodeURIComponent(button.dataset.revokeClient), {method:'DELETE'});
            toast('客户端认证已撤销', 'success');
            refreshRelayStatus();
          } catch (err) { toast(err.message || '撤销失败', 'error'); button.disabled = false; }
        });
      });
      clientsHost.querySelectorAll('[data-delete-client]').forEach(function (button) {
        button.addEventListener('click', async function () {
          if (!confirm('删除此已撤销的配对记录？删除后重新连接仍需使用当前配对密钥重新配对。')) return;
          button.disabled = true;
          try {
            await api('/admin/api/upstream-relay/clients/' + encodeURIComponent(button.dataset.deleteClient) + '/record', {method:'DELETE'});
            toast('配对记录已删除', 'success');
            refreshRelayStatus();
          } catch (err) { toast(err.message || '删除失败', 'error'); button.disabled = false; }
        });
      });
    } catch (err) { if (result.isConnected) result.textContent = err.message || '读取状态失败'; }
  }

  async function downloadRelayPackage(button) {
    var platform = button.dataset.relayPlatform;
    var baseline = {};
    (SETTINGS.groups || []).forEach(function (group) { group.items.forEach(function (item) { baseline[item.key] = String(item.value); }); });
    var fields = $$('[data-key]', $('#set-upstream_proxy_type').closest('section'));
    if (fields.some(function (field) { return !field.disabled && field.value !== baseline[field.dataset.key]; })) {
      toast('请先保存当前上游代理配置，再下载程序包', 'warn'); return;
    }
    button.disabled = true;
    try {
      var response = await fetch('/admin/api/upstream-relay/package?platform=' + encodeURIComponent(platform), {method:'POST',
        headers:{Authorization:'Bearer ' + state.token, 'Content-Type':'application/json'}, body:JSON.stringify({server:window.location.origin})});
      if (!response.ok) { var failure = await response.json(); throw new Error(failure.msg || '下载失败'); }
      var blob = await response.blob(), url = URL.createObjectURL(blob), link = document.createElement('a');
      link.href = url; link.download = 'tvk-relay-' + platform + '.zip'; document.body.appendChild(link); link.click(); link.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
      toast(platform === 'windows-x64' ? 'Windows 版已下载，域名和配对密钥已预填；启动后在托盘查看' : 'Linux x64 版已下载，域名和配对密钥已预填，解压后运行 sh start.sh', 'success');
    } catch (err) { toast(err.message || '下载失败', 'error'); }
    finally { button.disabled = false; }
  }

  async function testUpstreamProxy() {
    var input = $('#set-upstream_proxy'), button = $('#set-proxy-test'), result = $('#set-proxy-result');
    var kind = $('#set-upstream_proxy_type').value;
    if (kind === 'ordinary' && !input.value.trim()) { result.textContent = '请先填写代理地址再测试'; input.focus(); return; }
    var values = {upstream_proxy_type:kind, upstream_proxy:input.value.trim()};
    button.disabled = true;
    result.textContent = '正在通过所选路径连接上游，请稍候…';
    try {
      var d = await api('/admin/api/system-settings/test-proxy', {method:'POST', body:values, timeout:15000});
      if (result.isConnected) {
        result.textContent = d.msg + ' · 耗时 ' + d.latency_ms + ' ms';
        toast(d.msg, 'success');
      }
    } catch (err) {
      if (result.isConnected) {
        result.textContent = (err.message || '代理测试失败') +
          (err.body && err.body.latency_ms != null ? ' · 耗时 ' + err.body.latency_ms + ' ms' : '');
        toast(err.message || '代理测试失败', 'error');
      }
    } finally { button.disabled = false; }
  }

  function settingsDrafts(excludedKeys) {
    var baseline = {}, drafts = {};
    (SETTINGS && SETTINGS.groups || []).forEach(function (group) {
      group.items.forEach(function (item) { baseline[item.key] = String(item.value); });
    });
    $$('#set-host [data-key]').forEach(function (el) {
      var key = el.dataset.key;
      if (excludedKeys.indexOf(key) < 0 && el.value !== baseline[key]) drafts[key] = el.value;
    });
    return drafts;
  }

  async function saveSettings() {
    var panel = $('#set-host [role="tabpanel"]:not([hidden])');
    if (!panel) return;
    var invalid = $$('[data-key]', panel).find(function (el) { return !el.matches(':disabled') && !el.checkValidity(); });
    if (invalid) { invalid.reportValidity(); return; }
    var keys = $$('[data-key]', panel).map(function (el) { return el.dataset.key; });
    var btn = $('#set-save');
    if (btn) btn.disabled = true;
    try {
      var d = await api('/admin/api/system-settings', { method: 'PATCH', body: { values: collectSettings(panel) } });
      toast(d.msg || '设置已保存', d.restart && d.restart.length ? 'warn' : 'success');
      await loadSettings(false, settingsDrafts(keys));
    } catch (err) {
      toast(err.message || '保存失败', 'error');
    }
    if (btn) btn.disabled = false;
  }

  async function resetSettings(keys) {
    var ok = await confirmDialog({
      title: keys ? '恢复本组默认' : '全部恢复默认',
      message: keys ? '这些设置项会回到环境变量/代码默认值。确认？' : '所有系统设置都会回到默认值。确认？',
      confirmText: '恢复', danger: true
    });
    if (!ok) return;
    try {
      var d = await api('/admin/api/system-settings/reset', { method: 'POST', body: { keys: keys || undefined } });
      toast(d.msg || '已恢复默认', 'success');
      await loadSettings(false, keys ? settingsDrafts(keys) : {});
    } catch (err) {
      toast(err.message || '恢复失败', 'error');
    }
  }

  /* ===================================================================== *
   * 启动
   * ===================================================================== */
  function init() {
    watchAdminAutofill();
    buildNav();
    startClock();
    wireGlobal();
    var saved = '';
    try { saved = localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { saved = ''; }
    if (saved) {
      state.token = saved;
      try { state.username = localStorage.getItem(USER_KEY) || 'admin'; } catch (e) { state.username = 'admin'; }
      enterApp();
    } else {
      showLogin();
    }
  }

  init();
})();
