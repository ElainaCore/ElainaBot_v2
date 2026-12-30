'use strict';
// Runs in the station's isolated panel document. Keep the original controls and their
// handlers (including delegated listeners and framework-managed inputs) intact.
(() => {
  const root = document.documentElement;
  const style = document.getElementById('ec-adapted-style');
  if (!style || root.querySelector('[data-ec-mode-switch]')) return;
  let enabled = false;
  const side = '.sidebar,.ab-sidebar,.panel-sidebar,.eb-sidebar,aside';
  const items = 'nav button,nav a[href],.nav-item,button[data-page],.menu-item,[role="tab"]';
  const set = (node,key,value) => {
    if (node.getAttribute(key)!==value) node.setAttribute(key,value);
  };
  const all = (node,selector) => Array.from(node.querySelectorAll(selector));

  // Sidebar buttons may carry internal data and closures. Forward taps instead of
  // rebuilding application routes from text. Badges, active state and order can change.
  const menus = new Map();
  function tabs(source) {
    const buttons = all(source,items).filter(n => n.closest(side)===source && !n.hidden &&
      !n.closest('[hidden]') && !n.matches('.collapse-btn,.sidebar-toggle') &&
      n.style.display!=='none' && n.textContent.trim());
    let nav = menus.get(source);
    if (!buttons.length || !source.isConnected) {
      if (nav) {
        nav.remove();
        menus.delete(source);
        source.removeAttribute('data-ec-source');
        source.parentElement?.removeAttribute('data-ec-layout');
      }
      return;
    }
    if (!nav) {
      nav = document.createElement('div');
      nav.dataset.ecTabs = '';
      nav.setAttribute('role','navigation');
      nav.setAttribute('aria-label',source.querySelector('nav')?.getAttribute('aria-label') || '页面导航');
      const row = document.createElement('div');
      row.dataset.ecStrip = '';
      const more = document.createElement('button');
      more.type = 'button';
      more.dataset.ecExpand = '';
      more.setAttribute('aria-label','展开或收起页面导航');
      more.setAttribute('aria-expanded','false');
      more.onclick = () => {
        const open = nav.toggleAttribute('data-ec-open');
        more.setAttribute('aria-expanded',String(open));
        if (!open) center(row);
      };
      nav.append(row,more);
      source.before(nav);
      menus.set(source,nav);
      // Some sidebars include a live service state or controls below the menu.
      // Leave these available in place, only repurpose the navigation.
      source.dataset.ecSource = '';
      source.parentElement.dataset.ecLayout = '';
    }
    const row = nav.firstElementChild;
    while (row.children.length > buttons.length) row.lastElementChild.remove();
    const previous = row.querySelector('[aria-current=true]');
    buttons.forEach((item,index) => {
      let proxy = row.children[index];
      if (!proxy) {
        proxy = document.createElement('button');
        proxy.type = 'button';
        proxy.dataset.ecTab = '';
        row.append(proxy);
      }
      const badge = item.querySelector('.nav-badge,em,.badge');
      const title = item.querySelector('.nav-label,span:not(.badge,.nav-badge)') || item;
      const label = title.textContent.trim() + (title!==item && badge && !badge.hidden && badge.textContent.trim()!=='0' ? ' '+badge.textContent.trim() : '');
      if (proxy.textContent!==label) proxy.textContent=label;
      const active = item.matches('.active,.selected,.on,[aria-selected=true],[aria-current]:not([aria-current=false])');
      set(proxy,'aria-current',String(active));
      proxy.disabled = item.disabled || item.getAttribute('aria-disabled')==='true';
      item.dataset.ecNavItem = '';
      proxy.onclick = () => {
        if (nav.hasAttribute('data-ec-open')) nav.lastElementChild.click();
        item.click();
        if (item.hasAttribute('data-page')) window.scrollTo(0,0);
      };
    });
    if (previous!==row.querySelector('[aria-current=true]')) center(row);
    layoutTabs(nav);
  }
  function center(row) {
    const current = row.querySelector('[aria-current=true]');
    if (current) row.scrollLeft += current.getBoundingClientRect().left - row.getBoundingClientRect().left
      - (row.clientWidth-current.offsetWidth)/2;
  }
  function layoutTabs(nav) {
    if (nav.hasAttribute('data-ec-open')) return;
    const row = nav.firstElementChild;
    nav.lastElementChild.hidden = true;
    nav.lastElementChild.hidden = row.scrollWidth <= row.clientWidth + 1;
  }

  // Turn simple, horizontally wide records into labelled rows. Keep native table
  // semantics and horizontal scrolling for multi-row headers, sorting and colspans.
  function tableCards(table) {
    if (!table.isConnected) return;
    // In a dashboard a small matrix of totals is already a card, with its own
    // caption and row headers. Keep the two dimensions visible together.
    if (table.closest('.metric,.stat') && table.caption) return;
    const head = table.tHead?.rows[0] || table.rows[0];
    const cells = head && Array.from(head.cells);
    const plain = cells && cells.length>1 && cells.every(c => c.tagName==='TH' && c.colSpan===1 &&
      c.rowSpan===1 && c.textContent.trim() && !c.hasAttribute('onclick') && !c.hasAttribute('aria-sort')) &&
      (!table.tHead || table.tHead.rows.length===1) && !head.querySelector('button,input,select,a,[role=button]') &&
      !table.querySelector('tbody [rowspan],table') &&
      !all(table,'tbody td[colspan]').some(td => td.colSpan!==cells.length);
    table.toggleAttribute('data-ec-cards',!!plain);
    table.toggleAttribute('data-ec-scroll',!plain);
    if (!plain) return;
    const labels = cells.map(c => c.textContent.trim());
    if (!head.hasAttribute('data-ec-head')) head.dataset.ecHead = '';
    for (const row of table.rows) {
      if (row===head) continue;
      let index = 0;
      for (const td of row.cells) {
        set(td,'data-ec-label',td.colSpan>1 ? '' : labels[index] || '');
        td.toggleAttribute('data-ec-controls',!!td.querySelector('button,input,select,textarea,[role=button]'));
        index += td.colSpan;
      }
    }
  }

  // The workflow canvas is genuinely two-dimensional. Keep its coordinates and
  // internal scroll area; translate dragging the original node headers on touch.
  const wiredCanvases = new WeakSet();
  function workflow() {
    const canvas = document.querySelector('#canvasWrap #canvas');
    const wrap = canvas?.closest('.wrap');
    if (!wrap || !wrap.querySelector('#wfList')) return;
    wrap.dataset.ecFlow = '';
    if (wiredCanvases.has(canvas)) return;
    wiredCanvases.add(canvas);
    canvas.addEventListener('pointerdown',e => {
      if (!enabled) return;
      const bar = e.target.closest('.nh');
      if (!bar || e.pointerType!=='touch' || !e.isPrimary || e.target.closest('.del,button,input')) return;
      const mouse = (kind,event) => bar.dispatchEvent(new MouseEvent(kind,{bubbles:true,cancelable:true,
        clientX:event.clientX,clientY:event.clientY,buttons:kind==='mouseup'?0:1}));
      let moved = false;
      function drag(ev) {
        if (ev.pointerId!==e.pointerId) return;
        if (!moved && Math.hypot(ev.clientX-e.clientX,ev.clientY-e.clientY)<6) return;
        if (!moved) { mouse('mousedown',e); moved=true; }
        mouse('mousemove',ev);
      }
      function end(ev) {
        if (ev.pointerId!==e.pointerId) return;
        if (moved) {
          mouse('mouseup',ev);
          const cancel = click => {click.preventDefault();click.stopPropagation();};
          bar.addEventListener('click',cancel,{capture:true,once:true});
          setTimeout(() => bar.removeEventListener('click',cancel,true),400);
        }
        bar.removeEventListener('pointermove',drag);
        bar.removeEventListener('pointerup',end);
        bar.removeEventListener('pointercancel',end);
      }
      bar.setPointerCapture(e.pointerId);
      bar.addEventListener('pointermove',drag);
      bar.addEventListener('pointerup',end);
      bar.addEventListener('pointercancel',end);
    });
  }

  const dirty = new Set();
  let frame = 0;
  function update() {
    frame=0;
    if (!enabled) return;
    for (const menu of menus.keys()) if (!menu.isConnected) tabs(menu);
    for (const node of dirty) {
      if (node.matches('table')) tableCards(node);
      else if (node.matches(side)) tabs(node);
      else workflow();
    }
    dirty.clear();
  }
  const candidates = side+',table,#canvasWrap';
  function discover(node) {
    if (node.nodeType!==1) return;
    if (node.matches(candidates)) dirty.add(node);
    for (const child of node.querySelectorAll(candidates)) dirty.add(child);
  }
  const observer = new MutationObserver(records => {
    for (const r of records) {
      const node = r.target.nodeType===1 ? r.target : r.target.parentElement;
      if (!node || node.closest('[data-ec-tabs]')) continue;
      const owner = node.closest(candidates);
      if (owner && !owner.matches('#canvasWrap')) dirty.add(owner);
      for (const n of r.addedNodes) discover(n);
    }
    if (!frame && (dirty.size || Array.from(menus.keys()).some(n => !n.isConnected))) {
      frame=requestAnimationFrame(update);
    }
  });
  function setLayout(adapted) {
    enabled = adapted;
    style.media = enabled ? 'all' : 'not all';
    root.toggleAttribute('data-ec-mobile',enabled);
    if (enabled) {
      discover(document.body);
      update();
      observer.observe(document.body,{childList:true,subtree:true,characterData:true,attributes:true,
        attributeFilter:['class','hidden','disabled','aria-current','aria-selected','aria-disabled','colspan','rowspan']});
    } else {
      observer.disconnect();
      cancelAnimationFrame(frame);
      frame = 0;
      dirty.clear();
      menus.forEach(nav => nav.remove());
      menus.clear();
      for (const key of ['source','layout','nav-item','cards','scroll','head','label','controls','flow']) {
        const attr = 'data-ec-'+key;
        for (const el of document.querySelectorAll('['+attr+']')) el.removeAttribute(attr);
      }
    }
  }

  // Keep the control out of the extension's body, CSS and button selectors.
  function start() {
    const host = document.createElement('div');
    host.dataset.ecModeSwitch = '';
    const shadow = host.attachShadow({mode:'open'});
    shadow.innerHTML = `<style>
      :host{all:initial!important;position:fixed!important;display:block!important;z-index:2147483647!important;
        right:max(14px,env(safe-area-inset-right))!important;
        bottom:clamp(max(14px,env(safe-area-inset-bottom)),var(--ec-bottom,14px),calc(100% - 58px))!important}
      button{display:flex;align-items:center;gap:6px;height:44px;padding:0 15px 0 13px;
        border:1px solid #ffffff70;border-radius:24px;color:white;background:linear-gradient(120deg,#7247d1,#9762ee);
        box-shadow:0 4px 12px #6332b036;font:500 14px/1 Roboto,sans-serif;white-space:nowrap;
        touch-action:none;user-select:none;cursor:pointer;-webkit-tap-highlight-color:transparent}
      button:active{filter:brightness(.92)}
      button:focus-visible{outline:2px solid #6236b0;outline-offset:2px}
    </style><button type="button" aria-label="切换到适配版"><svg aria-hidden="true" width="18" height="18"
      viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"
      stroke-linejoin="round"><path d="M3 7h17l-4-4m5 14H4l4 4"/></svg><span>适配版</span></button>`;
    const button = shadow.querySelector('button');
    // Let users uncover a plugin's own fixed action buttons without changing modes.
    let startY, bottom, dragging;
    button.addEventListener('touchstart',event => {
      startY = event.touches[0].clientY;
      bottom = root.clientHeight - host.getBoundingClientRect().bottom;
      dragging = false;
    },{passive:true});
    button.addEventListener('touchmove',event => {
      const dy = startY - event.touches[0].clientY;
      if (!dragging && Math.abs(dy)<6) return;
      dragging = true;
      event.preventDefault();
      host.style.setProperty('--ec-bottom',Math.max(14,Math.min(root.clientHeight-58,bottom+dy))+'px');
    },{passive:false});
    button.addEventListener('touchend',event => {
      if (dragging) event.preventDefault();
    },{passive:false});
    button.addEventListener('click',event => {
      event.stopPropagation();
      setLayout(!enabled);
      const next = enabled ? '原版' : '适配版';
      button.querySelector('span').textContent = next;
      button.setAttribute('aria-label','切换到'+next);
    });
    root.append(host);
    const resize = () => menus.forEach(layoutTabs);
    style.addEventListener('load',resize);
    window.addEventListener('resize',resize);
  }
  if (document.readyState==='loading') document.addEventListener('DOMContentLoaded',start,{once:true});
  else start();
})();
