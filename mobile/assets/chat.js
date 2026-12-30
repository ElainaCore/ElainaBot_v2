(() => {
    'use strict';

    const art = {
        back: '<path d="M32 4 12 24l20 20"/>',
        menu: '<path d="M6 11h36M6 24h36M6 37h36"/>',
        ear: '<path d="M12 25C6 9 24 0 34 10c8 9 1 17-3 22-2 3-1 10-9 10-5 0-7-4-7-8m3-14c0-10 14-9 11 1m-11-1c4 2 5 6 2 10"/>',
        announcement: '<rect x="8" y="3" width="32" height="42" rx="7"/><path d="M17 13h14m-14 13 6 6 9-10"/>',
        close: '<path d="m11 11 26 26M37 11 11 37" stroke-width="3"/>',
        audio: '<rect x="16" y="4" width="16" height="27" rx="8"/><path d="M9 22a15 15 0 0 0 30 0m-15 15v7"/>',
        image: '<rect x="3" y="7" width="42" height="34" rx="7"/><circle cx="32" cy="17" r="4"/><path d="m4 32 9-8q3-3 6 0l8 8 3-2q3-2 6 1l7 7"/>',
        camera: '<path d="M4 16q0-5 5-5h3l4-6h16l4 6h3q5 0 5 5v20q0 5-5 5H9q-5 0-5-5Z"/><circle cx="24" cy="25" r="9"/>',
        faces: '<path d="M7 19Q14 3 31 5M43 19q3 11-5 18l5 5H23Q10 42 7 28"/><path d="M3 18q9-1 16 5t-3 6Q7 29 3 18Zm34 0q-9-1-16 5t3 6q9 0 13-11Z"/><path fill="currentColor" stroke-width="1" d="m39 3 2 4 4 2-4 2-2 4-2-4-4-2 4-2Z"/>',
        emoji: '<circle cx="24" cy="24" r="20"/><path d="M18 16v5m12-5v5m-14 8q8 8 16 0"/>',
        plus: '<circle cx="24" cy="24" r="20"/><path d="M24 13v22M13 24h22"/>',
        file: '<path d="M4 39V11q0-4 4-4h10l5 6h17q4 0 4 4v22q0 3-4 3H8q-4 0-4-3ZM4 20h40"/>'
    };
    function icon(key) {
        return `<svg aria-hidden="true" viewBox="0 0 48 48" stroke="currentColor" fill="none" stroke-linejoin="round" stroke-linecap="round" stroke-width="3.4">${art[key]}</svg>`;
    }
    const actions = {audio:'语音', image:'相册', camera:'拍照', faces:'颜文字', emoji:'表情'};
    const emoji = '😀 😄 🥰 😍 🤩 😘 🤗 🤔 🤭 🫣 😊 😋 😎 😴 🥹 😭 😂 🤣 😅 😌 😮 😳 😱 😡 🤯 🥺 😉 😇 🫶 👋 👍 👏 🙏 ✌️ 💪 ✨ 🎉 🌹 ❤️ 💕 🍀 🌙 ☀️ 🐱 🐶 🐧 🦊 🎂'.split(' ');
    const faces = ['(｡･ω･｡)', '(≧▽≦)', '(*^▽^*)', '(´▽｀)', '╰(°▽°)╯', '(๑•̀ㅂ•́)و✧', '(=^･ω･^=)', '(￣▽￣)', '(´･ω･｀)', '(╥﹏╥)', '꒰ᐢ. .ᐢ꒱', 'Σ( ° △ °)', '(づ￣ ³￣)づ', '(⊙o⊙)', '( •̀ ω •́ )✧', '(-_-)zzz'];

    function imageURL(value) {
        if (!value || value.length > 8192) return '';
        if (/^\/api\/media\/[a-f0-9]{32}\.(?:png|jpe?g|webp|gif)$/i.test(value)) return App.mediaUrl(value);
        try {
            const u = new URL(value);
            const qqImage = window.ElainaRich?.qqImageHost(u.hostname);
            if (qqImage && u.protocol==='http:') u.protocol='https:';
            if (u.protocol === 'https:' && !u.username && !u.password && !u.port && window.ElainaRich?.mediaHost(u.hostname)) return u.href;
        } catch (_) { /* Malformed attachment. */ }
        return '';
    }

    // Same exception as the Web panel. Other accelerated COS buckets still need a tap.
    const qqUpload = 'qqbot-file-upload-1251316161.cos.accelerate.myqcloud.com';
    const photoPrompt = text => `${icon('image')}<span>${text}</span>`;
    function renderPhoto(value,label='图片',w=0,h=0) {
        const src = imageURL(value);
        if (!src) return '';
        const {esc} = App;
        const host = new URL(src).hostname;
        // Size the button once so loading, retrying and previewing share the same footprint.
        const size = w && h ? ` data-width="${w}" data-height="${h}" style="width:min(${w}px,5.48rem,${7*w/h}rem);aspect-ratio:${w}/${h}"` : '';
        const cls = size && (w<112 || h<40) ? 'ec-photo ec-photo-compact' : 'ec-photo';
        if (host.endsWith('.myqcloud.com') && host!==qqUpload) {
            // No src attribute or Image object until this particular placeholder is tapped.
            return `<button type="button" class="${cls} ec-photo-prompt" aria-label="点击查看：${esc(label)}" data-act="load-photo" data-image-src="${esc(src)}" data-alt="${esc(label)}"${size}>${photoPrompt('点击查看')}</button>`;
        }
        const dimensions = size ? ` width="${w}" height="${h}"` : '';
        return `<button type="button" class="${cls}" aria-label="查看图片" data-act="photo" data-image-src="${esc(value)}"${size}><img loading="lazy" referrerpolicy="no-referrer" src="${esc(src)}" alt="${esc(label)}"${dimensions}></button>`;
    }
    // Old stations put only the first attachment in content. Do not include images
    // from the quoted message, or treat a video on the same QQ host as a photo.
    function attachmentMedia(raw,group,groupFiles) {
        let payload;
        try { payload = typeof raw==='string' && raw ? JSON.parse(raw) : raw; } catch (_) { /* Compact files still work. */ }
        const files = (payload?.d || payload)?.attachments;
        const photos = Array.isArray(files) ? files.filter(file=>/^image\//i.test(file?.content_type) && typeof file.url==='string')
            .map(file=>imageURL(file.url.trim().replace(/&amp;/gi,'&'))).filter(Boolean) : [];
        return {photos,files:group ? ElainaGroupFiles.read(groupFiles?.length ? groupFiles : files) : []};
    }
    function addPhotos(node,urls) {
        if (!urls.length) return;
        const bubble = node.querySelector('.ec-bubble');
        if (!bubble) return;
        // Match one displayed image per attachment. A duplicate file deliberately
        // sent twice should still occupy two positions in the message.
        const shown = new Map();
        for (const button of bubble.querySelectorAll('[data-image-src]')) {
            const src = imageURL(button.dataset.imageSrc);
            shown.set(src,(shown.get(src) || 0)+1);
        }
        let html = '';
        for (const src of urls) {
            if (shown.get(src)) shown.set(src,shown.get(src)-1);
            else html += renderPhoto(src);
        }
        if (!html) return;
        if (!bubble.children.length && /^(?:\[(?:图片|媒体|消息)\]\s*)+$/.test(bubble.textContent)) {
            bubble.textContent = '';
            bubble.classList.add('ec-body-image');
        }
        bubble.insertAdjacentHTML('beforeend',html);
    }
    function showPhotoRetry(button) {
        button.dataset.act = 'load-photo';
        button.classList.add('ec-photo-prompt','ec-photo-retry');
        button.setAttribute('aria-label','加载失败，点击重试');
        button.innerHTML = photoPrompt('加载失败，点击重试');
        button.disabled = false;
    }
    function loadPhoto(button) {
        const src = imageURL(button.dataset.imageSrc);
        if (!src || button.disabled) return;
        const w = Number(button.dataset.width), h = Number(button.dataset.height);
        button.disabled = true;
        button.classList.remove('ec-photo-retry');
        button.setAttribute('aria-label','正在加载图片');
        button.querySelector('span').textContent = '正在加载…';
        const img = new Image();
        img.referrerPolicy = 'no-referrer';
        img.alt = button.dataset.alt;
        if (w && h) {
            img.width = w;
            img.height = h;
        }
        img.onload = () => {
            button.disabled = false;
            button.dataset.act = 'photo';
            button.setAttribute('aria-label','查看图片');
            button.classList.remove('ec-photo-prompt');
            button.replaceChildren(img);
        };
        img.onerror = () => showPhotoRetry(button);
        img.src = src;
    }

    // Sent payloads usually contain only a target ID. Resolve it against this
    // conversation without changing the history rows compared on every poll.
    function referenceLookup(rows) {
        const byRef = new Map(), byMessage = new Map();
        const key = ElainaLive.referenceKey;
        for (const m of rows) {
            if (m.reference_id) byRef.set(key(m.reference_id),m);
            if (m.message_id) byMessage.set(key(m.message_id),m);
        }
        return (message,ref) => {
            if (!ref?.id) return;
            for (const id of ref.ids || [ref.id]) {
                const index = key(id);
                const original = byRef.get(index);
                if (original && original!==message) return original;
                const target = byMessage.get(index);
                if (target && target!==message) return target;
            }
        };
    }
    const quoteAuthor = ref => ref?.author==='引用消息' ? '' : ref?.author;
    function referencePreview(ref,original) {
        if (!original) return ref;
        const author = original.nickname || original.user_id || ref.author;
        if (original.recalled) return {id:ref.id,author,text:'[原消息已撤回]'};
        return {...ref,author:quoteAuthor(ref) || author,text:ref.text || original.content || '[消息]'};
    }
    function referenceText(ref,names) {
        const text = ref.text ? (window.ElainaRich?.summary(ref.text,names) || ref.text) : '[原消息未加载]';
        return (ref.author || '引用消息')+'　'+text;
    }
    function messageBody(message, names) {
        const {esc} = App;
        let raw = String(message.content || '').replace(/\r\n?/g,'\n');
        const record = ElainaRecords.parse(raw);
        if (record) return ElainaRecords.card(record);
        // Parse the video marker before the image heuristic. QQ may use the
        // same extensionless download endpoint for both kinds of attachment.
        const clip = raw.match(/\[视频\](?:[ \t]*\[视频\])*(?:\s*<?((?:https?:\/\/|\/api\/media\/)[^\s<>]+)>?)?\s*$/i);
        let video = '';
        if (clip && message.sendType!=='text') {
            video=ElainaVideo.render(clip[1],message);
            raw=raw.slice(0,clip.index).trimEnd();
        }
        // The station stores the original recording under a .silk filename, with an optional caption.
        const voice = raw.match(/(?:\[(?:语音|音频)\])+\s*(?:<?((?:https?:\/\/|\/api\/media\/)[^\s<>]+)>?)?\s*$/i);
        let sound = '';
        if (voice && message.sendType!=='text' && (voice[1] || message.recording || message.voiceUrl ||
            !raw.slice(0,voice.index).trim() || raw[voice.index-1]==='\n')) {
            sound=ElainaVoice.render(voice[1] || message.voiceUrl,message.recording,message);
            raw=raw.slice(0,voice.index).trimEnd();
        } else if (message.recording && /\[(?:媒体|media)\]\s*$/i.test(raw)) {
            sound=ElainaVoice.render('',message.recording,message);
            raw=raw.replace(/\s*\[(?:媒体|media)\]\s*$/i,'');
        }
        // Single attachments use a borderless bubble. Rich text handles inline and multiple images.
        const match = raw.match(/(?:<((?:https?:\/\/|\/api\/media\/)[^<>\s]+)>|(?:\[(?:图片|媒体|media)\])+\s*((?:https?:\/\/|\/api\/media\/)[^\s<>]+))\s*$/i);
        let text = raw, photo = '';
        const url = match ? match[1] || match[2] : raw.trim();
        const tagged = !!match?.[2] || url.startsWith('/api/media/');
        const recognized = /^https?:\/\/[^\s<>]+$/i.test(url) && window.ElainaRich?.imageLink(url);
        if (tagged || recognized || (match?.[1] && /^https:\/\/[^/]+\.myqcloud\.com\//i.test(url))) {
            photo = renderPhoto(url.replace(/&amp;/gi,'&'));
            if (photo || tagged) text = match ? raw.slice(0,match.index).trimEnd() : '';
        }
        text = text.replace(/(\[文件\])\s*(?:https?:\/\/|\/api\/media\/)\S+$/i, '$1');
        const ref = message.reference;
        const quote = ref?.text || ref?.id ?
            `<blockquote data-act="locate"><button type="button" title="定位原消息">${esc(referenceText(ref,names))}</button></blockquote>` : '';
        const card = message.is_self && ElainaComposer.preview(text);
        const content = message.sendType==='text' ? esc(text) :
            card?.html || (window.ElainaRich ? ElainaRich.body(message,text,names,renderPhoto) : esc(text));
        if (message.preview && /^[a-zA-Z0-9+/=]+$/.test(message.preview))
            photo = `<button class="ec-photo" data-act="photo" aria-label="查看图片"><img alt="图片" src="data:image/jpeg;base64,${message.preview}"></button>`;
        const body = quote + content + (photo || (match?.[2] ? '[图片]' : '')) + sound + video;
        const borderless = !text && !quote && (photo || video);
        return `<div class="ec-bubble${borderless ? ' ec-body-image' : ''}">${body || '[消息]'}</div>`;
    }

    const roleName = role => ({owner:'群主',admin:'管理员',member:'普通成员',normal:'普通成员'})[role] || role || '未记录身份';
    const {roleBadge,botBadge} = ElainaGroup;
    function rowHTML(message, group, bot, role, isBot, names) {
        const {avatar, esc} = App;
        const mine = message.is_self === true;
        const name = (mine ? bot.name : message.nickname) || message.nickname || message.user_id || '未知用户';
        const note = value => `<div class="ec-notice">${esc(value)}</div>`;
        if (message.recalled) return note(`${name} 撤回了一条消息`);
        if (message.event_type) {
            const events = {member_add:'加入了群聊', member_remove:'退出了群聊'};
            return note(`${name} ${message.content || events[message.event_type] || message.event_type}`);
        }
        if (message.nudge) {
            const n = message.nudge;
            return note(`${n.from_name || name} ${n.action || '戳一戳'} ${n.is_you ? '你' : n.to_name || ''}`);
        }
        const person = mine ? bot : {type:'user', chat_id:message.user_id, raw_user_id:message.raw_user_id, nickname:name};
        const sender = group ? `<div class="ec-name">${roleBadge(role)}<span class="ec-nick">${esc(name)}</span>${isBot?botBadge:''}</div>` : '';
        const delivery = message.delivery ? `<span class="ec-delivery" role="status" data-delivery="${esc(message.delivery)}">${esc(message.delivery)}</span>` : '';
        const action = group && !mine && message.user_id ? `查看${name}的成员资料和操作` : '';
        return `<div data-message="${esc(keyOf(message))}" class="ec-row${mine ? ' ec-mine' : ''}">${avatar(person,87,action)}<div class="ec-stack">${sender}${messageBody(message,names)}${delivery}</div></div>`;
    }

    const keyOf = m => `${m.date || String(m.timestamp).slice(0,10)}/${m.id ?? m.message_id}`;
    function dateLabel(stamp, previous) {
        if (!stamp) return '';
        const date = new Date(stamp.replace(' ', 'T'));
        if (isNaN(date)) return '';
        const today = new Date().toDateString();
        const sameDay = previous && previous.slice(0,10) === stamp.slice(0,10);
        if (sameDay && date - new Date(previous.replace(' ', 'T')) < 300000) return '';
        return `<div class="ec-timestamp">${App.esc((date.toDateString() === today ? '' : stamp.slice(0,10) + ' ') + stamp.slice(11,16))}</div>`;
    }

    function mediaType(kind, {name, mime = ''}) {
        if (kind === 'audio' || kind === 'record' || mime.startsWith('audio/')) return 3;
        if (kind === 'video' || mime.startsWith('video/')) return 2;
        if (kind === 'image' || kind === 'camera' || mime.startsWith('image/')) return 1;
        if (/\.(?:wav|aac|m4a|mp3|silk|amr|ogg|opus|flac)$/i.test(name)) return 3;
        if (/\.(?:mp4|mov|mkv|webm|avi|3gp|m4v)$/i.test(name)) return 2;
        if (/\.(?:png|gif|jpe?g|webp|heic|heif|bmp)$/i.test(name)) return 1;
        return 4;
    }

    window.openChat = function (chat) {
        const {api, toast, esc, bot} = App;
        const group = chat.type === 'group' ? chat : null;
        if (!bot || !bot.appid || !chat.chat_id || (!group && chat.type !== 'user')) return toast('会话信息不完整');
        const target = {appid:String(bot.appid), chat_type:chat.type, chat_id:String(chat.chat_id)};
        const groupKey = {appid:target.appid, group_id:target.chat_id};
        const count = () => group && Number(group.group_member_num) > 0 ? `(${Number(group.group_member_num)})` : '';
        let title = chat.nickname || chat.group_name || target.chat_id;
        const heading = () => `<span>${esc(title)}${count()}</span>
            ${group?.recv_msg_setting || group?.is_full_access ? `<i aria-label="消息接收范围">${icon('ear')}</i>` : ''}`;
        const btn = (key, name) => `<button type="button" class="ec-btn" data-act="${key}" aria-label="${name}">${icon(key)}</button>`;
        let closed = false, timer, resizeObserver, rawObserver, releaseHold, mentions;
        const root = App.pushPage(`
            <section class="ec-chat">
                <header class="ec-toolbar">
                    ${btn('back', '返回')}
                    <button data-act="details" class="ec-title">${heading()}</button>
                    ${btn('menu', '聊天详情')}
                </header>
                <div class="ec-thread">
                    <div class="ec-todo" hidden><button data-act="notice">${icon('announcement')}<span></span></button>${btn('close','收起公告')}</div>
                    <div class="ec-scroll">
                        <button class="ec-earlier" data-act="older" disabled>正在加载消息…</button>
                        <div class="ec-log"></div>
                    </div>
                    <button hidden data-act="latest" class="ec-float"></button>
                </div>
                <footer class="ec-compose">
                    <div class="ec-quote" hidden><span class="cut"></span><button data-act="unquote" aria-label="取消引用">${icon('close')}</button></div>
                    <div class="ec-compose-line">
                        <div class="ec-draft" contenteditable="plaintext-only" role="textbox" aria-multiline="true" aria-label="输入消息"></div>
                        <button class="ec-send" data-act="send" disabled>发送</button>
                    </div>
                    <div class="ec-tools">${Object.entries(actions).map(([key,label])=>btn(key,label)).join('')}
                        <button type="button" class="ec-btn ec-format" data-act="format" aria-haspopup="dialog">${icon('plus')}</button>
                    </div>
                    <div class="ec-extra" hidden></div>
                </footer>
            </section>`, () => {
            closed = true;
            ElainaVoice.stop();
            clearInterval(timer);
            clearTimeout(syncTimer);
            clearTimeout(highlightTimer);
            unwatch?.();
            releaseHold?.();
            mentions?.close();
            document.removeEventListener('visibilitychange', refresh);
            if (resizeObserver) resizeObserver.disconnect();
            rawObserver?.disconnect();
        },chat);
        const find = key => root.querySelector(key);
        const scroller = find('.ec-scroll'), earlier = find('.ec-earlier'), log = find('.ec-log');
        // Expired QQ downloads should not leave a broken thumbnail or the full signed URL.
        function photoError(event) {
            const img = event.target;
            if (!img.matches?.('.ec-photo[data-act="photo"] > img')) return;
            const button = img.parentElement;
            button.dataset.alt = img.alt;
            showPhotoRetry(button);
        }
        log.addEventListener('error',photoError,true);
        const jump = find('.ec-float'), input = find('.ec-draft'), sendButton = find('.ec-send');
        const formatButton = find('[data-act=format]');
        const extra = find('.ec-extra'), banner = find('.ec-todo');
        let rows = [], next = '', replyId = '', error = '', announcement = null;
        const outbox = [];
        const sentFormats = new WeakMap();
        let localId = 0, syncTimer, unwatch;
        const liveRows = [];
        let ready = false, loading = false, pendingRefresh = false, sending = false, selecting = false, retryOlder = false;
        let sendType = 'markdown';
        let stickBottom = true, followTop = -1, unread = 0, panel = '', modal = 0, retryAt = 0, quote = null;
        const roles = new Map(), pendingRoles = new Set();
        const alive = () => !closed && root.isConnected && App.bot && String(App.bot.appid) === target.appid;
        const botNames = App.botNames, names = new Map(botNames);
        const memberIsBot = (uid,flag) => botNames.has(uid) || flag===true || flag===1 || flag==='1';
        if (!group) names.set(target.chat_id, title);
        const editor = ElainaDraft(input,names,updateInput,submit);
        if (group) mentions=ElainaMentions({root,input,editor,names,fetchMembers,insertDraft});
        let entries = new Map(), ordered = [], anchor = null, touching = false, gap = false;
        let findOriginal, locating, highlightTimer;
        const distance = () => scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
        function remember() {
            anchor = null;
            if (stickBottom || !ordered.length) return;
            // Keep the first visible message at its current offset even if an earlier
            // image, group badge or keyboard changes height after the API response.
            const top = scroller.getBoundingClientRect().top;
            let low = 0, high = ordered.length - 1;
            while (low < high) {
                const mid = (low + high) >> 1;
                if (ordered[mid].node.getBoundingClientRect().bottom <= top) low = mid+1;
                else high = mid;
            }
            const item = ordered[low];
            anchor = {key:item.key, y:item.node.getBoundingClientRect().top-top, scroll:scroller.scrollTop};
        }
        function updateJump() {
            jump.hidden = !gap && !unread && distance() < scroller.clientHeight;
            const label = gap ? '↓ 查看最新消息' : unread ? `↓ ${unread} 条新消息` : '↓ 回到最新';
            if (jump.textContent !== label) jump.textContent = label;
        }

        function bottom() {
            scroller.scrollTop = scroller.scrollHeight;
            followTop = scroller.scrollTop;
            stickBottom = true;
            anchor = null;
            unread = 0;
            updateJump();
        }
        function readPosition() {
            // Never write scrollTop inside a scroll event: the first small drag
            // away from the bottom must be left to Android's touch scroller.
            stickBottom = distance() <= 1;
            if (stickBottom) unread = 0;
            remember();
            updateJump();
        }
        function showOriginal(message) {
            if (message.recalled) return toast('原消息已撤回');
            const node = entries.get(keyOf(message)).node;
            const viewport = scroller.getBoundingClientRect();
            const top = banner.hidden ? viewport.top : banner.getBoundingClientRect().bottom;
            const rect = node.getBoundingClientRect();
            // Center normal rows below the announcement. Start at the top of a long message.
            scroller.scrollTop += rect.top - top - Math.max(0,(viewport.bottom-top-rect.height)/2);
            readPosition();
            node.classList.add('ec-located');
            highlightTimer = setTimeout(()=>node.classList.remove('ec-located'),1600);
        }
        function cancelLookup() {
            locating?.block.removeAttribute('aria-busy');
            locating = null;
        }
        function previewMatches(reply,ref,detail) {
            // Some incoming quotes carry a different index from the logged original.
            // Only consider earlier rows in this conversation, never the rendered
            // bubble (which includes its own quoted text), a substring or a later echo.
            const clean = value => String(value || '').replace(/\s+/g,' ').trim();
            const text = clean(ref.text);
            if (!text || /^\[.+\]$/.test(text)) return [];
            const uid = detail?.userId, author = quoteAuthor(detail) || quoteAuthor(ref);
            const matches = [];
            for (const {message:m} of ordered) {
                if (m===reply) break;
                if (m.event_type || m.nudge || m.recalled || m.delivery || clean(m.content)!==text) continue;
                if (uid && ![m.user_id,m.raw_user_id].includes(uid)) continue;
                if (!uid && author && ![m.nickname,m.user_id,m.raw_user_id,m.is_self && bot.name].includes(author)) continue;
                matches.push(m);
            }
            if (matches.length>1 && detail?.timestamp) {
                const time = Date.parse(String(detail.timestamp).replace(' ','T'));
                const timed = matches.filter(m=>Date.parse(String(m.timestamp).replace(' ','T'))===time);
                if (timed.length) return timed;
            }
            return matches;
        }
        async function locateOriginal() {
            if (root.hasAttribute('aria-hidden')) return cancelLookup();
            const job = locating;
            if (!job || job.reading) return;
            const item = entries.get(job.key);
            if (!item?.reference || item.message.recalled) return cancelLookup();
            const {message,reference:ref} = item;
            const {block,cursors} = job;
            const original = findOriginal(message,ref) || findOriginal(message,job.detail);
            if (original) {
                cancelLookup();
                return showOriginal(original);
            }
            // Compact history can omit the element's own message ID and sender.
            // Fetch just the tapped reply, once, before trying older pages.
            if (!job.checked && ref.text && (message.raw_message || (message.raw_available && message.date && message.id))) {
                job.checked = job.reading = true;
                block.setAttribute('aria-busy','true');
                try {
                    const raw = message.raw_message || (await api('/api/message/history',
                        {...target,date:message.date,raw_id:message.id})).raw_message;
                    const data = typeof raw==='string' ? JSON.parse(raw) : raw;
                    job.detail = ElainaLive.readReference(data?.d || data || {});
                } catch (_) { /* Older servers may only provide compact history. */ }
                job.reading = false;
                if (alive() && locating===job) return locateOriginal();
                return;
            }
            // A refresh or manual page load may already be in flight. Resume after merge.
            if (loading) return;
            if (!ref.id && !job.detail?.id) {
                cancelLookup();
                return toast('缺少原消息 ID，无法定位');
            }
            const matches = previewMatches(message,ref,job.detail);
            if (matches.length) {
                cancelLookup();
                if (matches.length===1) return showOriginal(matches[0]);
                return toast('有多条相同的消息，无法确定原消息');
            }
            if (!next || cursors.has(next)) {
                cancelLookup();
                return toast('未找到原消息');
            }
            // Bound the work per tap when a quote points outside the retained history.
            if (cursors.size>=8) {
                cancelLookup();
                return toast('暂未找到原消息，再点引用可继续查找');
            }
            cursors.add(next);
            block.setAttribute('aria-busy','true');
            load(true);
        }
        scroller.addEventListener('scroll', () => {
            // A programmatic scroll may be reported after a photo has grown.
            // Don't interpret that delayed event as a drag away from the end.
            if (!touching && stickBottom && scroller.scrollTop===followTop) return;
            readPosition();
        }, {passive:true});
        // Watch the initial direction without taking the scroll gesture away from WebView.
        let panelDrag;
        scroller.addEventListener('touchstart', e => {
            touching = true;
            panelDrag = panel && e.touches.length===1 ? e.touches[0] : null;
        }, {passive:true});
        scroller.addEventListener('touchmove', e => {
            cancelLookup();
            if (!panelDrag) return;
            const finger = e.touches[0];
            if (e.touches.length!==1 || finger.identifier!==panelDrag.identifier) {
                panelDrag = null;
                return;
            }
            const dx = finger.clientX-panelDrag.clientX, dy = finger.clientY-panelDrag.clientY;
            if (Math.hypot(dx,dy)<16) return;
            panelDrag = null;
            if (dy>Math.abs(dx)*1.25) toolsPanel('');
        }, {passive:true});
        for (const event of ['touchend','touchcancel']) {
            scroller.addEventListener(event, () => {
                panelDrag = null;
                touching = false;
                readPosition();
            }, {passive:true});
        }
        function reflow() {
            if (!alive() || touching) return;
            if (stickBottom) return bottom();
            const node = anchor && entries.get(anchor.key)?.node;
            if (node && Math.abs(scroller.scrollTop - anchor.scroll) < 1) {
                const dy = node.getBoundingClientRect().top - scroller.getBoundingClientRect().top - anchor.y;
                if (Math.abs(dy) >= 0.5) scroller.scrollTop += dy;
            }
            remember();
            updateJump();
        }
        resizeObserver = new ResizeObserver(reflow);
        resizeObserver.observe(scroller);
        resizeObserver.observe(log);
        resizeObserver.observe(earlier);
        log.addEventListener('load',reflow,true);
        log.addEventListener('error',reflow,true);

        function rememberBotIds(ids) {
            if (!group || !bot.name || !Array.isArray(ids)) return false;
            let changed = false;
            for (const id of ids) {
                if (!id || botNames.has(id)) continue;
                botNames.set(id,bot.name);
                names.set(id,bot.name);
                changed = true;
            }
            return changed;
        }
        function learnMentions(m,raw) {
            if (!group || m.is_self || !m.content?.includes('<@')) return false;
            return rememberBotIds(ElainaRich.botMentions(raw,m.content,target.chat_id));
        }
        function missingMention(row) {
            return [...row.querySelectorAll('[data-act=mention]')].some(el=>!names.has(el.dataset.value));
        }
        function refreshMentions() {
            for (const el of log.querySelectorAll('[data-act=mention]')) {
                const name = names.get(el.dataset.value);
                if (name && name !== el.dataset.value && el.textContent !== '@'+name) el.textContent = '@'+name;
            }
            for (const {reference:ref,node} of entries.values()) {
                if (!ref?.text?.includes('<@')) continue;
                const block = node.querySelector('.ec-bubble > blockquote > button');
                if (block) block.textContent = referenceText(ref,names);
            }
            if (quote) renderQuote();
            reflow();
        }

        // Share the bounded, near-viewport lookup for attachments, keyboards and mentions.
        // Keep only preview metadata outside the history comparison.
        const attachments = new WeakMap();
        function addAttachments(m,node,raw) {
            if (!attachments.has(m)) attachments.set(m,attachmentMedia(raw,group,m.group_files));
            const {photos,files}=attachments.get(m);
            addPhotos(node,photos);
            ElainaGroupFiles.append(node,files);
        }
        function needsAttachments(m,node) {
            if (m.is_self || attachments.has(m) || m.recalled || m.image_count===1) return false;
            return !m.content || /^\s*(?:\[(?:图片|媒体|消息|群文件|文件)\]\s*)*$/.test(m.content) ||
                node.querySelectorAll('.ec-bubble [data-image-src]').length===1;
        }
        let activeRaw = 0;
        const rawQueue = new Set();
        function queueRaw(node) {
            if (!node?.hasAttribute('data-pending')) return;
            rawObserver?.unobserve(node);
            rawQueue.add(node);
            drainRaw();
        }
        async function drainRaw() {
            if (!alive() || activeRaw >= 2 || !rawQueue.size) return;
            const node = rawQueue.values().next().value;
            rawQueue.delete(node);
            const item = entries.get(node.closest('[data-message]')?.dataset.message);
            node.removeAttribute('data-pending');
            const keyboard = node.matches('.ec-keyboard');
            if (!item || !node.isConnected) return drainRaw();
            const m = item.message;
            const lookupAttachments = needsAttachments(m,item.node);
            if (!keyboard && !lookupAttachments && !missingMention(node)) return drainRaw();
            activeRaw++;
            node.setAttribute('aria-busy','true');
            try {
                const data = await api('/api/message/history',{...target,date:m.date,raw_id:m.id});
                if (!alive() || !node.isConnected || m.recalled) return;
                if (lookupAttachments) {
                    addAttachments(m,item.node,data.raw_message);
                    reflow();
                }
                if (learnMentions(m,data.raw_message)) refreshMentions();
                const board = keyboard && ElainaRich.keyboard(data.raw_message);
                if (board) {
                    node.innerHTML = board;
                    reflow();
                }
            } catch (_) {
                if (keyboard && alive() && node.isConnected) node.setAttribute('data-retry','');
            } finally {
                node.removeAttribute('aria-busy');
                activeRaw--;
                drainRaw();
            }
        }
        if (window.IntersectionObserver) {
            rawObserver = new IntersectionObserver(batch => {
                for (const entry of batch) if (entry.isIntersecting) queueRaw(entry.target);
            }, {root:scroller, rootMargin:'500px 0px'});
        }

        const template = document.createElement('template');
        function create(html) {
            template.innerHTML = html;
            return template.content.firstElementChild;
        }
        function redraw() {
            const updated = new Map(), parts = [], pending = [];
            const visible = rows.concat(liveRows,outbox);
            findOriginal = referenceLookup(visible);
            let previous = '';
            for (const m of visible) {
                const key = keyOf(m), old = entries.get(key);
                const stamp = String(m.timestamp || '');
                const time = dateLabel(stamp, previous);
                previous = stamp;
                const member = roles.get(m.user_id);
                const role = m.is_self ? group?.bot_member_role : member?.role || m.member_role;
                const isBot = !!group && (m.is_self===true || memberIsBot(m.user_id,member?.is_bot ?? m.is_bot));
                const format = sentFormats.get(m);
                const ref = format?.reference || m.reference;
                const reference = referencePreview(ref,findOriginal(m,ref));
                const same = old?.message === m && old.recalled === m.recalled &&
                    old.reference?.text === reference?.text && old.reference?.author === reference?.author;
                const node = same ? old.node : create(rowHTML({...m,...format,reference,
                    recording:m.recording || format?.recording || ElainaVoice.recording(target,m)},group,bot,role,isBot,names));
                const label = time === old?.time ? old.label : time && create(time);
                if (same && m.delivery && old.delivery!==m.delivery) {
                    const status=node.querySelector('[data-delivery]');
                    status.dataset.delivery=status.textContent=m.delivery;
                }
                // Keep the message and all in-flight image loads attached during role lookups.
                if (same && old.role!==role) {
                    const sender = node.querySelector('.ec-name');
                    sender?.querySelector('.ec-role')?.remove();
                    sender?.insertAdjacentHTML('afterbegin',roleBadge(role));
                }
                if (same && old.isBot!==isBot) {
                    const sender = node.querySelector('.ec-name');
                    if (isBot) sender?.insertAdjacentHTML('beforeend',botBadge);
                    else sender?.querySelector('.ec-bot-badge')?.remove();
                }
                if (!same) {
                    if (!m.is_self && !m.recalled && (m.raw_message || m.group_files?.length || attachments.has(m)))
                        addAttachments(m,node,m.raw_message);
                    window.ElainaRich?.typeset(node);
                    // Preserve manually revealed photos if a message's metadata changes.
                    if (old && !m.recalled) {
                        const before = old.node.querySelectorAll('[data-image-src]');
                        node.querySelectorAll('[data-image-src]').forEach((el,i) => {
                            if (before[i]?.dataset.imageSrc===el.dataset.imageSrc) el.replaceWith(before[i]);
                        });
                        // Keep the playhead when a live message gets its permanent history ID.
                        for (const player of old.node.querySelectorAll('.ec-group-file audio')) {
                            const card=player.parentElement, index=card.dataset.fileIndex;
                            const file=attachments.get(m)?.files[index];
                            if (file?.kind==='audio' && file.url===player.src && file.filename===player.getAttribute('aria-label'))
                                node.querySelectorAll('.ec-group-file')[index]?.replaceWith(card);
                        }
                    }
                    const board = node.querySelector('.ec-keyboard[data-pending]');
                    if (board) pending.push(board);
                    else if (!m.is_self && m.raw_available && !m.raw_message && m.date && m.id &&
                        (needsAttachments(m,node) || (group && m.content?.includes('<@') && missingMention(node)))) {
                        node.setAttribute('data-pending','');
                        pending.push(node);
                    }
                }
                if (label) parts.push(label);
                parts.push(node);
                updated.set(key,{key,message:m,reference,role,isBot,recalled:m.recalled,delivery:m.delivery,node,label,time});
            }
            // Reconcile by message ID so polling and pagination leave existing
            // images, selection and scrolling momentum intact.
            for (const [key,old] of entries) {
                const item = updated.get(key);
                if (old.node !== item?.node) {
                    const source = old.node.querySelector('.ec-keyboard[data-pending]') || old.node;
                    rawObserver?.unobserve(source);
                    rawQueue.delete(source);
                    old.node.remove();
                }
                if (old.label && old.label !== item?.label) old.label.remove();
            }
            let cursor = log.firstElementChild;
            for (const node of parts) {
                if (cursor === node) cursor = cursor.nextElementSibling;
                else log.insertBefore(node,cursor);
            }
            entries = updated;
            ElainaVoice.sync(log);
            ordered = Array.from(entries.values());
            reflow();
            for (const node of pending) {
                if (rawObserver) rawObserver.observe(node);
                else queueRaw(node);
            }
            // Prime visible rows even in a WebView awaiting its first compositor frame.
            const bounds = scroller.getBoundingClientRect();
            for (const node of pending) {
                const rect = node.getBoundingClientRect();
                if (rect.bottom >= bounds.top-500 && rect.top <= bounds.bottom+500) queueRaw(node);
            }
        }
        let botAdmin=false, canUnmute=false, canRemove=false, canBlacklist=false;
        async function getRoles(ids) {
            const result = await api('/api/message/group-roles',{...groupKey,user_ids:ids});
            if (!alive()) return;
            const members = result.members || result;
            botAdmin=result.bot_is_admin===true;
            canUnmute=result.bot_can_unmute===true;
            canRemove=result.bot_can_remove===true;
            canBlacklist=botAdmin && result.bot_can_blacklist===true;
            if (group && !group.bot_member_role && typeof result.bot_is_admin==='boolean'
                && (group.is_admin==null || result.bot_is_admin && !group.is_admin)) {
                group.is_admin = result.bot_is_admin;
                if (groupPage) ElainaGroup.render(groupPage,group,bot);
            }
            // The full role map is sparse. Keep it separate from the detailed
            // member checks used for moderation and chat badges.
            if (!ids) return members;
            let changed = false;
            for (const id of ids) {
                const data = members[id], previous = roles.get(id);
                if (previous?.role !== data?.role || previous?.is_bot !== data?.is_bot) changed = true;
                roles.set(id,data || {});
            }
            if (changed) redraw();
            return members;
        }
        async function senderRoles(messages) {
            const ids = [...new Set(messages.filter(m => !m.is_self && m.user_id && !roles.has(m.user_id)
                && !pendingRoles.has(m.user_id)).map(m=>m.user_id))];
            if (!ids.length) return;
            ids.forEach(id=>pendingRoles.add(id));
            try { await getRoles(ids); }
            catch (_) { /* An older server can still display conversations. */ }
            finally { ids.forEach(id=>pendingRoles.delete(id)); }
        }
        // Text/Markdown pushes come from the proactive sender, media from WebPanel.
        // Both can arrive before the HTTP acknowledgement, which may omit the ID.
        function outgoingIndex(m,live=false) {
            if (!outbox.length || !m.is_self || m.recalled || m.event_type) return -1;
            const id = local => local.message_id || local.echo?.message_id;
            if (m.message_id) {
                const exact = outbox.findIndex(local=>local.delivery!=='发送失败' && id(local)===m.message_id);
                if (exact>=0) return exact;
            }
            if (m.source && m.source!=='web_panel' && m.source!=='proactive') return -1;
            const text = String(m.content || '').replace(/\r\n?/g,'\n').trim();
            return outbox.findIndex(local => {
                // A second identical send needs its own slot. Never pair conflicting IDs.
                if (local.delivery==='发送失败' || (live && local.echo) || (m.message_id && id(local))) return false;
                if (!local.media) return text===local.plain || text===local.display;
                const tag = text.match(/\[(图片|文件|视频|语音|媒体)\]/);
                if (!tag || (tag[1]!==local.media && tag[1]!=='媒体')) return false;
                return text.slice(0,tag.index).trim()===local.plain ||
                    text.slice(tag.index+tag[0].length).trim()===local.plain;
            });
        }
        function reconcile(added) {
            if (!outbox.length) return;
            for (const m of added) {
                const i = outgoingIndex(m);
                if (i>=0) {
                    const [local]=outbox.splice(i,1);
                    if (local.echo) local.echo.confirmed=true;
                    // History may omit the format or truncate card JSON. Keep the original
                    // rendering for a confirmed submission while this conversation is open.
                    const format = {};
                    if (['ark','card','text'].includes(local.sendType))
                        Object.assign(format,{sendType:local.sendType,content:local.content});
                    else if (local.recording) {
                        if (!ElainaVoice.recording(target,m,local.recording)) format.recording=local.recording;
                    }
                    else if (local.voiceUrl) format.voiceUrl=local.voiceUrl;
                    else if (local.videoToken || local.videoUrl)
                        Object.assign(format,{videoToken:local.videoToken,videoUrl:local.videoUrl});
                    // Stations with raw logging disabled can omit the quote entirely.
                    if (local.reference && !m.reference) format.reference = local.reference;
                    if (Object.keys(format).length) sentFormats.set(m,format);
                }
            }
        }
        function matchesLive(m,live) {
            if (m.event_type || m.is_self!==live.is_self) return false;
            if (m.message_id && live.message_id) return m.message_id===live.message_id;
            return m.timestamp===live.timestamp && m.user_id===live.user_id && m.content===live.content;
        }
        function receiveLive(batch) {
            if (!alive() || !batch.length) return;
            const added = [];
            for (const m of batch) {
                if (rows.slice(-60).some(row=>matchesLive(row,m))) {
                    m.confirmed=true;
                    continue;
                }
                // Keep the local bubble and its delivery status until history replaces it.
                const i = outgoingIndex(m,true);
                if (i>=0) {
                    outbox[i].echo=m;
                    continue;
                }
                if (!m.is_self) {
                    m.nickname = names.get(m.user_id) || m.nickname || '用户'+m.user_id.slice(-6);
                    if (m.message_id) replyId=m.message_id;
                }
                if (m.raw_message) learnMentions(m,m.raw_message);
                liveRows.push(m);
                added.push(m);
            }
            if (!added.length) return;
            if (liveRows.length>200) liveRows.splice(0,liveRows.length-200);
            if (!stickBottom || touching) unread+=added.length;
            if (groupPage) ElainaGroup.renderReply(groupPage,replyId);
            loadLabel();
            redraw();
            if (touching) updateJump();
            if (group) senderRoles(added);
        }
        function merge(messages, older, page) {
            const incoming = messages.filter(m => !m.appid || String(m.appid) === target.appid);
            const index = new Map(rows.map((m,i) => [keyOf(m),i]));
            const added = incoming.filter(m => !index.has(keyOf(m)));
            // If a whole page arrived while in the background, reset the cursor to avoid a gap.
            const reset = !older && (!rows.length || (page.has_more && incoming.length && incoming.length === added.length));
            let dirty = !ready || reset || added.length > 0;
            let newCount = added.length;
            if (!older) {
                // A whole newer page must not evict the history being read.
                gap = !!(reset && rows.length && (!stickBottom || touching));
                if (gap) { updateJump(); return; }
                // Promote pushed messages to database rows once, without counting them as new again.
                let through = -1;
                for (const m of incoming) {
                    if (!liveRows.length) break;
                    const i = liveRows.findIndex(live=>matchesLive(m,live));
                    if (i<0) continue;
                    const [live] = liveRows.splice(i,1);
                    through = i;
                    live.confirmed = true;
                    const media=attachments.get(live);
                    if (!m.recalled && !m.group_files?.length && (media?.photos.length || media?.files.length)) attachments.set(m,media);
                    if (quote===live) quote=m;
                    if (locating?.key===keyOf(live)) locating.key=keyOf(m);
                    if (anchor?.key===keyOf(live)) anchor.key=keyOf(m);
                    const old = entries.get(keyOf(live));
                    if (old) {
                        entries.delete(keyOf(live));
                        entries.set(keyOf(m),old);
                    }
                    if (!index.has(keyOf(m))) newCount--;
                    dirty=true;
                }
                // Bursts can exceed one page. Older confirmed messages now belong behind the cursor.
                if (reset && page.has_more && through>0) liveRows.splice(0,through);
                while (liveRows.length && Date.now()-liveRows[0].received>30000) {
                    liveRows.shift();
                    dirty=true;
                }
                replyId = page.last_msg_id || '';
                for (const m of liveRows) if (!m.is_self && m.message_id) replyId=m.message_id;
                if (groupPage) ElainaGroup.renderReply(groupPage,replyId);
                reconcile(added);
            }
            if (older && stickBottom && distance()>1) readPosition();
            if (older || reset) next = page.has_more ? page.next_cursor || '' : '';
            if (reset) rows = incoming;
            else {
                for (const m of incoming) {
                    const i = index.get(keyOf(m));
                    if (i !== undefined && JSON.stringify(rows[i]) !== JSON.stringify(m)) {
                        rows[i] = m;
                        dirty = true;
                    }
                }
                rows = older ? added.concat(rows) : rows.concat(added);
            }
            ready = true;
            if (groupPage && !older) readUnionId(groupPage);
            // The server may learn another mention ID after the initial bot list was loaded.
            let namesChanged = rememberBotIds(page.bot_openids);
            if (!dirty) {
                if (namesChanged) refreshMentions();
                return;
            }
            for (const m of incoming) {
                if (m.is_self || m.recalled) continue;
                for (const id of [m.user_id,m.raw_user_id]) {
                    if (id && m.nickname && !botNames.has(String(id)) && names.get(String(id)) !== m.nickname) {
                        names.set(String(id),m.nickname);
                        namesChanged = true;
                    }
                }
                if (m.raw_message && learnMentions(m,m.raw_message)) namesChanged = true;
            }
            if (!older && !reset && (!stickBottom || touching)) unread += newCount;
            loadLabel();
            redraw();
            if (namesChanged && !reset) refreshMentions();
            if (group) senderRoles(incoming);
            if (quote && rows.find(m=>keyOf(m)===keyOf(quote))?.recalled) setQuote(null);
            if (touching) updateJump();
        }

        function loadLabel() {
            earlier.hidden = ready && !next && !error && (rows.length > 0 || liveRows.length > 0 || outbox.length > 0);
            earlier.disabled = loading || (!error && ready && !next);
            earlier.textContent = error ? `${error}，点击重试` : !ready ? '正在加载消息…' :
                next ? (loading ? '正在加载…' : '查看更多消息') : (rows.length ? '没有更早的消息了' : '暂无聊天记录');
        }

        async function load(older = false) {
            if (!alive()) return;
            if (loading) {
                if (!older) pendingRefresh = true;
                return;
            }
            loading = true;
            error = '';
            loadLabel();
            try {
                const page = await api('/api/message/history', {...target, include_raw:false, limit:60, cursor:older ? next : ''});
                if (!alive()) return;
                if (!page || !Array.isArray(page.messages)) throw new Error('消息数据格式不正确');
                merge(page.messages, older, page);
                retryAt = 0;
            } catch (err) {
                if (!alive()) return;
                if (ready && !older) {
                    if (!retryAt) toast(err.message || '消息同步失败，稍后自动重试');
                    retryAt = Date.now() + 15000;
                } else {
                    error = err.message || '消息加载失败';
                    retryOlder = older;
                }
            } finally {
                loading = false;
                if (alive()) {
                    loadLabel();
                    updateInput();
                    if (locating && error) {
                        cancelLookup();
                        toast('原消息加载失败，请重试');
                    } else if (locating) locateOriginal();
                    if (!loading && pendingRefresh) {
                        pendingRefresh = false;
                        load();
                    }
                }
            }
        }

        function refresh() {
            if (!document.hidden && !loading && !sending && !modal && !selecting && !error && Date.now() >= retryAt) load();
        }

        let groupPage;
        function showAnnouncement(item) {
            if (!item?.content) return;
            announcement = {name:item.type === 'instruction' ? '入群须知' : '群公告', text:item.content};
            banner.querySelector('span').textContent = announcement.name + '丨' + announcement.text;
            if (groupPage) groupPage.querySelector('.ec-announce-summary').textContent = announcement.text;
        }
        async function getAnnouncement() {
            try {
                const data = await api('/api/message/group-announces', {...groupKey, cursor:'', limit:1});
                const item = data.announces && data.announces[0];
                if (!alive() || !item || !item.content) return;
                showAnnouncement(item);
                banner.hidden = false;
                reflow();
            } catch (_) { /* 群公告是可选权限。 */ }
        }

        function sheet(name, content) {
            modal++;
            const page = App.pushPage(`<div class="ec-shade"><div class="ec-sheet">
                <h3>${esc(name)}</h3>${content}<button data-cancel>关闭</button></div></div>`,
                () => { modal--; });
            page.classList.add('ec-overlay');
            page.onclick = e => {
                if (e.target.matches('.ec-shade, [data-cancel]')) App.back();
            };
            return page;
        }

        const meta = items => `<div class="ec-meta">${items.map(([key,val]) =>
            `<div><span>${esc(key)}</span><span>${esc(val)}</span></div>`).join('')}</div>`;
        const present = page => page.isConnected && alive();
        function bind(page,selector,fn) {
            const button = page.querySelector(selector);
            button.onclick = async () => {
                if (button.disabled || !present(page)) return;
                button.disabled = true;
                try { await fn(button); }
                catch (e) { if (alive()) toast(e.message || '操作失败'); }
                finally { button.disabled = false; }
            };
        }
        function confirmAction(action, description, perform, danger=false) {
            const page = sheet(action,`<p>${esc(description)}</p><button class="${danger?'ec-confirm-remove':'ec-primary'}" data-confirm>确认${esc(action)}</button>`);
            bind(page,'[data-confirm]',async () => {
                await perform(page);
                if (present(page)) App.back();
            });
        }
        // Fetch on demand so private records, member lists and raw messages never enter the home model.
        async function readPage(name,kind,loadContent) {
            const page = sheet(name,'<section class="ec-result">正在加载…</section>');
            page.classList.add(kind);
            const content = page.querySelector('.ec-result');
            try {
                const html = await loadContent();
                if (present(page)) content.innerHTML = html;
            } catch (e) { if (present(page)) content.textContent = e.message || '加载失败'; }
        }
        function userGroups(uid) {
            readPage('所在群聊','ec-user-groups',async () => {
                const {groups} = await api('/api/message/user-groups',{appid:target.appid,user_id:uid});
                return groups.filter(item=>String(item.appid)===target.appid).map(item=>
                    meta([['群名称',item.group_name || item.chat_id],['群 ID',item.chat_id],
                        ['成员身份',roleName(item.member_role)],['最近活跃',item.last_active || '暂无记录']])).join('')
                    || '<p>当前机器人暂无该用户的群记录</p>';
            });
        }
        function canManage(uid) {
            const member=roles.get(uid);
            return !!(group && botAdmin && uid && group.in_group!==false && group.in_group!==0 &&
                member?.is_bot===false && !['owner','admin'].includes(member.role));
        }
        function moderationControls(page,uid,nickname,onRemoved) {
            const box=page.querySelector('.ec-moderation');
            box.innerHTML=`<p data-status role="status" hidden></p>
                <label class="ec-field">禁言时长（分钟）
                <input type="number" min="1" max="43200" step="1" value="30" inputmode="numeric"></label>
                <div class="ec-mute-options"><button data-minutes="10">10 分钟</button>
                <button data-minutes="60">1 小时</button><button data-minutes="1440">1 天</button></div>
                <div${canUnmute?' class="ec-detail-actions"':''}><button data-mute>禁言</button>
                ${canUnmute?'<button data-unmute>解除禁言</button>':''}</div>
                ${!canBlacklist?`<p class="ec-caption">更新并重启服务端后可使用${!canUnmute && !canRemove?'解禁、移出本群和':''}群黑名单。</p>`:''}
                <div${canRemove && canBlacklist?' class="ec-detail-actions"':''}>
                    ${canRemove?'<button class="ec-danger" data-remove-member>移出本群</button>':''}
                    ${canBlacklist?'<button class="ec-danger" data-blacklist>拉黑</button>':''}
                </div>`;
            const field=box.querySelector('input');
            for (const button of box.querySelectorAll('[data-minutes]'))
                button.onclick=()=>{field.value=button.dataset.minutes;};
            const targetInfo=`群聊　${title}\n成员　${nickname || uid}${nickname && nickname!==uid?'（'+uid+'）':''}\n`;
            function ask(action,label,description,minutes) {
                confirmAction(label,targetInfo+description,async confirm=>{
                    await getRoles([uid]);
                    if (!present(confirm)) return;
                    if (!canManage(uid) || (action==='unmute' && !canUnmute) || (action==='remove' && !canRemove)
                        || (action==='blacklist' && !canBlacklist))
                        throw new Error('成员身份或管理权限已变化，请重新打开成员资料');
                    const result=await api('/api/message/group-member/'+action,{...groupKey,user_id:uid,minutes});
                    if (!alive()) return;
                    if (action==='remove') {
                        const removed=new Set(result?.removed_ids || [uid]);
                        for (const id of removed) roles.set(id,{});
                        if (Number(group.group_member_num)>0) updateGroup({group_member_num:Number(group.group_member_num)-1});
                        onRemoved?.(removed);
                        box.textContent='已移出本群';
                        toast('已移出本群');
                    } else if (present(page)) {
                        const status=box.querySelector('[data-status]');
                        if (action==='blacklist') {
                            box.querySelector('[data-blacklist]').disabled=true;
                            status.textContent='已加入本群黑名单，可在群管理中解除';
                        } else status.textContent=minutes?`已禁言 ${minutes} 分钟`:'已解除禁言';
                        status.hidden=false;
                        toast(status.textContent);
                    }
                },action==='remove' || action==='blacklist');
            }
            bind(page,'[data-mute]',()=>{
                const minutes=Number(field.value);
                if (!Number.isInteger(minutes) || minutes<1 || minutes>43200) return toast('请输入 1 至 43200 的整数');
                ask('mute','禁言',`确定禁言该成员 ${minutes} 分钟吗？`,minutes);
            });
            if (canUnmute) bind(page,'[data-unmute]',()=>ask('unmute','解除禁言','确定解除该成员的个人禁言吗？'));
            if (canRemove) bind(page,'[data-remove-member]',()=>ask('remove','移出本群','确定将该成员移出本群吗？此操作不会将对方加入黑名单。'));
            if (canBlacklist) bind(page,'[data-blacklist]',()=>ask('blacklist','拉黑','确定将该成员加入本群黑名单吗？仅对当前群生效，不会同时移出群聊。'));
        }
        async function profile(userId,nickname,onRemoved) {
            const uid = String(userId || '');
            if (!alive() || !group || !uid) return;
            const canChat = !botNames.has(uid);
            const page = sheet(nickname || uid,`<div class="ec-profile-data">正在读取群身份…</div>
                <div${canChat?' class="ec-detail-actions"':''}>
                    ${canChat?'<button class="ec-primary" data-private-chat>进入私聊</button>':''}
                    <button data-user-groups>查看所在群聊</button>
                </div><div class="ec-moderation"></div>`);
            page.classList.add('ec-profile');
            if (canChat) bind(page,'[data-private-chat]',()=>{
                if (uid.length>128 || /[<>\s]/.test(uid)) return toast('成员 ID 无效');
                ElainaVoice.stop();
                App.back();
                App.openPrivateChat(uid,nickname || names.get(uid) || uid);
            });
            bind(page,'[data-user-groups]',()=>userGroups(uid));
            const fields = page.querySelector('.ec-profile-data');
            try {
                await getRoles([uid]);
                if (!present(page)) return;
                const member = roles.get(uid);
                if (memberIsBot(uid,member.is_bot)) page.querySelector('h3').insertAdjacentHTML('beforeend',botBadge);
                const identity = member.is_bot==null?'未同步或已离群':member.is_bot?'机器人':roleName(member.role);
                fields.innerHTML = meta([['用户 ID',uid],['身份',identity]]);
                if (canManage(uid)) moderationControls(page,uid,nickname,onRemoved);
            } catch (e) { if (present(page)) fields.textContent = e.message || '无法读取成员身份'; }
        }
        // Resolve roles across the whole group before either list takes its first page.
        async function fetchMembers() {
            const [data,allRoles] = await Promise.all([
                api('/api/message/group-members',groupKey),getRoles().catch(()=>null)
            ]);
            if (!alive()) return [];
            // 成员接口可能只有统一 ID，只复用这个机器人在当前群收到的头像 ID。
            const openids = new Map();
            for (const m of rows.concat(liveRows)) {
                if (!m.is_self && m.raw_user_id) openids.set(m.user_id,m.raw_user_id);
            }
            return data.members.filter(m=>m.user_id && (!m.appid || String(m.appid)===target.appid)).map(m=>{
                const uid=String(m.user_id), info=allRoles?.[uid] || roles.get(uid);
                const owner=uid===group.owner_openid || uid===group.owner_union_openid;
                const role=owner?'owner':info?.role || m.member_role || m.role;
                return {user_id:uid,raw_user_id:m.raw_user_id || openids.get(uid),nickname:m.nickname || uid,
                    is_bot:memberIsBot(uid,info?.is_bot ?? m.is_bot),
                    role,rank:role==='owner'?0:role==='admin'?1:2};
            });
        }
        function membersList(loadMembers,renderGrid) {
            const page = sheet('群成员',`<input class="ec-member-search" type="search" placeholder="搜索昵称或用户 ID">
                <div class="ec-members"></div><button data-more>正在加载…</button>`);
            const list = page.querySelector('.ec-members'), search = page.querySelector('input'), more = page.querySelector('[data-more]');
            let members, offset = 0, pass = 0;
            async function nextPage() {
                const step = ++pass;
                if (!present(page)) return;
                if (!members) members = await loadMembers();
                if (step!==pass || !present(page)) return;
                const q = search.value.trim().toLowerCase();
                const matches = members.filter(m=>!q || `${m.nickname} ${m.user_id}`.toLowerCase().includes(q));
                const chunk = matches.slice(offset,offset+50);
                if (!offset) list.textContent = matches.length?'':'未找到成员';
                list.insertAdjacentHTML('beforeend',chunk.map(m=>{
                    const name = m.nickname || m.user_id;
                    const badge = roleBadge(m.role);
                    const detail = m.is_bot ? botBadge : badge ? '' : `<small>${esc(roleName(m.role))}</small>`;
                    return `<button data-member="${esc(m.user_id)}">${App.avatar({type:'user',chat_id:m.user_id,raw_user_id:m.raw_user_id,nickname:name},72)}
                        ${badge}<span class="grow">${esc(name)}</span>${detail}</button>`;
                }).join(''));
                offset += chunk.length;
                more.textContent = '查看更多成员';
                more.hidden = offset>=matches.length;
            }
            list.onclick = e => {
                const id = e.target.closest('[data-member]')?.dataset.member;
                if (id) profile(id,members.find(m=>m.user_id===id)?.nickname,removed=>{
                    renderGrid(members,removed);
                    offset=0;
                    nextPage().catch(e=>{ if (present(page)) toast(e.message); });
                });
            };
            let debounce;
            search.oninput = () => {
                clearTimeout(debounce);
                debounce = setTimeout(() => { if (present(page)) { offset=0; nextPage().catch(e=>{ if (present(page)) toast(e.message); }); } },250);
            };
            bind(page,'[data-more]',async () => {
                try { await nextPage(); } catch (e) { more.textContent='重新加载群成员'; throw e; }
            });
            more.click();
        }
        function groupBlacklist() {
            const page=sheet('本群黑名单','<div class="ec-members"></div><button data-more>正在加载…</button>');
            const list=page.querySelector('.ec-members'), more=page.querySelector('[data-more]');
            let cursor='';
            function showEmpty() {
                if (!list.children.length && more.hidden) list.textContent='本群黑名单为空';
            }
            bind(page,'[data-more]',async ()=>{
                more.textContent='重新加载黑名单';
                const data=await api('/api/message/group-blacklist',{...groupKey,cursor});
                if (!present(page)) return;
                for (const {user_id:uid,nickname} of data.users) {
                    const name=nickname || names.get(uid) || uid;
                    const button=create(`<button data-unblacklist="${esc(uid)}">${App.avatar({type:'user',chat_id:uid,nickname:name},72)}
                        <span class="grow">${esc(name)}</span><small>解除拉黑</small></button>`);
                    button.onclick=()=>confirmAction('解除拉黑',`群聊　${title}\n成员　${name===uid?uid:name+'（'+uid+'）'}\n确定从本群黑名单中移除该用户吗？`,async ()=>{
                        await api('/api/message/group-member/unblacklist',{...groupKey,user_id:uid});
                        if (!present(page)) return;
                        button.remove();
                        showEmpty();
                        toast('已解除拉黑');
                    });
                    list.append(button);
                }
                more.hidden=!data.next_cursor || data.next_cursor===cursor;
                cursor=data.next_cursor;
                more.textContent='查看更多';
                showEmpty();
            });
            more.click();
        }
        function notices() {
            const page = sheet('群公告','<div class="ec-notices"></div><button data-more>正在加载…</button>');
            let cursor = '';
            bind(page,'[data-more]',async more => {
                more.textContent = '重新加载公告';
                const data = await api('/api/message/group-announces',{...groupKey,cursor,limit:10});
                if (!present(page)) return;
                const items = data.announces || [];
                if (!cursor) showAnnouncement(items[0]);
                page.querySelector('.ec-notices').insertAdjacentHTML('beforeend',items.map(item=>
                    `<p>${item.type==='instruction'?'入群须知':'群公告'}\n${esc(item.content)}</p>`).join('') || (cursor?'':'暂无公告'));
                more.hidden = !data.next_cursor || data.next_cursor===cursor;
                more.textContent = '查看更多公告';
                cursor = data.next_cursor;
            });
            page.querySelector('[data-more]').click();
        }
        // Some stations store the group union ID only on received QQ events.
        // Inspect at most one event per visit, without refreshing server-side group data.
        async function readUnionId(page) {
            if (group.union_group_openid || page.dataset.unionChecked) return;
            const msg = [...rows].reverse().find(m=>!m.is_self && !m.event_type && !m.recalled &&
                (m.raw_message || (m.raw_available && m.date && m.id)));
            if (!msg) return;
            page.dataset.unionChecked='1';
            try {
                const raw=msg.raw_message || (await api('/api/message/history',{...target,date:msg.date,raw_id:msg.id})).raw_message;
                if (!raw || !present(page) || group.union_group_openid) return;
                const payload=typeof raw==='string'?JSON.parse(raw):raw;
                const event=payload?.d || payload;
                if (String(event?.group_openid || event?.group_id || '')!==target.chat_id ||
                    typeof event.union_group_openid!=='string' || !event.union_group_openid.trim()) return;
                group.union_group_openid=event.union_group_openid.trim();
                ElainaGroup.render(page,group,bot);
            } catch (_) { /* An unavailable raw event leaves the field marked 未获取. */ }
        }
        function groupInfo() {
            const info = [['当前机器人',bot.name || target.appid],['AppID',target.appid],['群 ID',target.chat_id]];
            if (group.group_name) info.push(['群名称',group.group_name]);
            if (group.group_qq) info.push(['群号',group.group_qq]);
            if (count()) info.push(['群成员',group.group_member_num]);
            if (group.in_group===false || group.in_group===0) info.push(['接入状态',group.removed?'群已不存在':'已退群']);
            else if (group.is_full_access) info.push(['群类型','全量群']);
            return meta(info.concat(ElainaGroup.profile(group)));
        }
        function renderGroupSummary(page) {
            const number = group.group_qq ? '群号：'+group.group_qq : '群 ID：'+target.chat_id;
            page.querySelector('[data-group-card]').innerHTML = `${App.avatar(group,158)}
                <span class="grow"><strong class="cut">${esc(title)}</strong><span class="cut">${esc(number)}</span></span>
                ${window.icon('arrow',34,4)}`;
            page.querySelector('[data-group-name]').hidden = !group.group_name;
            page.querySelector('[data-group-name] .cut').textContent = group.group_name || '';
            page.querySelector('[data-remark] .cut').textContent = group.remark || '未设置';
            page.querySelector('[data-members] .cut').textContent = count() ? Number(group.group_member_num)+'人' : '';
            ElainaGroup.render(page,group,bot);
            ElainaGroup.renderReply(page,replyId);
        }
        function updateGroup(fields) {
            if (!alive()) return;
            Object.assign(group,fields);
            title = group.remark || group.group_name || target.chat_id;
            group.nickname = title;
            find('.ec-title').innerHTML = heading();
            App.groupChanged?.(target.chat_id,{...fields,nickname:title});
            if (groupPage) renderGroupSummary(groupPage);
        }
        async function editRemark(detailsPage) {
            const remarks = await api('/api/message/remarks');
            if (!present(detailsPage)) return;
            const current = remarks[target.chat_id];
            const page = sheet('站点群备注',`<p class="ec-caption">备注和群号对当前站点的所有机器人生效。</p>
                <label class="ec-field">群备注<input maxlength="128" placeholder="请输入群备注" value="${esc(current?.name || '')}"></label>
                <label class="ec-field">群号<input inputmode="numeric" maxlength="15" placeholder="用于获取群头像" value="${esc(current?.qq || '')}"></label>
                <button class="ec-primary" data-save>保存到站点</button>${current?'<button class="ec-danger" data-delete>删除备注和群号</button>':''}`);
            bind(page,'[data-save]',async () => {
                const [remark,group_qq] = [...page.querySelectorAll('input')].map(input=>input.value.trim());
                if (!remark && !group_qq) return toast('请输入备注或群号');
                if (group_qq && !/^\d{5,15}$/.test(group_qq)) return toast('群号应是 5 至 15 位数字');
                await api('/api/message/remarks',{...groupKey,remark,group_qq});
                updateGroup({remark,group_qq});
                if (present(page)) { App.back(); toast('群备注已保存'); }
            });
            if (current) bind(page,'[data-delete]',()=>confirmAction('删除备注',`从当前站点移除「${title}」的群备注及群号？`,async () => {
                await api('/api/message/remarks/delete',groupKey);
                updateGroup({remark:'',group_qq:''});
                if (present(page)) {
                    page.querySelector('.ec-sheet').innerHTML = '<h3>群备注和群号已删除</h3><button data-cancel>关闭</button>';
                }
            }));
        }
        async function refreshGroup() {
            const result = await api('/api/message/group-info/refresh',{...groupKey,allow_left:true});
            if (!alive()) return;
            if (result.left_group || result.removed) {
                updateGroup({in_group:false,removed:!!result.removed});
                toast(result.message || (result.removed?'群已不存在':'机器人已退群，保留历史资料'));
                return;
            }
            updateGroup(ElainaGroup.refreshed(result));
            if (alive()) { redraw(); toast(result.group_info && result.bot_state?'群资料已刷新':'已刷新部分群资料'); }
        }
        async function autoRefresh(detailsPage) {
            const path = '/api/message/group-info/auto-refresh';
            const data = await api(path);
            if (!present(detailsPage)) return;
            const page = sheet('全站群资料更新','<div class="ec-refresh"></div>');
            const controls = page.querySelector('.ec-refresh');
            function show(state) {
                const status = state.running?'正在更新':state.enabled?'等待更新':state.last_completed?'已完成':state.has_history?'已暂停':'未开始';
                controls.innerHTML = `<p class="ec-caption">此操作会更新站点内所有机器人的群资料。</p>
                    ${meta([['任务状态',status],['进度',`${state.completed || 0} / ${state.total || 0}`],['成功',state.updated || 0],['失败',state.failed || 0]])}
                    ${state.error?`<p>${esc(state.error)}</p>`:''}
                    ${state.enabled?'<button data-job="pause">暂停更新</button>':
                      state.has_history?'<button data-job="resume">继续更新</button><button data-job="restart">重新开始</button>':
                      '<button class="ec-primary" data-job="start">开始更新</button>'}
                    <button data-progress>刷新进度</button>`;
                for (const option of controls.querySelectorAll('[data-job]')) {
                    option.onclick = () => confirmAction(option.textContent,`${option.textContent}当前站点所有机器人的群资料任务？`,async () => {
                        const action = option.dataset.job, body = {appid:target.appid,enabled:action!=='pause'};
                        if (action==='resume' || action==='restart') body.action = action;
                        const updated = await api(path,body);
                        if (present(page)) show(updated);
                    });
                }
                bind(page,'[data-progress]',async () => { const updated=await api(path); if (present(page)) show(updated); });
            }
            show(data);
        }
        function details() {
            if (!group) {
                const page = sheet(title,meta([['当前机器人',bot.name || target.appid],['AppID',target.appid],['用户 ID',target.chat_id]])+
                    '<button data-user-groups>查看所在群聊</button><button data-nickname>刷新昵称</button>');
                bind(page,'[data-user-groups]',()=>userGroups(target.chat_id));
                bind(page,'[data-nickname]',async () => {
                    const {nickname} = await api('/api/message/nickname',{appid:target.appid,user_id:target.chat_id});
                    if (present(page) && nickname) page.querySelector('h3').textContent = find('.ec-title span').textContent = title = nickname;
                });
                return;
            }
            const arrow = window.icon('arrow',34,4);
            modal++;
            const page = App.pushPage(`<header class="ec-info-toolbar">
                    <button data-cancel aria-label="返回">${icon('back')}</button><span>聊天信息</span>
                    <button data-group-more aria-label="更多操作">${window.icon('more',47,5)}</button>
                </header>
                <div class="scroll ec-info-content">
                    <button data-group-card aria-label="查看群资料"></button>
                    <section class="ec-info-block">
                        <button class="ec-info-row" data-members>群成员<span class="grow cut"></span>${arrow}</button>
                        <div class="ec-member-grid" aria-label="群成员预览"></div>
                    </section>
                    <section class="ec-info-block">
                        <button class="ec-info-row" data-group-name>群名称<span class="grow cut"></span>${arrow}</button>
                        <button class="ec-info-row" data-remark>群备注<span class="grow cut"></span>${arrow}</button>
                        <button class="ec-info-row" data-notices><span class="grow">群公告
                            <span class="ec-announce-summary">${esc(announcement?.text)}</span></span>${arrow}</button>
                        <button class="ec-info-row" data-manage-group>群管理<span class="grow cut">成员管理、机器人权限</span>${arrow}</button>
                    </section>
                    <section class="ec-info-block ec-info-values" data-group-profile>
                        <div class="ec-info-heading">群资料<button data-group-refresh aria-label="刷新群资料">${window.icon('refresh',36)}刷新</button></div>
                        <div data-group-ids></div>
                    </section>
                    <section class="ec-info-block ec-info-values">
                        <div class="ec-info-heading">最近消息 ID<button data-reply-refresh aria-label="刷新消息 ID">${window.icon('refresh',36)}刷新</button></div>
                        <div data-last-message></div>
                    </section>
                </div>`, () => { modal--; groupPage = null; });
            page.classList.add('ec-group-details');
            groupPage = page;
            renderGroupSummary(page);
            readUnionId(page);
            page.addEventListener('click',async e=>{
                const button=e.target.closest('[data-copy-id]');
                if (!button || !present(page)) return;
                const value=button.closest('.ec-id-line').querySelector('.ec-id-value')?.textContent;
                if (!value) return;
                try { await App.copyId(value); if (present(page)) toast('ID 已复制'); }
                catch (err) { if (present(page)) toast(err.message); }
            });
            bind(page,'[data-group-refresh]',refreshGroup);
            bind(page,'[data-reply-refresh]',async ()=>{
                const data=await api('/api/message/history',{...target,limit:1,include_raw:false});
                if (!present(page)) return;
                replyId=data.last_msg_id || '';
                ElainaGroup.renderReply(page,replyId);
                toast(replyId?'消息 ID 已刷新':'暂无可用的消息 ID');
            });
            // The framework returns one snapshot for all members. Share it between
            // the preview and search until this page closes, scoped to this robot.
            let memberRequest;
            function loadMembers() {
                if (!memberRequest) memberRequest = fetchMembers()
                    .then(members=>members.sort((a,b)=>a.rank-b.rank))
                    .catch(error => { memberRequest = null; throw error; });
                return memberRequest;
            }
            const grid = page.querySelector('.ec-member-grid');
            function renderGrid(members,removed) {
                if (!present(page)) return;
                if (removed) {
                    for (let i=members.length-1;i>=0;i--)
                        if (removed.has(members[i].user_id)) members.splice(i,1);
                }
                grid.innerHTML = members.slice(0,15).map(({user_id,raw_user_id,nickname,is_bot}) =>
                    `<button data-preview-member="${esc(user_id)}">${App.avatar({type:'user',chat_id:user_id,raw_user_id,nickname},87)}
                        <span class="ec-grid-name"><span class="cut">${esc(nickname)}</span>${is_bot?botBadge:''}</span></button>`).join('');
                grid.onclick = e => {
                    const button = e.target.closest('[data-preview-member]');
                    if (button) profile(button.dataset.previewMember,button.querySelector('.cut').textContent,
                        removed=>renderGrid(members,removed));
                };
            }
            loadMembers().then(renderGrid).catch(() => { /* The member list can be retried from the row above. */ });
            bind(page,'[data-cancel]',App.back);
            bind(page,'[data-group-card]',()=>page.querySelector('[data-group-profile]').scrollIntoView({block:'start'}));
            bind(page,'[data-group-name]',()=>sheet('群资料',groupInfo()));
            bind(page,'[data-members]',()=>membersList(loadMembers,renderGrid));
            bind(page,'[data-notices]',notices);
            bind(page,'[data-remark]',()=>editRemark(page));
            bind(page,'[data-manage-group]',async ()=>{
                try { await getRoles([]); } catch (_) { /* Group details remain available offline. */ }
                if (!present(page)) return;
                const manage = sheet('群管理',meta(ElainaGroup.permissions(group))+'<button data-manage-members>成员管理</button>'+
                    (canBlacklist?'<button data-group-blacklist>本群黑名单</button>':''));
                bind(manage,'[data-manage-members]',()=>membersList(loadMembers,renderGrid));
                if (canBlacklist) bind(manage,'[data-group-blacklist]',groupBlacklist);
            });
            bind(page,'[data-group-more]',()=>{
                const menu = sheet('群资料更新','<button data-refresh>刷新当前群</button><button data-auto>全站群资料更新</button>');
                bind(menu,'[data-refresh]',async () => { await refreshGroup(); if (present(menu)) App.back(); });
                bind(menu,'[data-auto]',()=>autoRefresh(menu));
            });
        }

        function showRecord(message) {
            const record = message && ElainaRecords.parse(message.content);
            if (!record) return;
            modal++;
            const page = App.pushPage(`<header class="page-title">
                <button class="headbtn" data-act="back" aria-label="返回">${window.icon('back',48)}</button>
                <span class="grow cut">${esc(record.title)}</span>
                <button class="headbtn" data-record-more aria-label="更多">${window.icon('more',47)}</button>
                </header><div class="scroll"></div>`,()=>{modal--;ElainaVoice.stop();});
            page.classList.add('ec-record-page');
            const body = page.querySelector('.scroll');
            page.addEventListener('click',chatClick);
            page.addEventListener('error',photoError,true);
            bind(page,'[data-record-more]',()=>{
                const menu=sheet(record.title,`<p class="ec-caption">共 ${record.items.length} 条消息</p>
                    <button data-origin>查看转发原文</button>`);
                bind(menu,'[data-origin]',()=>{App.back();sheet('转发原文',`<p>${esc(message.content)}</p>`);});
            });
            function display(raw) {
                if (!present(page)) return;
                if (raw) ElainaRecords.enrich(record,raw);
                const html=ElainaRecords.details(record,renderPhoto,names);
                if (!body.childElementCount) {
                    body.innerHTML=html;
                    window.ElainaRich?.typeset(body);
                    return;
                }
                const old=body.querySelectorAll('.ec-row');
                const anchor=[...old].find(el=>el.getBoundingClientRect().bottom>body.getBoundingClientRect().top);
                const top=anchor?.getBoundingClientRect().top;
                const fragment=document.createElement('template');
                fragment.innerHTML=html;
                const updated=fragment.content.querySelectorAll('.ec-row');
                const idx=[...old].indexOf(anchor);
                updated.forEach((row,i)=>{
                    const photos=old[i].querySelectorAll('[data-image-src]');
                    row.querySelectorAll('[data-image-src]').forEach((photo,j)=>{
                        if (photos[j]?.dataset.imageSrc===photo.dataset.imageSrc) photo.replaceWith(photos[j]);
                    });
                });
                const y=body.scrollTop;
                body.replaceChildren(fragment.content);
                window.ElainaRich?.typeset(body);
                if (idx>=0 && y>0) body.scrollTop+=updated[idx].getBoundingClientRect().top-top;
            }
            display(message.raw_message);
            if (message.raw_available && !message.raw_message && message.id && message.date)
                api('/api/message/history',{...target,date:message.date,raw_id:message.id})
                    .then(data=>{if (data?.raw_message) display(data.raw_message);})
                    .catch(()=>{}); // Keep the parsed text if the station no longer retains raw events.
        }
        function renderQuote() {
            const line = find('.ec-quote');
            line.hidden = !quote;
            const preview = quote && (window.ElainaRich?.summary(quote.content,names) || quote.content);
            line.querySelector('span').textContent = quote ? `${quote.nickname || quote.user_id}　${preview || '[消息]'}` : '';
        }
        function setQuote(message) {
            quote = message;
            renderQuote();
            if (quote) input.focus();
            reflow();
        }
        const validMessage=m=>!m.recalled && !m.event_type && !m.delivery &&
            !String(m.message_id || '').startsWith('msg_auditid_');
        const canQuote=m=>validMessage(m) && (m.message_id || m.reference_id);
        const canRecall=m=>validMessage(m) && m.message_id &&
            (m.is_self || (group && botAdmin && ElainaGroup.mayRecallOthers(group)));
        function copyMessage(message) {
            App.copyText(String(message.content)).then(()=>{if (alive()) toast('已复制');})
                .catch(err=>{if (alive()) toast(err.message);});
        }
        function recall(message) {
            const who=message.is_self?bot.name:message.nickname || message.user_id;
            const excerpt=String(window.ElainaRich?.summary(message.content,names) || message.content || '[消息]').slice(0,180);
            confirmAction('撤回',`从「${title}」撤回这条消息？\n${who || '发送者'}：${excerpt}`,async confirm=>{
                if (!message.is_self) await getRoles(message.user_id?[message.user_id]:[]);
                if (!present(confirm)) return;
                const current=entries.get(keyOf(message))?.message;
                if (!current || current.message_id!==message.message_id || !canRecall(current))
                    throw new Error('这条消息已失效或当前没有撤回权限');
                await api('/api/message/recall',{...target,message_id:message.message_id});
                if (!alive()) return;
                const row=entries.get(keyOf(message))?.message;
                if (row) row.recalled=true;
                if (quote && keyOf(quote)===keyOf(message)) setQuote(null);
                redraw();
                toast('消息已撤回');
            });
        }
        function messageActions(target,y) {
            if (!alive() || modal || root.hasAttribute('aria-hidden')) return false;
            const key=target.closest('[data-message]')?.dataset.message;
            const m=entries.get(key)?.message;
            if (!m || m.recalled || m.event_type || (m.delivery && !m.content)) return false;
            const uid=m.user_id;
            if (target.matches('.face')) {
                if (m.is_self || !uid || /[<>\s]/.test(uid) || sending || selecting) return false;
                insertDraft(`<@${uid}>`);
                return true;
            }
            function actions() {
                const result={};
                if (m.content) result.copy=()=>copyMessage(m);
                if (canQuote(m)) result.quote=()=>setQuote(m);
                if (canRecall(m)) result.recall=()=>recall(m);
                if (!m.is_self && canManage(uid)) result.manage=()=>{
                    const page=sheet('成员管理',meta([['群聊',title],['成员',m.nickname || uid]])+'<div class="ec-moderation"></div>');
                    moderationControls(page,uid,m.nickname);
                };
                if (!m.delivery) result.more=()=>messageMenu(m);
                return result;
            }
            modal++;
            const update=ElainaActions.show(target,y,actions(),()=>{modal--;});
            if (group && !m.is_self && uid) {
                // Show copy and quote immediately, then update any stale roles.
                getRoles([uid]).then(()=>update(actions())).catch(()=>{ /* Confirmations also recheck access. */ });
            }
            return true;
        }
        function messageMenu(message) {
            const mine = message.is_self === true;
            const name = mine ? bot.name : message.nickname || message.user_id;
            const page = sheet(name,`<p class="ec-excerpt">${esc(message.content || '[消息]')}</p>
                ${meta([['发送时间',message.timestamp],['消息 ID',message.message_id || '未记录']])}
                ${message.content ? '<button data-copy>复制消息</button>' : ''}
                ${canQuote(message) ? '<button data-quote>引用回复</button>' : ''}
                ${!mine && message.user_id ? '<button data-person>查看发送者</button>' : ''}
                ${message.raw_available ? '<button data-raw>查看原始记录</button>':''}
                ${canRecall(message) ? '<button data-recall class="ec-danger">撤回消息</button>' : ''}`);
            page.querySelector('.ec-sheet').onclick = event => {
                const b = event.target.closest('button');
                if (!b || b.hasAttribute('data-cancel')) return;
                App.back();
                if (b.hasAttribute('data-copy')) copyMessage(message);
                if (b.hasAttribute('data-quote')) setQuote(message);
                if (b.hasAttribute('data-person')) group ? profile(message.user_id,name) : details();
                if (b.hasAttribute('data-raw')) readPage('原始记录','ec-raw',async () => {
                    const data = await api('/api/message/history',{...target,date:message.date,raw_id:message.id});
                    let raw = data.raw_message;
                    if (!raw) return '该消息没有原始记录';
                    try { raw = JSON.stringify(JSON.parse(raw),null,2); } catch (_) { /* Plain text. */ }
                    return `<pre>${esc(raw)}</pre>`;
                });
                if (b.hasAttribute('data-recall')) recall(message);
            };
        }
        const directInput = () => sendType==='markdown' || sendType==='text';
        function chooseFormat() {
            if (sending || selecting) return;
            toolsPanel('');
            const page = sheet('选择消息类型',ElainaComposer.choices(sendType)+`
                <div class="ec-type-actions">
                    <button data-file>${icon('file')}发送文件</button>
                    <button data-advanced>${icon('announcement')}高级消息</button>
                </div>`);
            page.querySelector('[data-file]').onclick=()=>{App.back();pick('file');};
            page.querySelector('[data-advanced]').onclick=()=>{App.back();specialMessage();};
            page.querySelectorAll('[data-format]').forEach(button => {
                button.onclick = () => {
                    sendType = button.dataset.format;
                    App.back();
                    updateInput();
                    if (!directInput()) specialMessage();
                };
            });
        }
        function specialMessage() {
            if (!ready || sending || selecting) return toast('请稍后再试');
            toolsPanel('');
            ElainaComposer.edit({sheet,bind,present,title,sendType,draft:editor.value,send,
                canReply:()=>!!replyId});
        }
        function submit() {
            if (directInput()) send();
            else specialMessage();
        }
        function updateInput() {
            const direct = directInput();
            formatButton.disabled = sending || selecting;
            if (formatButton.dataset.type!==sendType) {
                const label = ElainaComposer.labels[sendType];
                formatButton.dataset.type=sendType;
                formatButton.setAttribute('aria-label',`选择消息类型，当前为${label}`);
                input.dataset.placeholder=direct ? '' : sendType==='media' ? '本地附件配文（可选）' : '卡片内容（可选）';
            }
            const value = editor.value;
            input.toggleAttribute('data-empty',!value);
            sendButton.disabled = sending || selecting || !ready || (direct && !value.trim());
            sendButton.textContent = sending ? '发送中' : direct ? '发送' : sendType==='media' ? '选择' : '编辑';
        }
        updateInput();
        function insertDraft(value,replace) {
            if (!directInput()) sendType='markdown';
            toolsPanel('');
            mentions?.close();
            editor.insert(value,true,replace);
            if (replace) Elaina.showKeyboard();
        }
        function toolsPanel(value) {
            panelDrag = null;
            panel = panel === value ? '' : value;
            extra.hidden = !panel;
            for (const button of root.querySelectorAll('.ec-tools [data-act=faces],.ec-tools [data-act=emoji]')) {
                button.setAttribute('aria-pressed', String(button.dataset.act === panel));
            }
            if (!panel) return;
            input.blur();
            extra.className = 'ec-extra' + (panel === 'faces' ? ' ec-faces' : '');
            extra.innerHTML = (panel === 'faces' ? faces : emoji).map(c => `<button data-act="insert">${esc(c)}</button>`).join('');
        }
        function syncOutgoing(attempt=0) {
            clearTimeout(syncTimer);
            if (!alive() || !outbox.some(m=>m.delivery==='已发送')) return;
            load();
            const delays = [300,700,1400,2400];
            if (attempt<delays.length) syncTimer=setTimeout(()=>syncOutgoing(attempt+1),delays[attempt]);
        }
        async function send(attachment,special) {
            if (!alive() || !ready || sending) return;
            mentions?.close();
            const draft = editor.value;
            const content = special?.content ?? draft.trim();
            if (!content && !attachment) return;
            const payload = {...target, content, msg_id:replyId, msg_type:sendType,...special};
            const reference = quote;
            if (reference?.reference_id) payload.message_reference_id = reference.reference_id;
            else if (reference?.message_id) payload.quote_message_id = reference.message_id;
            if (attachment) {
                payload.file_token = attachment.token;
                payload.media_file_type = attachment.type;
                payload.msg_type = 'media';
            }
            sending = true;
            const media = payload.msg_type==='media' && ['','图片','视频','语音','文件'][payload.media_file_type];
            const preview = attachment?.type===1 ? attachment.preview : '';
            const plain = content.replace(/\r\n?/g,'\n');
            const tag = {ark:`[ARK:${payload.ark_template_id}] `,card:`[卡片:${payload.card_type}] `,markdown:'[Markdown] '}[payload.msg_type] || '';
            const local = {id:'local-'+(++localId),is_self:true,delivery:'发送中',plain,media,preview,
                recording:media==='语音' ? attachment?.token : '',
                voiceUrl:media==='语音' && !attachment ? content : '',
                videoToken:media==='视频' ? attachment?.token : '',
                videoUrl:media==='视频' && !attachment ? content : '',
                sendType:payload.msg_type,
                content:media && !attachment ? '['+media+']' : plain+(media && !preview ? (plain?'\n':'')+'['+media+']' : ''),
                display:tag+Array.from(plain).slice(0,200).join(''),
                reference:reference && {id:reference.reference_id || reference.message_id,author:reference.nickname,text:reference.content},
                timestamp:new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,19).replace('T',' ')};
            if (payload.msg_type==='ark' || payload.msg_type==='card') local.content=tag+plain;
            // A failed attempt restores the draft. Dismiss its temporary error
            // bubble on the next submission so it can't trail a later reply.
            const failed = outbox.findIndex(m=>m.delivery==='发送失败');
            if (failed>=0) outbox.splice(failed,1);
            outbox.push(local);
            const clearDraft = !special || draft.trim()===content ||
                (special.msg_type===sendType && !directInput() && (!media || !!attachment));
            if (clearDraft) editor.value = '';
            if (reference) setQuote(null);
            toolsPanel('');
            updateInput();
            loadLabel();
            redraw();
            bottom();
            try {
                const result = await api('/api/message/send',payload);
                if (!alive()) return;
                local.delivery = '已发送';
                local.message_id = result?.message_id || '';
                if (outbox.includes(local)) redraw();
                syncOutgoing();
                return true;
            } catch (err) {
                if (!alive() || !outbox.includes(local)) return;
                local.delivery = '发送失败';
                if (reference && !quote && (!editor.value || editor.value===draft)) setQuote(reference);
                if (!editor.value && clearDraft) editor.value = draft;
                redraw();
                toast(err.message || '发送失败，请稍后重试');
            } finally {
                sending = false;
                if (alive()) updateInput();
            }
        }
        async function pick(kind) {
            if (sending || selecting) return;
            if (!ready) return toast('请先加载聊天记录');
            selecting = true;
            try {
                const file = await App.pickMedia(kind);
                if (!file || !alive()) return;
                const type = mediaType(kind,file);
                const caption = editor.value.trim();
                const name = ['','图片','视频','语音','文件'][type];
                const confirm = sheet('发送' + name,
                    `<p>接收方　${esc(title)}</p><p>${esc(file.name || name)}</p>${caption ? `<p>附言　${esc(caption)}</p>` : ''}
                    <button class="ec-primary">确认发送</button>`);
                confirm.querySelector('.ec-primary').onclick = () => {
                    App.back();
                    send({token:file.token, type, preview:file.preview});
                };
            } catch (err) {
                if (alive()) toast(err.message || '选择附件失败');
            } finally {
                selecting = false;
            }
        }

        async function voiceRaw(button) {
            // Resolve against the current row in case history just replaced the local bubble.
            const m=entries.get(button.closest('[data-message]')?.dataset.message)?.message;
            if (!m || m.recalled) return '';
            if (m.raw_message) return m.raw_message;
            if (!m.raw_available || !m.id || !m.date) return '';
            return (await api('/api/message/history',{...target,date:m.date,raw_id:m.id})).raw_message;
        }
        async function saveGroupFile(button,file) {
            if (button.hasAttribute('aria-busy')) return;
            button.disabled=true;
            button.setAttribute('aria-busy','true');
            try {
                const saved=await App.saveGroupFile(file);
                if (saved && alive()) toast('已保存 '+file.filename);
            } catch (e) {
                if (alive()) toast(e.message || '保存失败，请重试');
            } finally {
                button.disabled=false;
                button.removeAttribute('aria-busy');
            }
        }
        function openGroupFile(button) {
            const message=entries.get(button.closest('[data-message]')?.dataset.message)?.message;
            const index=button.closest('.ec-group-file')?.dataset.fileIndex;
            const file=attachments.get(message)?.files[index];
            if (!file || message.recalled) return;
            if (!file.url) return toast('群文件链接不可用');
            if (button.dataset.act==='save-group-file') return saveGroupFile(button,file);
            if (file.kind==='audio') {
                ElainaGroupFiles.toggleAudio(button,file);
            } else if (file.kind==='video') {
                button.dataset.video=file.url;
                playVideo(button);
            } else if (file.kind==='photo') {
                modal++;
                previewPhoto(file.url,()=>{ modal--; });
            } else {
                const page=sheet('群文件',meta([['文件名',file.filename],['大小',ElainaGroupFiles.sizeLabel(file.size)]])+
                    '<button class="ec-primary" data-save>保存文件</button>');
                bind(page,'[data-save]',save=>saveGroupFile(save,file));
            }
        }
        async function playVideo(button) {
            if (!button.dataset.video) {
                // Older stations can retain the URL only in the original QQ event.
                const message=entries.get(button.closest('[data-message]')?.dataset.message)?.message;
                if (!message || button.disabled) return;
                button.disabled=true;
                try {
                    const data=await api('/api/message/history',{...target,date:message.date,raw_id:message.id});
                    if (!alive() || !button.isConnected || message.recalled) return;
                    const replacement=create(ElainaVideo.render('',{raw_message:data.raw_message}));
                    button.replaceWith(replacement);
                    if (!replacement.dataset.video || document.hidden || root.hasAttribute('aria-hidden')) return;
                    button=replacement;
                } catch (_) {
                    button.disabled=false;
                    if (alive()) toast('视频地址读取失败，请重试');
                    return;
                }
            }
            modal++;
            ElainaVideo.open(button,()=>{ modal--; });
        }
        input.addEventListener('focus', () => toolsPanel(''));
        function chatClick(e) {
            if (!alive() || e.currentTarget.hasAttribute('aria-hidden')) return;
            if (e.target.closest('audio')) return;
            cancelLookup();
            // A voice-only bubble has a single control. Include its padding in the tap area.
            let button = e.target.closest('[data-act]');
            if (!button && e.target.matches('.ec-bubble') && e.target.childNodes.length===1)
                button=e.target.querySelector(':scope > .ec-voice');
            if (!button) {
                const key = e.target.closest('[data-message]')?.dataset.message;
                if (!key || !e.target.closest('.face,.ec-bubble,.ec-name')) return;
                const message = entries.get(key)?.message;
                if (!message || message.delivery) return;
                if (group && e.target.closest('.face,.ec-name') && !message.is_self && message.user_id)
                    profile(message.user_id,message.nickname);
                else messageMenu(message);
                return;
            }
            const action = button.dataset.act;
            switch (action) {
                case 'play-voice': ElainaVoice.toggle(button,voiceRaw); break;
                case 'play-video': playVideo(button); break;
                case 'group-file': case 'save-group-file': openGroupFile(button); break;
                case 'back': App.back(); break;
                case 'record': showRecord(entries.get(button.closest('[data-message]').dataset.message)?.message); break;
                case 'locate': {
                    const item = entries.get(button.closest('[data-message]').dataset.message);
                    if (!item?.reference) return;
                    clearTimeout(highlightTimer);
                    log.querySelector('.ec-located')?.classList.remove('ec-located');
                    locating = {key:item.key,block:button,cursors:new Set()};
                    locateOriginal();
                    break;
                }
                case 'older': load(error ? retryOlder : !!next); break;
                case 'latest': bottom(); if (gap) load(); break;
                case 'command': {
                    if (sending) break;
                    const value = button.dataset.value;
                    if (!value) break;
                    if (button.closest('.ec-record-page')) App.back();
                    insertDraft(value);
                    break;
                }
                case 'link': App.openLink(button.dataset.value).catch(e=>toast(e.message)); break;
                case 'mention': {
                    const id = button.dataset.value;
                    if (group) profile(id,names.get(id));
                    else sheet(names.get(id) || '提及的用户',meta([['用户 ID',id]]));
                    break;
                }
                case 'label': {
                    const board = button.closest('.ec-keyboard');
                    if (board?.matches('[data-pending],[aria-busy]')) {
                        queueRaw(board);
                        toast('正在读取按钮');
                    } else if (board?.hasAttribute('data-retry')) {
                        board.removeAttribute('data-retry');
                        board.setAttribute('data-pending','');
                        queueRaw(board);
                        toast('正在重新读取按钮');
                    } else toast('该消息只记录了按钮名称');
                    break;
                }
                case 'qq-only': toast(`请在 QQ 中使用${button.dataset.value}按钮`); break;
                case 'format': chooseFormat(); break;
                case 'send': submit(); break;
                case 'unquote': setQuote(null); break;
                case 'menu': case 'details': details(); break;
                case 'close': banner.hidden = true; reflow(); break;
                case 'notice':
                    if (announcement) sheet(announcement.name, `<p>${esc(announcement.text)}</p>`);
                    break;
                case 'load-photo': loadPhoto(button); break;
                case 'photo': {
                    modal++;
                    previewPhoto(button.querySelector('img').src,()=>{ modal--; });
                    break;
                }
                case 'faces': case 'emoji': toolsPanel(action); break;
                case 'audio': {
                    if (!ready || sending || selecting) return;
                    const picker = sheet('语音','<button data-source="record">录制语音</button><button data-source="audio">选择音频文件</button>');
                    for (const option of picker.querySelectorAll('[data-source]')) {
                        option.onclick = () => { App.back(); pick(option.dataset.source); };
                    }
                    break;
                }
                case 'image': pick('gallery'); break;
                case 'camera': pick(action); break;
                case 'insert':
                    editor.insert(button.textContent,false);
                    break;
            }
        }
        root.addEventListener('click',chatClick);
        releaseHold=ElainaActions.listen(log,messageActions,()=>{
            // WebView can blur the draft for a native context menu after the
            // long-press timer fires. Restore the caret when the finger lifts.
            if (!alive() || modal || root.hasAttribute('aria-hidden')) return;
            editor.focus();
            Elaina.showKeyboard();
        });
        scroller.addEventListener('click', () => { if (panel) toolsPanel(''); });
        document.addEventListener('visibilitychange', refresh);
        unwatch = App.watchMessages(chat,receiveLive);
        load();
        if (group) getAnnouncement();
        // Keep the normal history reconciliation cadence while SSE is healthy.
        let tick=0;
        timer = setInterval(()=>{ if (++tick%4===0 || !ElainaLive.connected) refresh(); },1250);
    };
})();
