'use strict';
(() => {
  const $ = sel => document.querySelector(sel);
  const home = $('#home'), pages = $('#pages');
  const motion = window.ElainaMotion;
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
    ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[c]);
  let seq = 0, toastId, model, embedded, section = 0, tab = 0;
  const calls = new Map(), stack = [];
  const labels = ['消息','统计','联系人','插件'], icons = ['message','bars','person','plugins'];
  const contactTabs = [
    ['full_access','全量群','暂无全量群'], ['remark','备注','暂无群备注'],
    ['group','群聊','今天还没有群聊消息'], ['user','私聊','今天还没有私聊消息']
  ];
  const contactPageSize = 50;

  function initGroups(p) {
    p.assign ||= {};
    if (!Array.isArray(p.groups) || !p.groups.length) p.groups = ['未分组'];
    if (p.groupVersion===2) return;
    // Only old installs had preset slots. Keep renamed slots, slots with assigned IDs
    // (even if the friend is absent today), and every group created by the user.
    const old = ['特别关心','我的账号','同学','朋友','网友','嘿壳好友','二次元好友','科技好友'];
    if (p.groups.length>old.length) {
      const used = new Set(Object.values(p.assign)), positions = new Map(), names = [];
      p.groups.forEach((name,i) => {
        if (name===old[i] && !used.has(i)) return;
        positions.set(i,names.length);
        if (i===p.groups.length-1 && name==='暂未排列' && !names.includes('未分组')) name='未分组';
        names.push(name);
      });
      for (const [id,i] of Object.entries(p.assign)) if (positions.has(i)) p.assign[id] = positions.get(i);
      p.groups = names;
    }
    p.groupVersion = 2;
  }

  function updateBottomInset() {
    const bottom = Elaina.bottomInset() / devicePixelRatio;
    document.documentElement.style.setProperty('--system-bottom', bottom + 'px');
  }
  addEventListener('resize', updateBottomInset);
  updateBottomInset();

  window.receive = (key, json) => {
    const ticket = calls.get(key);
    calls.delete(key);
    if (!ticket) return;
    try {
      const r = JSON.parse(json);
      if (r.ok) ticket.resolve(r.data);
      else ticket.reject(Object.assign(new Error(r.message || '请求失败'),{status:r.status}));
    } catch (e) { ticket.reject(e); }
  };
  function call(action, args={}) {
    return new Promise((resolve,reject) => {
      calls.set(++seq,{resolve,reject});
      Elaina.call(seq,action,JSON.stringify(args));
    });
  }
  function toast(text) {
    const box = $('#toast');
    box.textContent = text;
    box.hidden = false;
    clearTimeout(toastId);
    toastId = setTimeout(() => box.hidden = true,2600);
  }
  function run(fn) {
    return (...args) => Promise.resolve().then(() => fn(...args)).catch(e => {
      if (!e.stale && e.status !== 401) toast(e.message);
    });
  }
  function barStyle() {
    const chat = !!pages.querySelector('.ec-chat');
    const top = pages.lastElementChild?.firstElementChild;
    const surface = top?.matches('.sheet,.bot-picker,.ec-shade') ? 'sheet' :
      top?.matches('.ec-preview,.ec-player') ? 'media' : 'page';
    document.body.classList.toggle('talking',chat);
    Elaina.bars(chat,!stack.length && section===0,surface);
    home.setAttribute('aria-hidden',String(!!stack.length));
  }
  function pushPage(html,close,chat) {
    resetSwipe();
    closeDialogSwipe();
    $('#toast').hidden = true;
    document.activeElement?.blur();
    const el = document.createElement('div');
    el.className = 'layer';
    el.innerHTML = html;
    const under = pages.lastElementChild || home;
    under.setAttribute('aria-hidden','true');
    pages.append(el);
    stack.push({el,close,chatKey:chat && ref(chat)});
    barStyle();
    motion.show(el,under);
    return el;
  }
  function pop(animate=true) {
    resetSwipe();
    const last = stack.pop();
    if (!last) return;
    const state = animate && motion.capture(last.el);
    last.el.remove();
    last.close?.();
    if (stack.length) stack[stack.length-1].el.removeAttribute('aria-hidden');
    barStyle();
    if (animate) motion.hide(last.el,pages.lastElementChild || home,state);
    resumeFeed();
  }
  function clearPages() {
    motion.reset();
    while (stack.length) pop(false);
  }
  // A private conversation can sit above a group and its member list.
  function openChatKey(end=stack.length) {
    while (end>0) {
      const key = stack[--end].chatKey;
      if (key) return key;
    }
    return '';
  }
  function back() {
    if (embedded) { embedded.control('back'); return true; }
    if (!stack.length) {
      if (closeDialogSwipe()) return true;
      if (section && model?.ready) { go(0); return true; }
      return false;
    }
    const {el,chatKey} = stack[stack.length-1];
    if (el.dismissOverlay?.()) return true;
    pop();
    if (chatKey && model?.bot) {
      model.justRead.add(chatKey);
      run(refresh)();
      if (section===2) run(loadContacts)();
    }
    return true;
  }
  // Keep the real previous layer mounted. A tab switch only needs a temporary
  // view of Messages because the four tabs share the same DOM container.
  let swipe;
  function resetSwipe() {
    const s = swipe;
    swipe = null;
    releaseSwipe(s);
  }
  function releaseSwipe(s) {
    resumeFeed();
    if (!s?.shade) return;
    clearTimeout(s.timer);
    s.layer.removeEventListener('transitionend',s.finish);
    s.shade.remove();
    s.shell.classList.remove('chat-sliding','chat-settling','return-home','swipe-closing');
    s.layer.classList.remove('slide-front');
    if (s.layer.isConnected) s.layer.style.transform = '';
    if (s.under) {
      s.under.style.transform = '';
      s.under.classList.remove('slide-under');
      if (s.tab) s.under.remove();
    }
    if (s.layer.isConnected && s.layer.hasPointerCapture(s.id)) s.layer.releasePointerCapture(s.id);
  }
  function finishOrCancelSwipe() {
    if (swipe?.finish) swipe.finish();
    else resetSwipe();
  }
  function beginSwipe(s) {
    // Take over at the visible edge if a finger catches a page still sliding in.
    s.startX = Math.max(0,s.layer.getBoundingClientRect().left);
    motion.reset();
    s.width = s.layer.offsetWidth;
    if (s.tab) {
      const preview = document.createElement('div');
      preview.className = 'home-preview';
      preview.setAttribute('aria-hidden','true');
      const rows = model.bot ? messageRows() : null;
      s.html = header(0)+'<div class="home-content">'+(rows ? messages(rows) : noBot())+'</div>';
      preview.innerHTML = s.html+bottomNav(0);
      updateNavBadge(preview);
      const feed = preview.querySelector('.scroll');
      feed.id = 'preview-feed';
      if (rows) renderMessages(feed,rows);
      s.shell.prepend(preview);
      feed.scrollTop = model.positions[0];
      s.under = preview;
    } else if (s.page===s.layer && !s.layer.matches('.sheet-wrap,.ec-overlay,.ec-action-layer')) {
      s.under = s.toHome ? home : s.layer.previousElementSibling || home;
    }
    s.under?.classList.add('slide-under');
    s.shade = document.createElement('div');
    s.shade.className = 'chat-shade';
    s.shell.append(s.shade);
    s.shell.classList.add('chat-sliding');
    if (s.toHome) s.shell.classList.add('return-home');
    s.layer.classList.add('slide-front');
  }
  function slide(s,x) {
    const offset = Math.max(0,Math.min(s.width,x));
    s.layer.style.transform = 'translate3d('+offset+'px,0,0)';
    if (s.under) s.under.style.transform = 'translate3d('+((offset-s.width)*.20)+'px,0,0)';
    s.shade.style.opacity = String((s.under ? .16 : 0)*(1-offset/s.width));
  }
  function settleSwipe(close) {
    const s = swipe;
    if (!s?.shade) return resetSwipe();
    if (s.finish) return;
    s.finish = event => {
      if (swipe!==s || (event && (event.target!==s.layer || event.propertyName!=='transform'))) return;
      // Pop while the outgoing page is still offscreen. Clearing its transform
      // first can show the old page again when WebView drops the compositor layer.
      swipe = null;
      try {
        if (!close || !s.layer.isConnected || (s.tab ? stack.length || section!==s.tab : pages.lastElementChild!==s.page)) return;
        if (s.tab) {
          // Reuse the visible list, including its loaded images and scroll position.
          model.positions[section] = $('#feed')?.scrollTop || 0;
          section = 0;
          const feed = s.under.querySelector('.scroll');
          home.replaceChildren(...s.under.childNodes);
          if (model.bot) feed.id = 'feed';
          model.rendered = s.html;
          feed.scrollTop = model.positions[0];
          barStyle();
        } else {
          back();
          if (s.toHome) clearPages(); // A chat opened via search still goes directly home.
        }
      } finally {
        releaseSwipe(s);
      }
    };
    if ((close && s.startX+s.dx>=s.width-1) || matchMedia('(prefers-reduced-motion: reduce)').matches) return s.finish();
    s.layer.getBoundingClientRect();
    s.shell.classList.add('chat-settling');
    s.shell.classList.toggle('swipe-closing',close);
    slide(s,close ? s.width : 0);
    s.layer.addEventListener('transitionend',s.finish);
    s.timer = setTimeout(s.finish,230);
  }
  document.addEventListener('pointerdown',e => {
    // A new touch belongs to the page now visible under the finger, even if
    // the previous transitionend is still queued.
    if (swipe?.finish) swipe.finish();
    if (swipe) {
      if (swipe.id!==e.pointerId) resetSwipe();
      return;
    }
    if (embedded || !e.isPrimary || e.button!==0 || (e.pointerType && e.pointerType!=='touch')) return;
    const page = pages.lastElementChild || (section && model?.ready ? home : null);
    const layer = page?.querySelector('.ec-at-picker') || page;
    if (!layer?.contains(e.target) || e.target.closest('input,textarea,select,video,[contenteditable],.ec-compose,pre,.ec-table,.ec-tex-math,.ec-preview.zoomed,.dialog-swipe')) return;
    swipe = {id:e.pointerId,layer,page,shell:pages.parentElement,x:e.clientX,y:e.clientY,
      toHome:!!layer.querySelector('.ec-chat') && !openChatKey(stack.length-1),tab:layer===home?section:0,
      start:e.timeStamp,last:e.timeStamp,dx:0,speed:0};
  },true);
  document.addEventListener('pointermove',e => {
    const s = swipe;
    if (!s || s.finish || s.id!==e.pointerId) return;
    const dx = e.clientX-s.x, dy = e.clientY-s.y;
    if (!s.shade) {
      if (Math.hypot(dx,dy)<12) return;
      if (dx<Math.abs(dy)*1.35 || e.timeStamp-s.start>440) return resetSwipe();
      beginSwipe(s);
      if (e.isTrusted && !s.layer.querySelector('.ec-preview')) s.layer.setPointerCapture(s.id);
    }
    const elapsed = e.timeStamp-s.last;
    if (elapsed>0) s.speed = (dx-s.dx)/elapsed;
    s.dx = dx;
    s.last = e.timeStamp;
    slide(s,s.startX+dx);
  },{capture:true,passive:true});
  document.addEventListener('pointerup',e => {
    const s = swipe;
    if (!s || s.finish || s.id!==e.pointerId) return;
    if (!s.shade) return resetSwipe();
    const speed = e.timeStamp-s.last<100 ? s.speed : 0;
    settleSwipe(speed>-.5 && (s.dx>=s.width/3 || (s.dx>=48 && speed>.7)));
  },true);
  document.addEventListener('pointercancel',e => {
    if (swipe?.id===e.pointerId) settleSwipe(false);
  },true);
  document.addEventListener('click',e => {
    if (swipe?.shade) { e.preventDefault(); e.stopPropagation(); }
  },true);
  window.addEventListener('blur',finishOrCancelSwipe);
  window.addEventListener('resize',finishOrCancelSwipe);
  document.addEventListener('visibilitychange',finishOrCancelSwipe);

  function sheet(title, choices) {
    const el = pushPage(`<div class="sheet"><div class="sheet-title">${esc(title)}</div>
      ${choices.map(([name,,style=''],i) => `<button data-option="${i}" class="${style}">${esc(name)}</button>`).join('')}
      <button data-back>取消</button></div>`);
    el.classList.add('sheet-wrap');
    el.onclick = run(async e => {
      const btn = e.target.closest('button');
      if (!btn && e.target !== el) return;
      pop();
      if (btn?.hasAttribute('data-option')) await choices[Number(btn.dataset.option)][1]();
    });
  }
  async function api(path,body) {
    const scope = model;
    try {
      const data = await call('request',{id:scope.site.id,path,body});
      if (scope !== model) throw {stale:true};
      return data;
    } catch (error) {
      if (scope !== model) throw {stale:true};
      if (error.status === 401) {
        embedded?.control('dismiss');
        clearPages();
        model = null;
        showLogin(scope.site, '登录已过期，请重新输入密钥');
      }
      throw error;
    }
  }
  function avatar(item,size=88,actionLabel='') {
    const id = String(item.chat_id || item.appid || ''), name = item.nickname || item.name || id;
    let src = '';
    if (item.type === 'user' && model?.bot && id) {
      // 统一 ID 仍用于会话和成员操作，只有头像需要当前机器人的原始 OpenID。
      src = `https://q.qlogo.cn/qqapp/${encodeURIComponent(model.bot.appid)}/${encodeURIComponent(item.raw_user_id || id)}/0`;
    }
    else if (item.type === 'group') {
      const number = model?.prefs?.groupNumbers?.['g'+id] || item.group_qq;
      if (/^\d+$/.test(number || '')) src = `https://p.qlogo.cn/gh/${number}/${number}/100/`;
    }
    else if (item.avatar && /^https?:\/\/[a-z0-9.-]+\.(qq\.com|qpic\.cn|qlogo\.cn|gtimg\.cn|myqcloud\.com)\//i.test(item.avatar))
      src = item.avatar.replace(/^http:/,'https:');
    else if (item.robot_qq && /^\d+$/.test(item.robot_qq))
      src = `https://q1.qlogo.cn/g?b=qq&nk=${item.robot_qq}&s=100`;
    else if (!item.type) src = 'elaina.png';
    const box = `width:${size/100}rem;height:${size/100}rem`;
    const image = src ? `<img loading="lazy" src="${esc(src)}" alt="">` : '';
    if (item.type === 'group') {
      const tone = Array.from(String(name)).reduce((sum,c) => sum + c.codePointAt(0),0) % 5;
      return `<span class="face group-face" data-tone="${tone}" style="${box}">${icon('groupAvatar',size*.48,1.6)}${image}${ElainaGroup.avatarStatus(item)}</span>`;
    }
    const color = Array.from(id).reduce((n,c) => (n * 31 + c.charCodeAt(0)) % 7,0);
    const fallback = esc(Array.from(String(name))[0] || '');
    const tag = actionLabel ? 'button' : 'span';
    const action = actionLabel ? ' type="button" aria-label="'+esc(actionLabel)+'"' : '';
    return `<${tag}${action} class="face" data-c="${color}" style="${box};font-size:${size*.0042}rem">${fallback}${image}</${tag}>`;
  }
  document.addEventListener('error',e => {
    if (e.target.matches?.('.face img')) e.target.remove();
  },true);
  window.App = {api,esc,avatar,toast,pushPage,back,get bot(){return model?.bot;},
    openPrivateChat:(id,nickname) => onChat({type:'user',chat_id:id,nickname}),
    watchMessages:(chat,callback) => model.watchMessages(ref(chat),callback),
    get botNames(){return model?.botNames;},
    openLink:url => call('external',{url}),
    saveGroupFile:({url,filename,size}) => call('saveGroupFile',{url,filename,size}),
    playVoice:(ticket,source) => Elaina.playVoice(ticket,model?.site.id || '',source),
    copyId:value => call('copyId',{value}),
    copyText:value => call('copyText',{value}),
    groupChanged:(id,fields) => {
      if (!model) return;
      for (const row of [...model.groups,...model.chats,...contactRows()])
        if (row.type==='group' && String(row.chat_id)===String(id)) Object.assign(row,fields);
      const key = 'group.'+id, pinned = model.prefs.pinned;
      if (pinned[key]) {
        pinned[key] = pinProfile({...pinned[key],...fields});
        save();
      }
      render();
    },
    pickMedia:kind => call('pick',{kind}),mediaUrl:path => location.origin + '/sites/' + model.site.id + path};

  const titleBar = (title,right='') => `<div class="page-title">
    <button class="headbtn" aria-label="返回" data-do="back">${icon('back',48,4.5)}</button>
    <span class="grow cut">${esc(title)}</span>
    <button class="headbtn sky-action" data-do="right" ${right?'':'disabled'}>${right}</button></div>`;
  const blank = (msg,action='',button='',symbol='message') =>
    `<div class="empty">${icon(symbol,84,3.4)}<span>${esc(msg)}</span>${action?`<button class="inline-btn" data-do="${action}">${esc(button)}</button>`:''}</div>`;
  const listItem = (title,desc='',right='',action='',idx='') => `<button class="setting" data-do="${action}" data-idx="${idx}">
    <span class="grow"><span class="cut">${esc(title)}</span>${desc?`<span class="sub cut">${esc(desc)}</span>`:''}</span>${right}</button>`;
  const arrow = icon('arrow',34,3.8);
  const readyBot = b => b.enabled !== false && b.connection_type !== '-';
  const botStatus = b => !readyBot(b) ? '未启动' :
    b.connection_type==='Webhook' && (!b.connection_status || b.connection_status.endsWith('接收中')) ?
      'Webhook' : b.connection_status || (b.connected?'已连接':'未连接');
  function botNames(bot) {
    const names = new Map();
    const ids = Array.isArray(bot.bot_openids) ? bot.bot_openids : [];
    for (const id of [bot.bot_id,bot.union_openid,bot.robot_qq,bot.appid,...ids]) {
      if (id && bot.name) names.set(String(id),bot.name);
    }
    return names;
  }
  async function fetchBots() {
    const data = await api('/api/bots');
    if (!Array.isArray(data?.bots)) throw new Error('站点没有返回机器人列表');
    return data.bots.filter(b=>b?.appid).map(b=>({...b,appid:String(b.appid)}));
  }
  const current = () => model?.site?.id;

  function showLogin(site,warning='',overlay=false) {
    if (!overlay) ElainaLive.stop();
    const html = `<div class="page-title">${overlay ? `<button class="headbtn" aria-label="返回" data-do="back">${icon('back')}</button>`:''}</div>
      <div class="scroll"><div class="login-art"><span>✦</span><span>✦</span><img src="elaina.png" alt=""></div>
      <h1>Elaina</h1><p class="lead">${site?'重新登录 '+esc(site.name):'登录你的机器人站点'}</p>
      <form autocomplete="off">
        <label>${icon('pc',43)}<input name="url" type="text" inputmode="url" spellcheck="false" autocapitalize="off" placeholder="IP 地址或域名" aria-label="站点地址" required value="${esc(site?.url || '')}"></label>
        <label>${icon('lock',43)}<input name="password" type="password" autocomplete="off" placeholder="站点密钥（面板密码）" aria-label="站点密钥" required>
        <button type="button" aria-label="显示密钥" data-eye>${icon('hide',44)}</button></label>
        <div class="error" role="alert">${esc(warning)}</div>
        <button class="primary" type="submit">登录</button>
      </form>
      <span class="help">仅填 IP 时使用 5200 端口，可填写 IP:端口<br>HTTP 会明文传输密钥，公网请使用 HTTPS</span>
      ${overlay?'':'<button class="sites-link" data-do="sites" hidden>切换站点</button>'}</div>`;
    const page = overlay ? pushPage(html) : home;
    if (!overlay) {
      section = 0;
      barStyle();
      home.innerHTML = html;
      call('sites').then(({sites}) => {
        const btn = home.querySelector('.sites-link');
        if (btn) btn.hidden = !sites.length;
      });
    }
    page.classList.add('login');
    const form = page.querySelector('form'), eye = form.querySelector('[data-eye]');
    const password = form.elements.password, submit = form.querySelector('.primary');
    eye.onclick = () => {
      const display = password.type === 'password';
      password.type = display ? 'text':'password';
      eye.innerHTML = icon(display?'eye':'hide',44);
      eye.setAttribute('aria-label',display?'隐藏密钥':'显示密钥');
    };
    form.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      submit.textContent = '正在登录…';
      form.querySelector('.error').textContent = '';
      try {
        const signed = await call('login',{url:form.elements.url.value.trim(),password:password.value});
        password.value = '';
        if (form.isConnected) await enter(signed);
        else if (model) await call('select',{id:current()});
      } catch (err) {
        form.querySelector('.error').textContent = err.message;
        submit.disabled = false;
        submit.textContent = '登录';
      }
    };
  }

  function centerLink() {
    return `<button class="setting center-link" data-do="manage">
      <span class="sky-action">${icon('dashboard',46)}</span>
      <span class="grow">管理中心</span><span class="sub">Web 面板</span>${arrow}</button>`;
  }
  // Keep the app shell local. All administrative mutations are handled by the station's own SPA.
  const panelEntries = [
    ['messages','消息记录','message','#2096fa'],['statistics','可视统计','statistics','#12b791'],
    ['logs','全局日志','logs','#6987db'],['plugins','插件与模块','plugins','#658cff'],
    ['market','插件市场','market','#ff9944'],['database','数据库','database','#298fe8'],
    ['openapi','开放平台','openapi','#927bea'],['config','框架配置','config','#10b8ad'],
    ['update','框架更新','update','#47a0f5']
  ];
  function management() {
    const scope = model;
    if (!scope) return;
    const {site,bot} = scope;
    const page = pushPage(titleBar('管理中心',icon('refresh',42)) + `
      <div class="scroll">
        <section class="admin-card">
          <button class="admin-identity" data-do="sites">${avatar(bot || {name:'Elaina'},94)}
            <span class="grow"><strong class="cut">${esc(bot?.name || site.name)}</strong>
            <span class="sub cut">${esc(bot?site.name:site.url)}${bot?'  ·  '+esc(bot.appid):''}</span></span>
            <span class="admin-switch">切换 ${icon('arrow',26)}</span></button>
          <button class="admin-stats" data-route="statistics"></button>
          <button class="admin-web" data-route="">${icon('pc',43,4.5)}打开 Web 管理面板${icon('arrow',29)}</button>
        </section>
        <section class="admin-grid">${panelEntries.map(([route,label,glyph,color]) =>
          `<button data-route="${route}"><span style="color:${color}">${icon(glyph,57,4.2)}</span>${label}</button>`).join('')}</section>
        <div class="section"><button class="setting" data-route="tools"><span class="sky-action">${icon('config',44)}</span>
          <span class="grow">站点工具</span><span class="sub">机器人、环境与登录</span>${arrow}</button>
          <button class="setting" data-route="platform"><span class="sky-action">${icon('openapi',44)}</span>
          <span class="grow">开放平台工具</span><span class="sub">通知、授权与指令面板</span>${arrow}</button></div>
        <div class="admin-pages"></div>
        <div class="admin-status"></div>
      </div>`);
    page.classList.add('admin-center');
    const grid = page.querySelector('.admin-stats'), more = page.querySelector('.admin-pages');
    const status = page.querySelector('.admin-status'), reload = page.querySelector('[data-do="right"]');
    reload.setAttribute('aria-label','刷新管理中心');
    const metric = (title,value) => `<span><b>${value==null?'—':esc(Number(value).toLocaleString('zh-CN'))}</b>${title}</span>`;
    async function update() {
      reload.disabled = true;
      grid.innerHTML = metric('今日消息')+metric('活跃用户')+metric('好友')+metric('群聊');
      const suffix = '?appid='+encodeURIComponent(bot?.appid || '');
      const request = path => api(path).catch(() => null);
      const [custom,info,stats,totals] = await Promise.all([request('/api/web-pages'),request('/api/system/info'),
        bot && request('/api/statistics/core'+suffix), bot && request('/api/statistics/totals'+suffix)]);
      if (!page.isConnected || scope!==model) return;
      reload.disabled = false;
      if (info) model.info = info;
      grid.innerHTML = metric('今日消息',stats?.summary?.total_messages) + metric('活跃用户',stats?.active?.active_users)
        + metric('好友',totals?.total_friends) + metric('群聊',totals?.total_groups);
      const plugins = Array.isArray(custom?.pages) ? custom.pages.filter(p => p.key):[];
      more.innerHTML = plugins.length ? `<div class="section-name">插件与模块页面</div><div class="section">${plugins.map(p =>
        `<button class="setting" data-route="custom/${esc(p.key)}" data-label="${esc(p.label || p.key)}"><span class="sky-action">${icon(p.source==='module'?'module':'plugins',42)}</span>
        <span class="cut grow">${esc(p.label || p.key)}</span>${arrow}</button>`).join('')}</div>`:'';
      status.innerHTML = info ? `<div class="section-name">站点运行状态</div><div class="section">${device()}</div>` :
        '<div class="note">站点状态暂不可用，点击右上角重试</div>';
      if (!bot) grid.innerHTML = '<span>站点尚无运行中的机器人，可进入框架配置</span>';
    }
    page.onclick = run(async event => {
      const btn = event.target.closest('button');
      if (btn===reload) await update();
      else if (btn?.hasAttribute('data-route')) await openPanel(btn.dataset.route,true,btn.dataset.label);
    });
    run(update)();
  }
  window.panelTitle = (key,title) => {
    if (key === embedded?.key && title) embedded.title.textContent = title;
  };
  const botSubtitle = (bot,all) => all ? '全部机器人' : bot?.name || bot?.appid || '';
  async function openPanel(route='',reopen=false,label='') {
    const scope = model;
    if (!scope || scope.panelOpen || embedded) return;
    resetSwipe();
    motion.reset();
    scope.panelOpen = true;
    const allBots = section===1 && !reopen && route==='statistics' && scope.overview.filters.scope==='all';
    const name = label || panelEntries.find(p=>p[0]===route)?.[1] ||
      ({tools:'站点工具',platform:'开放平台工具'})[route] || 'Web 面板';
    const shell = $('#shell'), page = document.createElement('section');
    const sub = botSubtitle(scope.bot,allBots);
    page.id = 'embedded-panel';
    page.innerHTML = `<header class="panel-bar">
      <button class="headbtn" data-panel="back" aria-label="返回">${icon('back',43,4.5)}</button>
      <div class="grow"><span class="cut">${esc(name)}</span><small class="cut">${esc(sub)}</small></div>
      <button class="headbtn" data-panel="refresh" aria-label="刷新页面">${icon('refresh',43,4.5)}</button>
      <button class="headbtn" data-panel="more" aria-label="更多操作">${icon('more',47,5)}</button>
    </header><div class="panel-slot"><span class="wheel"></span>正在加载…</div>`;
    document.activeElement?.blur();
    shell.append(page);
    shell.classList.add('embedded');
    home.setAttribute('aria-hidden','false');
    const slot = page.querySelector('.panel-slot');
    const bounds = () => {
      const r = slot.getBoundingClientRect();
      return {width:innerWidth,left:r.left,top:r.top,right:Math.max(0,innerWidth-r.right),
        bottom:Math.max(0,innerHeight-r.bottom)};
    };
    let destination = null, result;
    const request = call('panel',{id:scope.site.id,route,allBots,bounds:bounds()});
    const key = seq;
    function control(command,index=null) {
      if (embedded?.key!==key) return;
      if (command!=='resize') destination=index;
      const arg = command==='resize'?JSON.stringify(bounds()):command==='more'?scope.site.url:'';
      Elaina.panelControl(key,command,arg);
    }
    embedded = {key,control,title:page.querySelector('.panel-bar .cut')};
    page.onclick = e => {
      const button = e.target.closest('button[data-panel]');
      if (button) control(button.dataset.panel);
    };
    const resize = () => control('resize');
    const observer = new ResizeObserver(resize);
    observer.observe(slot);
    addEventListener('resize',resize);
    try {
      result = await request;
    } finally {
      observer.disconnect();
      removeEventListener('resize',resize);
      embedded = null;
      scope.panelOpen = false;
      page.remove();
      shell.classList.remove('embedded');
      home.setAttribute('aria-hidden',String(!!stack.length));
      resumeFeed();
    }
    if (scope!==model) return;
    // Keep the original list, its filters and scroll offset mounted. Only an
    // actual bot change requires rebuilding the local user's working state.
    if (destination!==null) {
      clearPages();
      if (destination!==section) go(destination);
    }
    const selected = allBots ? '' : result?.appid;
    if (!selected || selected===scope.bot?.appid) {
      const bots = await fetchBots();
      if (scope!==model || embedded) return;
      scope.bots = bots;
      const active = scope.bots.find(b=>b.appid===scope.bot?.appid && readyBot(b));
      if (active || (!scope.bot && !scope.bots.some(readyBot))) {
        if (active) {
          Object.assign(scope.bot,active);
          scope.botNames = botNames(active);
        }
        if (section===3 && (route==='plugins' || route==='market')) run(scope.overview.load)(section,true);
        return;
      }
    }
    if (scope!==model || embedded) return;
    const previous = section;
    await enter(scope.site,selected,scope.overview.filters);
    if (!model?.ready || current()!==scope.site.id) return;
    if (previous && previous!==section) go(previous);
    if (reopen && destination===null) management();
  }

  function botList(quick=false) {
    return model.bots.map((b,i) => `<button class="setting" data-do="choose" data-idx="${i}" data-appid="${esc(b.appid)}"
      aria-current="${model.bot?.appid===b.appid}" ${quick && !readyBot(b)?'disabled':''}>
      ${avatar(b,83)}<span class="grow"><span class="cut">${esc(b.name || b.appid)}</span>
      <span class="sub cut">${esc(b.appid)} · ${esc(botStatus(b))}</span></span>
      ${model.bot?.appid === b.appid ? `<span class="active">${icon('check',44,5)}</span>`:''}</button>`).join('') ||
      blank('站点还没有机器人','retry','刷新','bot');
  }
  function showBotPicker() {
    const scope = model;
    const page = pushPage(`<section class="bot-picker" role="dialog" aria-modal="true" aria-label="切换机器人">
      <header>切换机器人<button data-do="back" aria-label="关闭">${icon('close',34,4.8)}</button></header>
      <div class="scroll">${botList(true)}</div></section>`);
    page.classList.add('sheet-wrap');
    page.onclick = e => { if (e.target===page) pop(); };
    const picker = page.firstElementChild;
    const list = picker.querySelector('.scroll');
    // Show cached rows immediately. Revalidate by AppID, since the station may
    // insert, reorder or stop a bot while this menu is open.
    picker.latest = fetchBots().then(bots => {
      if (!page.isConnected || scope!==model) return;
      const previous = botList(true);
      scope.bots = bots;
      const html = botList(true);
      if (previous!==html) list.innerHTML = html;
      return bots;
    }).catch(error => {
      if (page.isConnected) toast(error.message || '机器人列表更新失败');
    });
  }
  async function quickSwitch(picker,appid) {
    if (model.bot?.appid===appid) return pop();
    const bots = await picker.latest;
    if (!pages.contains(picker)) return;
    if (!bots) return toast('请重新长按头像获取机器人列表');
    if (!bots.some(b=>b.appid===appid && readyBot(b))) return toast('该机器人当前不可用');
    await enter(model.site,appid,{...model.overview.filters,scope:'current'},bots);
  }
  async function sitesPage() {
    const {sites} = await call('sites');
    const page = pushPage(titleBar('站点与机器人','添加') +
      `<div class="scroll">${model?.bots ? `<div class="section">${centerLink()}</div><div class="section-name">当前站点的机器人</div><div class="section">${botList()}</div>` : ''}
        <div class="section-name">我的站点</div>
        <div class="section">${sites.map((s,i) => `<div class="snug">
          <button data-site="${i}"><span class="sky-action">${icon('pc',47)}</span>
            <span class="grow"><span class="cut" style="display:block">${esc(s.name)}</span>
            <span class="cut sub">${esc(s.url)}${s.authenticated?'':' · 请登录'}</span></span>
            ${current()===s.id ? `<span class="sky-action">${icon('check',40,5)}</span>`:''}</button>
          <button class="options" data-site-options="${i}" aria-label="站点选项">${icon('more',45)}</button></div>`).join('')}
          ${listItem('添加站点','',icon('plus',38),'add-site')}</div></div>`);
    page.onclick = run(async e => {
      const b = e.target.closest('button');
      if (!b) return;
      if (b.dataset.do === 'right') return showLogin(null,'',true);
      if (b.hasAttribute('data-site')) {
        const site = sites[b.dataset.site];
        if (!site.authenticated) return showLogin(site,'',true);
        await enter(await call('select',{id:site.id}));
      } else if (b.hasAttribute('data-site-options')) {
        const s = sites[b.dataset.siteOptions];
        sheet(s.name,[['修改站点名称',() => editField('站点名称',s.name,async name => {
          if (!name) throw new Error('请输入站点名称');
          const updated = await call('rename',{id:s.id,name});
          if (s.id === current()) { model.site = updated; render(); }
          clearPages();
          await sitesPage();
        })],['重新登录',() => showLogin(s,'',true)],['移除站点',() =>
          sheet('移除该站点并清除本机分组？',[['确认移除',() => removeSite(s),'danger']]),'danger']]);
      }
    });
  }
  async function removeSite(s) {
    const state = await call('remove',{id:s.id});
    for (const k of Object.keys(localStorage))
      if (k.startsWith('prefs.'+s.id+'.')) localStorage.removeItem(k);
    clearPages();
    if (current() === s.id || !model) await restore(state);
    else await sitesPage();
  }
  async function restore(state) {
    const active = state.sites.find(s => s.id === state.active);
    if (active?.authenticated) return enter(active);
    model = null;
    showLogin(active);
  }

  async function enter(site,preferred,filters,quickBots) {
    ElainaLive.stop();
    clearPages();
    // Keep the active dashboard when changing bots, but never reuse another bot's data.
    if (!quickBots) {
      section = isOverview() ? section : 0;
      tab = 0;
    }
    home.className = '';
    barStyle();
    const scope = model = {site,bots:[],chats:[],friends:[],groups:[],expanded:new Set(),
      contactLists:{},justRead:new Set(),
      more:{},dirReady:{},dirError:{},positions:[0,0,0,0],prefs:{},ready:false};
    home.innerHTML = `<div class="centered grow"><span class="wheel"></span>正在连接站点…</div>`;
    try {
      scope.bots = quickBots || await fetchBots();
      const bot = scope.bots.find(b => b.appid === (preferred || site.appid) && readyBot(b)) || scope.bots.find(readyBot);
      if (bot) {
        if (site.appid !== bot.appid) scope.site = await call('choose',{id:site.id,appid:bot.appid});
        if (scope !== model) return;
        scope.bot = bot;
        scope.botNames = botNames(bot);
        scope.prefKey = 'prefs.'+site.id+'.'+bot.appid;
        try { scope.prefs = JSON.parse(localStorage.getItem(scope.prefKey)) || {}; } catch (_) {}
      }
      scope.overview = createOverview({api:(...args)=>scope===model?api(...args):Promise.reject({stale:true}),esc,blank,bot:scope.bot,filters,
        groupNames:() => new Map([...scope.groups,...scope.chats].filter(c=>c.type==='group')
          .map(c=>[String(c.chat_id),c.remark || c.nickname || c.group_name])),
        changed:index => { if (model === scope && section === index) render(); }});
      const p = scope.prefs;
      initGroups(p);
      p.read = p.read || {};
      p.deleted ||= {};
      p.muted = p.muted || {};
      p.pinned = p.pinned || {};
      p.groupNumbers = p.groupNumbers || {};
      scope.ready = true;
      scope.loading = !!bot;
      render();
      if (isOverview()) run(scope.overview.load)(section);
      if (section===2) run(loadContacts)();
      if (bot) {
        scope.watchMessages = ElainaLive.start(scope.site,bot,livePreviews);
        run(refresh)();
        api('/api/system/info').then(info => { scope.info = info; render(); }).catch(() => {});
      }
    } catch (e) {
      if (model !== scope) return;
      home.innerHTML = `<div class="centered grow">${blank(e.message,'retry','重试','pc')}</div>
        <button class="load" data-do="sites">切换站点</button>`;
    }
  }
  function save() {
    if (model.prefKey) {
      try { localStorage.setItem(model.prefKey,JSON.stringify(model.prefs)); }
      catch (_) { toast('本地存储空间不足'); }
    }
  }
  const ref = item => item.type+'.'+item.chat_id;
  const stamp = item => item.last_date + ':' + item.last_id;
  // Keep a pinned conversation reachable beyond today's first page without caching messages.
  function pinProfile({type,chat_id,raw_user_id,nickname,group_qq,in_group,is_full_access,recv_msg_setting,allow_proactive_msg}) {
    return {type,chat_id,raw_user_id,nickname,group_qq,in_group,is_full_access,recv_msg_setting,allow_proactive_msg};
  }
  function togglePin(item) {
    const key = ref(item), pinned = model.prefs.pinned;
    delete model.prefs.deleted[key];
    if (pinned[key]) delete pinned[key];
    else pinned[key] = pinProfile(item);
    if (section!==0 || stack.length) toast(pinned[key]?'已置顶到消息列表':'已取消置顶');
    save();
    render();
    if (section===0 && pinned[key]) {
      home.querySelector(`.dialog-row[data-key="${CSS.escape(key)}"]`)?.scrollIntoView({block:'nearest'});
    }
  }
  function markRead(item) {
    const key = ref(item);
    if (item.last_time) model.prefs.read[key] = stamp(item);
    closeDialogSwipe();
    save();
    render();
  }
  function deleteDialog(item) {
    const key = ref(item), scope = model;
    const last = item.last_time ? stamp(item) : scope.prefs.read[key];
    sheet('从本机消息列表删除「'+(item.nickname || item.chat_id)+'」？聊天记录会保留，有新消息时会再次显示。',[
      ['确认删除',() => {
        if (scope!==model) return;
        const current = scope.chats.find(c=>ref(c)===key);
        if (current && stamp(current)!==last) return toast('已收到新消息，请重新确认');
        delete scope.prefs.pinned[key];
        if (last) scope.prefs.deleted[key] = scope.prefs.read[key] = last;
        save();
        render();
      },'danger']
    ]);
  }
  function unread(item) {
    const key = ref(item), seen = model.prefs.read[key];
    return !!item.last_time && !!seen && seen !== stamp(item) && openChatKey() !== key;
  }
  function chatPage(scope,type,page=1,search='',pageSize=100) {
    return api('/api/message/chats',{type,appid:scope.bot.appid,search,page,page_size:pageSize})
      .then(data => {
        // full_access and remark are directory filters. History and sending use group.
        const rows = data.chats.filter(c => String(c.appid) === scope.bot.appid)
          .map(c => ({...c,type:type==='user'?'user':'group',chat_id:String(c.chat_id)}));
        const total = Number(data.total) || rows.length;
        const pages = Math.max(1,Math.ceil(total/(Number(data.page_size) || pageSize)));
        const current = Math.max(1,Math.min(Number(data.page) || page,pages));
        return {rows,total,pages,page:current,hasMore:current<pages,indexing:data.indexing};
      });
  }
  function contactRows() {
    return Object.values(model.contactLists).flatMap(list => list.rows);
  }
  async function loadContacts(requested,attempt=0) {
    const scope = model, type = contactTabs[tab][0];
    if (!scope?.bot || section!==2) return;
    const previous = scope.contactLists[type] || {rows:[],page:1,pages:1};
    if (previous.busy || (previous.loading && !requested)) return;
    const page = requested || previous.page;
    if (page<1 || page>previous.pages) return;
    clearTimeout(previous.retry);
    // A tap can supersede a background refresh. A late response must not undo a page change.
    const list = scope.contactLists[type] = {...previous,loading:true,busy:!!requested,slow:false};
    const current = () => scope===model && scope.contactLists[type]===list;
    const visible = () => current() && section===2 && contactTabs[tab][0]===type;
    // Fast first loads go straight to the result. Refreshes keep the current page on screen.
    const hint = !list.loaded && setTimeout(() => {
      list.slow = true;
      if (visible()) render();
    },200);
    if (list.busy) render();
    try {
      // Each filter owns one server page. Never merge directory rows into the message feed.
      const data = await chatPage(scope,type,page,'',contactPageSize);
      if (!current()) return;
      list.error = '';
      if (data.indexing && !data.rows.length && list.rows.length && page===list.page) {
        list.indexing = true;
      } else {
        if (visible() && list.page!==data.page) resetContactsScroll();
        Object.assign(list,data,{loaded:true});
      }
      if (data.indexing && attempt<3) list.retry = setTimeout(() => {
        if (visible() && !document.hidden) run(loadContacts)(undefined,attempt+1);
      },1800);
    } catch (e) {
      list.error = e.message;
      list.failedPage = page;
    } finally {
      clearTimeout(hint);
      list.loading = list.busy = false;
      if (visible()) render();
    }
  }
  function resetContactsScroll() {
    const feed = $('#feed.contacts');
    if (feed) feed.scrollTop = Math.min(feed.scrollTop,feed.querySelector('.shortcuts').offsetHeight);
  }
  // Apply data immediately, but move rows only between gestures. A deferred
  // frame is resumed by the corresponding close/release, never by a busy loop.
  let homePointer;
  function feedBlocked() {
    return document.hidden || stack.length || model.panelOpen || swipe || openSwipe || homePointer!=null;
  }
  function resumeFeed() {
    const scope = model;
    if (!scope?.feedDirty || scope.feedFrame || feedBlocked()) return;
    scope.feedFrame = requestAnimationFrame(() => {
      scope.feedFrame = null;
      if (scope!==model || !scope.feedDirty || feedBlocked()) return;
      // Live previews don't change the toolbar, charts or contacts. Only a
      // first message can replace the empty state. A pending poll takes priority.
      const feed = section===0 && home.querySelector('#feed');
      if (scope.feedDirty==='refresh' || (section===0 && !feed?.dialogs?.size)) return render();
      scope.feedDirty = null;
      if (feed) renderMessages(feed,messageRows(),true);
      updateNavBadge(home);
    });
  }
  function queueFeed(change) {
    if (model.feedDirty!=='refresh') model.feedDirty = change;
    resumeFeed();
  }
  home.addEventListener('pointerdown',e => {
    if (e.isPrimary && e.button===0) homePointer = e.pointerId;
  },true);
  function releaseHome(e) {
    if (e.pointerId!=null && e.pointerId!==homePointer) return;
    homePointer = null;
    resumeFeed();
  }
  for (const event of ['pointerup','pointercancel','visibilitychange'])
    document.addEventListener(event,releaseHome,true);
  window.addEventListener('blur',releaseHome);

  function livePreviews(batch) {
    const scope = model, {read,pinned} = scope.prefs;
    const latest = new Map(), all = new Map(scope.chats.map(item=>[ref(item),item]));
    for (const m of batch) {
      const key = ref(m), old = latest.get(key) || all.get(key) || pinned[key];
      if (old?.last_time>m.timestamp) continue;
      const row = {...old,appid:m.appid,type:m.type,chat_id:m.chat_id,
        nickname:old?.nickname || (m.type==='user' && !m.is_self && m.nickname) || m.chat_id,
        last_id:m.id,last_date:m.timestamp.slice(0,10),last_time:m.timestamp,last_content:m.content.slice(0,240),
        liveUntil:m.received+30000};
      if (m.type==='user' && !m.is_self && m.raw_user_id) row.raw_user_id=m.raw_user_id;
      if (m.type==='group' && !m.is_self && !row.last_content && m.group_files?.length) row.last_content='[群文件]';
      // Move the most recent notification first even when timestamps share a second.
      latest.delete(key);
      latest.set(key,row);
      delete scope.prefs.deleted[key];
      if (key===openChatKey()) read[key]=stamp(row);
      else {
        // A refresh started on leaving the chat must not acknowledge a later push.
        scope.justRead.delete(key);
        read[key] ||= 'new';
      }
    }
    if (!latest.size) return;
    scope.chats = [...Array.from(latest.values()).reverse(),...scope.chats.filter(row=>!latest.has(ref(row)))]
      .sort((a,b)=>String(b.last_time).localeCompare(String(a.last_time)));
    queueFeed('preview');
  }
  function mergeChats(scope,rows,replace=false) {
    const now = Date.now();
    const all = new Map(scope.chats.filter(c=>!replace || c.liveUntil>now).map(item => [ref(item),item]));
    for (let item of rows) {
      const key = ref(item);
      const live = all.get(key);
      if (live?.liveUntil) {
        // A poll started before the push must not roll back its preview or unread state.
        const same = live.last_time===item.last_time && live.last_content===item.last_content;
        if (!same && live.liveUntil>now && item.last_time<=live.last_time) {
          const {last_id,last_date,last_time,last_content,liveUntil} = live;
          item = {...item,last_id,last_date,last_time,last_content,liveUntil};
        } else if (same) {
          for (const marks of [scope.prefs.read,scope.prefs.deleted])
            if (marks[key]===stamp(live)) marks[key]=stamp(item);
        }
      }
      all.set(key,item);
      if (item.last_time && scope.prefs.deleted[key]!==stamp(item)) delete scope.prefs.deleted[key];
      if (scope.prefs.pinned[key]) scope.prefs.pinned[key] = pinProfile(item);
    }
    scope.chats = Array.from(all.values()).sort((a,b) => String(b.last_time).localeCompare(String(a.last_time)));
  }
  async function refresh() {
    const scope = model;
    if (!scope?.bot || scope.fetching) return;
    scope.fetching = true;
    try {
      const [users,groups] = await Promise.all(['user','group'].map(t => chatPage(scope,t)));
      if (model !== scope) return;
      mergeChats(scope,[...users.rows,...groups.rows],!scope.paged);
      const read = scope.prefs.read;
      for (const chat of scope.chats) {
        const key = ref(chat);
        if (scope.justRead.has(key) || !read[key] && !scope.baseline) read[key] = stamp(chat);
        else if (!read[key]) read[key] = 'new';
      }
      scope.justRead.clear();
      scope.baseline = true;
      save();
      if (!scope.paged) scope.more = {user:users.hasMore?2:0,group:groups.hasMore?2:0};
      scope.indexing = users.indexing || groups.indexing;
      scope.error = '';
      if (scope.indexing && (scope.attempts || 0)<3) {
        scope.attempts = (scope.attempts || 0)+1;
        setTimeout(() => { if (model === scope && !document.hidden) run(refresh)(); },1800);
      }
    } catch (e) {
      if (model === scope) scope.error = e.message;
    } finally {
      const initial = scope.loading;
      scope.fetching = scope.loading = false;
      // Switching bots can immediately reopen management above the new home.
      if (model===scope) {
        if (initial) render();
        else queueFeed('refresh');
      }
    }
  }
  async function moreMessages() {
    const scope = model;
    if (scope.fetching) return;
    scope.fetching = true;
    try {
      for (const type of ['user','group']) {
        if (!scope.more[type]) continue;
        const data = await chatPage(scope,type,scope.more[type]);
        if (scope !== model) return;
        scope.paged = true;
        mergeChats(scope,data.rows);
        scope.more[type] = data.hasMore?data.page+1:0;
      }
      render();
    } finally { scope.fetching = false; }
  }
  async function directory() {
    const scope = model;
    if (!scope?.bot || scope.dirLoading || scope.dirDone) return;
    scope.dirLoading = true;
    scope.dirError = {};
    const redraw = () => { if (scope===model && section===2) render(); };
    redraw();
    try {
      const {databases} = await api('/api/database/list');
      const {appid} = scope.bot;
      const db = databases.find(d => String(d.appid)===appid && d.name==='data.db' && !d.mounted && !d.date);
      if (!db) throw new Error('站点暂无通讯录');
      // Count the full directory, never just the first 100 private conversations.
      await Promise.all(['user','group'].map(async type => {
        const users = type==='user', table = users?'members':'groups_users';
        const found = new Map();
        try {
          for (let page=1;scope===model;page++) {
            const {rows,total,page_size} = await api('/api/database/query',{path:db.path,table,page,page_size:200});
            for (const row of rows) {
              const id = String((users ? row.user_id : row.group_id) ?? '');
              if (!id || (!users && Number(row.in_group)===0)) continue;
              found.set(id,users ? {type,chat_id:id,nickname:id} :
                {...row,type,chat_id:id,nickname:row.group_name || id});
            }
            if (!rows.length || page*(page_size || rows.length)>=total) break;
          }
          if (scope!==model) return;
          const result = Array.from(found.values());
          scope[users?'friends':'groups'] = result;
          scope.dirReady[type] = true;
          redraw();
          if (!users) return;
          for (let i=0;i<result.length && scope===model;i+=500) {
            const chunk = result.slice(i,i+500);
            const names = await api('/api/message/nicknames',{user_ids:chunk.map(r=>r.chat_id),appid}).catch(()=>null);
            if (!names?.nicknames) break;
            for (const row of chunk) row.nickname = names.nicknames[row.chat_id] || row.chat_id;
          }
        } catch (e) { scope.dirError[type] = e.message; }
      }));
      scope.dirDone = !Object.keys(scope.dirError).length;
    } catch (e) { scope.dirError = {user:e.message,group:e.message}; }
    finally { scope.dirLoading = false; redraw(); }
  }
  function contacts(type) {
    const rows = type === 'group' ? model.groups:model.friends;
    const recent = model.chats.filter(c => c.type===type);
    if (!model.dirReady[type]) return recent;
    const index = new Map(recent.map(c => [c.chat_id,c]));
    return rows.map(r => ({...r,...index.get(r.chat_id)}));
  }
  function allRows() {
    const all = new Map(Object.entries(model.prefs.pinned));
    for (const item of [...contacts('user'),...contacts('group'),...contactRows(),...model.chats]) all.set(ref(item),item);
    return Array.from(all.values());
  }
  function onChat(item) {
    if (!item || !model.bot) return;
    const key = ref(item);
    delete model.prefs.deleted[key];
    const latest = model.chats.find(c => ref(c)===key);
    if (latest) {
      model.prefs.read[key] = stamp(latest);
      save();
      // The mounted home is visible beneath a back swipe, before the next poll.
      const entry = home.querySelector('#feed')?.dialogs?.get(key);
      if (entry) updateDialog(entry,latest);
      updateNavBadge(home);
    }
    window.openChat({...item,...latest});
  }

  const isOverview = () => section === 1 || section === 3;
  function header(index=section) {
    const {bot,error} = model;
    if (index===1 || index===3) {
      const name = section === 1 ? '可视统计' : '插件与模块';
      const all = section===1 && model.overview.filters.scope==='all';
      const sub = botSubtitle(bot,all);
      const busy = model.overview.loading(section);
      return `<header class="top overview-header"><button class="top-left" aria-label="切换站点或机器人，长按头像快速切换机器人" data-do="sites">
        <span class="top-face">${avatar(bot || {name:'Elaina'},76)}</span>
        <span class="grow"><span class="top-name">${name}${icon('arrow',24,5)}</span>
        <span class="cut">${esc(sub)}</span></span></button>
        <button class="top-plus" aria-label="刷新${name}" data-do="overview-refresh" ${busy?'disabled':''}>${icon('refresh',48,4.6)}</button></header>`;
    }
    const online = bot && !error && (bot.connected || bot.connection_type === 'Webhook');
    const net = Elaina.network();
    const status = error?'连接失败':online?'在线':'离线';
    const title = index || !bot ? esc(labels[index]) :
      `<span class="grow"><span class="top-name"><span class="cut">${esc(bot.name || bot.appid)}</span></span>
        <span class="top-status"><i class="online-light ${online?'':'offline'}"></i>${status}${net?' - '+esc(net):''}</span></span>`;
    return `<header class="top"><button class="top-left" aria-label="切换站点或机器人，长按头像快速切换机器人" data-do="sites">
      <span class="top-face">${avatar(bot || {name:'Elaina'},76)}</span>${title}</button>
      <button class="top-plus" aria-label="更多操作" data-do="plus">${index===2?icon('friend',45,5):icon('plus',48,4.6)}</button></header>`;
  }
  function bottomNav(index=section) {
    return `<nav class="nav">${labels.map((label,i) => {
      const selected = index===i;
      const glyph = icons[i] + (selected && (i===0 || i===2)?'On':'');
      return `<button data-do="section" data-idx="${i}" class="${selected?'current':''}" aria-current="${selected?'page':'false'}">
        <span>${icon(glyph,47,5.5)}</span>${label}</button>`;
    }).join('')}</nav>`;
  }
  function updateNavBadge(root) {
    const target = root.querySelector('.nav [data-idx="0"] > span');
    if (!target) return;
    const count = model.chats.filter(c => unread(c) && !model.prefs.muted[ref(c)]).length;
    const badge = target.querySelector('.badge');
    const text = count>99?'99+':String(count);
    if (!count) badge?.remove();
    else if (!badge) target.insertAdjacentHTML('beforeend','<b class="badge">'+text+'</b>');
    else if (badge.textContent!==text) badge.textContent = text;
  }
  function timeText(timestamp) {
    const s = String(timestamp || '');
    return s.match(/(?:^|[T ])(\d\d:\d\d)/)?.[1] || '';
  }
  function previewText(item) {
    const value = String(item.last_content || '').replace(/^\[Bot:[^\]]+\]\s*/,'');
    return (window.ElainaRich?.summary(value) || value)
      .replace(/(\[(?:图片|媒体|media|语音|视频|文件)\])\s*(?:\/api\/media\/|https?:\/\/)\S+/gi,'$1')
      .replace(/<https?:\/\/[^\s>]+>/g,'[图片]') || '[消息]';
  }
  function dialogRow(item) {
    const key = ref(item), muted = model.prefs.muted[key], pinned = model.prefs.pinned[key];
    const name = item.nickname || item.chat_id, action = pinned?'取消置顶':'置顶';
    return `<div class="dialog-swipe">
      <button class="dialog-row${pinned?' is-pinned':''}" data-do="chat" data-key="${esc(key)}">
      <span class="dialog-face">${avatar(item,113)}</span>
      <span class="dialog-meta"><span>
        <span class="dialog-title cut">${esc(name)}</span>
        ${pinned?`<span class="dialog-pin-mark" role="img" aria-label="已置顶">${icon('pin',32,4.5)}</span>`:''}
        <time></time></span>
        <span><span class="dialog-preview cut"></span>
        ${muted?`<span class="muted">${icon('mute',29,3.9)}</span>`:''}</span>
      </span></button>
      <button class="dialog-action dialog-pin" data-do="pin" data-key="${esc(key)}" aria-label="${action}${esc(name)}">${action}</button>
      <button class="dialog-action dialog-read" data-do="read" data-key="${esc(key)}">标为已读</button>
      <button class="dialog-action dialog-delete" data-do="delete-dialog" data-key="${esc(key)}">删除</button>
      </div>`;
  }
  // Only the timestamp, preview and badge change on most pushes. Leave the
  // original touch targets and the decoded avatar attached to the same row.
  function updateDialog(entry,item) {
    const {node} = entry, time = timeText(item.last_time);
    const preview = item.last_time ? previewText(item) : '点击查看聊天记录';
    if (entry.time!==time) {
      node.querySelector('time').textContent = time;
      entry.time = time;
    }
    if (entry.preview!==preview) {
      const text = node.querySelector('.dialog-preview');
      if (preview.startsWith('[@全体成员]'))
        text.innerHTML = '<span class="mention-all">[@全体成员] </span>'+esc(preview.substring(7));
      else text.textContent = preview;
      entry.preview = preview;
    }
    const show = unread(item);
    if (show!==!!entry.unread) {
      const face = node.querySelector('.dialog-face');
      if (show) face.insertAdjacentHTML('beforeend',`<i class="badge ${model.prefs.muted[ref(item)]?'quiet':''}">1</i>`);
      else face.querySelector('.badge')?.remove();
      entry.unread = show;
    }
  }
  function messageRows() {
    // Keep both sections in message time order. Live rows supersede saved profiles.
    const missing = new Map(Object.entries(model.prefs.pinned)), pinned = [], regular = [];
    for (const chat of model.chats) {
      if (model.prefs.deleted[ref(chat)]===stamp(chat)) continue;
      if (missing.delete(ref(chat))) pinned.push(chat);
      else regular.push(chat);
    }
    return [...pinned,...missing.values(),...regular];
  }
  function messages(rows) {
    const {loading,more,error,indexing} = model;
    return `<div class="scroll" id="feed">
      <button class="msg-search" data-do="search">${icon('search',34,4.5)}搜索</button>
      ${error?blank(error,'reload','重新连接','pc'):''}
      ${!rows.length && !error ? (loading || indexing?'<div class="note">正在同步消息…</div>':blank('今天还没有消息','to-contacts','查看联系人')):''}
      ${more.user || more.group?'<button class="load" data-do="more">加载更多会话</button>':''}
      </div>`;
  }
  function renderMessages(feed,rows,previewOnly=false) {
    feed.dialogs = syncRows(feed,feed.dialogs,rows,dialogRow,previewOnly);
    if (openSwipe && !openSwipe.isConnected) openSwipe = null;
  }
  function contactRow(item) {
    const key = esc(ref(item));
    const count = item.type==='group' && item.group_member_num ? ' ('+Number(item.group_member_num)+')':'';
    const name = item.nickname || item.chat_id;
    const detail = item.last_time ? previewText(item) :
      item.group_name && item.group_name!==name ? item.group_name :
      item.type==='group' && name!==item.chat_id ? item.chat_id : '';
    return `<div class="contact-row">
      <button class="contact-main" data-do="chat" data-key="${key}">${avatar(item,89)}
        <span class="grow"><span class="contact-name"><span class="cut">${esc(name)}</span>${count?`<span>${count}</span>`:''}</span>
        ${detail?`<span class="sub cut">${esc(detail)}</span>`:''}</span>
      </button>
      <button class="options" aria-label="联系人选项" data-do="options" data-key="${key}">${icon('more',44)}</button>
      </div>`;
  }
  function category(item) {
    const i = model.prefs.assign['u'+item.chat_id];
    return Number.isInteger(i) && i>=0 && i<model.prefs.groups.length-1 ? i:model.prefs.groups.length-1;
  }
  function friendGroups() {
    const {expanded,prefs} = model;
    const buckets = prefs.groups.map(() => []);
    for (const f of contacts('user')) buckets[category(f)].push(f);
    return buckets.map((items,i) => {
      if (!items.length && i===buckets.length-1 && prefs.groups[i]==='未分组') return '';
      const open = expanded.has(i);
      return `<button class="group-head ${open?'open':''}" data-do="group" data-idx="${i}" aria-expanded="${open}">
        <i class="triangle"><svg viewBox="0 0 16 22"><path fill="currentColor" d="M0 4Q0 0 4 2L14 9Q17 11 14 13L4 20Q0 22 0 18Z"/></svg></i>
        <span class="grow cut">${esc(prefs.groups[i])}</span><span class="counts">${items.length} 人</span></button>
        ${open?(items.map(contactRow).join('') || '<div class="note">该分组暂无好友</div>'):''}`;
    }).join('') || blank('暂无好友','','','people');
  }
  function openFriendGroups() {
    rowsPage('好友分组','').classList.add('friend-groups');
    renderFriendGroups();
    return directory();
  }
  function renderFriendGroups() {
    const list = pages.querySelector('.friend-groups .scroll');
    if (!list) return;
    const error = model.dirError.user;
    const notice = error ? `<button class="load" data-do="directory">${esc(error)} · 重试</button>` : '';
    const html = model.dirReady.user ? friendGroups()+notice :
      notice || '<div class="note">正在同步通讯录…</div>';
    if (list.rendered===html) return;
    const pos = list.scrollTop;
    list.innerHTML = list.rendered = html;
    list.scrollTop = pos;
  }
  function device() {
    const data = model.info;
    const fields = [['站点',model.site.url],['系统',data?.system_version],['机器人数量',model.bots.length],
      ['CPU 使用率',data?.cpu_percent != null ? data.cpu_percent+'%':'—'],
      ['内存使用率',data?.memory_percent != null ? data.memory_percent+'%':'—'],
      ['运行时长',data?.uptime != null ? Math.floor(data.uptime/3600)+' 小时 '+Math.floor(data.uptime%3600/60)+' 分钟':'—']];
    return fields.map(([k,v]) => `<div class="setting"><span class="grow">${k}</span><span class="status">${esc(v ?? '—')}</span></div>`).join('') +
      '<button class="load" data-do="sites">管理站点</button>';
  }
  function addressBook() {
    return `<div id="feed" class="scroll contacts">
      <div class="shortcuts">
        <button class="shortcut" data-do="friends"><span class="grow">新朋友</span>${arrow}</button>
        <button class="shortcut" data-do="notices"><span class="grow">群通知</span>${arrow}</button>
      </div>
      <div class="contact-pages"><div class="contact-controls">
        <div class="tabline">${contactTabs.map(([,name],i) =>
          `<button data-do="tab" data-idx="${i}">${name}</button>`).join('')}<i aria-hidden="true"></i></div>
        <div class="contact-pager">
          <span class="grow cut"></span>
          <button data-do="contact-page" aria-label="上一页" disabled>${icon('back',26,6)}</button>
          <span class="page-number" aria-live="polite"></span>
          <button data-do="contact-page" aria-label="下一页" disabled>${icon('arrow',26,6)}</button>
        </div></div>
        <div class="contact-status"></div><div class="contact-list"></div>
      </div></div>`;
  }
  function renderContacts(feed) {
    // Keep the same scroll surface, sticky controls and loaded avatars across refreshes.
    const list = model.contactLists[contactTabs[tab][0]] || {rows:[]};
    const {page=1,pages=1,loaded,busy,indexing,rows,error} = list;
    const label = busy ? '正在加载…' : indexing ? '正在整理会话…' :
      loaded ? `共 ${list.total} 个会话` : list.slow && list.loading ? '正在加载会话…' : '';
    const status = error ? `<button class="load" data-do="contact-page" data-idx="${list.failedPage}">${esc(error)} · 重试</button>` :
      loaded && !rows.length && !indexing ? blank(contactTabs[tab][2],'','','people') : '';
    const previous = feed.contactsView || {};
    if (previous.tab!==tab) {
      feed.querySelector('.tabline').style.setProperty('--tab',tab);
      feed.querySelectorAll('.tabline button').forEach((button,i) => {
        button.classList.toggle('selected',i===tab);
        button.setAttribute('aria-pressed',String(i===tab));
      });
    }
    if (previous.label!==label) feed.querySelector('.contact-pager .grow').textContent = label;
    const number = loaded ? `${page} / ${pages}` : '';
    if (previous.number!==number || previous.busy!==busy) {
      feed.querySelector('.page-number').textContent = number;
      const [prev,next] = feed.querySelectorAll('.contact-pager button');
      prev.dataset.idx = page-1;
      next.dataset.idx = page+1;
      prev.disabled = !loaded || busy || page<=1;
      next.disabled = !loaded || busy || page>=pages;
    }
    if (previous.status!==status) feed.querySelector('.contact-status').innerHTML = status;
    const body = feed.querySelector('.contact-list');
    const entries = syncRows(body,previous.entries,rows,contactRow);
    if (feed.contactsView && !stack.length && !swipe && !embedded) {
      const direction = tab-previous.tab || page-previous.page;
      // Don't start an animation on an empty list. A delayed response should
      // paint at its final position, just like an ordinary background refresh.
      if (direction) motion.shift(rows.length ? body : null,direction,4);
    }
    feed.contactsView = {tab,page,label,number,busy,status,entries};
  }
  // A reply or read badge may arrive between pointerdown and click. Do not
  // replace the entire feed, scroll surface and navigation for a single row.
  function syncRows(body,previous,rows,renderRow,previewOnly=false) {
    const entries = new Map();
    for (const item of rows) {
      const key = ref(item), old = previous?.get(key);
      // livePreviews replaces changed items, so unchanged rows need no HTML or rich text parsing.
      if (previewOnly && old?.item===item) {
        entries.set(key,old);
        continue;
      }
      const html = renderRow(item);
      if (old?.html===html) entries.set(key,old);
      else {
        const template = document.createElement('template');
        template.innerHTML = html;
        entries.set(key,{html,node:template.content.firstElementChild});
      }
      if (renderRow===dialogRow) {
        const entry = entries.get(key);
        entry.item = item;
        updateDialog(entry,item);
      }
    }
    for (const [key,old] of previous || []) {
      if (entries.get(key)!==old) old.node.remove();
    }
    let cursor = renderRow===dialogRow ? body.querySelector('.dialog-swipe,[data-do="more"]') : body.firstElementChild;
    for (const {node} of entries.values()) {
      if (cursor===node) cursor = node.nextElementSibling;
      else body.insertBefore(node,cursor);
    }
    return entries;
  }
  const groupEvents = new Map([
    ['group_member_add','进群'],['member_add','进群'],
    ['group_member_del','退群'],['group_member_remove','退群'],['member_remove','退群'],
    ['group_add','机器人进群'],['group_add_robot','机器人进群'],
    ['group_del','机器人退群'],['group_del_robot','机器人退群'],
    ['group_join_request','入群申请'],['group_member_role_change','角色变更'],
    ['group_bot_permission_change','权限变更'],['group_bot_proactive_msg_change','推送变更'],
    ['group_bot_recv_scope_change','接收范围'],['group_msg_reject','关闭推送'],
    ['group_msg_receive','开启推送'],['subscribe_status','订阅变更']
  ]);
  function noticeOpenId(row,type) {
    // The lifecycle log identifies the member (or operator) separately from the chat.
    if (row.user_id) return String(row.user_id);
    let raw = row.raw_message || row.extra;
    if (typeof raw==='string' && raw) {
      try { raw = JSON.parse(raw); } catch (_) { raw = null; }
    }
    const data = raw?.d || raw || {};
    const member = /^(group_member_|member_|group_join_request)/.test(type);
    const field = member ? 'member_openid' : 'op_member_openid';
    return row[field] || data[field] || data.user_openid || data.user_id || '';
  }
  function groupNotice(row,item,key) {
    const type = String(row.type || '').toLowerCase();
    const action = groupEvents.get(type) || '群通知';
    const tone = action.endsWith('进群') ? 'join' : action.endsWith('退群') ? 'leave' : 'change';
    const id = noticeOpenId(row,type);
    const group = item?.remark || item?.nickname || item?.group_name || row.group_id;
    const tag = item ? 'button' : 'div';
    const target = item ? ` data-do="event-chat" data-key="${esc(key)}"` : '';
    return `<${tag} class="setting group-notice"${target}>
      <span class="notice-main">
        <span class="notice-id">${esc(id || '未记录 OpenID')}</span>
        <span class="notice-kind ${tone}">${action}</span>
      </span>
      <span class="notice-meta">
        <span class="notice-group"><span class="cut">${esc(group)}</span>${item?icon('arrow',23,4):''}</span>
        <time>${esc(row.timestamp)}</time>
      </span>
    </${tag}>`;
  }
  async function notifications(kind) {
    const {appid} = model.bot;
    const page = rowsPage(kind==='user'?'新朋友':'群通知','<div class="note">正在加载…</div>');
    const list = page.querySelector('.scroll');
    let data;
    try {
      data = await api('/api/logs/recent?type=lifecycle&appid='+appid);
    } catch (e) {
      if (page.isConnected) list.innerHTML = blank(e.message);
      return;
    }
    if (!page.isConnected) return;
    const verbs = new Map([['friend_add','添加了好友'],['friend_del','解除了好友关系'],
      ['c2c_msg_reject','关闭私聊消息推送'],['c2c_msg_receive','开启私聊消息推送'],['subscribe_status','订阅变更']]);
    const lookup = new Map(allRows().map(c => [ref(c),c]));
    const rows = data.lifecycle.filter(r => String(r.appid)===appid && (kind==='user' ? !r.group_id : !!r.group_id)).reverse();
    list.innerHTML = rows.map(r => {
      const type = r.group_id?'group':'user', id = r.group_id || r.user_id;
      const key = type+'.'+id, item = lookup.get(key);
      if (type==='group') return groupNotice(r,item,key);
      const name = item?.nickname || id || model.bot.name;
      return listItem(verbs.get(r.type) || '好友通知',name+' · '+r.timestamp,item?arrow:'',item?'event-chat':'',esc(key));
    }).join('') || blank(kind==='user'?'暂无新朋友':'暂无群通知','','','people');
  }
  function noBot() {
    return `<div class="scroll">${centerLink()}${blank('此站点没有运行中的机器人','config','打开框架配置','bot')}</div>`;
  }
  function render() {
    if (!model?.ready) return;
    model.feedDirty = null;
    renderFriendGroups();
    const old = $('#feed');
    const previous = old?.scrollTop || 0;
    const rows = section===0 && model.bot ? messageRows() : null;
    const content = isOverview() ? model.overview.html(section) :
      !model.bot ? noBot() :
      section === 0 ? messages(rows) : addressBook();
    const heading = header(), body = `<div class="home-content">${content}</div>`;
    const html = heading+body;
    if (model.rendered !== html) {
      openSwipe = null;
      // Keep the animated container and navigation intact when the active tab's
      // data arrives. A header-only update also leaves the scroll surface alone.
      const pane = home.querySelector('.home-content');
      if (pane && home.querySelector('.nav .current')?.dataset.idx===String(section)) {
        if (!model.rendered.startsWith(heading)) home.firstElementChild.outerHTML = heading;
        if (!model.rendered.endsWith(body)) pane.innerHTML = content;
      } else home.innerHTML = html+bottomNav();
      model.rendered = html;
      const feed = $('#feed');
      if (feed) {
        if (rows) renderMessages(feed,rows);
        if (section===2) renderContacts(feed);
        feed.scrollTop = previous;
        if (section === 2) {
          const shortcuts = feed.querySelector('.shortcuts');
          feed.onscroll = () => feed.classList.toggle('pinned',feed.scrollTop >= shortcuts.offsetHeight-1);
          feed.onscroll();
        }
      }
    } else {
      if (rows && old) renderMessages(old,rows);
      if (section===2 && old) renderContacts(old);
    }
    updateNavBadge(home);
  }
  function go(index) {
    if (!model?.ready) return;
    resetSwipe();
    model.positions[section] = $('#feed')?.scrollTop || 0;
    const previous = section, repeated = section === index;
    section = index;
    barStyle();
    render();
    if (!repeated && motion.enabled()) {
      motion.shift(home.querySelector('.home-content'),index-previous);
      const lens = home.querySelector('.nav .current');
      lens.style.setProperty('--from',(previous-index)*100+'%');
      lens.classList.add('gliding');
    }
    if ($('#feed')) $('#feed').scrollTop = repeated ? 0:model.positions[index];
    if (section === 2) run(loadContacts)();
    if (isOverview()) run(model.overview.load)(section,repeated);
    else if (repeated) run(refresh)();
  }
  function rowsPage(title,html) {
    return pushPage(titleBar(title)+`<div class="scroll rows-page">${html}</div>`);
  }
  function search() {
    const scope = model;
    let request = 0, timer;
    const page = pushPage(`<div class="searchbox"><label class="grow">${icon('search',39)}
      <input type="search" placeholder="搜索" aria-label="搜索联系人和会话"></label>
      <button data-do="back" class="sky-action">取消</button></div><div class="scroll"></div>`,() => clearTimeout(timer));
    page.classList.add('search-page');
    const input = page.querySelector('input'), results = page.querySelector('.scroll');
    function show(items) {
      results.innerHTML = items.slice(0,150).map(contactRow).join('') || blank('没有匹配的联系人','','','search');
      results.onclick = e => {
        const btn = e.target.closest('[data-key]');
        if (!btn) return;
        e.stopPropagation();
        const item = items.find(c => ref(c) === btn.dataset.key);
        if (btn.dataset.do === 'options') options(item);
        else onChat(item);
      };
    }
    function update() {
      const q = input.value.trim().toLowerCase(), id = ++request;
      clearTimeout(timer);
      const matches = allRows().filter(c => !q || [c.nickname,c.chat_id,c.last_content].some(v => String(v || '').toLowerCase().includes(q)));
      show(matches);
      if (q) timer = setTimeout(run(async () => {
        const rows = await Promise.all(['group','user'].map(t => chatPage(scope,t,1,q)));
        if (!page.isConnected || request !== id || model !== scope) return;
        const merged = new Map(matches.map(c => [ref(c),c]));
        rows.forEach(data => data.rows.forEach(c => merged.set(ref(c),c)));
        show(Array.from(merged.values()));
      }),300);
    }
    input.oninput = update;
    input.focus();
    update();
    directory().then(() => { if (page.isConnected) update(); });
  }
  function editField(title,initial,submit,placeholder=title,numeric=false) {
    const page = pushPage(`<div class="sheet"><div class="sheet-title">${esc(title)}</div>
      <div class="field"><input placeholder="${esc(placeholder)}" maxlength="32" ${numeric?'inputmode="numeric"':''} value="${esc(initial)}"></div>
      <button class="sky-action">确定</button><button data-do="back">取消</button></div>`);
    page.classList.add('sheet-wrap');
    const field = page.querySelector('input');
    field.focus();
    const ok = page.querySelector('button');
    ok.onclick = run(async () => {
      ok.disabled = true;
      try {
        await submit(field.value.trim());
        if (page.isConnected) pop();
      } finally { ok.disabled = false; }
    });
  }
  function editGroups(index=-1,friend) {
    const groups = model.prefs.groups;
    editField(index<0?'新建分组':'修改分组名称',groups[index] || '',text => {
      if (!text || groups.some((g,i) => g===text && index!==i)) throw new Error('请填写不重复的分组名称');
      if (index < 0) {
        const before = groups.length-1;
        groups.splice(before,0,text);
        if (model.expanded.delete(before)) model.expanded.add(before+1);
        if (friend) {
          model.prefs.assign['u'+friend.chat_id] = before;
          model.expanded.add(before);
          toast('已移至'+text);
        }
      }
      else groups[index] = text;
      save();
      render();
    },'分组名称');
  }
  function options(item) {
    if (!item) return;
    const key = ref(item), prefs = model.prefs;
    const choices = [['打开聊天',() => onChat(item)]];
    if (item.type==='group') choices.push(['设置群头像',() => {
      const id = 'g'+item.chat_id;
      editField('用 QQ 群号获取群头像',prefs.groupNumbers[id] || item.group_qq || '',value => {
        if (value && !/^\d{5,15}$/.test(value)) throw new Error('请输入有效的 QQ 群号');
        if (value) prefs.groupNumbers[id] = value;
        else delete prefs.groupNumbers[id];
        save(); render();
      },'仅保存在本机，留空恢复默认',true);
    }]);
    if (item.type==='user') choices.push(['移动到分组',() =>
      sheet('移动到分组',[...prefs.groups.map((name,i) => [(category(item)===i?'✓  ':'')+name,() => {
        const id = 'u'+item.chat_id;
        if (i===prefs.groups.length-1) delete prefs.assign[id];
        else prefs.assign[id] = i;
        save(); render(); toast('已移至'+name);
      }]),['新建分组并移入',()=>editGroups(-1,item)]])]);
    choices.push([prefs.pinned[key]?'取消置顶':'置顶',() => togglePin(item)]);
    if (section===0) choices.push(['标为已读',() => markRead(item)]);
    choices.push([prefs.muted[key]?'取消消息免打扰':'消息免打扰',() => {
      prefs.muted[key] = !prefs.muted[key]; save(); render();
      toast(prefs.muted[key]?'已关闭此会话的角标提醒':'已开启此会话的角标提醒');
    }]);
    if (section===0) choices.push(['删除会话',() => deleteDialog(item),'danger']);
    sheet(item.nickname || item.chat_id,choices);
  }
  function plus() {
    const choices = [['管理中心',management],['打开 Web 面板',() => openPanel()]];
    if (model?.bot) {
      choices.push(['搜索联系人',search]);
      if (section === 2) choices.push(['好友分组',openFriendGroups],['新建分组',() => editGroups()],['重命名分组',() =>
        sheet('选择需要重命名的分组',model.prefs.groups.map((g,i) => [g,() => editGroups(i)]))]);
      choices.push(['刷新',() => {model.dirDone = false; if (section===2) run(loadContacts)(); return refresh();}]);
    }
    choices.push(['切换站点或机器人',sitesPage],['添加站点',() => showLogin(null,'',true)]);
    sheet(model.site.name,choices);
  }
  document.addEventListener('click',run(async event => {
    const btn = event.target.closest('[data-do]');
    if (!btn || btn.disabled) return;
    const idx = Number(btn.dataset.idx);
    switch (btn.dataset.do) {
      case 'back': back(); break;
      case 'sites': if (!pages.querySelector('.bot-picker')) await sitesPage(); break;
      case 'add-site': showLogin(null,'',true); break;
      case 'plus': plus(); break;
      case 'manage': management(); break;
      case 'web': await openPanel(btn.dataset.route,false,btn.dataset.label); break;
      case 'overview-refresh': await model.overview.load(section,true); break;
      case 'trend-jump': $('#feed .'+btn.dataset.target)?.scrollIntoView({block:'start'}); break;
      case 'overview-filter': {
        const {kind,scope,period} = btn.dataset;
        const buttons = [...(btn.closest('.overview-switch')?.children || [])];
        const direction = buttons.indexOf(btn)-buttons.findIndex(b=>b.classList.contains('selected'));
        const loading = model.overview.select(section,btn.dataset);
        if (direction && (kind || scope || period)) {
          motion.shift($('#feed '+(kind?'.registry':period?'.daily-plots':'.today')),direction,3);
        }
        await loading;
        break;
      }
      case 'rank-detail': {
        const name = btn.querySelector('.rank-name').textContent;
        const unit = btn.closest('.ranking').querySelector('.rank-unit').textContent;
        const rank = btn.querySelector('.rank-index').textContent;
        sheet(`${name}　·　第 ${rank} 名　·　${unit} ${btn.querySelector('b').textContent}`,[
          ['复制名称',async()=>{await App.copyText(name);toast('已复制');}]
        ]);
        break;
      }
      case 'config': await openPanel('config'); break;
      case 'retry': await enter(model.site); break;
      case 'reload': await enter(model.site); break;
      case 'directory': await directory(); break;
      case 'more': await moreMessages(); break;
      case 'choose': {
        const picker = btn.closest('.bot-picker');
        if (picker) return quickSwitch(picker,btn.dataset.appid);
        const b = model.bots[idx];
        if (!readyBot(b)) return toast('机器人未启动，请在面板中启用');
        if (model.bot?.appid === b.appid) { clearPages(); if (!isOverview()) go(0); break; }
        await enter(model.site,b.appid);
        break;
      }
      case 'section': if (embedded) embedded.control('close',idx); else go(idx); break;
      case 'tab':
        resetContactsScroll();
        tab=idx;
        render();
        await loadContacts();
        break;
      case 'contact-page': await loadContacts(idx); break;
      case 'group': {
        const opened = model.expanded;
        if (opened.has(idx)) opened.delete(idx); else opened.add(idx);
        render(); break;
      }
      case 'to-contacts': tab=0; go(2); break;
      case 'friends': await notifications('user'); break;
      case 'notices': await notifications('group'); break;
      case 'search': search(); break;
      case 'pin': case 'read': case 'delete-dialog': case 'options': case 'chat': case 'event-chat': {
        const key = btn.dataset.key || btn.dataset.idx;
        const item = allRows().find(c => ref(c)===key);
        if (!item) break;
        if (btn.dataset.do==='pin') togglePin(item);
        else if (btn.dataset.do==='read') markRead(item);
        else if (btn.dataset.do==='delete-dialog') deleteDialog(item);
        else if (btn.dataset.do==='options') options(item);
        else onChat(item);
        break;
      }
    }
  }));
  // Delegate to the stable shell: a background refresh may replace the header
  // (including its image) while the finger is still down.
  let avatarHold;
  function cancelAvatarHold() {
    clearTimeout(avatarHold?.timer);
    avatarHold = null;
  }
  document.addEventListener('pointerdown',e => {
    cancelAvatarHold();
    if (!e.isPrimary || e.button!==0 || !e.target.closest('#home .top-face') ||
        !model?.ready || stack.length || embedded) return;
    const scope = model, index = section;
    avatarHold = {id:e.pointerId,x:e.clientX,y:e.clientY,timer:setTimeout(() => {
      if (scope===model && index===section && !stack.length && !embedded) showBotPicker();
    },460)};
  },true);
  document.addEventListener('pointermove',e => {
    const hold = avatarHold;
    if (hold && e.pointerId===hold.id && Math.hypot(e.clientX-hold.x,e.clientY-hold.y)>10) cancelAvatarHold();
  },{capture:true,passive:true});
  for (const event of ['pointerup','pointercancel','visibilitychange'])
    document.addEventListener(event,cancelAvatarHold,true);
  window.addEventListener('blur',cancelAvatarHold);
  home.addEventListener('contextmenu',e => {
    if (e.target.closest('.top-face')) e.preventDefault();
  });
  home.addEventListener('touchend',e => {
    if (e.cancelable && pages.querySelector('.bot-picker,.sheet-wrap')) e.preventDefault();
  },{passive:false});

  // Native horizontal scrolling handles direction locking and cancels taps during a swipe.
  let openSwipe;
  function closeDialogSwipe() {
    if (!openSwipe) return false;
    openSwipe.scrollLeft = 0;
    openSwipe = null;
    resumeFeed();
    return true;
  }
  home.addEventListener('scroll',e => {
    const row = e.target;
    if (row.id==='feed') closeDialogSwipe();
    if (!row.classList.contains('dialog-swipe')) return;
    if (row.scrollLeft>0) {
      if (row!==openSwipe) closeDialogSwipe();
      openSwipe = row;
    } else if (row===openSwipe) {
      openSwipe = null;
      resumeFeed();
    }
  },true);
  home.addEventListener('click',e => {
    if (e.target.closest('.dialog-action')) return;
    if (closeDialogSwipe() && e.target.closest('.dialog-row')) e.stopPropagation();
  });

  let touch;
  home.addEventListener('touchstart',e => {
    const button = e.target.closest('[data-do="chat"]');
    if (button) touch = setTimeout(() => {
      if (button.isConnected) options(allRows().find(c => ref(c)===button.dataset.key));
    },520);
  },{passive:true});
  for (const event of ['touchend','touchmove','touchcancel']) home.addEventListener(event,() => clearTimeout(touch),{passive:true});
  function poll() {
    if (document.hidden || !model?.ready || model.panelOpen || stack.length) return;
    if (model.bot) run(refresh)();
    if (section === 2) run(loadContacts)();
    if (section === 1) run(model.overview.load)(section);
  }
  let pollTick=0;
  setInterval(()=>{ if (++pollTick%4===0 || (section===0 && !ElainaLive.connected)) poll(); },3000);
  document.addEventListener('visibilitychange',poll);
  // A warm session may return before the deferred group and chat renderers load.
  document.addEventListener('DOMContentLoaded',run(async () => restore(await call('sites'))),{once:true});
})();
