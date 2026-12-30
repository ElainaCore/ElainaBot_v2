'use strict';

// The member list lives above the composer, not in a separate page or text field.
// Until a row is chosen the draft stays exactly as typed, including the @ sign.
window.ElainaMentions = ({root,input,editor,groupKey,names,roles,getRoles,insertDraft}) => {
    const {api,avatar,esc} = App;
    const fold = value => value.normalize('NFKC').toLocaleLowerCase();
    const compare = new Intl.Collator('zh-CN',{numeric:true,sensitivity:'base'}).compare;
    let picker, composing=false, dismissed;
    function close() {
        if (!picker) return false;
        picker.view.remove();
        picker=null;
        input.setAttribute('aria-expanded','false');
        document.removeEventListener('selectionchange',moved);
        return true;
    }
    function dismiss() {
        dismissed=picker?.token.range;
        return close();
    }
    function badges(row) {
        const role=roles.get(row.id) || row;
        const tag=role.role==='owner'?'<small class="owner">群主</small>':
            role.role==='admin'?'<small class="admin">管理员</small>':'';
        return tag+(role.is_bot?'<small class="bot">机器人</small>':'');
    }
    function append(p) {
        const start=p.shown, rows=p.matches.slice(start,start+50);
        if (!rows.length) return;
        p.shown+=rows.length;
        p.list.insertAdjacentHTML('beforeend',rows.map((row,i)=>
            '<button type="button" role="option" data-at-index="'+(start+i)+'">'+
            avatar({type:'user',chat_id:row.id,nickname:row.name},72)+
            '<span class="cut">'+esc(row.name)+'</span><span class="ec-at-badges">'+badges(row)+'</span></button>'
        ).join(''));
        const ids=rows.map(row=>row.id).filter(id=>!roles.has(id) && !p.pending.has(id));
        if (!ids.length) return;
        ids.forEach(id=>p.pending.add(id));
        getRoles(ids).then(()=>{
            if (picker!==p) return;
            for (const button of p.list.querySelectorAll('[data-at-index]')) {
                const row=p.matches[button.dataset.atIndex];
                if (ids.includes(row.id)) button.querySelector('.ec-at-badges').innerHTML=badges(row);
            }
        }).catch(()=>{ /* A missing badge must not prevent a mention. */ })
          .finally(()=>ids.forEach(id=>p.pending.delete(id)));
    }
    function filter(p) {
        const query=fold(p.token.query);
        p.matches=query ? p.rows.filter(m=>m.search.includes(query)) : p.rows;
        p.list.textContent='';
        p.list.scrollTop=0;
        p.shown=0;
        p.count.textContent=p.matches.length+' 人';
        if (p.matches.length) append(p);
        else p.list.textContent=p.rows.length?'没有匹配的成员，可直接发送文字':'暂无群成员记录，可直接发送文字';
    }
    async function load(p) {
        try {
            const {members}=await api('/api/message/group-members',groupKey);
            if (picker!==p) return;
            const byId=new Map();
            for (const member of members) {
                const id=String(member.user_id || '');
                if (!id || id.length>128 || /[<>\s]/.test(id) || (member.appid && String(member.appid)!==groupKey.appid)) continue;
                const name=String(names.get(id) || member.nickname || id);
                const search=fold([name,member.nickname,id].join('\n'));
                byId.set(id,{id,name,search,role:member.member_role || member.role,is_bot:member.is_bot});
            }
            p.rows=Array.from(byId.values()).sort((a,b)=>compare(a.name,b.name));
            filter(p);
        } catch (_) {
            if (picker===p) p.list.textContent='群成员加载失败，可直接发送文字';
        }
    }
    function open(token) {
        const view=document.createElement('div');
        view.className='ec-at-picker';
        view.innerHTML='<section><header><strong>选择群成员</strong><span></span>'+
            '<button type="button" data-at-cancel>取消</button></header>'+
            '<div class="ec-at-list" role="listbox" aria-label="选择要提及的成员">正在加载群成员…</div></section>';
        const p=picker={view,token,list:view.querySelector('.ec-at-list'),count:view.querySelector('header span'),
            pending:new Set(),matches:[],shown:0};
        // Keep the IME and selection in the message field while tapping or scrolling.
        view.onpointerdown=e=>e.preventDefault();
        view.onmousedown=e=>e.preventDefault();
        view.onclick=e=>{
            if (e.target===view || e.target.closest('[data-at-cancel]')) return dismiss();
            const button=e.target.closest('[data-at-index]');
            if (!button || picker!==p || composing) return;
            const row=p.matches[button.dataset.atIndex], current=editor.mentionQuery();
            if (!current || current.query!==p.token.query) return close();
            names.set(row.id,row.name);
            insertDraft('<@'+row.id+'>',current.range);
        };
        p.list.onscroll=()=>{
            if (picker===p && p.list.scrollHeight-p.list.scrollTop-p.list.clientHeight<160) append(p);
        };
        root.querySelector('.ec-thread').append(view);
        input.setAttribute('aria-expanded','true');
        document.addEventListener('selectionchange',moved);
        load(p);
    }
    function update() {
        if (composing) return;
        const token=editor.mentionQuery();
        if (!token) {
            dismissed=null;
            return close();
        }
        if (dismissed && dismissed.compareBoundaryPoints(Range.START_TO_START,token.range)===0) return;
        dismissed=null;
        if (!picker) return open(token);
        const changed=picker.token.query!==token.query;
        picker.token=token;
        if (changed && picker.rows) filter(picker);
    }
    function moved() {
        if (picker) update();
    }
    input.setAttribute('aria-haspopup','listbox');
    input.setAttribute('aria-expanded','false');
    input.addEventListener('compositionstart',()=>{composing=true;});
    input.addEventListener('compositionend',()=>{composing=false;update();});
    input.addEventListener('input',e=>{
        if (e.data==='@' || e.data==='＠') dismissed=null;
        if (!e.isComposing) update();
    });
    input.addEventListener('blur',()=>{composing=false;close();});
    input.addEventListener('keydown',e=>{
        if (e.key==='Escape' && picker && !composing) { e.preventDefault(); dismiss(); }
    });
    root.dismissOverlay=dismiss;
    return {close};
};
