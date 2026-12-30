'use strict';

window.previewPhoto = (source,closed) => {
    const page = App.pushPage('<div class="ec-preview"><img draggable="false" referrerpolicy="no-referrer" alt="查看图片"><output hidden></output></div>',()=>{
        window.removeEventListener('resize',fit);
        closed();
    });
    const area = page.firstElementChild, img = area.querySelector('img'), label = area.querySelector('output');
    const points = new Map();
    let scale=1, x=0, y=0, start, moved=false;
    function draw() {
        // Translation is in viewport pixels, independent of the image scale.
        const limit=(value,span)=>Math.sign(value)*Math.min(Math.abs(value),Math.max(0,span/2));
        x=limit(x,img.offsetWidth*scale-area.clientWidth);
        y=limit(y,img.offsetHeight*scale-area.clientHeight);
        img.style.transform='translate3d('+x+'px,'+y+'px,0) scale('+scale+')';
        area.classList.toggle('zoomed',scale>1);
        label.hidden=scale===1;
        label.textContent=Math.round(scale*100)+'%';
    }
    function fit() {
        points.clear();
        scale=1;
        x=y=0;
        draw();
    }
    function geometry() {
        const [a,b=a]=points.values();
        const r=area.getBoundingClientRect();
        return {cx:(a.clientX+b.clientX-r.left-r.right)/2, cy:(a.clientY+b.clientY-r.top-r.bottom)/2,
            distance:Math.max(1,Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY))};
    }
    function anchor() {
        if (points.size) start={...geometry(),x,y,scale};
    }
    area.onpointerdown=e=>{
        if (e.button!==0) return;
        if (!points.size) moved=false;
        else moved=true;
        points.set(e.pointerId,e);
        if (e.isTrusted) area.setPointerCapture(e.pointerId);
        anchor();
    };
    area.onpointermove=e=>{
        if (!points.has(e.pointerId)) return;
        points.set(e.pointerId,e);
        const {cx,cy,distance}=geometry();
        if (Math.hypot(cx-start.cx,cy-start.cy)>7) moved=true;
        if (points.size===1 && (scale===1 || !moved)) return;
        scale=Math.min(5,Math.max(1,start.scale*distance/start.distance));
        // Keep the same image point under the moving midpoint of both fingers.
        x=cx-(start.cx-start.x)*scale/start.scale;
        y=cy-(start.cy-start.y)*scale/start.scale;
        draw();
    };
    area.onpointerup=area.onpointercancel=area.onlostpointercapture=e=>{
        if (!points.delete(e.pointerId)) return;
        if (e.type!=='pointerup') moved=true;
        anchor();
    };
    area.onclick=()=>{
        if (moved || points.size) return;
        if (scale>1) fit();
        else App.back();
    };
    window.addEventListener('resize',fit);
    img.onerror=()=>{
        if (!page.isConnected || page.hasAttribute('aria-hidden')) return;
        App.back();
        App.toast('图片加载失败，链接可能已过期或格式不支持');
    };
    img.src=source;
};
