'use strict';
// The QQ menu endpoint only permits specific c2c or group targets, up to 20 IDs per call.
window.panelTargets = async () => {
  const {show,api,appid,site,toast,confirm,esc,icon,back} = Mobile;
  const base = '/api/openapi/menu-panel/';
  const view=show('指令面板关联对象',`<div class="card pad"><label>机器人<select class="input" aria-label="机器人"></select></label></div>
    <div class="segments"><button class="active" data-scope="c2c">私聊</button><button data-scope="group">群聊</button></div>
    <div class="card" data-panels></div>`);
  const bots=view.querySelector('select'), list=view.querySelector('[data-panels]');
  let next='', records=[], ticket=0, scope='c2c';
  const note=text=>`<div class="pad sub">${esc(text)}</div>`;
  async function load(append=false) {
    const request=++ticket;
    if (!append) { next='';records=[];list.innerHTML=note('正在读取面板…'); }
    if (!bots.value) {list.innerHTML=note('暂无可用机器人');return;}
    try {
      const params=new URLSearchParams({scope,appid:bots.value,cursor:next,limit:20});
      const {data}=await api(base+'panels?'+params);
      if (request!==ticket) return;
      records.push(...(data.records||[]));
      next=data.is_end || data.next_cursor===next?'':data.next_cursor;
      list.innerHTML=records.map((r,i)=>`<button class="row" data-panel="${i}">
        <span class="grow">${esc(r.panel?.remark || r.panel_id)}
        <span class="sub">${r.target_type==='specific'?'指定对象':'全部对象'} · ${esc(r.panel_id)}</span></span>${icon('arrow',16)}</button>`).join('') || note('暂无此场景的指令面板');
      if (next) list.insertAdjacentHTML('beforeend','<button class="row blue" data-more>加载更多</button>');
    } catch(e) {
      if (request===ticket) list.innerHTML=`<button class="row blue" data-retry>${esc(e.message)} · 重试</button>`;
    }
  }
  async function edit(record) {
    if (record.target_type!=='specific') return toast('此面板适用于全部对象，请先在开放平台配置指定对象面板');
    const id=record.panel_id, selected=bots.value, recordScope=scope;
    const key=scope==='group'?'group_openids':'user_openids';
    const detail=show('修改关联对象',`<div class="card pad"><b>${esc(record.panel?.remark || id)}</b>
      <span class="sub">${esc(site)} · ${esc(selected)} · ${esc(id)}</span><p data-existing class="sub">正在读取已关联对象…</p></div>
      <div class="card pad"><label>${scope==='group'?'群':'用户'} OpenID
        <textarea rows="5" class="input" placeholder="每行一个，单次最多 20 个"></textarea></label>
        <div class="row"><button data-op="del" class="btn danger grow">移除关联</button>
        <button data-op="add" class="btn primary grow">添加关联</button></div></div>`);
    const field=detail.querySelector('textarea');
    let busy=false;
    detail.beforeBack=()=>busy ? Mobile.confirmLeave() : !field.value.trim() || confirm('放弃未提交的修改？',id,'放弃',true);
    detail.onclick=async e=>{
      const op=e.target.closest('[data-op]')?.dataset.op;
      if (!op || busy) return;
      const ids=[...new Set(field.value.trim().split(/[\s,，]+/).filter(Boolean))];
      if (!ids.length || ids.length>20) return toast('每次可提交 1 至 20 个 OpenID');
      const action=op==='add'?'添加关联':'移除关联';
      if (!await confirm(action+'？',[site,selected,id,...ids].join('\n'),action,op==='del')) return;
      field.readOnly=busy=true;
      try {
        const r=await api(base+'targets',{appid:selected,panel_id:id,op,[key]:ids},'PUT');
        field.value=''; busy=false; toast(r.message||'关联已更新');
        await back(detail);
        if (view.isConnected && bots.value===selected && scope===recordScope) await load();
      } finally {field.readOnly=busy=false;}
    };
    const {data}=await api(base+'panel?'+new URLSearchParams({appid:selected,panel_id:id})).catch(()=>({data:record}));
    detail.querySelector('[data-existing]').textContent=(data?.[key]||record[key])?.join('、') || '当前面板未返回关联列表';
  }
  view.onclick=e=>{
    const btn=e.target.closest('button');
    if (!btn) return;
    if (btn.dataset.scope) {
      scope=btn.dataset.scope;
      view.querySelectorAll('[data-scope]').forEach(b=>b.classList.toggle('active',b===btn));
      load();
    } else if (btn.hasAttribute('data-panel')) edit(records[btn.dataset.panel]);
    else if (btn.hasAttribute('data-more')) load(true);
    else if (btn.hasAttribute('data-retry')) load();
  };
  bots.onchange=()=>load();
  try {
    const {data}=await api(base+'bots');
    for (const bot of data.bots) bots.add(new Option(bot.name+' · '+bot.appid,bot.appid,false,String(bot.appid)===appid));
    await load();
  } catch(e) {list.innerHTML=note(e.message);}
};
