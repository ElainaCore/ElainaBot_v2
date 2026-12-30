'use strict';
// Only one chat voice owns the native player or the SILK decoder at a time.
window.ElainaVoice = (() => {
    let serial = 0, current;
    // Only keep a handle to the native, size-limited preview. Scope it to the
    // confirmed log row so identical captions in other conversations cannot match.
    const recordings = new Map();
    function recording(target,message,token) {
        if ((!recordings.size && !token) || !message.is_self || !message.date || !message.id) return '';
        const key = JSON.stringify([App.mediaUrl(''),target.appid,target.chat_type,target.chat_id,
            message.date,message.id,message.message_id,message.timestamp]);
        if (message.recalled) recordings.delete(key);
        else if (token) {
            recordings.set(key,token);
            if (recordings.size>200) recordings.delete(recordings.keys().next().value);
        }
        return recordings.get(key) || '';
    }
    function sourcePath(source) {
        const src = String(source || '').replace(/&amp;/gi,'&');
        const valid = /^(?:\/api\/media\/[a-f0-9]{32}\.(?:silk|slk|wav|amr|m4a|aac|3gp|mp3|opus|ogg|flac)|https?:\/\/[^\s<>]+)$/i.test(src);
        return valid && src.length<=8192 ? src.replace(/^http:\/\//i,'https://') : '';
    }
    function fromRaw(raw) {
        let event;
        try { event=typeof raw==='string' ? JSON.parse(raw) : raw; } catch (_) { return []; }
        const body=event?.d || event;
        // Only inspect this message's own media, never quoted attachments or file_info.
        const files=Array.isArray(body?.attachments) ? body.attachments : [];
        const media=files.find(f=>f?.voice_wav_url || /^(voice$|audio\/)/i.test(f?.content_type)) || body?.media;
        return [media?.voice_wav_url,media?.raw_url,media?.url].map(sourcePath).filter(Boolean);
    }
    function render(source, local='', message={}) {
        const path = sourcePath(source) || fromRaw(message.raw_message)[0] || '';
        const lookup=message.raw_available && message.date && message.id;
        if (!path && !local && !lookup) return '<span class="ec-voice-missing">语音暂无可用音频</span>';
        return `<button type="button" class="ec-voice" data-act="play-voice" aria-label="播放语音" aria-pressed="false"
            data-voice="${App.esc(path)}" data-recording="${App.esc(local)}">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path class="ec-voice-play" d="M6 4Q6 2 8 3L21 11Q22 12 21 13L8 21Q6 22 6 20Z"/>
            <rect class="ec-voice-stop" x="4" y="4" width="16" height="16" rx="3"/></svg>
            <i aria-hidden="true">${[9,15,23,13,20,27,18,11,19,13,7].map(n=>`<b style="height:${n/100}rem"></b>`).join('')}</i>
            <span>语音</span></button>`;
    }
    function state(button, mode, text) {
        const active = mode==='loading' || mode==='playing';
        button.dataset.state=mode;
        button.setAttribute('aria-pressed',String(active));
        button.setAttribute('aria-label',active ? '停止播放' : mode==='error' ? '重试播放语音' : '播放语音');
        button.querySelector('span').textContent=text;
    }
    function stop(except) {
        // Group file audio streams in the WebView and shares playback with voice messages.
        for (const audio of document.querySelectorAll('.ec-group-file audio')) {
            if (audio!==except && !audio.paused) audio.pause();
        }
        const job=current;
        if (!job) return;
        current=null;
        clearTimeout(job.timer);
        job.worker?.terminate();
        if (job.audio) {
            job.audio.pause();
            URL.revokeObjectURL(job.audio.src);
        }
        state(job.button,'idle',job.button.dataset.duration || '语音');
        App.playVoice(0,'');
    }
    function fail(job,reason) {
        if (current!==job) return;
        stop();
        state(job.button,'error','重试');
        App.toast(reason || '语音解码失败，文件可能不完整或格式不支持');
    }
    function playing(job,ms) {
        clearTimeout(job.timer);
        if (job.extra.includes(job.path)) job.button.dataset.voice=job.path;
        if (ms>0 && Number.isFinite(ms)) job.button.dataset.duration=Math.ceil(ms/1000)+'″';
        state(job.button,'playing',job.button.dataset.duration || '播放中');
    }
    function decode(job,path) {
        const worker=job.worker=new Worker('/voice-worker.js');
        worker.onerror=()=>fail(job);
        worker.onmessage=({data})=>{
            if (job!==current) return;
            worker.terminate();
            if (!data || data.type!=='audio/wav' || data.size<=44) return fail(job);
            const player=job.audio=new Audio(URL.createObjectURL(data));
            player.onplaying=()=>{if (job===current) playing(job,player.duration*1000);};
            player.onended=()=>{if (job===current) stop();};
            player.onerror=()=>fail(job);
            player.play().catch(()=>fail(job));
        };
        worker.postMessage(location.origin+path);
    }
    function event(ticket,mode,value) {
        const job=current;
        if (!job || ticket!==job.ticket) return;
        if (mode==='playing') playing(job,Number(value));
        else if (mode==='ended') stop();
        else if (mode==='silk') {
            try { decode(job,value); } catch (_) { fail(job); }
        } else nextSource(job,mode);
    }
    async function nextSource(job,mode) {
        const {button,tried}=job;
        // The station URL can arrive during local playback as history replaces the outbox.
        const {voice,recording}=button.dataset;
        let path=[recording && '/recorded/'+recording,voice,...job.extra].find(p=>p && !tried.has(p));
        if (!path && job.lookup) {
            const lookup=job.lookup;
            job.lookup=null;
            try { job.extra=fromRaw(await lookup(button)); }
            catch (_) { return fail(job,'语音地址读取失败，请重试'); }
            if (job!==current) return;
            if (!button.isConnected || button.closest('[aria-hidden=true]')) return stop();
            path=job.extra.find(p=>!tried.has(p));
        }
        if (!path) return fail(job,mode==='error'?'':'语音无法读取，请检查网络或确认文件是否已过期');
        tried.add(path);
        job.path=path;
        job.ticket=++serial;
        App.playVoice(job.ticket,path);
    }
    function toggle(button,lookup) {
        const same=current?.button===button;
        stop();
        if (same) return;
        const job=current={button,lookup,tried:new Set(),extra:[]};
        state(button,'loading','加载中');
        job.timer=setTimeout(()=>fail(job,'语音加载超时，请重试'),25000);
        nextSource(job);
    }
    function sync(root) {
        const old=current?.button;
        if (!old || old.isConnected) return;
        const replacement=[...root.querySelectorAll('.ec-voice')].find(el=>
            old.dataset.recording && el.dataset.recording===old.dataset.recording);
        if (!replacement) return stop();
        old.dataset.voice=replacement.dataset.voice;
        replacement.replaceWith(old);
    }
    document.addEventListener('visibilitychange',()=>{if (document.hidden) stop();});
    return {render,recording,toggle,event,stop,sync};
})();
