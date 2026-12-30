'use strict';
// Runs only in the panel WebView. The app bridge and the chat's local storage are not exposed.
window.pluginManager = async function () {
  const {api, esc, icon, toast, show, back, confirm, go, site, appid} = Mobile;
  const btn = (action, label, id='', style='btn') =>
    `<button type="button" class="${style}" data-pm="${action}" data-id="${esc(id)}">${label}</button>`;
  const sub = text => `<span class="sub">${esc(text)}</span>`;
  const arrow = icon('arrow',16);
  const note = text => `<div class="pad sub">${esc(text)}</div>`;
  const size = n => n<1024 ? n+' B' : (n/1024).toFixed(1)+' KB';
  const stem = file => file.name.replace(/\.py$/,'');
  const entry = d => d.is_large && ['index.py','app.py','main.py'].map(name => d.files.find(f => f.name===name)).find(Boolean);
  const page = (title,cls,html) => {
    const el = show(title,html);
    el.classList.add('pm-page',cls);
    return el;
  };
  function bind(el,actions) {
    el.onclick = async e => {
      const button = e.target.closest('button[data-pm]');
      if (!button || button.disabled || !el.contains(button)) return;
      button.disabled = true;
      try { await actions[button.dataset.pm](button.dataset.id,button); }
      catch (err) { if (el.isConnected) toast(err.message || '操作失败'); }
      finally { button.disabled = false; }
    };
  }

  let kind = 'all', items = [], pages = [], ticket = 0;
  const root = page('插件与模块管理','pm-root',`
    <div class="card">
      <div class="pm-search">${icon('search',20)}<input type="search" aria-label="搜索插件或模块" placeholder="搜索名称、文件或指令">
        ${btn('refresh',icon('refresh',22)+'<span>刷新</span>','','pm-refresh')}</div>
      <div class="pm-shortcuts">
        ${btn('create',icon('plus',21)+'新建插件','','')}
        ${btn('upload',icon('update',21)+'上传','','')}
        ${btn('market',icon('market',21)+'插件市场','','')}
      </div>
    </div>
    <div class="segments pm-filter"></div><div class="pm-warnings"></div>
    <div class="card pm-list">${note('正在读取站点扩展…')}</div>`);
  const search = root.querySelector('input');
  const list = root.querySelector('.pm-list');
  const filter = root.querySelector('.pm-filter');
  const status = item => item.error ? '异常' : item.enabled ? (item.module?'已启用':'已加载') :
    (item.module || item.status==='disabled' ? '已停用' : '未加载');
  const symbol = item => `<span class="pm-symbol ${item.module?'pm-module':''}">${icon(item.module?'module':'plugins',22)}</span>`;
  const label = item => item.display_name || item.meta?.name || item.name;
  const subtitle = item => [item.module?'模块':item.is_system?'系统插件':'插件',
    item.module?item.version:item.files.length+' 个文件',item.name!==label(item)?item.name:''].filter(Boolean).join(' · ');
  const badge = item => `<span class="pm-state ${item.error?'danger':item.enabled?'pm-on':''}">${status(item)}</span>`;

  function renderList() {
    const query = search.value.trim().toLowerCase();
    const matching = items.filter(p => !query || [label(p),p.name,p.description,p.meta?.description,
      ...p.files.map(f=>f.name+' '+(f.meta?.name||'')),...(p.commands||[]).map(c=>c.name+' '+c.pattern)]
      .join(' ').toLowerCase().includes(query));
    const visible = (p,k) => k==='all' || (k==='module')===p.module;
    filter.innerHTML = [['all','全部'],['plugin','插件'],['module','模块']].map(([key,name]) =>
      btn('filter',name+' '+matching.filter(p=>visible(p,key)).length,key,key===kind?'active':'')).join('');
    list.innerHTML = matching.filter(p => visible(p,kind)).map(p => btn('item',`
      ${symbol(p)}<span class="grow"><span class="cut">${esc(label(p))}</span>${sub(subtitle(p))}</span>
      ${badge(p)}${arrow}`,p.id,'row pm-item')).join('') || note(query?'没有匹配的插件或模块':'此分类暂无扩展');
  }
  async function scan() {
    const current = ++ticket;
    const [dirs,mods,summary,registered] = await Promise.all(['/api/plugins/scan-dirs','/api/modules/scan','/api/plugins/scan','/api/web-pages']
      .map(url => api(url).catch(e => ({failure:e.message}))));
    if (!root.isConnected || current!==ticket) return;
    pages = Array.isArray(registered.pages) ? registered.pages.filter(p=>p?.key && p.source_name) : [];
    const statuses = new Map((summary.plugins||[]).map(p=>[p.name,p.status]));
    items = [
      ...(dirs.dirs||[]).map(p=>({...p,id:'p/'+p.directory,name:p.directory,module:false,
        files:p.files||[],status:statuses.get(p.directory)})),
      ...(mods.modules||[]).map(m=>({...m,id:'m/'+m.name,module:true,files:[]}))
    ];
    root.querySelector('.pm-warnings').innerHTML = [dirs,mods].map((data,i) => data.failure
      ? btn('refresh',esc((i?'模块':'插件')+'读取失败 · '+data.failure+' · 重试'),'','row danger') : '').join('');
    renderList();
  }
  search.oninput = renderList;
  bind(root,{
    filter:id => { kind=id; renderList(); },
    item:id => inspect(items.find(item => item.id===id)),
    refresh:scan, market:() => go('market'),
    create:() => add(false), upload:() => add(true)
  });
  await scan();

  function handlers(item) {
    const names = {owner_only:'仅主人',group_only:'仅群聊',direct_only:'仅私聊',self_only:'仅自身'};
    return [['注册指令',item.commands],['戳一戳',item.nudge_handlers]].map(([title,rows]) =>
      !rows?.length ? '' : `<details class="card"><summary class="pad">${title} · ${rows.length}</summary>
      ${rows.map(h=>`<div class="row"><div class="grow">${esc(h.name || h.pattern || title)}
        ${sub([h.desc,...Object.keys(names).filter(k=>h[k]).map(k=>names[k])].filter(Boolean).join(' · '))}
        ${h.name && h.pattern ? sub(h.pattern) : ''}</div></div>`).join('')}</details>`).join('');
  }

  function inspect(item,fileName,updateParent) {
    if (!item) return;
    const el = page(fileName || label(item),'pm-detail','');
    let configs = [], file, main, generation = 0;
    const refresh = async () => {
      if (updateParent) await updateParent();
      else await scan();
      const updated = items.find(p=>p.id===item.id);
      if (!el.isConnected) return;
      if (!updated) { el.innerHTML = note('未找到扩展，请返回并刷新'); return; }
      item = updated;
      render();
    };
    async function getConfigs() {
      const token = ++generation;
      const area = el.querySelector('.pm-config');
      if (!area) return;
      try {
        const result = item.module ? item : await api('/api/plugins/config-files',{name:item.name});
        if (token!==generation || !area.isConnected) return;
        configs = result.config_files || [];
        area.innerHTML = configs.map((f,i) => btn('edit',`<span class="blue">${icon('config')}</span>
          <span class="grow">${esc(f.name)}${sub(f.format.toUpperCase()+' · '+size(f.size))}</span>${arrow}`,i,'row')).join('')
          || note('没有可编辑的配置文件');
      } catch (e) { area.innerHTML = btn('configs',esc(e.message)+' · 重试','','row blue'); }
    }
    function render() {
      file = fileName && item.files.find(f=>f.name===fileName);
      if (fileName && !file) { el.innerHTML = note('文件已移除'); return; }
      main = entry(item);
      const target = file || main || item;
      const identities = file ? [stem(file),file.meta?.name,item.name+'/'+stem(file)] : [item.name,label(item)];
      const links = pages.map((p,i)=>(p.source==='module')===item.module && identities.includes(p.source_name)
        ? btn('page',`<span class="blue">${icon('dashboard')}</span><span class="grow">${esc(p.label || p.key)}
          ${sub('打开扩展面板')}</span>${arrow}`,i,'row') : '').join('');
      const meta = file ? file.meta : item.module ? item : item.meta;
      const name = file ? meta?.name || file.name : label(item);
      const desc = meta?.description || (!file && item.description);
      const disabledParent = file && main && main!==file && !main.enabled;
      const key = item.name+(file ? '/'+stem(file) : '');
      el.innerHTML = `<div class="card">
        <div class="row">${symbol(item)}<span class="grow"><strong>${esc(name)}</strong>
        ${sub([file?item.name+'/'+file.name:item.name,meta?.version,meta?.author].filter(Boolean).join(' · '))}</span>
        ${file?'':badge(item)}</div>
        ${desc?`<div class="pm-meta">${esc(desc)}</div>`:''}
        ${file || item.module ? `<div class="pm-meta">${esc([file?size(file.size):'下次启动'+(item.persist_enabled?'启用':'停用'),target.last_modified].filter(Boolean).join(' · '))}</div>`:''}
        ${item.error?`<div class="pm-meta danger">${esc(item.error)}</div>`:''}
        ${disabledParent?note('请先启用插件入口文件'):item.module || file || main ?
          btn('toggle',`<span class="grow">${item.module?'模块':file?'文件':'插件'}开关</span>${sub(target.enabled?'已启用':'已停用')}
            <i class="pm-switch ${target.enabled?'pm-checked':''}"></i>`,'','row'):''}
        ${item.module?'':`${btn('bots',`<span class="grow">可用机器人</span>${sub(key)}${arrow}`,'','row')}
          ${file ? btn('source',`<span class="grow">查看与编辑源码</span>${arrow}`,'','row') : ''}
          ${btn('reload',`<span class="grow">重载插件</span>${icon('refresh',20)}`,'','row blue')}`}
      </div>
      ${links?`<div class="card">${links}</div>`:''}
      ${file?'':`<div class="pm-caption">配置文件</div><div class="card pm-config">${note('正在读取配置列表…')}</div>`}
      ${file || item.module?'':`<div class="pm-caption">插件文件 · ${item.files.length}</div><div class="card">
        ${item.files.map((f,i)=>btn('file',`<span class="grow">${esc(f.name)}${sub([f===main?'主入口':'',f.meta?.name,size(f.size)].filter(Boolean).join(' · '))}</span>
          ${sub(f.enabled?'已启用':'已停用')}${arrow}`,i,'row')).join('')}
        ${btn('create','新建文件','','row blue')}</div>${handlers(item)}`}
      ${!item.is_system && (item.module || (item.name==='alone' ? file : !file)) ?
        `<div class="card">${btn('remove','卸载'+(item.module?'模块':'插件'),'','row danger')}</div>`:''}`;
      if (!file) getConfigs();
    }
    async function apply(action) {
      const target = file || main || item;
      const reload = action==='reload';
      const verb = reload ? '重载' : target.enabled ? '停用':'启用';
      const name = item.name+(!reload && file ? '/'+file.name : '');
      const impact = item.module?'操作会改变当前站点的模块状态。':file && file!==main && !reload
        ? '所属插件可能会重新加载。' : '此操作会影响使用该插件的所有机器人。';
      if (!await confirm(verb+' '+name+'？',site+' · '+impact,verb,!reload && target.enabled) || !el.isConnected) return;
      const body = {name:item.name};
      if (!reload) {
        body.action = target.enabled ? 'disable' : 'enable';
        if (!item.module) body.file = stem(target);
      }
      const result = await api((item.module?'/api/modules/':'/api/plugins/')+action,body);
      toast(result.message || '操作成功');
      await refresh();
    }
    async function remove() {
      const name = file ? stem(file) : item.name;
      // The server resolves a directory before any same-named file in alone/.
      if (!/^[\p{L}\p{N}_ -]+$/u.test(name) || name.trim()!==name)
        return toast('卸载接口不支持该名称，无法安全确定目标');
      if (file && (await api('/api/plugins/folders')).folders.some(f=>f.name.toLowerCase()===name.toLowerCase()))
        return toast('存在同名插件目录，无法单独卸载此文件');
      if (!el.isConnected) return;
      const path = file?'plugins/alone/'+file.name:(item.module?'modules/':'plugins/')+name;
      const target = page('卸载扩展','pm-remove',`<div class="card pad">${esc(path)}
        ${sub(file?'将删除插件文件及对应依赖清单。':'将删除扩展目录中的程序文件。')}
        ${file?'':`<label class="pm-field pm-bool">保留框架支持的本地数据<input type="checkbox" checked></label>`}
        </div>${btn('remove','确认卸载','','btn danger pm-wide')}`);
      bind(target,{remove:async ()=>{
        const keep = !!target.querySelector('input')?.checked;
        if (!await confirm('卸载 '+name+'？',site+' · '+path+'\n'+(keep?'保留框架支持的本地数据。':'删除后无法恢复。'),'卸载',true) || !target.isConnected) return;
        const result = await api('/api/market/uninstall',{name,type:item.module?'module':'plugin',keep_data:keep});
        if (target.isConnected) {
          toast(result.message || '已卸载');
          if (await back(target)) await back(el);
        }
        if (updateParent) await updateParent();
        else await scan();
      }});
    }
    bind(el,{
      page:i=>go('custom/'+pages[i].key),
      toggle:()=>apply('toggle'), reload:()=>apply('reload'),
      file:i=>inspect(item,item.files[i].name,refresh), create:()=>add(false,item.name,refresh),
      source:()=>editor(file,false,refresh), edit:i=>editor(configs[i],true,refresh),
      configs:getConfigs, bots:()=>scope(item.name,file), remove
    });
    render();
  }

  async function add(upload,dir='',refresh=scan) {
    const el = page(upload?'上传扩展':'新建插件','pm-add','');
    const types = upload ? [['plugin','插件'],['module','模块']] : [['plugin','插件文件'],['folder','文件夹']];
    let type = upload && kind==='module' ? 'module' : 'plugin';
    const folders = new Set(['alone',...items.filter(p=>!p.module).map(p=>p.name)]);
    el.innerHTML = note('正在读取目录…');
    try {
      const data = await api('/api/plugins/folders');
      for (const f of data.folders) folders.add(f.path);
    } catch (_) { /* A scanned plugin directory can still be used. */ }
    if (!el.isConnected) return;
    function render() {
      const options = [...(type==='folder'?['']:[]),...folders];
      el.innerHTML = `<div class="card pad">
        <div class="segments">${types.map(([id,label])=>btn('type',label,id,id===type?'active':'')).join('')}</div>
        ${upload ? `<label class="pm-field">选择${type==='module'?'模块压缩包':'插件文件'}
          ${sub(type==='module'?'仅支持含 main.py 的 ZIP 压缩包':'支持单个 .py 文件或 ZIP 压缩包')}
          <input type="file" class="input" accept="${type==='module'?'.zip':'.py,.zip'}"></label>` :
          `<label class="pm-field">${type==='folder'?'文件夹名称':'文件名'}<input class="input" name="name"
            autocomplete="off" placeholder="${type==='folder'?'输入新文件夹名称':'自动补全 .py 后缀'}"></label>`}
        ${type==='module'?'':`<label class="pm-field" data-folder>${type==='folder'?'上级目录':'目标目录'}
          <select class="input">${options.map(f=>`<option value="${esc(f)}" ${dir===f?'selected':''}>${esc(f||'插件根目录')}</option>`).join('')}</select>
          </label>`}
      </div>${btn('save',upload?'上传':'创建','','btn primary pm-wide')}`;
    }
    el.onchange = () => {
      const folder = el.querySelector('[data-folder]');
      if (upload && folder) folder.hidden = /\.zip$/i.test(el.querySelector('input').files[0]?.name||'');
    };
    async function save() {
      const directory = el.querySelector('select')?.value;
      const input = el.querySelector('input');
      let path,body,warning;
      if (upload) {
        const f = input.files[0];
        if (!f || !f.size || !(type==='module'?/\.zip$/i:/\.(py|zip)$/i).test(f.name)) return toast('请选择支持的非空文件');
        const zip = /\.zip$/i.test(f.name);
        path = type==='module'?'/api/modules/upload':'/api/plugins/upload';
        body = new FormData();
        body.append('file',f);
        if (!zip) body.append('directory',directory);
        warning = (zip ? f.name+'\n压缩包可能替换同名目录。' : directory+'/'+f.name+'\n')+'请确认文件来源可信。';
      } else {
        const name = input.value.trim();
        if (!name || name==='.' || name==='..' || /[\\/\x00-\x1f]/.test(name)) return toast('请输入有效的名称');
        const folder = type==='folder';
        const filename = name.endsWith('.py') ? name : name+'.py';
        path = folder?'/api/plugins/create-folder':'/api/plugins/create';
        body = folder?{folder_name:name,parent_dir:directory}:{directory,filename};
        warning = 'plugins/'+(directory?directory+'/':'')+(folder?name:filename);
      }
      const verb = upload?'上传':'创建';
      if (!await confirm(verb+types.find(t=>t[0]===type)[1]+'？',site+'\n'+warning,verb,upload) || !el.isConnected) return;
      const result = await api(path,body);
      if (el.isConnected) { toast(result.message || verb+'成功'); await back(el); }
      await refresh();
    }
    bind(el,{type:id=>{if(type!==id){type=id;render();}},save});
    render();
  }

  // Values are associated with their original object keys, never with user-provided DOM IDs.
  function fields(parsed,config) {
    const values = [];
    function visit(obj,prefix) {
      return Object.keys(obj).map(key => {
        const value = obj[key];
        const path = prefix ? prefix+'.'+key : key;
        if (value && typeof value==='object' && !Array.isArray(value) && Object.keys(value).length)
          return `<div class="pm-caption">${esc(path)}</div>${visit(value,path)}`;
        const index = values.length;
        const rule = config.selectors?.[path];
        const info = rule?.help || config.comments?.[path];
        const title = rule?.label || key;
        let control,parse,attrs = `data-field="${index}" autocomplete="off" spellcheck="false"`;
        if (rule?.options?.length) {
          const options = rule.options;
          const selected = options.findIndex(o=>o.value===value || o.aliases?.includes(value));
          control = `<select class="input" ${attrs}>${selected<0?`<option value="-1">${esc(String(value))}</option>`:''}
            ${options.map((o,i)=>`<option value="${i}" ${i===selected?'selected':''}>${esc([o.group,o.label || String(o.value)].filter(Boolean).join(' · '))}</option>`).join('')}</select>`;
          parse = input => input.value==='-1'?value:options[Number(input.value)].value;
        } else if (typeof value==='boolean') {
          control = `<input type="checkbox" ${attrs} ${value?'checked':''}>`;
          parse = input => input.checked;
        } else if (typeof value==='string' && !value.includes('\n') && value.length<62) {
          const sensitive = /pass(word)?|secret|token|api[_-]?key|密钥|密码/i.test(key);
          control = `<input class="input" type="${sensitive?'password':'text'}" ${attrs} value="${esc(value)}">`;
          parse = input => input.value;
        } else if (typeof value==='number') {
          control = `<input class="input" type="number" step="any" ${attrs} value="${value}">`;
          parse = input => {
            if (!Number.isFinite(input.valueAsNumber)) throw Error(title+' 需要填写数字');
            return input.valueAsNumber;
          };
        } else {
          const text = typeof value==='string' ? value : JSON.stringify(value,null,2);
          control = `<textarea class="input" rows="4" ${attrs}>${esc(text)}</textarea>`;
          parse = input => {
            if (typeof value==='string') return input.value;
            try { return JSON.parse(input.value); } catch (_) { throw Error(title+' 需要有效的 JSON'); }
          };
        }
        values.push({obj,key,parse});
        return `<label class="pm-field ${control.includes('type="checkbox"')?'pm-bool':''}">
          <span>${esc(title)}${info?sub(info):''}</span>${control}</label>`;
      }).join('');
    }
    const html = visit(parsed,'');
    return {html,read(holder){
      const controls = [...holder.querySelectorAll('[data-field]')];
      const result = values.map((v,i)=>v.parse(controls[i]));
      values.forEach(({obj,key},i)=>{obj[key]=result[i];});
    }};
  }

  async function editor(file,config,refresh) {
    const el = page(file.name,'pm-editor',note('正在打开文件…'));
    const base = config?'/api/config-file/':'/api/plugins/';
    const read = () => api(base+'read',{path:file.path});
    let data;
    try { data = await read(); }
    catch (err) {
      if (el.isConnected) el.innerHTML = note(err.message || '文件加载失败');
      return;
    }
    if (!el.isConnected) return;
    const format = config ? data.format : 'python';
    let original = config ? data.raw : data.content;
    let parsed = data.parsed;
    // Reuse the framework's YAML parser without loading its desktop UI.
    let yaml;
    if (format==='yaml') {
      try { yaml = (await import(document.body.dataset.prefix+'/web/assets/js-yaml.js')).j; }
      catch (_) { /* Older sites still support editing the original YAML text. */ }
      if (!el.isConnected) return;
    }
    const visual = config && parsed && typeof parsed==='object' && Object.keys(parsed).length>0
      && (format==='json' || format==='yaml' && yaml);
    let mode = visual?'form':'raw', changed = false, pending = false, current = original;
    let form;
    el.beforeBack = () => pending ? Mobile.confirmLeave() : !changed || confirm('放弃更改？','尚未保存 '+file.name,'放弃',true);
    const holder = document.createElement('div');
    el.innerHTML = `<div class="card row"><span class="grow">${esc(format.toUpperCase())}${sub(site)}</span>
      ${visual?`<div class="segments">${btn('mode','表单','form','')}${btn('mode','原文','raw','')}</div>`:''}
      ${btn('save','保存','','btn primary')}</div>`;
    holder.className = 'card pad pm-content';
    el.append(holder);
    function render() {
      for (const b of el.querySelectorAll('[data-pm=mode]')) b.classList.toggle('active',b.dataset.id===mode);
      if (mode==='form') {
        form = fields(parsed,data);
        holder.innerHTML = form.html;
      } else {
        holder.innerHTML = '<textarea class="pm-code" aria-label="文件内容" autocomplete="off" autocapitalize="off" spellcheck="false"></textarea>';
        holder.querySelector('textarea').value = current;
      }
    }
    function content() {
      if (mode==='raw') return holder.querySelector('textarea').value;
      if (!changed) return current;
      form.read(holder);
      return format==='yaml' ? yaml.dump(parsed,{lineWidth:-1,noRefs:true}) : JSON.stringify(parsed,null,2);
    }
    holder.oninput = holder.onchange = () => { changed = true; };
    bind(el,{mode:id=>{
      if (mode===id || pending) return;
      current = content();
      if (id==='form') {
        try { parsed = format==='yaml'?yaml.load(current):JSON.parse(current); }
        catch (_) { return toast('请检查原文格式后再切换'); }
        if (!parsed || typeof parsed!=='object' || !Object.keys(parsed).length) return toast('当前内容仅支持原文编辑');
      }
      mode = id;
      render();
    },save:async ()=>{
      const text = content();
      if (!changed || text===original) return toast('没有需要保存的更改');
      if (!await confirm('保存 '+file.name+'？',site+'\n'+(config?'将覆盖站点配置，运行中的模块可能会自动重载。':'将覆盖站点上的插件源码，重载插件后生效。'),'保存') || !el.isConnected) return;
      pending = true;
      holder.querySelectorAll('input,textarea,select').forEach(control=>{control.disabled=true;});
      try {
        const latest = await read();
        if ((config?latest.raw:latest.content)!==original) return toast('文件已在其他地方修改，请重新打开后保存');
        if (!el.isConnected) return;
        const body = {path:file.path,content:text};
        if (config) body.format = format;
        const result = await api(base+'save',body);
        pending = changed = false;
        if (el.isConnected) {
          // The user may choose to stay if the save finishes during a leave prompt.
          original = current = text;
          toast(result.message || '已保存');
          await back(el);
        }
        await refresh();
      } finally {
        pending = false;
        holder.querySelectorAll('input,textarea,select').forEach(control=>{control.disabled=false;});
      }
    }});
    render();
  }

  async function scope(name,file) {
    const key = name+(file?'/'+stem(file):'');
    const el = page('可用机器人','pm-bots',note('正在读取机器人…'));
    let r,b;
    try { [r,b] = await Promise.all([api('/api/plugins/bots'),api('/api/bots')]); }
    catch (err) {
      if (el.isConnected) el.innerHTML = note(err.message || '无法读取机器人范围');
      return;
    }
    if (!el.isConnected) return;
    const mapping = r.plugin_bots;
    const original = Object.prototype.hasOwnProperty.call(mapping,key) ? mapping[key] : undefined;
    const selected = new Set((original||[]).map(String));
    const bots = new Map((b.data?.bots || b.bots || []).map(bot=>[String(bot.appid),bot.name]));
    for (const id of selected) if (!bots.has(id)) bots.set(id,'已移除的机器人');
    let mode = file && original===undefined ? 'inherit' : selected.size?'some':'all';
    const choices = [...(file?[['inherit','随插件']]:[]),['all','不限制'],['some','指定机器人']];
    function render() {
      el.innerHTML = `<div class="card pad"><strong>${esc(key)}</strong>
        <div class="pm-caption">运行范围</div><div class="segments">
        ${choices.map(([id,label])=>btn('mode',label,id,mode===id?'active':'')).join('')}</div></div>
        <div class="card">${mode==='some' ? Array.from(bots,([id,n]) =>
          `<label class="row"><span class="grow">${esc(n||id)}${sub(id+(id===String(appid)?' · 当前机器人':''))}</span>
          <input type="checkbox" value="${esc(id)}" ${selected.has(id)?'checked':''}></label>`).join('') || note('站点暂无机器人') :
            note(mode==='inherit'?'沿用所属插件的机器人设置。':'站点的所有机器人都可以使用。')}</div>
        ${btn('save','保存范围','','btn primary pm-wide')}`;
    }
    el.onchange = e => {
      const box = e.target;
      if (box.checked) selected.add(box.value); else selected.delete(box.value);
    };
    bind(el,{mode:id=>{mode=id;render();},save:async ()=>{
      if (mode==='some' && !selected.size) return toast('请至少选择一个机器人');
      const description = mode==='some' ? Array.from(selected).join('、') : mode==='all'?'不限制':'随插件';
      if (!await confirm('保存机器人范围？',site+' · '+key+'\n'+description,'保存')) return;
      // set_plugin_bots replaces the entire map, including entries from other extensions.
      const latest = (await api('/api/plugins/bots')).plugin_bots;
      const current = Object.prototype.hasOwnProperty.call(latest,key) ? latest[key] : undefined;
      if (JSON.stringify(current)!==JSON.stringify(original)) return toast('该范围已在其他地方修改，请返回后重新打开');
      const updated = {...latest,[key]:mode==='some'?Array.from(selected):[]};
      if (mode==='inherit') delete updated[key];
      if (!el.isConnected) return;
      const result = await api('/api/plugins/bots',{plugin_bots:updated});
      if (el.isConnected) { toast(result.message || '已保存'); await back(el); }
    }});
    render();
  }
};
