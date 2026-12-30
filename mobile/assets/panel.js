'use strict';
// Packaged controllers in the isolated station WebView. No native JavaScript bridge.
(() => {
  const {route,prefix,site} = document.body.dataset;
  const handoff = sessionStorage.getItem('elaina.handoff');
  sessionStorage.removeItem('elaina.handoff');
  const appid = /^[\w-]{1,128}$/.test(handoff || '') ? handoff : document.body.dataset.appid;
  window.__elainaCurrent = () => appid;
  const views = document.getElementById('views'), notice = document.getElementById('notice');
  const esc = v => String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
  const icon = (id,size=22,weight=4) => window.icon(id,size,weight,'px');
  let timer, dialog, locked = false;
  function toast(message) {
    clearTimeout(timer);
    notice.textContent = message || '操作失败';
    notice.hidden = false;
    timer = setTimeout(()=>notice.hidden=true,3200);
  }
  function confirm(title,text,action='确定',danger=false) {
    if (dialog) return Promise.resolve(false);
    return new Promise(resolve=>{
      const sheet = document.createElement('div');
      sheet.className='shade';
      sheet.innerHTML=`<section role="dialog" aria-modal="true">
        <strong>${esc(title)}</strong><p>${esc(text)}</p>
        <div><button>取消</button><button class="${danger?'danger':'blue'}" data-ok>${esc(action)}</button></div>
        </section>`;
      dialog = answer => {sheet.remove();dialog=null;resolve(answer);};
      sheet.onclick = e => {
        if (e.target===sheet || e.target.tagName==='BUTTON') dialog(e.target.hasAttribute('data-ok'));
      };
      document.body.append(sheet);
      sheet.querySelector('button').focus();
    });
  }
  function confirmLeave() {
    return confirm('操作尚未完成，确定离开？','离开后未保存的修改会丢失。已提交的操作可能仍在站点执行，请刷新确认结果后再操作。','离开');
  }
  async function api(path,body,method=body===undefined?'GET':'POST') {
    if (!path.startsWith('/api/')) throw Error('无效的站点接口');
    const options = {method,credentials:'same-origin',redirect:'error',cache:'no-store'};
    if (body instanceof FormData) options.body=body;
    else if (body!==undefined) {options.body=JSON.stringify(body);options.headers={'Content-Type':'application/json'};}
    // Bound both the wait for headers and a stalled response body. Never replay a write.
    const controller=new AbortController();
    const deadline=setTimeout(()=>controller.abort(),180000);
    try {
      const response = await fetch(prefix+path,{...options,signal:controller.signal}).catch(()=>{throw Error('连接站点失败，请检查网络');});
      if (response.status===401) {
        location.replace(prefix+'/web/login');
        throw Error('登录已过期');
      }
      const result = await response.json().catch(()=>null);
      if (!response.ok || !result || result.success===false || result.ok===false)
        throw Error(result?.message || result?.error || '站点返回异常（HTTP '+response.status+'）');
      return result;
    } catch (err) {
      if (controller.signal.aborted) throw Error(method==='GET'?'读取超时，请刷新重试':'请求超时，站点可能仍在处理，请先刷新确认结果');
      throw err;
    } finally {clearTimeout(deadline);}
  }
  function show(title,html='',onOpen) {
    const prev=views.lastElementChild;
    if (prev) prev.hidden=true;
    const page=document.createElement('section');
    page.className='page';
    if (prev) {
      page.innerHTML=`<header><button aria-label="返回">${icon('back')}</button><strong class="cut">${esc(title)}</strong></header>`;
      page.querySelector('button').onclick=()=>back();
    } else document.title='Elaina · '+title;
    const content=document.createElement('div');
    content.className='content';
    content.innerHTML=html;
    page.append(content);
    views.append(page);
    if (onOpen) onOpen(content);
    return content;
  }
  async function back(expected) {
    // An async completion may dismiss only its own page, never a newer page or dialog.
    const page=views.lastElementChild;
    if (expected && (dialog || page?.lastElementChild!==expected)) return false;
    if (dialog) {dialog(false);return false;}
    if (locked || !page?.previousElementSibling) return false;
    locked=true;
    try {
      if (page.lastElementChild.beforeBack && !await page.lastElementChild.beforeBack()) return false;
      if (views.lastElementChild!==page) return false;
      page.remove();
      views.lastElementChild.hidden=false;
      return true;
    } finally {locked=false;}
  }
  async function allowExit() {
    for (const page of Array.from(views.children).reverse()) {
      const content = page.lastElementChild;
      if (content.beforeBack && !await content.beforeBack()) return false;
    }
    return true;
  }
  window.__elainaNavigate = async dashboard => {
    if (dialog || locked || !await allowExit()) return;
    if (dashboard) location.assign(prefix+'/web/');
    else location.reload();
  };
  window.__elainaBack = close => {
    if (dialog) {dialog(false);return true;}
    if (!close && views.childElementCount>1) {back();return true;}
    if (!Array.from(views.children).some(p=>p.lastElementChild.beforeBack)) return false;
    allowExit().then(ok=>{if(ok)location.href=prefix+'/web/__elaina_mobile/close';});
    return true;
  };
  async function go(name) {
    if (!/^(?:plugins|market|openapi|custom\/[^/?#\\]+)$/.test(name) || !await allowExit()) return;
    if (name!=='openapi') sessionStorage.setItem('elaina.handoff',appid);
    location.href=prefix+'/web/'+name;
  }
  window.Mobile={api,esc,icon,toast,show,back,confirm,confirmLeave,go,appid,site};

  // Custom pages supply arbitrary HTML and scripts. Parse the document inertly first,
  // add the layout switch and the station's base path, then run it in this separate WebView.
  async function custom(key) {
    const path = prefix+'/api/web-pages/'+encodeURIComponent(key);
    const root = prefix+'/web/__elaina_mobile/';
    const [response,registry] = await Promise.all([
      fetch(path,{credentials:'same-origin',cache:'no-store',redirect:'error'}),
      api('/api/web-pages').catch(()=>null)
    ]);
    if (response.status===401) return location.replace(prefix+'/web/login');
    if (!response.ok || !response.headers.get('content-type')?.includes('text/html'))
      throw Error('无法打开扩展页面，请检查插件或模块是否已启用');
    const label = registry?.pages?.find(p=>p.key===key)?.label || key;
    const doc = new DOMParser().parseFromString(await response.text(),'text/html');
    doc.querySelectorAll('meta[name="viewport" i],base').forEach(el=>el.remove());
    if (prefix) for (const attr of ['src','href','action','poster']) {
      doc.querySelectorAll('['+attr+']').forEach(node=>{
        const value=node.getAttribute(attr);
        if (/^\/(api|web)\//.test(value) && !value.startsWith(prefix+'/')) node.setAttribute(attr,prefix+value);
      });
    }
    doc.documentElement.dataset.elainaCustom=key;
    doc.title='Elaina · '+label;
    doc.head.insertAdjacentHTML('afterbegin',`<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
      <base href="${esc(path)}"><script src="${esc(root)}panel-paths.js" data-prefix="${esc(prefix)}"
      data-key="${esc(key)}" data-site="${esc(site)}" data-appid="${esc(appid)}"></script>`);
    doc.head.insertAdjacentHTML('beforeend',`<link id="ec-adapted-style" rel="stylesheet" media="not all" href="${esc(root)}panel-custom.css">
      <script defer src="${esc(root)}panel-custom.js"></script>`);
    const mobile = '<!doctype html>'+doc.documentElement.outerHTML;
    // Match the framework's iframe URL before any extension script runs. A <base>
    // alone cannot fix new URL('../ext/...', location.href) or pathname checks.
    if (location.pathname!==path) history.replaceState(history.state,'',path+location.search+location.hash);
    document.open();
    document.write(mobile);
    document.close();
  }
  addEventListener('unhandledrejection',e=>toast(e.reason?.message || '请求未完成'));
  async function start() {
    if (route==='plugins') await window.pluginManager();
    else if (route==='market') await window.market();
    else if (route==='tools') await window.stationTools();
    else if (route==='platform') await window.platformExtras();
    else await custom(route.slice(7));
  }
  start().catch(err=>{
    const page=show('加载失败',`<div class="card pad">${esc(err.message)}<p><button class="btn">重新加载</button></p></div>`);
    page.querySelector('button').onclick=()=>location.reload();
  });
})();
