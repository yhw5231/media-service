/* 服务用户绑定组件：后台和独立用户页面共用，凭据与管理员会话分开保存。 */
(function () {
  'use strict';

  function mount(root) {
    root.innerHTML = '<div class="binding-notice notice" data-bind="notice" role="status" aria-live="polite" hidden></div>' +
      '<div class="stack"><section class="card"><div class="card-body">' +
      '<div data-bind="auth"><form data-bind="login"><h2>服务用户登录</h2><p class="hint">登录或注册服务用户账号后绑定设备。</p>' +
      '<label class="field"><span class="label">用户名</span><input class="input" data-bind="username" autocomplete="username" required></label>' +
      '<label class="field"><span class="label">密码</span><input class="input" data-bind="password" type="password" autocomplete="current-password" required></label>' +
      '<button class="btn btn-primary" data-bind="login-submit">登录</button></form>' +
      '<details class="membership-history" data-bind="registration" hidden><summary>注册新账号</summary><form data-bind="register">' +
      '<label class="field"><span class="label">用户名</span><input class="input" data-bind="register-username" pattern="[A-Za-z0-9_.-]{3,32}" minlength="3" maxlength="32" autocomplete="username" required></label>' +
      '<label class="field"><span class="label">密码（至少 6 位）</span><input class="input" data-bind="register-password" type="password" minlength="6" autocomplete="new-password" required></label>' +
      '<label class="field"><span class="label" data-bind="register-code-label">注册码 / 兑换码（选填）</span><input class="input" data-bind="register-code" maxlength="80" autocomplete="off"></label>' +
      '<button class="btn btn-primary" data-bind="register-submit">注册并登录</button></form></details>' +
      '<div class="membership-history" data-bind="oauth" hidden><label class="field"><span class="label" data-bind="oauth-code-label">首次授权注册的注册码 / 兑换码（选填）</span>' +
      '<input class="input" data-bind="oauth-code" maxlength="80" autocomplete="off"></label>' +
      '<button class="btn btn-primary" type="button" data-bind="oauth-submit">妖火授权登录</button><p class="hint" data-bind="oauth-hint"></p></div></div>' +
      '<div data-bind="account" hidden><h2 data-bind="name"></h2><p class="hint" data-bind="quota"></p>' +
      '<button class="btn btn-ghost" data-bind="logout" type="button">退出服务用户账号</button></div></div></section>' +
      '<section class="card" data-bind="pending" hidden><div class="card-head"><h2>待授权设备</h2><span class="hint" data-bind="pending-count"></span></div><div class="card-body">' +
      '<p class="hint">同一局域网内的客户端发起解析时会自动出现在这里（每 5 秒刷新），点「授权」即可绑定到当前账号。跨网络时，请用客户端报错里显示的 8 位激活码。</p>' +
      '<div class="binding-devices" data-bind="pending-list"></div></div></section>' +
      '<section class="card"><div class="card-head"><h2>输入匹配码 / 激活码</h2></div><div class="card-body">' +
      '<form data-bind="form"><label class="field"><span class="label">匹配码 / 激活码</span>' +
      '<input class="input binding-code" data-bind="code" maxlength="8" minlength="8" placeholder="8 位匹配码或激活码" autocomplete="off" required></label>' +
      '<label class="field"><span class="label">设备名称</span><input class="input" data-bind="device-name" placeholder="例如：客厅电视"></label>' +
      '<button class="btn btn-primary" data-bind="submit" disabled>绑定设备</button>' +
      '<p class="hint">匹配码 30 分钟内有效，只能绑定一次。绑定不扣解析次数；绑定后请返回客户端继续解析。</p></form>' +
      '<div class="binding-devices" data-bind="devices"></div></div></section>' +
      '<section class="card" data-bind="membership" hidden><div class="card-head"><h2>我的积分与套餐</h2></div><div class="card-body">' +
      '<p class="membership-summary" data-bind="summary"></p>' +
      '<form data-bind="redeem"><label class="field"><span class="label">兑换码（积分充值 / 套餐开通 / 设备与解析增量）</span><input class="input" data-bind="redeem-code" maxlength="80" autocomplete="off" required></label>' +
      '<button class="btn btn-primary" data-bind="redeem-submit">兑换</button></form>' +
      '<form class="membership-history" data-bind="purchase"><label class="field"><span class="label">选择订阅套餐</span><select class="select" data-bind="plans" required></select></label>' +
      '<p class="hint membership-summary" data-bind="plan-detail"></p><p class="hint">确认后扣除积分，套餐设备数和解析次数分别替换注册免费基础额度，套餐基础解析用量重置；兑换码设备与各周期解析增量继续叠加并保留用量。有效期在原到期时间上叠加，已到期从当前时间起算。永久账号将转为套餐有效期。</p>' +
      '<button class="btn btn-primary" data-bind="purchase-submit">确认积分购买 / 续期</button></form>' +
      '<div class="membership-history"><h3>积分流水</h3><div data-bind="ledger"></div><div class="card-tools"><button class="btn btn-sm" data-bind="ledger-prev">上一页</button><span class="hint" data-bind="ledger-page"></span><button class="btn btn-sm" data-bind="ledger-next">下一页</button></div></div>' +
      '<div class="membership-history"><h3>套餐开通记录</h3><div data-bind="subscriptions"></div><div class="card-tools"><button class="btn btn-sm" data-bind="subscriptions-prev">上一页</button><span class="hint" data-bind="subscriptions-page"></span><button class="btn btn-sm" data-bind="subscriptions-next">下一页</button></div></div>' +
      '</div></section></div>';

    var q = function (name) { return root.querySelector('[data-bind="' + name + '"]'); };
    var token = sessionStorage.getItem('tvk_user_token') || '';
    var registrationDevice = '';
    try { registrationDevice = localStorage.getItem('tvk_registration_device') || ''; } catch (e) {}
    if (!registrationDevice) {
      registrationDevice = 'web_' + Array.from(crypto.getRandomValues(new Uint8Array(24)), function (n) { return n.toString(16).padStart(2, '0'); }).join('');
      try { localStorage.setItem('tvk_registration_device', registrationDevice); } catch (e) {}
    }
    var user = null;
    var busy = false;
    var active = true;
    var pendingTimer = null;
    var controller = new AbortController();
    var plans = [], walletPage = 1, subscriptionPage = 1, walletTotal = 0, subscriptionTotal = 0, pendingPurchase = null;
    function note(message) {
      if (!active) return;
      q('notice').textContent = message;
      q('notice').hidden = !message;
    }
    function syncButtons() {
      q('submit').disabled = busy || !user || user.state !== 'active' || user.parse_quota.remaining <= 0;
      q('login-submit').disabled = busy;
      q('register-submit').disabled = busy;
      q('oauth-submit').disabled = busy;
      q('logout').disabled = busy;
      root.querySelectorAll('[data-unbind]').forEach(function (button) { button.disabled = busy; });
      q('redeem-submit').disabled = busy || !user;
      q('purchase-submit').disabled = busy || !user || !plans.length;
      q('ledger-prev').disabled = busy || walletPage <= 1;
      q('ledger-next').disabled = busy || walletPage * 10 >= walletTotal;
      q('subscriptions-prev').disabled = busy || subscriptionPage <= 1;
      q('subscriptions-next').disabled = busy || subscriptionPage * 10 >= subscriptionTotal;
    }
    function clearSession() {
      token = '';
      user = null;
      sessionStorage.removeItem('tvk_user_token');
      q('login').hidden = false;
      q('auth').hidden = false;
      q('account').hidden = true;
      q('devices').replaceChildren();
      q('pending').hidden = true;
      q('pending-list').replaceChildren();
      q('pending-count').textContent = '';
      if (pendingTimer) { clearInterval(pendingTimer); pendingTimer = null; }
      q('membership').hidden = true;
      plans = []; pendingPurchase = null; walletPage = subscriptionPage = 1;
      q('redeem-code').value = '';
      syncButtons();
    }
    async function api(path, body, method) {
      var headers = {};
      if (token) headers.Authorization = 'Bearer ' + token;
      if (body) headers['Content-Type'] = 'application/json';
      var response = await fetch(path, {
        method: method || 'POST', headers: headers,
        body: body ? JSON.stringify(body) : undefined, signal: controller.signal
      });
      var data = await response.json();
      if (!response.ok || data.code) {
        if (response.status === 401 && active) clearSession();
        throw new Error(data.msg || '请求失败');
      }
      return data;
    }
    function action(fn) {
      return async function (event) {
        if (event) event.preventDefault();
        if (busy || !active) return;
        busy = true;
        note('');
        syncButtons();
        try { await fn(); }
        catch (error) { if (active) note(error.message); }
        finally { busy = false; if (active) syncButtons(); }
      };
    }
    async function refresh() {
      var data = await api('/api/v1/app/me', null, 'GET');
      if (!active) return;
      user = data.user;
      q('login').hidden = true;
      q('auth').hidden = true;
      q('account').hidden = false;
      q('name').textContent = user.username;
      var quota = user.parse_quota;
      var deviceQuota = user.quota || {};
      var overDevice = !deviceQuota.unlimited && deviceQuota.used_devices > deviceQuota.max_devices;
      var deviceLabel = deviceQuota.unlimited ? '不限（已授权 ' + deviceQuota.used_devices + ' 台）' :
        deviceQuota.used_devices + ' / ' + deviceQuota.max_devices + ' 台' + (overDevice ? '（已超出上限，已有设备仍可用，暂不能新增）' : '');
      var buckets = quota.buckets || [];
      var activeBuckets = buckets.filter(function (b) { return b.limit > 0 || b.used > 0; });
      var bucketBrief = activeBuckets.map(function (b) { return b.label + ' ' + b.remaining + '/' + b.limit; }).join(' · ');
      q('quota').textContent = '设备授权 ' + deviceLabel + '；剩余解析次数 ' + quota.remaining + ' / ' + quota.limit +
        (bucketBrief ? '（' + bucketBrief + '）' : '');
      var baseDevice = deviceQuota.base_max_devices === 0 ? '不限' : (deviceQuota.base_max_devices || 0) + ' 台';
      var deviceDetail = (deviceQuota.base_source === 'plan' ? '套餐基础 ' : '注册免费基础 ') + baseDevice +
        ' + 兑换增量 ' + (deviceQuota.bonus_devices || 0) + ' 台';
      q('summary').textContent = '积分余额：' + user.points + '\n当前套餐：' + (user.subscription ? user.subscription.plan.name : '未订阅') +
        '\n设备授权：' + deviceLabel + '（' + deviceDetail + '）' +
        '\n解析总额度：' + quota.limit + ' 次（剩余 ' + quota.remaining + ' 次，扣减顺序：日 → 周 → 月）' +
        '\n' + (activeBuckets.length ? activeBuckets.map(function (b) {
          return b.label + '：' + b.limit + ' 次（基础 ' + b.base_limit + ' + 兑换增量 ' + b.bonus_limit + '，已用 ' + b.used + '，剩余 ' + b.remaining + '）';
        }).join('\n') : '解析分桶：暂无解析额度') +
        '\n账号到期：' + (user.expire_at ? date(user.expire_at) : '永久') + (user.state === 'expired' ? '（已到期，可在下方购买或兑换续期）' : '');
      q('membership').hidden = false;
      q('devices').replaceChildren.apply(q('devices'), user.devices.map(function (device) {
        var row = document.createElement('div');
        row.className = 'binding-device';
        var label = document.createElement('span');
        label.textContent = (device.name || device.device_id) + ' · ' + (device.status === 1 ? '已授权' : '已撤销');
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-sm btn-ghost';
        button.setAttribute('data-unbind', '');
        button.textContent = '解绑';
        button.addEventListener('click', action(async function () {
          await api('/api/v1/app/devices/' + device.id, null, 'DELETE');
          await refresh();
          note('设备已解绑');
        }));
        row.append(label, button);
        return row;
      }));
      q('pending').hidden = user.state !== 'active';
      if (user.state === 'active') { await refreshPending(); startPendingPolling(); }
      else if (pendingTimer) { clearInterval(pendingTimer); pendingTimer = null; }
      await refreshMembership();
      syncButtons();
    }
    async function refreshPending() {
      if (!user || user.state !== 'active') return;
      var data = await api('/api/v1/app/pending-devices', null, 'GET');
      if (!active) return;
      var items = data.items || [];
      q('pending-count').textContent = items.length ? items.length + ' 台待授权' : '暂无';
      q('pending-list').replaceChildren.apply(q('pending-list'), items.map(function (item) {
        var row = document.createElement('div');
        row.className = 'binding-device';
        var label = document.createElement('span');
        var who = item.source === 'ip' ? '按 IP 识别' : String(item.device_id || '').slice(0, 12);
        label.textContent = (item.ip || '未知 IP') + ' · ' + who +
          (item.model ? ' · ' + item.model : '') +
          ' · 最近 ' + date(item.last_seen) + ' · 激活码 ' + item.code;
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-sm btn-primary';
        button.textContent = '授权';
        button.addEventListener('click', action(async function () {
          await api('/api/v1/app/pending-devices/' + item.id + '/bind', { device_name: '' });
          await refresh();
          note('设备已授权，请返回客户端继续解析');
        }));
        row.append(label, button);
        return row;
      }));
    }
    function startPendingPolling() {
      if (pendingTimer) return;
      pendingTimer = setInterval(function () {
        if (!active || !user || busy) return;
        refreshPending().catch(function () {});
      }, 5000);
    }
    function date(ts) { return new Date(ts * 1000).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false}); }
    function lines(host, values) {
      var nodes = values.map(function (value) {
        var row = document.createElement('p'); row.className = 'hint membership-summary'; row.textContent = value; return row;
      });
      host.replaceChildren.apply(host, nodes);
    }
    function planDetail() {
      var plan = plans.find(function (p) { return String(p.id) === q('plans').value; });
      q('plan-detail').textContent = plan ? (plan.description ? plan.description + '\n' : '') + plan.duration_days + ' 天 · ' +
        (plan.max_devices || '不限') + ' 台设备 · ' + plan.parse_limit + ' 次/' + ({daily:'天',weekly:'周',monthly:'月'})[plan.quota_reset] + ' · ' + plan.price_points + ' 积分' : '暂无上架套餐，请联系管理员。';
    }
    async function refreshMembership() {
      var results = await Promise.all([api('/api/v1/app/plans', null, 'GET'),
        api('/api/v1/app/wallet?page=' + walletPage + '&size=10', null, 'GET'),
        api('/api/v1/app/subscriptions?page=' + subscriptionPage + '&size=10', null, 'GET')]);
      if (!active) return;
      plans = results[0].items;
      var selected = q('plans').value;
      q('plans').replaceChildren.apply(q('plans'), plans.map(function (p) {
        var option = document.createElement('option'); option.value = p.id; option.textContent = p.name + ' · ' + p.price_points + ' 积分 / ' + p.duration_days + ' 天'; return option;
      }));
      if (plans.some(function (p) { return String(p.id) === selected; })) q('plans').value = selected;
      planDetail();
      var wallet = results[1], subscriptions = results[2];
      walletTotal = wallet.total; subscriptionTotal = subscriptions.total;
      lines(q('ledger'), wallet.items.length ? wallet.items.map(function (r) { return date(r.created_at) + ' · ' + (r.amount > 0 ? '+' : '') + r.amount + ' · 余额 ' + r.balance + '\n' + r.remark; }) : ['暂无积分流水']);
      lines(q('subscriptions'), subscriptions.items.length ? subscriptions.items.map(function (r) { return r.plan.name + ' · ' + ({admin:'管理员开通',points:'积分购买',code:'兑换码'})[r.source] + ' · 实付 ' + r.points_paid + ' 积分\n' + date(r.start_at) + ' 开通 → ' + date(r.expire_at) + ' 到期'; }) : ['暂无开通记录']);
      q('ledger-page').textContent = walletPage + ' / ' + Math.max(1, Math.ceil(walletTotal / 10));
      q('subscriptions-page').textContent = subscriptionPage + ' / ' + Math.max(1, Math.ceil(subscriptionTotal / 10));
      syncButtons();
    }
    q('plans').addEventListener('change', function () { pendingPurchase = null; planDetail(); });
    q('redeem').addEventListener('submit', action(async function () {
      var redeemed = await api('/api/v1/app/redeem', {code:q('redeem-code').value});
      if (!active) return;
      q('redeem-code').value = ''; walletPage = subscriptionPage = 1;
      await refresh();
      var redeemedInfo = redeemed.data || {};
      var capped = redeemedInfo.kind === 'quota' && redeemedInfo.warnings && redeemedInfo.warnings.length;
      note(capped ? (redeemed.msg || '兑换成功；' + redeemedInfo.warnings.join('；')) :
        redeemedInfo.kind === 'quota' ? '兑换成功，账号设备数和解析次数已增加' : '兑换成功，账号权益已更新');
    }));
    q('purchase').addEventListener('submit', action(async function () {
      var id = q('plans').value;
      if (!id) return;
      if (!pendingPurchase || pendingPurchase.plan_id !== id) {
        pendingPurchase = {plan_id:id,request_id:Array.from(crypto.getRandomValues(new Uint8Array(16)), function (n) {return n.toString(16).padStart(2,'0');}).join('')};
      }
      await api('/api/v1/app/subscriptions', pendingPurchase);
      walletPage = subscriptionPage = 1;
      await refresh(); pendingPurchase = null; note('套餐购买 / 续期成功');
    }));
    [['ledger-prev',-1],['ledger-next',1],['subscriptions-prev',-1],['subscriptions-next',1]].forEach(function (item) {
      q(item[0]).addEventListener('click', action(async function () {
        if (item[0].indexOf('ledger') === 0) walletPage += item[1]; else subscriptionPage += item[1];
        await refreshMembership();
      }));
    });
    q('login').addEventListener('submit', action(async function () {
      var data = await api('/api/v1/app/login', { username: q('username').value, password: q('password').value });
      if (!active) return;
      token = data.token;
      sessionStorage.setItem('tvk_user_token', token);
      q('password').value = '';
      await refresh();
      note('已登录：同局域网内的未授权设备会自动出现在上方，也可以直接输入激活码');
    }));
    q('register').addEventListener('submit', action(async function () {
      var data = await api('/api/v1/app/register', { username:q('register-username').value,
        password:q('register-password').value, registration_code:q('register-code').value.trim(),
        device_id:registrationDevice, device_name:'用户中心浏览器', platform:'web' });
      if (!active) return;
      token = data.token; sessionStorage.setItem('tvk_user_token', token);
      q('register-password').value = ''; q('register-code').value = '';
      await refresh(); note(data.msg || '注册成功');
    }));
    q('oauth-submit').addEventListener('click', action(async function () {
      var data = await api('/api/v1/app/oauth/yaohuo/start', {
        registration_code:q('oauth-code').value.trim(), device_id:registrationDevice,
        device_name:'用户中心浏览器', platform:'web' });
      if (active) window.location.assign(data.authorization_url);
    }));
    q('form').addEventListener('submit', action(async function () {
      if (!user || user.parse_quota.remaining <= 0) return;
      await api('/api/v1/app/bind', { code: q('code').value.trim().toUpperCase(), device_name: q('device-name').value });
      if (!active) return;
      q('code').value = '';
      await refresh();
      note('设备绑定成功，请返回客户端继续解析');
    }));
    q('logout').addEventListener('click', action(async function () {
      try { await api('/api/v1/app/logout', {}); }
      finally { if (active) { clearSession(); note('已退出服务用户账号'); } }
    }));
    async function initialize() {
      try {
        var config = await api('/api/v1/app/auth-config', null, 'GET');
        if (!active) return;
        q('registration').hidden = !config.normal_register_enabled;
        q('register-code').required = config.registration_code_required;
        q('register-code-label').textContent = '注册码 / 兑换码（' + (config.registration_code_required ? '必填' : '选填') + '）';
        q('oauth').hidden = !config.oauth_enabled;
        q('oauth-code-label').hidden = !config.oauth_register_enabled;
        q('oauth-code').hidden = !config.oauth_register_enabled;
        q('oauth-hint').textContent = !config.oauth_register_enabled ? '仅限已关联的妖火账号登录，第三方注册已关闭。' :
          (config.registration_code_required ? '首次授权注册需填写注册码；已有账号可直接授权登录。' : '首次授权将自动创建账号，已有账号直接登录。');
      } catch (err) { if (active) note(err.message); }
      var fragment = new URLSearchParams(window.location.hash.slice(1)), pendingNotice = '';
      if (window.location.pathname === '/bind' && (fragment.has('oauth_ticket') || fragment.has('oauth_error'))) {
        history.replaceState(null, '', window.location.pathname + window.location.search);
        if (fragment.has('oauth_error')) { note(fragment.get('oauth_error')); return; }
        var data = await api('/api/v1/app/oauth/yaohuo/exchange', {ticket:fragment.get('oauth_ticket')});
        if (!active) return;
        token = data.token; sessionStorage.setItem('tvk_user_token', token);
        if (data.msg && data.msg !== '授权登录成功') pendingNotice = data.msg;
      }
      if (token) await refresh();
      if (pendingNotice) note(pendingNotice);
    }
    action(initialize)();
    return function () {
      active = false;
      controller.abort();
      if (pendingTimer) { clearInterval(pendingTimer); pendingTimer = null; }
    };
  }

  window.TVKDeviceBinding = { mount: mount };
  var standalone = document.querySelector('[data-device-binding]');
  if (standalone) mount(standalone);
})();
