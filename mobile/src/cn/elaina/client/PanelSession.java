package cn.elaina.client;

import android.webkit.CookieManager;
import android.webkit.WebView;
import org.json.JSONObject;
import java.net.URI;

/** One foreground panel at a time. No Android JavaScript interface is attached to it. */
final class PanelSession {
    final String baseUrl, name, appid, prefix;
    private String session;
    private final URI base;
    private boolean closed;
    private boolean stationStats;

    PanelSession(String url, String name, String appid, String session) {
        this.baseUrl = url;
        this.name = name;
        this.appid = appid;
        this.session = session;
        base = URI.create(url);
        prefix = base.getRawPath();
    }

    private static int port(URI uri) {
        return uri.getPort() == -1 ? ("https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80) : uri.getPort();
    }

    boolean allows(String url) {
        if (url == null) return false;
        try {
            URI u = URI.create(url);
            return !closed && base.getScheme().equalsIgnoreCase(u.getScheme()) && u.getRawUserInfo() == null
                && base.getHost().equalsIgnoreCase(u.getHost()) && port(u) == port(base)
                && u.getRawPath().startsWith(prefix + "/") && !u.getPath().contains("\\")
                && !u.getPath().matches(".*(?:^|/)\\.{1,2}(?:/.*|$)");
        } catch (IllegalArgumentException e) { return false; }
    }

    boolean sameHost(String url) {
        try { return base.getHost().equalsIgnoreCase(URI.create(url).getHost()); }
        catch (IllegalArgumentException e) { return false; }
    }

    String routeUrl(String route) {
        if (route == null || !route.matches("|logs|plugins|tools|platform|database|openapi|messages|statistics|market|config|update|custom/[\\p{L}\\p{N}._~-]{1,200}")
            || route.endsWith("/.") || route.endsWith("/..")) route = "";
        return URI.create(baseUrl + "/web/" + route).toASCIIString();
    }

    boolean isStationStats() { return stationStats; }

    void start(WebView view, String route, boolean allBots, Runnable ready, Runnable failed) {
        stationStats = allBots && "statistics".equals(route);
        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(view,false);
        // Cookies do not distinguish ports. Empty the panel's cookie jar before every site change.
        cookies.removeAllCookies(removed -> {
            if (closed) return;
            String attributes = "; HttpOnly; SameSite=Strict; Path=" + prefix + "/"
                    + ("https".equals(base.getScheme()) ? "; Secure" : "");
            cookies.setCookie(baseUrl + "/api/auth/check",session + attributes, accepted -> {
                session = null;
                if (closed) return;
                if (!accepted) { failed.run(); return; }
                ready.run();
                view.loadUrl(routeUrl(route));
            });
        });
    }

    // Apply the app's initial filter via the framework's Pinia store, never via bots/toggle.
    void enhance(WebView view) {
        if (!allows(view.getUrl()) || !view.getUrl().startsWith(baseUrl + "/web/")) return;
        String module = JSONObject.quote(baseUrl + "/web/assets/app.js");
        String target = JSONObject.quote(stationStats ? "" : appid);
        view.evaluateJavascript("(()=>{if(window.__elainaPanelReady||document.body.dataset.route||window.ElainaPage)return;window.__elainaPanelReady=true;"
            // A change made by Vue Router doesn't load a main document. Route extension pages
            // through the same mobile renderer as the home screen shortcuts.
            + "const base="+JSONObject.quote(prefix+"/web/")+";"
            + "const check=()=>{const path=location.pathname;if(path.startsWith(base)&&/^(plugins|market|custom\\/[^/]+)\\/?$/.test(path.slice(base.length))){"
            + "if(window.__elainaCurrent)sessionStorage.setItem('elaina.handoff',window.__elainaCurrent());location.reload()}};"
            + "for(const key of ['pushState','replaceState']){const orig=history[key];history[key]=function(...a){const result=orig.apply(this,a);queueMicrotask(check);return result}}"
            + "addEventListener('popstate',check);"
            + "if(!navigator.clipboard){try{Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{"
            + "const e=document.createElement('textarea');e.value=text;e.style.position='fixed';e.style.opacity=0;"
            + "document.body.appendChild(e);e.select();try{if(!document.execCommand('copy'))throw Error('无法复制')}"
            + "finally{e.remove()}}}})}catch{}}"
            + "const id=" + target + ",all=" + stationStats + ";if(!all&&!id)return;"
            + "async function select(){const m=await import(" + module + ");const s=m.u();await s.ensureBots();"
            + "if(all||s.bots.some(b=>String(b.appid)===id&&b.enabled!==false&&b.connection_type!=='-')){"
            + "s.switchBot(id);window.__elainaCurrent=()=>String(s.currentBotId||'');}}"
            + "const run=()=>select().catch(e=>window.__elainaFilterError=String(e));"
            + "if(document.querySelector('.layout-root'))run();else{const observer=new MutationObserver(()=>{"
            + "if(document.querySelector('.layout-root')){observer.disconnect();run()}});"
            + "observer.observe(document.body,{childList:true,subtree:true});setTimeout(()=>observer.disconnect(),45000);}})()",null);
    }

    void close() {
        if (closed) return;
        closed = true;
        session = null;
        CookieManager manager = CookieManager.getInstance();
        manager.setAcceptCookie(false);
        manager.removeAllCookies(null);
    }
}
