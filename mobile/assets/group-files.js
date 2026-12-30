'use strict';

window.ElainaGroupFiles = (() => {
    // The QQ file endpoint has an opaque path. Only the filename describes the file.
    function fileUrl(value) {
        if (typeof value!=='string' || value.length>8192 || !/^https?:\/\/[^\s<>\\]+$/i.test(value)) return null;
        try {
            const url=new URL(value.replace(/&amp;/gi,'&'));
            if (url.username || url.password || url.port || !window.ElainaRich?.mediaHost(url.hostname)) return null;
            url.protocol='https:';
            return url;
        } catch (_) { return null; }
    }
    function read(files) {
        if (!Array.isArray(files)) return [];
        return files.flatMap(file=>{
            if (!/^file$/i.test(file?.content_type)) return [];
            const url=fileUrl(file.url);
            const name=(typeof file.filename==='string' && file.filename.trim()) || url?.searchParams.get('fname') || '未命名文件';
            const filename=name.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g,'_');
            const kind=/\.(?:mp4|m4v|mov|webm|3gp|mkv|avi)$/i.test(filename) ? 'video' :
                /\.(?:mp3|wav|wave|m4a|aac|flac|ogg|oga|opus|weba|amr|wma|aiff?)$/i.test(filename) ? 'audio' :
                /\.(?:png|jpe?g|gif|webp|bmp|avif|heic|heif)$/i.test(filename) ? 'photo' : 'file';
            const size=/^\d+$/.test(file.size) && Number.isSafeInteger(+file.size) ? +file.size : null;
            return [{filename,kind,size,url:url?.href || ''}];
        });
    }
    function sizeLabel(size) {
        if (size==null) return '大小未知';
        if (size<1024) return size+' B';
        let unit=0;
        while (size>=1024 && unit<4) { size/=1024; unit++; }
        return size.toFixed(2)+' '+['B','KB','MB','GB','TB'][unit];
    }
    const signs={
        video:'<path d="M15 19v13l10-6.5Z" fill="currentColor" stroke="none"/>',
        audio:'<path d="M15 31V20l11-3v11M15 23l11-3"/><g fill="currentColor" stroke="none"><ellipse cx="12" cy="31" rx="4" ry="3"/><ellipse cx="23" cy="28" rx="4" ry="3"/></g>',
        photo:'<circle cx="14" cy="21" r="2"/><path d="M9 31l6-5 4 3 5-7 5 9"/>',
        file:'<path d="M10 19h17M10 25h11M10 31h7"/>'
    };
    function card(file,index) {
        const {esc}=App;
        const {filename,kind,size,url}=file;
        const action={video:'播放视频',audio:'播放音频',photo:'预览图片',file:'查看文件'}[kind];
        const suffix=filename.match(/\.[a-z0-9]{1,10}$/i)?.[0] || '';
        const title=esc(filename.slice(0,filename.length-suffix.length));
        return '<div class="ec-group-file" data-file-index="'+index+'">'+
            '<button class="ec-file-card" data-act="group-file" aria-label="'+action+' '+esc(filename)+'"'+
            (kind==='audio'?' aria-pressed="false"':'')+'>'+
            '<span class="grow"><span class="ec-file-title"><bdi class="cut">'+title+'</bdi>'+esc(suffix)+'</span>'+
            '<span class="ec-file-size">'+sizeLabel(size)+(url?'':' / 链接不可用')+'</span></span>'+
            '<svg viewBox="0 0 38 44" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+
            '<path d="M5 1h20l11 11v27q0 4-4 4H5q-4 0-4-4V5q0-4 4-4Z" fill="#fafbfc" stroke="#e5e7ea" stroke-width="1.3"/>'+
            '<path d="M25 2v7q0 3 3 3h7" stroke="#dfe2e6" stroke-width="1.3"/>'+signs[kind]+'</svg></button>'+
            '<button class="ec-file-save" data-act="save-group-file" aria-label="下载 '+esc(filename)+'"'+(url?'':' disabled')+'>'+
            '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 4h4v9h5l-7 7-7-7h5Z" fill="currentColor"/></svg></button>'+
            '<span class="ec-file-tag">群文件</span></div>';
    }
    function append(node,files) {
        const bubble=node.querySelector('.ec-bubble');
        if (!bubble || !files.length) return;
        // Keep quoted messages and captions separate from the file controls.
        const body=[...bubble.childNodes].filter(n=>n.nodeName!=='BLOCKQUOTE');
        if (body.every(n=>n.nodeType===3 && /^\s*(?:\[(?:群文件|文件|消息|媒体)\]\s*)*$/.test(n.textContent)))
            body.forEach(n=>n.remove());
        if (!bubble.classList.contains('ec-body-image')) {
            if (bubble.hasChildNodes()) {
                const caption=document.createElement('div');
                caption.className='ec-file-caption';
                caption.append(...bubble.childNodes);
                bubble.append(caption);
            }
            bubble.classList.add('ec-body-image');
        }
        bubble.insertAdjacentHTML('beforeend',files.map(card).join(''));
    }
    function toggleAudio(button,file) {
        const card=button.closest('.ec-group-file');
        let player=card.querySelector('audio');
        if (player && !player.paused) return player.pause();
        if (!player) {
            player=document.createElement('audio');
            player.controls=true;
            player.setAttribute('controlslist','nodownload');
            player.setAttribute('aria-label',file.filename);
            player.preload='none';
            const state=playing=>{
                button.setAttribute('aria-pressed',String(playing));
                button.setAttribute('aria-label',(playing?'暂停音频 ':'播放音频 ')+file.filename);
            };
            player.onplay=()=>{
                if (player.paused || !player.isConnected) return;
                ElainaVoice.stop(player);
                state(true);
            };
            player.onpause=player.onended=()=>state(false);
            player.onerror=()=>{
                if (!player.isConnected) return;
                state(false);
                player.remove();
                App.toast('音频无法播放，链接可能已过期或格式不支持，可尝试下载');
            };
            card.querySelector('.ec-file-tag').before(player);
            player.src=file.url;
        }
        player.play().catch(error=>{
            if (error.name!=='AbortError' && error.name!=='NotAllowedError') player.onerror();
        });
    }
    return {read,append,sizeLabel,toggleAudio};
})();
