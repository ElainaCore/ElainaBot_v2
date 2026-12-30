// Message types and template keys follow the framework's message panel.
window.ElainaComposer = (() => {
    'use strict';
    const labels = {markdown:'Markdown',text:'文本',media:'媒体',ark:'ARK',card:'卡片'};
    const options = {
        markdown:['MD','支持排版、链接和公式'],
        text:['T','发送纯文本'],
        media:['folder','图片、视频、语音和文件'],
        ark:['module','链接、文本和大图卡片'],
        card:['dashboard','标题、描述、配图和跳转链接']
    };
    const templates = {
        23:['#DESC#','#PROMPT#'],
        24:['#DESC#','#PROMPT#','#TITLE#','#METADESC#','#IMG#','#LINK#','#SUBTITLE#'],
        37:['#PROMPT#','#METATITLE#','#METASUBTITLE#','#METACOVER#','#METAURL#']
    };
    const fields = {
        '#DESC#':'描述','#PROMPT#':'提示','#TITLE#':'标题','#METADESC#':'详情',
        '#IMG#':'图片地址','#LINK#':'跳转地址','#SUBTITLE#':'副标题','#METATITLE#':'标题',
        '#METASUBTITLE#':'副标题','#METACOVER#':'封面地址','#METAURL#':'跳转地址',
        title:'标题',description:'描述',pic_url:'图片地址',url:'跳转地址'
    };
    const values = obj => Object.entries(obj).map(([id,label])=>`<option value="${id}">${label}</option>`).join('');

    function choices(type) {
        return `<div class="ec-type-list" role="group" aria-label="选择消息类型">${Object.entries(options).map(([id,[symbol,detail]])=>{
            const mark = id==='markdown' || id==='text' ? symbol : window.icon(symbol,39,4);
            return `<button data-format="${id}" aria-pressed="${id===type}"><span class="ec-kind">${mark}</span>
                <span class="grow">${labels[id]}<small>${detail}</small></span>${id===type ? window.icon('check',37,6):''}</button>`;
        }).join('')}</div>`;
    }

    function webUrl(value) {
        if (!/^https?:\/\/[^\s]+$/i.test(value)) return false;
        try {
            const url = new URL(value);
            return !!url.host && !url.username && !url.password;
        } catch (_) { return false; }
    }

    // The panel stores the template name followed by at most 200 characters of JSON.
    function preview(value) {
        const match=/^\[(ARK|卡片):([^\]\r\n]{1,64})\]\s*([\[{][\s\S]*)$/.exec(value);
        if (!match) return;
        const kind=match[1]==='ARK' ? 'ARK '+match[2] : match[2]==='tuwen' ? '图文卡片' : '卡片 '+match[2];
        let title='', detail='';
        const links=[];
        const link=(name,url)=>{
            if (typeof url==='string' && webUrl(url)) links.push([name || '查看详情',url]);
        };
        try {
            const data=JSON.parse(match[3]);
            if (Array.isArray(data)) {
                const get=(rows,key)=>rows.find(x=>x?.key===key);
                const field=key=>get(data,key)?.value;
                title=field('#TITLE#') || field('#METATITLE#') || field('#DESC#') || field('#PROMPT#');
                detail=field('#METADESC#') || field('#METASUBTITLE#') || field('#SUBTITLE#') || field('#DESC#');
                link('查看详情',field('#LINK#') || field('#METAURL#'));
                const list=get(data,'#LIST#')?.obj;
                if (Array.isArray(list)) for (const row of list) {
                    if (Array.isArray(row?.obj_kv)) link(get(row.obj_kv,'desc')?.value,get(row.obj_kv,'link')?.value);
                }
            } else {
                title=data.title;
                detail=data.description;
                link('查看详情',data.url);
            }
        } catch (_) { /* A truncated record can still show its type. */ }
        const esc=App.esc;
        const html=`<div class="ec-card-preview"><small>${esc(kind)}</small>${title ? `<b>${esc(title)}</b>` : ''}
            ${detail && detail!==title ? `<span>${esc(detail)}</span>` : ''}
            ${links.map(([name,url])=>`<button class="ec-control" data-act="link" data-value="${esc(url)}">${esc(name)} ${window.icon('arrow',23,5)}</button>`).join('')}</div>`;
        return {html,summary:`[${kind}] ${title || detail || ''}`.trim()};
    }

    function edit({sheet,bind,present,title,sendType,draft,send,canReply}) {
        const page=sheet('高级消息',`<div class="ec-editor">
            <div class="ec-recipient cut">发送给　${App.esc(title)}</div>
            <div class="ec-editor-head">
                <label>消息类型<select name="type">${values(labels)}</select></label>
                <label>发送方式<select name="mode"><option value="default">自动</option>
                    <option value="active">主动</option><option value="passive">被动回复</option></select></label>
            </div>
            <section data-section="media" hidden>
                <label class="ec-field">媒体类型<select name="media-type">
                    ${values({1:'图片',2:'视频',3:'语音',4:'文件'})}</select></label>
                <button data-pick>${window.icon('folder',35)}<span class="cut">选择本地图片</span></button>
                <button data-clear-file hidden>移除附件</button>
                <label class="ec-field">网络地址<input name="media-url" type="url" placeholder="或输入 https://…" autocomplete="off"></label>
            </section>
            <section data-section="structured" hidden>
                <label class="ec-field">编辑方式<select name="editor"><option value="form">填写表单</option><option value="json">自定义 JSON</option></select></label>
                <label class="ec-field" hidden>ARK 模板<select name="template">
                    <option value="23">23 · 链接卡片</option><option value="24">24 · 文本卡片</option><option value="37">37 · 大图卡片</option></select></label>
                <label class="ec-field" hidden>模板 ID<input name="template-id" value="23" inputmode="numeric"></label>
                <label class="ec-field" hidden>卡片类型<input name="card" value="tuwen"></label>
                <div class="ec-card-fields"></div>
                <textarea class="ec-message-text" name="links" rows="2" aria-label="链接列表" placeholder="每行一条链接，例如&#10;查看详情 | https://example.com"></textarea>
                <textarea class="ec-message-text" name="json" rows="4" aria-label="自定义 JSON" spellcheck="false"></textarea>
            </section>
            <textarea class="ec-message-text" name="body" rows="3" aria-label="消息正文"></textarea>
            <button class="ec-primary" data-special>确认发送</button></div>`);
        const q=sel=>page.querySelector(sel), field=name=>q(`[name="${name}"]`);
        const type=field('type'), template=field('template'), editor=field('editor'), text=field('body');
        const mediaType=field('media-type'), url=field('media-url'), source=field('json'), links=field('links');
        const form=q('.ec-card-fields'), rawId=field('template-id');
        let file=null, picking=false;
        type.value=sendType;
        text.value=draft;
        // Keep independent form values when switching templates. Only visible keys are sent.
        form.innerHTML=Object.entries(fields).map(([key,label])=>`<label class="ec-field">${label}
            <input data-field="${key}" placeholder="${label.endsWith('地址')?'https://…':'选填'}"></label>`).join('');
        const inputs=[...form.querySelectorAll('input')];
        const formKeys=()=>type.value==='ark' ? templates[template.value] : ['title','description','pic_url','url'];
        const drafts={ark:'',card:''};
        let previous='';
        if (sendType==='ark' || sendType==='card') {
            if (/^\s*[\[{]/.test(draft)) {
                editor.value='json';
                drafts[sendType]=draft;
            } else {
                q(sendType==='ark'?'[data-field="#DESC#"]':'[data-field=title]').value=draft;
                if (sendType==='ark') q('[data-field="#METATITLE#"]').value=draft;
            }
        }
        function refresh() {
            const ark=type.value==='ark', media=type.value==='media', structured=ark || type.value==='card';
            const raw=editor.value==='json';
            if (previous && previous!==type.value) drafts[previous]=source.value;
            if (structured && previous!==type.value) source.value=drafts[type.value];
            previous=structured ? type.value : '';
            q('[data-section=structured]').hidden=!structured;
            q('[data-section=media]').hidden=!media;
            template.parentElement.hidden=!ark || raw;
            rawId.parentElement.hidden=!ark || !raw;
            field('card').parentElement.hidden=ark || !raw;
            source.hidden=!raw;
            source.placeholder=ark?'输入 ARK kv 数组（JSON）':'输入卡片内容对象（JSON）';
            links.hidden=raw || !ark || template.value!=='23';
            form.hidden=raw;
            const keys=formKeys();
            for (const el of inputs) el.parentElement.hidden=!keys.includes(el.dataset.field);
            q('[data-pick] span').textContent=file?.name || '选择本地'+mediaType.selectedOptions[0].textContent;
            q('[data-clear-file]').hidden=!file;
            url.parentElement.hidden=!!file;
            text.hidden=structured || (media && !file);
            text.placeholder=media ? '添加配文（选填）' : type.value==='markdown' ? '输入 Markdown 消息' : '输入文本消息';
        }
        type.onchange=editor.onchange=refresh;
        template.onchange=()=>{ rawId.value=template.value; refresh(); };
        mediaType.onchange=q('[data-clear-file]').onclick=()=>{ file=null; refresh(); };
        refresh();
        bind(page,'[data-pick]',async()=>{
            const kind=['','image','video','audio','file'][mediaType.value];
            picking=true;
            try {
                const picked=await App.pickMedia(kind);
                if (picked && present(page)) {
                    file={...picked,type:Number(mediaType.value)};
                    url.value='';
                    refresh();
                }
            } finally { picking=false; }
        });

        function formData() {
            const data={};
            for (const key of formKeys()) {
                const value=inputs.find(el=>el.dataset.field===key).value.trim();
                if (!value) continue;
                if (fields[key].endsWith('地址') && !webUrl(value)) throw new Error('请检查'+fields[key]);
                data[key]=value;
            }
            if (type.value==='card') return data;
            const kv=Object.entries(data).map(([key,value])=>({key,value}));
            if (template.value==='23' && links.value.trim()) {
                const obj=links.value.split('\n').filter(s=>s.trim()).map(line=>{
                    const [desc,link]=line.split('|',2).map(s=>s.trim());
                    if (!desc || !webUrl(link)) throw new Error('链接请按「文字 | https://…」填写');
                    return {obj_kv:[{key:'desc',value:desc},{key:'link',value:link}]};
                });
                kv.push({key:'#LIST#',obj});
            }
            return kv;
        }
        bind(page,'[data-special]',async button=>{
            if (picking) return;
            const payload={msg_type:type.value,send_mode:field('mode').value,content:text.value.trim()};
            if (payload.send_mode==='passive' && !canReply()) return App.toast('暂无可被动回复的消息');
            const media=type.value==='media', attachment=media ? file : null;
            if (media) {
                payload.media_file_type=Number(mediaType.value);
                if (!file) {
                    payload.content=url.value.trim();
                    if (!webUrl(payload.content)) return App.toast('请选择本地媒体，或填写有效的网络地址');
                }
            } else if (type.value==='ark' || type.value==='card') {
                const raw=editor.value==='json';
                let data;
                if (raw) {
                    try { data=JSON.parse(source.value); } catch (_) { return App.toast('请检查 JSON 格式'); }
                } else data=formData();
                if (type.value==='ark') {
                    const id=raw ? rawId.value.trim() : template.value;
                    if (!/^[1-9]\d{0,8}$/.test(id)) return App.toast('请检查 ARK 模板 ID');
                    if (!Array.isArray(data) || !data.length) return App.toast(raw?'请输入非空的 kv 数组':'请填写 ARK 内容');
                    payload.ark_template_id=id;
                } else {
                    payload.card_type=raw ? field('card').value.trim() : 'tuwen';
                    if (!payload.card_type || !data || typeof data!=='object' || Array.isArray(data) || !Object.keys(data).length)
                        return App.toast('请填写卡片类型和内容');
                }
                payload.content=JSON.stringify(data);
            } else if (!payload.content) return App.toast('请输入消息内容');
            button.textContent='发送中…';
            const success=await send(attachment,payload);
            if (!present(page)) return;
            if (success) App.back();
            else {
                button.textContent='确认发送';
                if (attachment) { file=null; refresh(); }
            }
        });
    }
    return {labels,choices,edit,preview};
})();
