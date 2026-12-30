'use strict';

window.ElainaActions = (() => {
    const labels = {copy:'复制',quote:'引用',recall:'撤回',manage:'管理',more:'更多'};
    const art = {
        copy:'<rect x="3" y="6" width="15" height="15" rx="3.5"/><path d="M7 4A4 4 0 0 1 10 2h8a4 4 0 0 1 4 4v8a4 4 0 0 1-2 3.5V9a5 5 0 0 0-5-5Z"/>',
        quote:'<path fill-rule="evenodd" d="M12 2a10 9 0 0 1 3 17.6L17 23C10 21 2 19 2 11A10 9 0 0 1 12 2ZM10 7Q6 8 6 12a2.3 2.3 0 1 0 2-2q.2-1 2-1.8ZM16 7q-4 1-4 5a2.3 2.3 0 1 0 2-2q.2-1 2-1.8Z"/>',
        recall:'<path d="M10 3 1 11l9 8v-5c6.5 0 9.6 1.6 13 6C22 10 17.5 8 10 8Z"/>',
        manage:'<path fill-rule="evenodd" d="M12 1 3 4.5V11c0 5.6 4.5 9.9 9 12 4.5-2.1 9-6.4 9-12V4.5ZM6.5 11.5 11 16l7-7-1.6-1.6L11 12.8l-2.9-2.9Z"/>',
        more:'<circle cx="4" cy="12" r="2.3"/><circle cx="12" cy="12" r="2.3"/><circle cx="20" cy="12" r="2.3"/>'
    };
    const selector='.ec-bubble,.ec-record-card,.ec-row:not(.ec-mine) > .face';
    function listen(log,open,onMentionEnd) {
        let hold, consumed=false, mentionPointer;
        const cancel=()=>{ clearTimeout(hold?.timer); hold=null; };
        const start=e=>{
            cancel();
            mentionPointer=null;
            if (!e.isPrimary || e.button!==0 || e.target.closest('audio')) return;
            consumed=false;
            const target=e.target.closest(selector);
            if (!target || !log.contains(target)) return;
            const scroll=log.parentElement, top=scroll.scrollTop;
            hold={x:e.clientX,y:e.clientY,timer:setTimeout(()=>{
                hold=null;
                if (document.hidden || !target.isConnected || Math.abs(scroll.scrollTop-top)>5) return;
                consumed=open(target,e.clientY);
                if (consumed && target.matches('.face')) mentionPointer=e.pointerId;
            },460)};
        };
        const move=e=>{
            if (hold && Math.hypot(e.clientX-hold.x,e.clientY-hold.y)>10) cancel();
        };
        // A drag, second finger, system interruption or release cancels the hold.
        const finish=e=>{
            cancel();
            if (e.type==='pointerup' && e.pointerId===mentionPointer) onMentionEnd();
            mentionPointer=null;
        };
        document.addEventListener('pointerdown',start,true);
        document.addEventListener('pointermove',move,{capture:true,passive:true});
        const ends=['pointerup','pointercancel','visibilitychange'];
        ends.forEach(type=>document.addEventListener(type,finish,true));
        window.addEventListener('blur',finish);
        for (const type of ['contextmenu','dragstart']) log.addEventListener(type,e=>{
            if (e.target.closest(selector)) e.preventDefault();
        });
        log.addEventListener('touchend',e=>{
            if (consumed && e.cancelable) e.preventDefault();
        },{passive:false});
        log.addEventListener('click',e=>{
            if (consumed && e.detail) { e.preventDefault(); e.stopPropagation(); }
        },true);
        return ()=>{
            cancel();
            document.removeEventListener('pointerdown',start,true);
            document.removeEventListener('pointermove',move,true);
            ends.forEach(type=>document.removeEventListener(type,finish,true));
            window.removeEventListener('blur',finish);
        };
    }
    function show(bubble,touchY,actions,onClose) {
        let observer;
        const scroller=bubble.closest('.ec-scroll');
        const chat=scroller.closest('.ec-chat');
        const page=App.pushPage('<div class="ec-action-menu" role="group" aria-label="消息操作"></div>',()=>{
            observer?.disconnect();
            scroller.removeEventListener('scroll',place);
            bubble.classList.remove('ec-selected');
            chat.classList.remove('ec-holding');
            onClose();
        });
        page.classList.add('ec-action-layer');
        chat.classList.add('ec-holding');
        bubble.classList.add('ec-selected');
        const menu=page.firstElementChild;
        function place() {
            if (!page.isConnected) return;
            const base=page.getBoundingClientRect(), rect=bubble.getBoundingClientRect();
            const w=menu.offsetWidth, h=menu.offsetHeight, edge=10, gap=13;
            const clamp=(x,low,high)=>Math.max(low,Math.min(high,x));
            const incoming=!bubble.closest('.ec-mine');
            const x=clamp((incoming?rect.left:rect.right-w)-base.left,edge,base.width-w-edge);
            const viewport=scroller.getBoundingClientRect();
            const banner=scroller.parentElement.querySelector('.ec-todo:not([hidden])');
            const top=Math.max(viewport.top,banner?.getBoundingClientRect().bottom || 0);
            const above=rect.top-top, below=viewport.bottom-rect.bottom;
            const space=h+2*edge+gap;
            const up=below<space && (above>=space || touchY>base.top+base.height/2);
            const oversized=Math.max(rect.top-base.top,base.bottom-rect.bottom)<space;
            const anchor=oversized?touchY:up?rect.top:rect.bottom;
            const y=clamp(anchor-base.top+(up?-gap-h:gap),edge,base.height-h-edge);
            menu.classList.toggle('ec-above',up);
            menu.style.transform=`translate3d(${x}px,${y}px,0)`;
            menu.style.setProperty('--tip',clamp((rect.left+rect.right)/2-base.left-x,20,w-20)+'px');
        }
        function update(next) {
            if (!page.isConnected) return;
            actions=next;
            const keys=Object.keys(actions);
            if (menu.dataset.keys===keys.join()) return place();
            menu.dataset.keys=keys.join();
            menu.innerHTML=keys.map(key=>`<button data-action="${key}"><svg viewBox="0 0 24 24" aria-hidden="true">${art[key]}</svg>${labels[key]}</button>`).join('');
            place();
        }
        page.onclick=e=>{
            const button=e.target.closest('[data-action]');
            if (!button && e.target!==page) return;
            App.back();
            if (button) actions[button.dataset.action]();
        };
        update(actions);
        observer=new ResizeObserver(place);
        observer.observe(page);
        observer.observe(bubble);
        observer.observe(scroller);
        observer.observe(scroller.querySelector('.ec-log'));
        scroller.addEventListener('scroll',place,{passive:true});
        return update;
    }
    return {listen,show};
})();
