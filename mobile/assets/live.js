'use strict';

// Panel notifications precede the database batch. Keep a short, in-memory window
// so opening a conversation from a just-updated preview also shows its message.
window.ElainaLive = (() => {
  let ticket = 0, serial = 0, current;

  // A query-string parser can turn a literal '+' in REFIDX into a space.
  // Other versions of the history endpoint return the percent-encoded form.
  function referenceKey(value) {
    let id = String(value || '');
    if (id.includes('%')) {
      try { id = decodeURIComponent(id); } catch (_) { /* Retain opaque IDs. */ }
    }
    return id.replace(/ /g,'+');
  }

  function readReference(body) {
    const ext = body.message_scene?.ext;
    const ids = [];
    const add = id => { if (id) ids.push(String(id)); };
    // msg_idx belongs to the reply itself. Only the ref_* fields identify its target.
    for (const item of Array.isArray(ext) ? ext : [ext]) {
      if (typeof item!=='string') continue;
      const params = new URLSearchParams(item.slice(item.indexOf('?')+1).replace(/\+/g,'%2B'));
      for (const key of ['ref_msg_idx','ref_msg_id','reference_id','message_reference_id']) add(params.get(key));
    }
    add(body.message_reference?.message_id || body.message_reference_id || body.reference_message_id);
    const parts = Array.isArray(body.msg_elements) ? body.msg_elements.filter(Boolean) : [];
    const element = body.referenced_message ||
      parts.find(part=>part.msg_idx && ids.some(id=>referenceKey(id)===referenceKey(part.msg_idx))) ||
      parts.find(part=>String(part.message_type)==='103') || parts[0];
    if (!ids.length && !element) return null;
    add(element?.msg_idx);
    add(element?.message_id);
    add(element?.id);
    const author = element?.author;
    return {id:ids[0] || '',ids,text:String(element?.content || ''),
      author:author?.member_nickname || author?.username || '',userId:author?.member_openid || author?.id,
      timestamp:element?.timestamp};
  }

  function decode(data,bot) {
    if (String(data.appid)!==bot.appid || data.log_type!=='message') return;
    const group = data.group_id && data.group_id!=='c2c';
    const type = group?'group':'user', chat_id = String((group?data.group_id:data.user_id) || '');
    if (!chat_id || !data.timestamp) return;
    const mine = data.is_bot===true || data.direction==='send';
    const raw = typeof data.raw_message==='string'?data.raw_message:'';
    let reference = null, author, files=data.group_files;
    if (raw.startsWith('{')) {
      try {
        const payload = JSON.parse(raw);
        const body = payload.d || payload;
        author = body.author;
        if (group && !mine && !files && Array.isArray(body.attachments))
          files=body.attachments.filter(file=>/^file$/i.test(file?.content_type));
        reference = readReference(body);
      } catch (_) { /* History supplies the compact reference if available. */ }
    }
    const source = data.source || (data.plugin_name==='WebPanel'?'web_panel':data.plugin_name || '');
    return {id:'live-'+(++serial),received:Date.now(),type,chat_id,appid:bot.appid,
      message_id:String(data.message_id || ''),reference_id:String(data.reference_id || ''),reference,
      user_id:String(data.user_id || ''),raw_user_id:data.raw_user_id,is_self:mine,source,
      nickname:mine?bot.name:data.nickname || author?.member_nickname || author?.username || '',
      timestamp:String(data.timestamp),content:String(data.content || '').replace(/^\[Bot:[^\]]+\]\s*/,''),
      raw_message:raw,group_files:files,nudge:data.nudge};
  }

  function stop() {
    if (!current) return;
    current = null;
    window.ElainaMessages?.watch('','',++ticket);
  }
  function start(site,bot,preview) {
    const feed = current = {bot,preview,recent:[],watchers:new Map()};
    window.ElainaMessages?.watch(site.id,bot.appid,++ticket);
    return (key,callback) => {
      // Opening a member's private chat keeps the underlying group mounted.
      feed.watchers.set(callback,key);
      callback(feed.recent.filter(m=>!m.confirmed && Date.now()-m.received<30000 && key===m.type+'.'+m.chat_id));
      return () => feed.watchers.delete(callback);
    };
  }
  window.receiveMessages = (token,json) => {
    if (!current || token!==ticket) return;
    if (typeof json==='boolean') {
      current.connected=json;
      return;
    }
    const feed = current, batch = [];
    feed.recent = feed.recent.filter(m=>Date.now()-m.received<30000);
    for (const data of JSON.parse(json)) {
      const m = decode(data,feed.bot);
      if (!m || (m.message_id && feed.recent.some(prev=>prev.message_id===m.message_id &&
          prev.type===m.type && prev.chat_id===m.chat_id && prev.is_self===m.is_self))) continue;
      feed.recent.push(m);
      if (feed.recent.length>200) feed.recent.shift();
      batch.push(m);
    }
    if (!batch.length) return;
    for (const [callback,key] of feed.watchers)
      callback(batch.filter(m=>key===m.type+'.'+m.chat_id));
    feed.preview(batch);
  };
  return {start,stop,referenceKey,readReference,get connected(){return !!current?.connected;}};
})();
