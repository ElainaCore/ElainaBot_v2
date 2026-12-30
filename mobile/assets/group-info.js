'use strict';

// Chats use typed JSON. The searchable directory also contains raw data.db rows.
window.ElainaGroup = (() => {
    const {esc} = App;
    function roleBadge(role) {
        if (role==='owner') return '<b class="ec-role owner">群主</b>';
        if (role==='admin') return '<b class="ec-role admin">管理员</b>';
        return '';
    }
    const botBadge = `<svg class="ec-bot-badge" viewBox="0 0 36 40" role="img" aria-label="机器人" focusable="false">
        <circle cx="18" cy="4.5" r="4.4" fill="currentColor"/>
        <path d="M18 7v5M2 28a16 16 0 0 1 32 0v3a7 7 0 0 1-7 7H9a7 7 0 0 1-7-7Z M13.3 21v4m9.4-4v4"
            fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round"/>
    </svg>`;
    const ids = [['chat_id','群 ID'],['union_group_openid','群互联统一 ID'],
        ['owner_openid','群主 ID'],['owner_union_openid','群主互联统一 ID']];
    const permissionNames = new Map([['remove_member','移除成员'],['recall_others_message','撤回他人消息'],
        ['at_all_members','@全体成员']]);
    const flag = v => v===true || v===1 || v==='1' ? true : v===false || v===0 || v==='0' ? false : null;
    function list(v) {
        if (typeof v==='string') {
            try { v=JSON.parse(v); } catch (_) { return []; }
        }
        return Array.isArray(v) ? v : [];
    }
    function profile(group) {
        const tags = list(group.group_tags).filter(tag=>typeof tag==='string').join('、');
        return [['群介绍',group.group_finger_memo],['群分类',group.group_class_text],['群标签',tags]]
            .filter(([,value])=>value);
    }
    function permissions(group) {
        const roles = {owner:'群主',admin:'管理员',member:'群成员',normal:'群成员'};
        const ranges = {all:'全部消息',only_mention:'仅 @ 机器人',mention_and_context:'@ 机器人及上下文'};
        const role = roles[group.bot_member_role] || group.bot_member_role;
        const scope = group.recv_msg_setting, admin=flag(group.is_admin), proactive=flag(group.allow_proactive_msg);
        const rows = [
            ['机器人身份',role || (admin==null ? '未获取' : admin ? '管理员' : '群成员')],
            ['主动消息',proactive==null ? '未获取' : proactive ? '已开启' : '未开启'],
            ['接收消息范围',ranges[scope] || scope || '未获取']
        ];
        for (const item of list(group.admin_permissions)) {
            if (!item?.permission) continue;
            const enabled = flag(item.group_authorized);
            rows.push([permissionNames.get(item.permission) || item.permission,
                enabled==null?'未获取':enabled?'已授权':'未授权']);
        }
        return rows;
    }
    function access(group) {
        const left = flag(group.in_group)===false;
        const full = flag(group.is_full_access) ?? (group.recv_msg_setting ? group.recv_msg_setting==='all' : null);
        return {left,full:!left && full,active:!left && flag(group.allow_proactive_msg)};
    }
    function avatarStatus(group) {
        const {full,active} = access(group);
        const dot = (kind,label,value) => {
            const text = label+'：'+(value==null?'未获取':value?'已开启':'未开启');
            return `<span class="${kind}-dot${value?' enabled':''}" role="img" aria-label="${text}" title="${text}"></span>`;
        };
        return `<span class="group-status">${dot('full-access','全量接入',full)}${dot('proactive','主动消息',active)}</span>`;
    }
    function status(group) {
        const {left,full,active} = access(group);
        const text = left?(group.removed?'群已不存在':'已退群'):full==null?'未获取':full?'全量接入':'标准接入';
        return `<span class="ec-access${left || full==null?' inactive':''}">${text}</span>`+
            (active?'<span class="ec-access proactive">主动接入</span>':'');
    }
    function idLine(key,label,value) {
        const text=String(value ?? '').trim();
        return `<div class="ec-id-line" data-id-key="${key}">
            <div class="grow${text?'':' ec-id-empty'}">${label?`<div class="ec-id-label">${label}</div>`:''}
            ${text?`<div class="ec-id-value" dir="ltr">${esc(text)}</div>`:
                `<div class="ec-id-none">${key==='last_msg_id'?'暂无可用的消息 ID':'未获取'}</div>`}</div>
            ${text?`<button data-copy-id aria-label="复制${label || '最近消息 ID'}">${window.icon('copy',36)}</button>`:''}</div>`;
    }
    function render(page,group,bot) {
        const appid=String(bot.appid), name=group.bot_name || bot.name;
        const owner=name && name!==appid ? appid+'：'+name : appid;
        const pair=([key,value])=>`<div class="ec-info-pair"><span>${esc(key)}</span><span>${esc(value)}</span></div>`;
        page.querySelector('[data-group-ids]').innerHTML = ids.map(([key,label])=>idLine(key,label,group[key])).join('')+
            pair(['所属机器人',owner])+profile(group).map(pair).join('')+
            `<div class="ec-info-pair ec-status"><span>接入状态</span><span>${status(group)}</span></div>`;
    }
    function renderReply(page,id) {
        page.querySelector('[data-last-message]').innerHTML=idLine('last_msg_id','',id);
    }
    // Older stations can return just one of these snapshots. Keep the other intact.
    function refreshed({group_info:info,bot_state:state}) {
        const fields={};
        for (const key of ['group_name','group_member_num','group_finger_memo','group_tags','group_class_text',
            'owner_openid','owner_union_openid','union_group_openid']) {
            if (info?.[key]!=null) fields[key]=info[key];
        }
        if (state) {
            fields.in_group=true;
            fields.removed=false;
            if (state.member_role) {
                fields.bot_member_role=state.member_role;
                fields.is_admin=['admin','owner'].includes(state.member_role);
            }
            if (state.recv_msg_setting) {
                fields.recv_msg_setting=state.recv_msg_setting;
                fields.is_full_access=state.recv_msg_setting==='all';
            }
            for (const key of ['allow_proactive_msg','admin_permissions'])
                if (state[key]!=null) fields[key]=state[key];
        }
        return fields;
    }
    function mayRecallOthers(group) {
        return flag(group.in_group)!==false && !list(group.admin_permissions)
            .some(p=>p?.permission==='recall_others_message' && flag(p.group_authorized)===false);
    }
    return {profile,permissions,avatarStatus,roleBadge,botBadge,render,renderReply,refreshed,mayRecallOthers};
})();
