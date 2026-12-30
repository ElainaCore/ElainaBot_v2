'use strict';
(() => {
  const {prefix,key,appid,site} = document.currentScript.dataset;
  window.ElainaPage = Object.freeze({prefix,key,appid,site});
  window.__elainaCurrent = () => appid;
  if (!prefix) return;
  const fix = value => {
    if (typeof value!=='string' && !(value instanceof URL)) return value;
    const url=new URL(value,document.baseURI);
    if (url.origin!==location.origin || !/^\/(api|web)\//.test(url.pathname) || url.pathname.startsWith(prefix+'/')) return value;
    return prefix+url.pathname+url.search+url.hash;
  };
  const fetch=window.fetch, open=XMLHttpRequest.prototype.open;
  window.fetch = (resource,init)=>fetch.call(window,fix(resource),init);
  XMLHttpRequest.prototype.open=function(method,path,...rest){return open.call(this,method,fix(path),...rest);};
  if (window.EventSource) {
    const Native=window.EventSource;
    window.EventSource=class extends Native {constructor(url,options){super(fix(url),options);}};
  }
})();
