'use strict';
// Only one chat voice owns the native player or the SILK decoder at a time.
window.ElainaVoice = (() => {
    let serial = 0, current;
    function render(source, local='') {
        const src = String(source || '').replace(/&amp;/gi,'&');
        const valid = /^(?:\/api\/media\/[a-f0-9]{32}\.(?:silk|slk|wav|amr|m4a|aac|3gp|mp3|opus|ogg|flac)|https?:\/\/[^\s<>]+)$/i.test(src);
        const path = valid && src.length<=8192 ? src.replace(/^http:\/\//i,'https://') : '';
        if (!path && !local) return '<span class="ec-voice-missing">语音暂无可用音频</span>';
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
    function stop() {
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
        } else if (mode==='missing' && job.fallback) {
            App.playVoice(ticket,job.fallback);
            job.fallback='';
        } else fail(job,mode==='missing'?'语音无法读取，请检查网络或确认文件是否已过期':'');
    }
    function toggle(button) {
        const same=current?.button===button;
        stop();
        if (same) return;
        const {voice,recording}=button.dataset;
        const job=current={button,ticket:++serial,fallback:recording ? voice : ''};
        state(button,'loading','加载中');
        job.timer=setTimeout(()=>fail(job,'语音加载超时，请重试'),25000);
        App.playVoice(job.ticket,recording ? '/recorded/'+recording : voice);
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
    return {render,toggle,event,stop,sync};
})();
