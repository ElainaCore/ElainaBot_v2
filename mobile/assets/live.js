'use strict';

// Panel notifications precede the database batch. Keep a short, in-memory window
// so opening a conversation from a just-updated preview also shows its message.
window.ElainaLive = (() => {
  let ticket = 0, serial = 0, current;

  function decode(data,bot) {
    if (String(data.appid)!==bot.appid || data.log_type!=='message') return;
    const group = data.group_id && data.group_id!=='c2c';
    const type = group?'group':'user', chat_id = String((group?data.group_id:data.user_id) || '');
    if (!chat_id || !data.timestamp) return;
    const mine = data.is_bot===true || data.direction==='send';
    const raw = typeof data.raw_message==='string'?data.raw_message:'';
    let reference = null, author;
    if (raw.startsWith('{')) {
      try {
        const payload = JSON.parse(raw);
        const body = payload.d || payload;
        author = body.author;
        const element = body.msg_elements?.[0];
        const id = body.message_reference?.message_id || body.message_reference_id || body.reference_message_id || element?.msg_idx;
        if (id || element) reference = {id:String(id || ''),text:String(element?.content || ''),
          author:element?.author?.member_nickname || element?.author?.username || ''};
      } catch (_) { /* History supplies the compact reference if available. */ }
    }
    const source = data.source || (data.plugin_name==='WebPanel'?'web_panel':data.plugin_name || '');
    return {id:'live-'+(++serial),received:Date.now(),type,chat_id,appid:bot.appid,
      message_id:String(data.message_id || ''),reference_id:String(data.reference_id || ''),reference,
      user_id:String(data.user_id || ''),raw_user_id:data.raw_user_id,is_self:mine,source,
      nickname:mine?bot.name:data.nickname || author?.member_nickname || author?.username || '',
      timestamp:String(data.timestamp),content:String(data.content || '').replace(/^\[Bot:[^\]]+\]\s*/,''),
      raw_message:raw,nudge:data.nudge};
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
  return {start,stop,get connected(){return !!current?.connected;}};
})();
