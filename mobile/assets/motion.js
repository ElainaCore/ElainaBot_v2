'use strict';

// Animate navigation only. Polling, new messages and layout changes never start a transition.
window.ElainaMotion = (() => {
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const enter = 'cubic-bezier(.2,.78,.2,1)';
    const leave = 'cubic-bezier(.32,0,.66,.45)';
    const horizontal = percent => ({transform:`translate3d(${percent}%,0,0)`});
    const vertical = rem => ({transform:`translate3d(0,${rem}rem,0)`});
    const depth = -20, rise = 1.35;
    const running = new Set();
    let departing, timeout, opening;
    const enabled = () => !reduced.matches && !document.hidden && !!Element.prototype.animate;

    function reset() {
        clearTimeout(timeout);
        for (const animation of running) animation.cancel();
        running.clear();
        departing?.remove();
        departing = opening = null;
    }
    function play(el, frames, duration, easing=enter, fill='none') {
        const animation = el.animate(frames,{duration,easing,fill});
        running.add(animation);
        animation.onfinish = animation.oncancel = () => running.delete(animation);
        // A WebView without a drawing surface can leave animations pending forever.
        clearTimeout(timeout);
        timeout = setTimeout(reset,duration+120);
        return animation;
    }
    function shift(el, direction, distance=6) {
        reset();
        if (!el || !direction || !enabled()) return;
        play(el,[{...horizontal(Math.sign(direction)*distance),opacity:.38},
            {...horizontal(0),opacity:1}],215);
    }
    function sheet(page) {
        const first = page.firstElementChild;
        return first?.matches('.ec-shade') ? first.firstElementChild :
            first?.matches('.sheet,.bot-picker') ? first : null;
    }
    function show(page,under) {
        reset();
        if (!enabled()) return;
        const card = sheet(page);
        let animation;
        if (card) {
            play(page,[{opacity:0},{opacity:1}],235);
            animation = play(card,[vertical(rise),vertical(0)],235);
        } else if (page.firstElementChild?.matches('.ec-action-menu,.ec-preview,.ec-player')) {
            // The menu and photo viewer own their transforms for placement and zoom.
            play(page,[{opacity:0},{opacity:1}],145);
            return;
        } else {
            play(under,[horizontal(0),horizontal(depth)],265);
            animation = play(page,[horizontal(100),horizontal(0)],265);
        }
        opening = {page,animation};
    }
    function capture(page) {
        if (!enabled() || page.matches('.slide-front,.login,.ec-action-layer') ||
            page.firstElementChild?.matches('.ec-preview,.ec-player')) return;
        // A quick back press should reverse from the currently visible position.
        const active = opening?.page===page && running.has(opening.animation);
        const from = active ? opening.animation.effect?.getComputedTiming?.().progress ?? 1 : 1;
        if (!from) return;
        // Android WebView resets scroll offsets when moving nodes between parents.
        const scroll = [...page.querySelectorAll('.scroll,.sheet,.ec-scroll,.ec-sheet,.ec-draft,.ec-extra')]
            .map(el=>[el,el.scrollTop]).filter(([,top])=>top);
        return {from,scroll};
    }
    function hide(page,under,state) {
        reset();
        if (!state) return;
        const {from,scroll} = state;
        // The popped controller must stay detached. Reuse the rendered children in
        // a non-interactive shell for the exit, without copying long chat logs.
        const layer = departing = page.cloneNode(false);
        layer.setAttribute('inert','');
        layer.setAttribute('aria-hidden','true');
        layer.classList.add('departing');
        layer.append(...page.childNodes);
        document.getElementById('shell').append(layer);
        for (const [el,top] of scroll) el.scrollTop = top;
        const card = sheet(layer);
        const duration = (card ? 155 : 215)*Math.sqrt(from);
        let exit;
        if (card) {
            play(card,[vertical(rise*(1-from)),vertical(rise)],duration,leave);
            exit = play(layer,[{opacity:from},{opacity:0}],duration,leave,'forwards');
        } else {
            play(under,[horizontal(depth*from),horizontal(0)],duration);
            exit = play(layer,[horizontal(100*(1-from)),horizontal(100)],duration,enter,'forwards');
        }
        exit.onfinish = () => { if (departing===layer) reset(); };
    }
    document.addEventListener('visibilitychange',reset);
    reduced.addListener(reset);
    return {enabled,reset,shift,show,capture,hide};
})();
