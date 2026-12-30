'use strict';
// The station's own management APIs run in the isolated panel session.
window.stationTools = async function () {
  const {api,esc,icon,toast,show,confirm,appid,site} = Mobile;
  const prefix = document.body.dataset.prefix || '';
  const arrow = icon('arrow',16);
  const sub = value => `<span class="sub">${esc(value)}</span>`;
  const note = value => `<div class="pad sub">${esc(value)}</div>`;
  const button = (action,html,id='',cls='row') =>
    `<button data-tool="${action}" data-id="${esc(id)}" class="${cls}">${html}</button>`;
  const fact = (label,value) => `<div class="row st-fact"><span>${esc(label)}</span>
    <span class="grow">${esc(value==null||value===''?'—':value)}</span></div>`;
  const line = (name,detail) => `<span class="grow"><span class="cut">${esc(name)}</span>${sub(detail)}</span>`;
  const mark = (glyph,cls='') => `<i class="st-icon ${cls}">${icon(glyph,22)}</i>`;
  const page = (name,cls,html='') => {
    const el = show(name,html);
    el.classList.add('station',cls);
    return el;
  };
  function bind(el,actions) {
    el.onclick = async event => {
      const button = event.target.closest('button[data-tool]');
      if (!button || button.disabled || !el.contains(button)) return;
      button.disabled = true;
      try { await actions[button.dataset.tool](button.dataset.id); }
      catch (e) { if (el.isConnected) toast(e.message || '操作失败'); }
      finally { button.disabled = false; }
    };
  }
  const failure = msg => button('refresh',esc(msg)+' · 重试','','row blue');
  const active = b => b.connection_type && b.connection_type!=='-';
  const botName = b => b.name || b.appid;
  const status = b => !active(b) ? (b.enabled===false?'已停用':'未启动') :
    b.connection_type==='Webhook' && (!b.connection_status || b.connection_status.endsWith('接收中')) ?
      'Webhook' : b.connection_status || (b.connected?'已连接':'未连接');
  const botRow = b => `${mark('bot',active(b)?'':'st-grey')}
    ${line(botName(b),[b.appid,String(b.appid)===appid?'当前机器人':''].filter(Boolean).join(' · '))}
    <span class="st-status ${active(b) && (b.connected || b.connection_type==='Webhook')?'st-ok':''}">${esc(status(b))}</span>`;

  const root = page('站点管理','station-tools',`
    <div class="card row">${mark('pc')}<span class="grow"><strong>${esc(site)}</strong><span class="sub st-version">读取版本…</span></span>
      ${button('refresh',icon('refresh')+'刷新','','btn')}</div>
    <div class="card">
      ${button('env',mark('config','st-violet')+line('运行环境与依赖','部署方式、更新权限和依赖版本')+arrow)}
      ${button('logs',mark('logs','st-green')+line('登录记录','查看登录地址与封禁状态')+arrow)}
      ${button('history',mark('folder')+line('历史日志','分页查看框架日志与错误详情')+arrow)}
    </div>
    <div class="st-title">机器人管理<span class="sub st-summary"></span></div>
    <div class="card st-list">${note('正在读取机器人…')}</div>`);
  let bots = [], ticket = 0;
  async function refresh() {
    const serial = ++ticket;
    const version = root.querySelector('.st-version');
    api('/api/update/version').then(({data})=>{
      if (serial===ticket) version.textContent = ['框架 '+(data.version||'版本未知'),
        data.update_time && data.update_time!=='unknown'?data.update_time:''].filter(Boolean).join(' · ');
    }).catch(()=>{ if (serial===ticket) version.textContent='框架版本暂不可用'; });
    const list = root.querySelector('.st-list');
    const summary = root.querySelector('.st-summary');
    try {
      const result = await api('/api/bots');
      if (serial!==ticket || !root.isConnected) return;
      bots = result.data?.bots || result.bots || [];
      summary.textContent = bots.filter(active).length+' 台运行中 · 共 '+bots.length+' 台';
      list.innerHTML = bots.map(b=>button('bot',botRow(b)+arrow,b.appid)).join('') || note('站点尚未配置机器人');
    } catch (e) {
      if (serial!==ticket) return;
      bots = [];
      summary.textContent = '';
      list.innerHTML = failure(e.message);
    }
  }
  bind(root,{refresh,bot:id=>robot(id),env:environment,logs:loginRecords,history:historyLogs});
  await refresh();

  function robot(id) {
    const el = page('机器人详情','station-bot');
    let bot, info, generation = 0;
    const render = async () => {
      const request = ++generation;
      bot = bots.find(b=>String(b.appid)===id);
      if (!bot) { el.innerHTML = failure('未找到该机器人'); return; }
      info = {};
      el.innerHTML = `<div class="card row">${botRow(bot)}</div>
        <div class="card">
          ${fact('AppID',id)}${fact('连接方式',active(bot)?bot.connection_type:'未启动')}
          ${bot.bot_id?fact('机器人 ID',bot.bot_id):''}
          ${button('toggle',`<span class="grow">${bot.enabled===false?'启用机器人':'停用机器人'}</span>${arrow}`,'',bot.enabled===false?'row blue':'row danger')}
        </div>
        <div class="st-title">机器人资料${button('refresh','刷新','','blue')}</div>
        <div class="st-info">${note('正在读取机器人资料…')}</div>`;
      let error;
      try {
        const data = await api('/api/robot/info?appid='+encodeURIComponent(id));
        if (generation!==request || !el.isConnected) return;
        info = data;
      } catch (e) { error = e.message; }
      if (generation!==request || !el.isConnected) return;
      const qq = info.qq || bot.robot_qq;
      el.querySelector('.st-info').innerHTML = `<div class="card">
        ${error?note('公开资料暂不可用 · '+error):''}
        ${info.name?fact('名称',info.name):''}
        ${info.description?fact('简介',info.description):''}
        ${fact('QQ 号',qq)}
        ${info.status?fact('平台状态',info.is_banned?'已封禁':info.status):''}
        ${info.union_openid || bot.union_openid ? fact('Union OpenID',info.union_openid || bot.union_openid):''}
        ${info.webhook_url ? fact('Webhook',info.webhook_url)+fact('端口',info.webhook_port):''}
        </div><div class="card">
        ${qq?button('qr',mark('people')+line('群聊二维码','分享机器人到群聊')+arrow):''}
        ${button('channel',mark('message','st-violet')+line('频道二维码','分享机器人到频道')+arrow)}
        </div>`;
    };
    function qr(channel) {
      const qq = info.qq || bot.robot_qq;
      const url = 'https://qun.qq.com/qunpro/robot/'+(channel?'share?robot_appid='+encodeURIComponent(id):
        'qunshare?robot_uin='+encodeURIComponent(qq));
      const path = prefix+'/api/robot/qrcode?url='+encodeURIComponent(url);
      const detail = page(channel?'频道二维码':'群聊二维码','station-qr',`<div class="card pad">
        <strong>${esc(info.name || botName(bot))}</strong>${sub(channel?'扫码分享至频道':'扫码分享至群聊')}
        <div class="st-image">${note('正在生成二维码…')}</div>
        <div class="st-url">${esc(url)}</div>${sub('长按链接可复制')}</div>`);
      const img = new Image();
      img.alt = '机器人分享二维码';
      img.onload = () => { if (detail.isConnected) detail.querySelector('.st-image').replaceChildren(img); };
      img.onerror = () => {
        if (detail.isConnected) detail.querySelector('.st-image').innerHTML = note('二维码加载失败，可复制下方分享链接。');
      };
      img.src = path;
    }
    async function reload() {
      await refresh();
      if (el.isConnected) await render();
    }
    async function toggle() {
      const enabled = bot.enabled===false;
      const verb = enabled?'启用':'停用';
      const impact = enabled?'将保存配置并尝试启动机器人。':'将保存配置并停止该机器人收发消息。';
      if (!await confirm(verb+'机器人？',site+' · '+botName(bot)+' ('+id+')\n'+impact,verb,!enabled) || !el.isConnected) return;
      const revision = ++generation;
      try {
        const result = await api('/api/bots/toggle',{appid:id,enabled});
        toast(result.message || '配置已保存');
      } finally {
        // Even a failed runtime sync can mean the saved enabled flag has changed.
        if (revision===generation) await reload();
      }
    }
    bind(el,{toggle,refresh:reload,qr:()=>qr(false),channel:()=>qr(true)});
    return render();
  }

  function environment() {
    const el = page('运行环境与依赖','station-env',`<div class="st-title">更新环境${button('refresh','刷新','','blue')}</div>
      <div class="card st-deploy"></div><div class="st-title">运行依赖</div><div class="card st-deps"></div>`);
    const deploy = el.querySelector('.st-deploy'), deps = el.querySelector('.st-deps');
    const dependency = d => {
      const state = ({ok:'符合要求',low:'版本过低',high:'版本过高',missing:'未安装'})[d.status] || '未确认';
      return `<div class="row">${line(d.name,(d.installed||'未安装')+(d.required?' · 要求 '+d.required:''))}
        <span class="st-status ${d.status==='ok'?'st-ok':'danger'}">${esc(state)}</span></div>`;
    };
    async function refresh() {
      deploy.innerHTML = deps.innerHTML = note('正在读取…');
      await Promise.all([
        api('/api/update/environment').then(({data})=>{
          deploy.innerHTML = fact('部署方式',data.docker?'Docker':'非 Docker')+fact('项目目录',data.writable?'可写':'不可写')
            +(data.warnings||[]).map(note).join('');
        }).catch(e=>{deploy.innerHTML=failure(e.message);}),
        api('/api/system/dependencies').then(({python,dependencies})=>{
          deps.innerHTML = (python?dependency({...python,name:'Python',installed:python.version}):'')
            +(dependencies||[]).map(dependency).join('');
          if (!deps.innerHTML) deps.innerHTML = note('站点没有返回依赖信息');
        }).catch(e=>{deps.innerHTML=failure(e.message);})
      ]);
    }
    bind(el,{refresh});
    return refresh();
  }

  function loginRecords() {
    const el = page('登录记录','station-logs',`<div class="card row"><input type="search" placeholder="搜索 IP 地址"
      class="input grow" aria-label="搜索 IP 地址">${button('refresh','刷新','','btn')}</div>
      <div class="segments"></div><div class="card st-logs"></div>`);
    const search = el.querySelector('input'), tabs = el.querySelector('.segments'), list = el.querySelector('.st-logs');
    let rows = [], banned = false, limit = 40;
    function render() {
      const filtered = rows.filter(r=>r.ip.includes(search.value.trim()));
      const blocked = filtered.filter(r=>r.is_banned);
      tabs.innerHTML = button('filter','全部 '+filtered.length,'all',banned?'':'active')
        +button('filter','已封禁 '+blocked.length,'banned',banned?'active':'');
      const selected = banned?blocked:filtered;
      list.innerHTML = selected.slice(0,limit).map(r=>`<details><summary class="row">
          ${line(r.ip,r.last_access || '暂无访问时间')}
          <span class="st-status ${r.is_banned?'danger':''}">${r.is_banned?'已封禁':'失败 '+Number(r.fail_count||0)+' 次'}</span>${arrow}</summary>
          ${fact('首次访问',r.first_access)}${fact('最近访问',r.last_access)}${fact('失败次数',r.fail_count)}
          ${r.is_banned?fact('封禁时间',r.ban_time):''}
          <div class="st-actions">${r.is_banned?button('unban','解除封禁',r.ip,'btn'):''}
            ${button('remove','删除记录',r.ip,'btn danger')}</div></details>`).join('') || note('暂无登录记录');
      if (selected.length>limit) list.innerHTML += button('more','加载更多','','row blue');
    }
    let generation = 0;
    async function refresh() {
      const serial = ++generation;
      list.innerHTML = note('正在读取…');
      try {
        const result = await api('/api/logs/login');
        if (!el.isConnected || serial!==generation) return;
        rows = Array.isArray(result.data)?result.data:[];
        render();
      } catch (e) {
        if (serial!==generation) return;
        rows = []; tabs.innerHTML = '';
        list.innerHTML = failure(e.message);
      }
    }
    async function change(ip,remove) {
      const row = rows.find(r=>r.ip===ip);
      if (!row) return;
      const action = remove?'删除记录':'解除封禁';
      const message = remove ? '该地址的登录记录将被永久删除。'+(row.is_banned?'同时会清除该地址的封禁状态。':'')
        : '该地址将可以再次登录，登录失败计数将清零。';
      if (!await confirm(action+'？',site+' · '+ip+'\n'+message,action,true) || !el.isConnected) return;
      const data = await api(remove?'/api/logs/delete-ip':'/api/logs/unban',{ip});
      toast(data.message || '已更新');
      if (el.isConnected) await refresh();
    }
    search.oninput = ()=>{limit=40;render();};
    bind(el,{refresh,filter:key=>{banned=key==='banned';limit=40;render();},
      more:()=>{limit+=40;render();},unban:ip=>change(ip,false),remove:ip=>change(ip,true)});
    return refresh();
  }

  function historyLogs() {
    const el = page('历史日志','station-history',`<div class="segments"></div><div class="st-paging"></div>
      <div class="st-records"></div>`);
    const tabs = el.querySelector('.segments'), bar = el.querySelector('.st-paging'), records = el.querySelector('.st-records');
    let type = 'framework', current = 1, total = 0, serial = 0;
    const expandable = (label,body) => body ? `<details><summary>${esc(label)}</summary>
      <div class="st-text">${esc(body)}</div></details>` : '';
    async function fetchPage(number) {
      const revision = ++serial;
      current = number;
      tabs.innerHTML = button('type','框架日志','framework',type==='framework'?'active':'')
        +button('type','错误日志','error',type==='error'?'active':'');
      records.innerHTML = note('正在读取…');
      bar.innerHTML = '';
      el.scrollTop = 0;
      try {
        const result = await api('/api/logs/'+type+'?page='+number+'&size=50');
        if (!el.isConnected || revision!==serial) return;
        total = Math.max(1,Number(result.total_pages)||1);
        bar.innerHTML = button('prev','上一页','','btn')+button('refresh','第 '+current+' / '+total+' 页 '+icon('refresh',16),'','st-count')
          +button('next','下一页','','btn');
        bar.querySelector('[data-tool=prev]').disabled = current<=1;
        bar.querySelector('[data-tool=next]').disabled = current>=total;
        records.innerHTML = (result.logs||[]).map(r => `<section class="card pad">
          <div class="sub">${esc(r.timestamp)} · ${type==='error'?'<span class="danger">错误</span>':esc(r.level||'INFO')}</div>
          ${type==='error'?sub([r.appid,r.module_type,r.module_name].filter(Boolean).join(' · ')):''}
          <div class="st-text">${esc(r.content)}</div>
          ${expandable('错误堆栈',r.traceback)}${expandable('上下文',r.context)}
        </section>`).join('') || note('这一页暂无日志');
      } catch (e) { if (revision===serial) records.innerHTML=failure(e.message); }
    }
    bind(el,{type:key=>{type=key;return fetchPage(1);},refresh:()=>fetchPage(current),
      prev:()=>fetchPage(Math.max(1,current-1)),next:()=>fetchPage(Math.min(total,current+1))});
    return fetchPage(1);
  }
};
