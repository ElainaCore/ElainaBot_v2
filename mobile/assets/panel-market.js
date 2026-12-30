'use strict';
window.market = async function() {
  const {api,show,back,esc,icon,confirm,go,site,toast}=Mobile;
  const category = item=>item.category || '未分类';
  const kind = item=>/^(module|mod)$/i.test(item.type)?'模块':/^(single|alone|standalone)$/i.test(item.type)?'独立插件':'插件';
  // Work belongs to the extension, not its transient detail page.
  const jobs=new Map();
  const key=item=>JSON.stringify([item.type,item.name]);
  const suffix = item=>item.has_update?'可更新':item.installed?'已安装':'详情';
  const note = text=>`<div class="pad sub">${esc(text)}</div>`;
  const row = (name,desc,id,cls='')=>`<button class="row ${cls}" data-id="${id}"><span class="grow">${esc(name)}
    ${desc?`<span class="sub">${esc(desc)}</span>`:''}</span>${icon('arrow',16)}</button>`;
  const symbol = item=>`<span class="mk-symbol ${kind(item)==='模块'?'mk-mod':''}">${icon(kind(item)==='模块'?'module':'plugins',23)}</span>`;
  const page=show('插件市场',`<div class="card">
    <div class="mk-search">${icon('search',20)}<input type="search" placeholder="搜索名称、作者或功能" aria-label="搜索扩展">
      <button aria-label="刷新市场" data-act="refresh">${icon('refresh',22)}</button></div>
    <div class="mk-actions">
      <button data-act="manage">${icon('config',20)}管理扩展</button>
      <button data-act="local">${icon('folder',21)}本地源码</button>
    </div></div>
    <div class="segments">${['全部','插件','模块','已安装','可更新'].map((s,i)=>`<button data-tab="${i}" class="${i?'':'active'}">${s}</button>`).join('')}</div>
    <div class="mk-meta"><span class="grow">正在读取市场…</span><select aria-label="分类"><option value="">全部分类</option></select></div>
    <div class="card mk-list"></div>`);
  page.classList.add('mk-root');
  const list=page.querySelector('.mk-list'), search=page.querySelector('input'), select=page.querySelector('select');
  const refresh=page.querySelector('[data-act=refresh]');
  let items=[], index=0, generation=0;
  function render() {
    const query=search.value.trim().toLowerCase();
    const visible=items.map((item,i)=>{
      if (select.value && select.value!==category(item)) return '';
      if (![true,kind(item)!=='模块',kind(item)==='模块',item.installed,item.has_update][index]) return '';
      if (![item.name,item.author,item.description,item.tags].join(' ').toLowerCase().includes(query)) return '';
      const job=jobs.get(key(item));
      return `<button class="row mk-item" data-id="${i}" ${job?'disabled aria-busy="true"':''}>${symbol(item)}
        <span class="grow"><b class="cut">${esc(item.name)}</b>
        <span class="sub cut">${esc([kind(item),item.version,item.author].filter(Boolean).join(' · '))}</span>
        <span class="mk-intro">${esc(item.description)}</span></span>
        <span class="mk-action ${!job&&item.installed&&!item.has_update?'done':''}">${job || suffix(item)}</span></button>`;
    }).filter(Boolean);
    page.querySelector('.mk-meta span').textContent=visible.length+' 个扩展';
    list.innerHTML=visible.join('') || note('暂无匹配的扩展');
  }
  async function load(force=false) {
    const request=++generation;
    refresh.disabled=true;
    page.querySelector('.mk-meta span').textContent='正在读取市场…';
    try {
      if (force) await api('/api/market/refresh',{});
      const [all,cats]=await Promise.all([api('/api/market/list'),api('/api/market/categories').catch(()=>({}))]);
      if (request!==generation) return;
      items=all.data || [];
      const previous=select.value;
      const options=[...new Set([...(cats.data || []),...items.map(category)])];
      select.innerHTML='<option value="">全部分类</option>'+options.map(val=>`<option>${esc(val)}</option>`).join('');
      select.value=options.includes(previous)?previous:'';
      render();
    } catch(e) {
      if (request!==generation) return;
      page.querySelector('.mk-meta span').textContent='市场加载失败';
      list.innerHTML=`<button data-act="refresh" class="row blue">${esc(e.message)} · 重试</button>`;
    } finally {if (request===generation) refresh.disabled=false;}
  }
  search.oninput=select.onchange=render;
  page.onclick=async e=>{
    const btn=e.target.closest('button');
    if (!btn || btn.disabled) return;
    if (btn.dataset.tab) {
      page.querySelector('.segments .active').classList.remove('active');
      btn.classList.add('active');index=+btn.dataset.tab;render();return;
    }
    if (btn.dataset.act==='refresh') return load(true);
    if (btn.dataset.act==='manage') return go('plugins');
    if (btn.dataset.act==='local') return local();
    if (btn.dataset.id) await detail(items[+btn.dataset.id]);
  };
  async function detail(item) {
    const el=show(item.name,note('正在读取详情…'));
    const response=await api('/api/market/detail',{name:item.name}).catch(()=>null);
    if (!el.isConnected) return;
    if (response?.data?.type===item.type) item={...response.data,...item};
    const url=item.github || item.url || item.download_url;
    const {name,type,branch,path,alone}=item;
    const action=item.has_update?'更新':item.installed?'重新安装':'安装';
    const remove=item.installed && (item.name!=='system' || kind(item)==='模块');
    const fields=[['类别',kind(item)+' · '+category(item)],['作者',item.author],['市场版本',item.version],
      ['当前版本',item.local_version],['来源',url],['分支',branch],['路径',path]];
    el.innerHTML=`<div class="card pad mk-detail"><div class="mk-name">${symbol(item)}<strong>${esc(name)}</strong></div>
      <p>${esc(item.description || '暂无说明')}</p>
      <div class="mk-actions"><button data-read class="btn">查看说明</button>
        <button class="btn primary" data-install>${action}</button></div></div>
      <div class="card">${fields.filter(([,v])=>v).map(([k,v])=>`<div class="row mk-pair"><span>${k}</span><span>${esc(v)}</span></div>`).join('')}</div>
      ${remove?`<div class="card"><label class="row"><input type="checkbox" checked>卸载时保留数据目录</label>
        <button class="row danger" data-remove>卸载${kind(item)}</button></div>`:''}`;
    const id=key(item);
    el.onclick=async e=>{
      const btn=e.target.closest('button');
      if (!btn || jobs.has(id)) return;
      if (btn.hasAttribute('data-read')) {
        const reader=show('使用说明',note('正在读取说明…'));
        try {
          const {files}=await api('/api/market/preview',{github:url,branch,path});
          reader.innerHTML=files?.map((f,i)=>`<details class="card" ${i?'':'open'}><summary class="pad">${esc(f.name)}</summary>
            <pre class="mk-doc">${esc(f.content)}</pre></details>`).join('') || note('该扩展未提供说明文档');
        } catch(err) {reader.innerHTML=note(err.message);}
        return;
      }
      const uninstall=btn.hasAttribute('data-remove'), keep=el.querySelector('input')?.checked;
      const verb=uninstall?'卸载':action;
      const message=uninstall?(keep?'将移除该扩展的代码，保留数据目录。':'将移除该扩展及其数据，无法撤销。')
        :'来源 '+url+'\n扩展会在站点上运行。请确认来源可信，已有文件可能被覆盖。';
      if (!await confirm(verb+'「'+name+'」','站点 '+site+'\n'+message,verb,uninstall) || !el.isConnected) return;
      const label=btn.textContent;
      btn.textContent=verb+'中…';
      jobs.set(id,btn.textContent);
      el.querySelectorAll('button,input').forEach(control=>control.disabled=true);
      render();
      try {
        const result=uninstall ? await api('/api/market/uninstall',{name,type,keep_data:keep})
          : await api('/api/market/install',{name,type,github:url,branch,path,alone});
        toast(name+' · '+(result.message || verb+'完成'));
        await back(el);
        await load();
      } catch (err) {
        toast(name+' · '+err.message);
      } finally {
        jobs.delete(id);
        if (list.querySelector('.mk-item')) render();
        btn.textContent=label;
        el.querySelectorAll('button,input').forEach(control=>control.disabled=false);
      }
    };
  }
  async function local() {
    const el=show('本地插件源码',note('正在读取…'));
    try {
      const {plugins}=await api('/api/market/local');
      el.innerHTML=`<div class="card">${plugins.map((f,i)=>row(f.name,f.path,i)).join('')||note('暂无本地插件')}</div>`;
      el.onclick=async e=>{
        const btn=e.target.closest('[data-id]');
        if (!btn) return;
        const f=plugins[btn.dataset.id];
        const fileView=show(f.name,note('正在读取…'));
        try {
          const {files}=await api('/api/market/local/read',{path:f.path});
          fileView.innerHTML=`<div class="card">${files.map((file,i)=>row(file.name,file.path,i)).join('') || note('没有可读文件')}</div>`;
          fileView.onclick=ev=>{
            const button=ev.target.closest('[data-id]');
            if (!button) return;
            const file=files[button.dataset.id];
            if (file.editable===false || typeof file.content!=='string') return toast('此文件无法编辑');
            const editor=show(file.name,`<div class="mk-editor"><span class="sub">${esc(file.path)}</span>
              <textarea class="card" autocorrect="off" spellcheck="false" aria-label="文件内容"></textarea><button class="btn primary">保存修改</button></div>`);
            const field=editor.querySelector('textarea'), save=editor.querySelector('button');
            field.value=file.content;
            editor.beforeBack=()=>save.disabled ? Mobile.confirmLeave() : field.value===file.content || confirm('放弃未保存的更改？',file.path,'放弃',true);
            save.onclick=async ()=>{
              if (!await confirm('覆盖站点上的源文件？',site+'\n'+file.path,'保存',true)) return;
              field.readOnly=save.disabled=true;
              try {
                const result=await api('/api/market/local/save',{files:[{path:file.path,content:field.value}]});
                file.content=field.value;toast(result.message || '已保存');
              } finally {field.readOnly=save.disabled=false;}
            };
          };
        } catch(err) {fileView.innerHTML=note(err.message);}
      };
    } catch(err) {el.innerHTML=note(err.message);}
  }
  await load();
};
