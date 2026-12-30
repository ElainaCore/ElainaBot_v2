'use strict';
// Optional legacy QQ operations. Nothing is requested until the user taps a control.
window.platformExtras = async function () {
  const {api,esc,icon,toast,show,go,confirm,appid,site} = Mobile;
  const post = (name,data={}) => api('/api/openapi/'+name,data);
  const row = (key,glyph,name,note) =>
    `<button class="row" data-plat="${key}">
       <span class="blue">${icon(glyph,23)}</span>
       <span class="grow">${name}<span class="sub">${note}</span></span>${icon('arrow',16)}
     </button>`;
  const button = (key,label,primary=false) =>
    `<button class="btn${primary?' primary':''}" data-plat="${key}">${label}</button>`;
  const identity = `<span class="sub">${esc(site)} · ${appid?'AppID '+esc(appid):'未选择机器人'}</span>`;
  const page = (title,markup) => {
    const view = show(title,markup);
    view.classList.add('platform-page');
    return view;
  };
  function bind(view,actions) {
    view.onclick = async e => {
      const b=e.target.closest('button[data-plat]');
      if (!b || b.disabled || !view.contains(b)) return;
      b.disabled=true;
      try { await actions[b.dataset.plat](b); }
      catch (err) { if (view.isConnected) toast(err.message || '请求未完成'); }
      finally { b.disabled=false; }
    };
  }
  function needBot(action) {
    return () => appid ? action() : toast('请先在客户端选择要管理的机器人');
  }
  const home=page('开放平台工具',`
    <section class="card pad platform-account"><strong>开放平台账号</strong>${identity}
      <p data-account role="status">通过 QQ 开放平台登录后，可验证旧版服务的授权状态。</p>
      <div class="platform-pair">${button('verify','验证授权') + button('open','打开开放平台',true)}</div>
    </section>
    <section class="card">
      ${row('targets','dashboard','功能面板关联对象','管理菜单与功能面板的适用对象')}
      ${row('notifications','message','站内通知','最近 20 条开放平台通知')}
      ${row('webhook','openapi','回调地址验证','向 QQ 平台验证地址，不会保存修改')}
      ${row('whitelist','lock','IP 白名单','查看并批量添加 IPv4 地址')}
    </section>
    <div class="sub pad">站内通知、回调验证和批量添加依赖旧版开放平台授权。若提示未登录，请先打开开放平台完成账号授权。</div>`);
  const account=home.querySelector('[data-account]');
  bind(home,{
    open:()=>go('openapi'),
    targets:()=>window.panelTargets(),
    verify:async()=>{
      if (!await confirm('验证开放平台授权','框架将向 QQ 核实旧版账号的授权状态。验证失败时，框架可能清除旧版登录记录。','继续验证')) return;
      const res=await post('verify-login');
      account.textContent=res.valid ? '授权有效'+(res.data?.uin?' · QQ '+res.data.uin:'')
        : (res.message || '授权无效')+'，请打开开放平台重新授权。';
    },
    notifications,
    webhook:needBot(webhook),
    whitelist:needBot(whitelist)
  });

  async function notifications() {
    const view=page('站内通知','<div data-list></div>');
    const list=view.querySelector('[data-list]');
    const refresh=async()=>{
      list.innerHTML='<div class="card pad">正在读取通知…</div>';
      try {
        const {data}=await post('notifications');
        const items=Array.isArray(data?.messages) ? data.messages.slice(0,20) : [];
        list.innerHTML=items.map(m=>`<article class="card pad">
          <strong>${esc(m.title || m.type || '站内通知')}</strong>
          <span class="sub">${esc(m.send_time)}</span><div class="platform-text">${esc(m.content)}</div>
        </article>`).join('') || '<div class="card pad">暂无站内通知</div>';
      } catch (err) {
        list.innerHTML=`<div class="card pad">${esc(err.message)}<p>${button('retry','重试')}</p></div>`;
      }
    };
    bind(view,{retry:refresh});
    await refresh();
  }

  function webhook() {
    const view=page('回调地址验证',`<section class="card pad"><strong>Webhook 回调地址</strong>${identity}
      <input class="input" type="url" name="webhook" autocomplete="off" spellcheck="false"
        aria-label="回调地址" placeholder="https://bot.example.com/webhook">
      <div class="platform-pair">${button('current','读取当前地址') + button('check','验证地址',true)}</div>
      <p class="sub">验证会由 QQ 开放平台向你配置的服务发起校验请求，不会更新已保存的回调地址。</p>
      <div data-result role="status"></div></section>`);
    const input=view.querySelector('input'), out=view.querySelector('[data-result]');
    input.oninput=()=>out.textContent='';
    bind(view,{
      current:async()=>{
        const before=input.value;
        const {data}=await post('webhook',{appid});
        if (input.value!==before) return;
        input.value=data?.webhook_url || '';
        out.textContent=input.value?'':'尚未配置回调地址';
      },
      check:async()=>{
        const address=input.value.trim();
        let url;
        try { url=new URL(address); } catch (_) {}
        if (!url || !['https:','http:'].includes(url.protocol) || url.username || url.password ||
            !/^https?:\/\//i.test(address) || /\s/.test(address)) throw Error('请填写完整的 HTTP 或 HTTPS 地址');
        out.textContent='';
        const {valid,message}=await post('webhook/check',{appid,webhook_url:address});
        if (input.value.trim()!==address) return;
        out.className=valid?'blue':'danger';
        out.textContent=message || (valid?'验证通过':'验证失败');
      }
    });
  }

  // The legacy API returns a QR-renderer URL. Never fetch it or load it as an image.
  // Encode only the expected QQ authorization payload with the bundled QR library.
  function paintCode(canvas,reply) {
    let payload;
    try {
      const link=new URL(reply.url);
      payload=link.origin==='https://q.qq.com' ? link : new URL(link.searchParams.get('data'));
    } catch (_) {}
    if (!payload || payload.origin!=='https://q.qq.com' || payload.pathname!=='/qrcode/check' ||
        payload.username || payload.password || !reply.qrcode || payload.searchParams.get('code')!==reply.qrcode)
      throw Error('平台未返回有效的 QQ 授权二维码');
    const qr=window.qrcode(0,'M');
    qr.addData(payload.href);
    qr.make();
    const n=qr.getModuleCount(), size=8;
    canvas.width=canvas.height=(n+8)*size;
    const ctx=canvas.getContext('2d');
    ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.fillStyle='#101723';
    for (let y=0;y<n;y++) for (let x=0;x<n;x++)
      if (qr.isDark(y,x)) ctx.fillRect((x+4)*size,(y+4)*size,size,size);
  }
  async function whitelist() {
    const view=page('IP 白名单',`<section class="card pad">
      <strong>批量添加</strong>${identity}
      <textarea class="input" aria-label="IPv4 地址" name="ips" rows="4" placeholder="每行一个 IPv4 地址，也可以用逗号分隔" spellcheck="false"></textarea>
      ${button('authorize','申请扫码授权',true)}
      <div class="platform-text" data-result role="status"></div>
    </section>
    <section class="card pad" data-qr hidden>
      <strong>使用手机 QQ 扫码授权</strong>
      <canvas aria-label="QQ 平台授权二维码"></canvas>
      <div class="platform-pair">${button('cancel','取消') + button('submit','已扫码，检查授权',true)}</div>
    </section>
    <section class="card"><div class="row"><span class="grow">已添加地址</span>${button('refresh','刷新')}</div><div data-list></div></section>`);
    const list=view.querySelector('[data-list]'), out=view.querySelector('[data-result]'), qr=view.querySelector('[data-qr]');
    const canvas=view.querySelector('canvas'), input=view.querySelector('textarea');
    const authorize=view.querySelector('[data-plat=authorize]');
    let existing=new Set(), request=0, challenge, pending=[], writing=false;
    const reset=()=>{
      challenge=null;pending=[];
      canvas.width=canvas.height=0;
      input.disabled=false;
      qr.hidden=true;
      authorize.hidden=false;
    };
    const refresh=async()=>{
      const id=++request;
      list.innerHTML='<div class="row sub">正在读取…</div>';
      try {
        const {data}=await post('whitelist',{appid});
        if (request!==id) return;
        const items=Array.isArray(data?.ip_list) ? data.ip_list : [];
        existing=new Set(items.map(i=>i.ip));
        list.innerHTML=items.map(i=>`<div class="row"><span class="grow">${esc(i.ip)}
          <span class="sub">${esc(i.description)}</span></span></div>`).join('') || '<div class="row sub">暂无已添加地址</div>';
      } catch (err) { if (request===id) list.innerHTML=`<div class="row danger">${esc(err.message)}</div>`; }
    };
    view.beforeBack=async()=>{
      if (writing && !await Mobile.confirmLeave()) return false;
      reset();
      return true;
    };
    bind(view,{
      refresh,cancel:reset,
      authorize:async()=>{
        const ips=[...new Set(input.value.trim().split(/[\s,，;；]+/).filter(Boolean))];
        if (!ips.length) throw Error('请输入 IPv4 地址');
        if (ips.some(ip=>ip.split('.').length!==4 || !ip.split('.').every(n=>/^(0|[1-9]\d{0,2})$/.test(n) && Number(n)<=255)))
          throw Error('请输入有效 IPv4 地址，不支持网段');
        pending=ips.filter(ip=>!existing.has(ip));
        if (!pending.length) throw Error('这些地址已在白名单内');
        if (!await confirm('申请白名单授权',site+' · AppID '+appid+'\n待添加 '+pending.length+' 个地址，已跳过现有地址。扫码后还需确认提交。','申请授权')) return;
        out.textContent='';
        input.disabled=true;
        try {
          // The site's add and delete operations share this QR challenge endpoint.
          const res=await post('whitelist/delete-qr',{appid});
          if (!view.isConnected) return;
          paintCode(canvas,res);
          challenge=res.qrcode;
          qr.hidden=false;
          authorize.hidden=true;
          qr.scrollIntoView({block:'nearest'});
        } catch (e) { reset(); throw e; }
      },
      submit:async()=>{
        if (!challenge) return;
        const current=challenge;
        const status=await post('whitelist/check-delete-auth',{appid,qrcode:current});
        if (current!==challenge || !view.isConnected) return;
        if (status.authorized!==true) throw Error('尚未收到授权，请扫码确认。过期后请取消并重新申请。');
        if (!await confirm('确认添加到白名单？',site+' · AppID '+appid+'\n'+pending.join('\n'),'确认添加')) return;
        if (current!==challenge || !view.isConnected) return;
        writing=true;
        const cancel=view.querySelector('[data-plat=cancel]');
        cancel.disabled=true;
        try {
          const {data,message}=await post('whitelist/batch-add',{appid,qrcode:current,ip_list:pending});
          if (!view.isConnected) return;
          const failed=Array.isArray(data?.failed_ips) ? data.failed_ips : [];
          out.textContent=(message || '批量添加已完成')+(failed.length?'\n未添加的地址\n'+failed.join('\n'):'');
          input.value=failed.join('\n');
          await refresh();
        } finally {
          writing=false;
          cancel.disabled=false;
          reset();
        }
      }
    });
    await refresh();
  }
};
