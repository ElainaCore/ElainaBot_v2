'use strict';
// Each site/bot selection owns a fresh instance. Only the display filters survive a panel round trip.
window.createOverview = ({api,esc,blank,bot,groupNames,changed,filters={period:'week',kind:'all',scope:'current'}}) => {
  const byScope = {current:{},all:{}}, catalog = {};
  let stats = byScope[filters.scope];
  const days = () => ({fortnight:14,month:30})[filters.period] || 7;
  const state = index => index===1 ? stats : catalog;
  const loading = index => !!state(index).busy;
  const number = n => Number.isFinite(n) ? n.toLocaleString('zh-CN') : '—';
  const trends = createTrends({esc,number});
  const web = route => `data-do="web" data-route="${esc(route)}"`;
  const reload = text => `<button class="load" data-do="overview-refresh">${esc(text)} · 重试</button>`;
  const switches = (key,options) => `<div class="overview-switch">${options.map(([id,title]) =>
    `<button data-do="overview-filter" data-${key}="${id}" class="${id===filters[key]?'selected':''}"
      aria-pressed="${id===filters[key]}">${title}</button>`).join('')}</div>`;
  function select(index,{kind,period,point,scope,line,plot}) {
    if (kind) filters.kind = kind;
    if (scope && scope!==filters.scope) {
      filters.scope = scope;
      stats = byScope[scope];
      stats.points = {};
      changed(index);
      return load(index);
    }
    if (period) {
      filters.period = period;
      if (stats.points) delete stats.points.daily;
      if (days()>(stats.chart?.labels?.length || 0)) {
        changed(index);
        return load(index);
      }
    }
    if (line) {
      const hidden = stats.hidden ||= new Set();
      if (hidden.has(line)) hidden.delete(line); else hidden.add(line);
    }
    if (point != null) (stats.points ||= {})[plot] = Number(point);
    changed(index);
  }

  async function load(index,force=false) {
    const target = state(index);
    const size = index===1 ? days() : 0;
    if (index===1 && !bot) return;
    if (target.busy) {
      // A longer range may be requested while a previous one is still being fetched.
      if (size>target.requestDays) target.extend=true;
      return;
    }
    const fresh = !force && Date.now()<target.until;
    if (fresh && (index===3 || target.chart?.labels?.length>=size)) return;
    const selected = filters.scope;
    target.requestDays = size;
    target.busy = true;
    changed(index);
    try {
      if (index===3) {
        const data = await api('/api/web-pages');
        if (!Array.isArray(data?.pages)) throw new Error('未收到面板列表');
        catalog.pages = data.pages.filter(p => p?.key);
        catalog.error = '';
      } else {
        // A failed chart must not make available metrics or the full Web view inaccessible.
        const suffix = '?appid='+(selected==='all'?'':encodeURIComponent(bot.appid));
        const keys = ['core','chart','hourly','top','events','totals'];
        const requests = fresh ? ['chart'] : keys;
        await Promise.all(requests.map(async key => {
          const range = key==='chart' && size!==7 ? '&days='+size : '';
          target[key] = await api('/api/statistics/'+key+suffix+range).catch(()=>null);
        }));
        const data = keys.map(key=>target[key]);
        target.pending = data.some(d => d?.pending);
        target.error = data.every(d => !d) ? '无法读取统计' : data.some(d => !d) ? '部分统计未能加载' : '';
        if (!fresh) {
          const ids = target.top?.top_users?.map(row=>row.user_id).filter(Boolean) || [];
          if (ids.length && bot) {
            api('/api/message/nicknames',{appid:bot.appid,user_ids:ids}).then(result=>{
              target.nicknames = result.nicknames;
              if (target===stats) changed(1);
            }).catch(()=>{});
          }
        }
      }
    } catch (e) {
      target.error = e.message || '加载失败';
    } finally {
      target.busy = false;
      if (!fresh || target.error) target.until = Date.now() + (target.error || target.pending ? 10000 : 60000);
      if (target===state(index)) {
        changed(index);
        if (target.extend && size<days()) { target.extend=false; await load(index); }
      }
    }
  }

  function ranking(key,title,caption,label) {
    const rows = stats.top?.[key];
    if (!Array.isArray(rows) || !rows.length) return '';
    const value = r=>r.count ?? r.message_count;
    const max = Math.max(1,...rows.map(r=>Number(value(r)) || 0));
    return `<section class="overview-card ranking" data-ranking="${key}">
      <div class="overview-title"><span data-caption="${caption}">${title}</span><span class="rank-unit">${key==='top_commands'?'调用次数':'消息数'}</span></div>
      ${rows.map((r,i)=>`<div class="command-row">
        <span>${i+1}</span><span class="rank-name">${esc(label(r))}</span>
        <i><i style="width:${Math.max(0,Number(value(r))||0)*100/max}%"></i></i>
        <b>${number(value(r))}</b></div>`).join('')}</section>`;
  }
  function split(left,a,right,b) {
    if (!Number.isFinite(a) || !Number.isFinite(b) || a+b<=0) return '';
    const percent = 100*a/(a+b);
    return `<div class="split-row">
      <svg class="split-bar" viewBox="0 0 100 100" aria-hidden="true" fill="none" stroke-width="15">
        <circle cx="50" cy="50" r="40" stroke="var(--secondary)"/>
        <circle cx="50" cy="50" r="40" stroke="var(--primary)" transform="rotate(-90 50 50)"
          pathLength="100" stroke-dasharray="${percent} 100"/>
      </svg>
      <span>${left}</span><b>${number(a)}</b><span>${+percent.toFixed(1)}%</span>
      <span>${right}</span><b>${number(b)}</b><span>${+(100-percent).toFixed(1)}%</span>
    </div>`;
  }
  function figures(pairs) {
    const visible=pairs.filter(([,value])=>Number.isFinite(value));
    return visible.length?`<div class="today-details">${visible.map(([label,value])=>
      `<div>${label}<b>${number(value)}</b></div>`).join('')}</div>`:'';
  }
  function statistics() {
    const panel = `<button class="web-link" ${web('statistics')}>完整统计 ${icon('launch',29)}</button>`;
    if (!bot) return blank('此站点没有运行中的机器人','config','打开框架配置','bot')+panel;
    const summary = stats.core?.summary || {}, active = stats.core?.active || {};
    const pending = stats.core?.pending || summary.pending;
    const totals = stats.totals || stats.chart || {}, events = stats.events || {};
    const counts = figures([['累计用户',totals.total_users],['已记录成员',totals.total_friends],['群聊',totals.total_groups]]);
    const changes = figures([['新增好友',events.friend_add_count],['删除好友',events.friend_remove_count],
      ['机器人进群',events.group_join_count],['机器人退群',events.group_leave_count]]);
    const breakdown = pending ? '' : split('群聊',summary.total_messages-summary.private_messages,'私聊',summary.private_messages)
      + split('接收',summary.received_messages,'发送',summary.sent_messages);
    const names=groupNames();
    const highlights = [
      ['msg_total','消息总量',summary.total_messages,'TOTAL MESSAGES'],['msg_sent','发送消息',summary.sent_messages,'SENT'],
      ['active_users','活跃用户',active.active_users,'ACTIVE USERS'],['active_groups','活跃群聊',active.active_groups,'ACTIVE GROUPS']
    ].filter(([, ,value])=>Number.isFinite(value));
    const range = switches('period',[['week','7 天'],['fortnight','14 天'],['month','30 天']]);
    return `<div class="scope-switch">${switches('scope',[['current','当前机器人'],['all','全部机器人']])}</div>
      <section class="overview-card today">
        <div class="overview-title"><span data-caption="TODAY">今日概览</span>${panel}</div>
        ${pending || !highlights.length ?
          `<div class="stat-wait">${pending?'正在汇总…':stats.busy?'正在读取…':'暂无消息统计'}</div>` :
          `<div class="stat-highlights">${highlights.map(([key,label,value,caption])=>`
            <div class="stat-highlight ${key==='msg_total'?'message-count':''}" data-metric="${key}">
              <span data-caption="${caption}">${label}</span>${trends.sparkline(stats.chart,key,days())}<b>${number(value)}</b>
            </div>`).join('')}</div>`}
      </section>
      ${stats.error ? reload(stats.error) : stats.pending ? '<div class="note">正在汇总部分数据，稍后自动更新</div>' : ''}
      ${trends.render(stats,days(),range)}
      ${breakdown?`<section class="overview-card breakdown"><div class="overview-title"><span data-caption="DISTRIBUTION">今日消息构成</span></div>${breakdown}</section>`:''}
      ${counts || changes ? `<section class="overview-card population">
        ${counts?`<div class="overview-title"><span data-caption="AUDIENCE">用户与群聊</span></div>${counts}`:''}
        ${changes?`<div class="overview-title"><span data-caption="CHANGES">今日变动</span></div>${changes}`:''}</section>`:''}
      ${ranking('top_commands','今日热门指令','COMMANDS',r=>r.command)}
      ${ranking('top_users','今日活跃用户','TOP USERS',r=>stats.nicknames?.[r.user_id] || r.user_id)}
      ${ranking('top_groups','今日活跃群聊','TOP GROUPS',r=>names.get(String(r.group_id)) || r.group_id)}`;
  }

  function pluginList() {
    if (catalog.error) return reload(catalog.error);
    if (!catalog.pages) return '<div class="note">正在获取站点页面…</div>';
    const kind = p => p.source==='module' ? 'module' : 'plugin';
    const list = catalog.pages.filter(p => filters.kind==='all' || filters.kind===kind(p));
    if (!list.length) return `<div class="note">当前站点暂无${filters.kind==='all'?'已注册的':filters.kind==='module'?'模块':'插件'}页面</div>`;
    return list.map(p => {
      const type = kind(p), name = type==='module' ? '模块' : '插件';
      const source = p.source_name ? name+' · '+p.source_name : name;
      return `<button class="panel-row" ${web('custom/'+p.key)} data-label="${esc(p.label || p.key)}">
        <span class="panel-symbol ${type}">${icon(type==='module'?'module':'plugins',43,4)}</span>
        <span class="grow"><span class="cut">${esc(p.label || p.key)}</span><span class="sub cut">${esc(source)}</span></span>
        ${icon('arrow',31,4)}</button>`;
    }).join('');
  }
  function plugins() {
    return `<section class="overview-card tools">
      <button class="plugins-main" ${web('plugins')}>
        <span>插件与模块管理${icon('arrow',32,5)}</span>
        <span>启停、配置与更新</span>
        <svg class="tool-art" viewBox="0 0 250 188" aria-hidden="true">
          <defs><g id="cube" stroke="#fff" stroke-width="2" stroke-linejoin="round">
            <path d="M5 34L60 4 115 34 60 65Z" fill="#fff8ff"/>
            <path d="M5 34L60 65V125L5 94Z" fill="currentColor" fill-opacity=".48"/>
            <path d="M60 65L115 34V94L60 125Z" fill="currentColor"/></g></defs>
          <path d="M21 116L130 54 239 116 130 178Z" fill="#8860e8" fill-opacity=".12"/>
          <use href="#cube" x="101" y="8" color="#ff79b8"/><use href="#cube" x="40" y="46" color="#9770fc"/>
          <path d="M42 17V41M30 29H54M222 125V147M211 136H233" stroke="#a67afa" stroke-width="4" stroke-linecap="round"/>
        </svg>
      </button>
      <div class="tool-links"><button ${web('market')}>${icon('market',44)}插件市场</button>
        <button ${web('')}>${icon('dashboard',41)}Web 面板</button></div>
      </section>
      <section class="overview-card registry">
        <div class="overview-title"><span>Web 页面</span>${switches('kind',[['all','全部'],['plugin','插件'],['module','模块']])}</div>
        ${pluginList()}
      </section>`;
  }
  const html = index => `<div id="feed" class="scroll overview ${index===1?'stats':'plugins'}-feed">
    ${index===1?statistics():plugins()}</div>`;
  return {load,loading,select,html,filters};
};
