'use strict';
// A forward can outlive the raw QQ event. The stored text is sufficient for
// the card and remains the fallback when the station cannot return that event.
window.ElainaRecords = (() => {
    const clean = value => String(value || '').trim().replace(/&amp;/gi,'&');
    const header = /^\s*\[((?:群聊|私聊)的聊天记录)\]\s*$/;
    const boundary = /^\s*===\s*消息\s*(\d+)\s*===\s*$/;
    function parse(content) {
        if (!content?.includes('的聊天记录]') || !content.includes('===')) return null;
        const lines = content.replace(/\r\n?/g,'\n').split('\n');
        const items = [];
        let title='', prefix='', fence='', current=null;
        for (const line of lines) {
            const mark = line.trimStart().match(/^(`{3,}|~{3,})/);
            if (mark) {
                if (!fence) fence=mark[1];
                else if (mark[1].startsWith(fence)) fence='';
            }
            if (!title) {
                const head = !fence && line.match(header);
                if (head) title=head[1];
                else prefix+=line+'\n';
                continue;
            }
            if (!fence && boundary.test(line)) {
                current = {name:'',stamp:'',lines:[],files:[]};
                items.push(current);
                continue;
            }
            if (!current) continue;
            const label = !fence && line.match(/^\s*\[(发送者|消息内容|发送时间|时间|附件\s*\d*)\]\s*(.*)$/);
            if (!label) { current.lines.push(line); continue; }
            const [,type,value]=label;
            if (type==='发送者') current.name=value.trim();
            else if (type==='时间' || type==='发送时间') current.stamp=value.trim();
            else if (type==='消息内容') current.lines.push(value);
            else {
                const kind = value.match(/类型\s*[:：]\s*(图片|视频|语音|音频|文件)/)?.[1] || '文件';
                const url = clean(value.match(/(?:https?:\/\/|\/api\/media\/)[^\s<>]+/i)?.[0]);
                current.files.push({kind,url});
            }
        }
        if (!items.length) return null;
        for (const item of items) {
            item.text=item.lines.join('\n').trim();
            delete item.lines;
            for (const file of item.files) {
                if (!file.url) {
                    const extra = item.text.match(/(?:^|\n)\s*<?((?:https?:\/\/|\/api\/media\/)[^\s<>]+)>?\s*$/i);
                    if (extra) file.url=clean(extra[1]);
                }
                if (file.url) item.text=item.text.replace(/&amp;/gi,'&').replace('<'+file.url+'>','').replace(file.url,'').trim();
            }
        }
        return {title,prefix:prefix.trim(),items};
    }
    function enrich(record,raw) {
        let payload;
        try { payload=typeof raw==='string' ? JSON.parse(raw) : raw; } catch (_) { return; }
        const data=payload?.d || payload;
        const nodes=[data?.parallel_message?.msg_nodes,data?.msg_elements,data?.msg_nodes]
            .find(list=>Array.isArray(list) && list.length===record.items.length);
        if (!nodes) return;
        record.items.forEach((item,i)=>{
            const node=nodes[i]?.message || nodes[i];
            if (!node || typeof node!=='object') return;
            const author=node.author || node.sender || {};
            const name=clean(author.member_nickname || author.username || author.nickname);
            if (item.name && name && item.name!==name) return;
            item.name ||= name;
            item.id=author.member_openid || author.id || node.user_id;
            item.avatar=author.avatar;
            item.stamp ||= node.timestamp || node.time;
            const attachments=Array.isArray(node.attachments) ? node.attachments : [];
            attachments.forEach((a,j)=>{
                const url=clean(a?.voice_wav_url || a?.url);
                if (!url) return;
                const kind=a.voice_wav_url || /^(voice$|audio\/)/i.test(a.content_type) ? '语音' :
                    /^video\//i.test(a.content_type) ? '视频' :
                    /^image\//i.test(a.content_type) || window.ElainaRich?.imageLink(url) ? '图片':'文件';
                if (item.files[j]) {
                    item.files[j].url=url;
                    if (kind!=='文件' && !['语音','音频','视频'].includes(item.files[j].kind)) item.files[j].kind=kind;
                } else if (!item.text.includes(url)) item.files.push({kind,url});
            });
            if (!item.text && !item.files.length) item.text=clean(node.content);
        });
    }
    function card({title,prefix,items}) {
        const {esc}=App;
        const rows=items.slice(0,3).map(item=>{
            const text=(window.ElainaRich?.summary(item.text) || item.text).replace(/\s+/g,' ');
            const brief=text || (item.files.length?'['+item.files[0].kind+']':'[消息]');
            return `<span class="cut">${esc(item.name||'未知发送者')}：${esc(brief.slice(0,100))}</span>`;
        }).join('');
        return (prefix?`<div class="ec-bubble">${esc(prefix)}</div>`:'')+
            `<button class="ec-record-card" data-act="record"><strong>${esc(title)}</strong>${rows}<small>聊天记录</small></button>`;
    }
    function clock(stamp) {
        if (!stamp) return '';
        const raw=String(stamp);
        const d=/^\d{10,13}$/.test(raw) ? new Date(Number(raw)*(raw.length===10?1000:1)) : new Date(raw.replace(' ','T'));
        if (isNaN(d)) return raw;
        const pad=n=>String(n).padStart(2,'0');
        return '星期'+'日一二三四五六'[d.getDay()]+' '+pad(d.getHours())+':'+pad(d.getMinutes());
    }
    function details(record,renderPhoto,names) {
        const {esc,avatar}=App;
        let previous='';
        return record.items.map(item=>{
            const name=item.name || '未知发送者';
            const face=avatar({type:item.id && !item.avatar?'user':'member',chat_id:item.id,avatar:item.avatar,nickname:name},87);
            const time=clock(item.stamp);
            const label=time && time!==previous ? `<div class="ec-timestamp">${esc(time)}</div>`:'';
            previous=time;
            const body=window.ElainaRich?.body({},item.text,names,renderPhoto) || esc(item.text);
            const media=item.files.map(file=>{
                if (file.kind==='图片') return renderPhoto(file.url) || '<div class="ec-bubble">[图片已失效]</div>';
                if (file.kind==='视频') return ElainaVideo.render(file.url);
                if (file.kind==='语音' || file.kind==='音频') return `<div class="ec-bubble">${ElainaVoice.render(file.url)}</div>`;
                return `<div class="ec-bubble">[${esc(file.kind)}]</div>`;
            }).join('');
            return label+`<div class="ec-row">${face}<div class="ec-stack"><div class="ec-name"><span class="ec-nick">${esc(name)}</span></div>
              ${body?`<div class="ec-bubble">${body}</div>`:''}${media}${!body&&!media?'<div class="ec-bubble">[消息]</div>':''}</div></div>`;
        }).join('');
    }
    return {parse,enrich,card,details};
})();
