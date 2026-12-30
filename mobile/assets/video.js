'use strict';

window.ElainaVideo = (() => {
    // The station and the picker use private paths. Never resolve a message's
    // arbitrary relative URL against the WebView that owns the app bridge.
    function source(value) {
        if (typeof value!=='string' || !value || value.length>8192) return null;
        if (/^\/api\/media\/[a-f0-9]{32}\.mp4$/i.test(value)) return {src:App.mediaUrl(value)};
        if (!/^https?:\/\/[^\s<>\\]+$/i.test(value)) return null;
        try {
            const url=new URL(value.replace(/&amp;/gi,'&'));
            if (url.username || url.password || url.hostname===location.hostname) return null;
            if (!url.port && window.ElainaRich?.mediaHost(url.hostname)) {
                url.protocol='https:';
                return {src:url.href};
            }
            // Other websites keep the isolated link viewer and its visible domain.
            return {link:url.href,host:url.host};
        } catch (_) { return null; }
    }
    function fromRaw(raw) {
        let event;
        try { event=typeof raw==='string' ? JSON.parse(raw) : raw; } catch (_) { return ''; }
        const data=event?.d || event;
        const files=Array.isArray(data?.attachments) ? data.attachments : [];
        const video=files.find(a=>/^video\//i.test(a?.content_type) && a.url);
        return video?.url || data?.media?.raw_url || data?.media?.url || '';
    }
    function render(value, message={}) {
        const {esc}=App;
        const url=value || message.videoUrl || fromRaw(message.raw_message);
        const media=source(url);
        const local=!url && message.videoToken && /^[a-f0-9-]{36}$/.test(message.videoToken);
        const src=local ? App.mediaUrl('/video/'+message.videoToken) : media?.src;
        const lookup=!url && message.raw_available && message.date && message.id;
        if (!src && !media?.link && !lookup) return '<span class="ec-video-missing">视频地址不可用</span>';
        const action=media?.link ? 'data-act="link" data-value="'+esc(media.link)+'"' :
            'data-act="play-video" data-video="'+esc(src || '')+'"';
        return '<button type="button" class="ec-video" '+action+' aria-label="'+(media?.link?'打开视频链接':'播放视频')+'">'+
            '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#10152755" stroke="white" stroke-width="1.7"/>'+
            '<path fill="white" d="M19 15q0-2 2-1l14 9q1.6 1 0 2l-14 9q-2 1-2-1Z"/></svg>'+
            '<span class="cut">'+(media?.link?'打开视频 · '+esc(media.host):'视频')+'</span></button>';
    }

    // Keep one small frame in the bubble after the first play. Scrolling a
    // conversation never starts a download or creates a player per message.
    function poster(button,video) {
        if (!button.isConnected || !button.matches('.ec-video') || button.querySelector('canvas') || !video.videoWidth || !video.videoHeight) return;
        const frame=document.createElement('canvas');
        frame.width=320;
        frame.height=180;
        const scale=Math.max(frame.width/video.videoWidth,frame.height/video.videoHeight);
        const w=video.videoWidth*scale, h=video.videoHeight*scale;
        frame.getContext('2d')?.drawImage(video,(frame.width-w)/2,(frame.height-h)/2,w,h);
        button.prepend(frame);
        const time=Math.round(video.duration);
        if (time>0 && Number.isFinite(time))
            button.querySelector('span').textContent=Math.floor(time/60)+':'+String(time%60).padStart(2,'0');
    }

    function open(button,closed) {
        ElainaVoice.stop();
        const page=App.pushPage('<div class="ec-player">'+
            '<video controls playsinline controlslist="nodownload nofullscreen" disablepictureinpicture aria-label="视频"></video>'+
            '<button class="ec-video-close" aria-label="关闭视频">'+window.icon('close',50)+'</button>'+
            '<div role="status"><span></span><button hidden>重新播放</button></div></div>',()=>{
            clearTimeout(timer);
            video.onplaying=video.onerror=video.onwaiting=video.onpause=null;
            video.pause();
            video.removeAttribute('src');
            video.load();
            closed();
        });
        const video=page.querySelector('video'), status=page.querySelector('[role=status]');
        const retry=status.querySelector('button'), label=status.querySelector('span');
        let timer;
        function fail() {
            clearTimeout(timer);
            video.pause();
            status.hidden=retry.hidden=false;
            label.textContent='视频无法播放，链接可能已过期或格式不支持';
        }
        function loading() {
            clearTimeout(timer);
            status.hidden=false;
            retry.hidden=true;
            label.textContent='正在加载视频…';
            timer=setTimeout(fail,25000);
        }
        function play() {
            loading();
            video.src=button.dataset.video;
            video.play().catch(error=>{
                if (page.isConnected && error.name!=='AbortError') fail();
            });
        }
        video.onwaiting=()=>{if (!video.paused) loading();};
        video.onpause=()=>{
            clearTimeout(timer);
            if (retry.hidden) status.hidden=true;
        };
        video.onplaying=()=>{
            clearTimeout(timer);
            status.hidden=true;
            poster(button,video);
        };
        video.onerror=fail;
        page.querySelector('.ec-video-close').onclick=App.back;
        retry.onclick=play;
        play();
    }
    function pause() {
        document.querySelector('.ec-player video')?.pause();
    }
    document.addEventListener('visibilitychange',()=>{if (document.hidden) pause();});
    return {render,open,pause};
})();
