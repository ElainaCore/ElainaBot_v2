package cn.elaina.client;

import android.app.Instrumentation;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.View;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

/** Mobile controllers and original panel SPA on authenticated loopback origins, without a native bridge. */
final class PanelSmoke {
    private static final String MODE_BUTTON =
            "document.querySelector('[data-ec-mode-switch]')?.shadowRoot?.querySelector('button')";
    private final Instrumentation runner;
    private final SiteClient client;
    private final Handler main = new Handler(Looper.getMainLooper());
    private WebView view;
    private PanelSession session;
    private String origin;
    private int checks;
    private volatile String scriptError = "";
    private volatile String finished;

    PanelSmoke(Instrumentation runner, SiteClient client) {
        this.runner = runner;
        this.client = client;
    }

    private void check(boolean pass, String label) {
        if (!pass) throw new AssertionError(label);
        checks++;
    }

    private JSONObject call(String operation, JSONObject args) throws Exception {
        JSONObject r = new JSONObject(client.call(operation, args.toString()));
        check(r.getBoolean("ok"), operation + " failed: " + r.optString("message"));
        return r.getJSONObject("data");
    }

    private String login(int port) throws Exception {
        return call("login", new JSONObject().put("url", "127.0.0.1:" + port)
                .put("password", "mobile-demo")).getString("id");
    }

    private String eval(String js) throws Exception {
        CompletableFuture<String> result = new CompletableFuture<>();
        main.post(() -> view.evaluateJavascript(js, result::complete));
        return result.get(5, TimeUnit.SECONDS);
    }

    private void expect(String label, String expression) throws Exception {
        long end = SystemClock.elapsedRealtime() + 12000;
        do {
            if ("true".equals(eval("Boolean(" + expression + ")"))) {
                ++checks;
                return;
            }
            Thread.sleep(80);
        } while (SystemClock.elapsedRealtime() < end);
        throw new AssertionError(label + " error " + scriptError + " at " + eval("[location.pathname,document.readyState,document.body.innerText.slice(0,100),"
                + "document.body.innerHTML.slice(0,250),performance.getEntriesByType('resource').slice(-10).map(x=>x.name.split('/').pop()),"
                + "window.__elainaPanelReady,window.__elainaFilterError,typeof window.__elainaCurrent,"
                + "document.querySelector('.bot-selector .bot-name')?.textContent,"
                + "document.querySelector('main.content > *')?.className]"));
    }

    private void create(PanelSession panel, String site, boolean stationStats, CompletableFuture<Boolean> started) {
        view = new WebView(runner.getTargetContext());
        WebSettings settings = view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setUseWideViewPort(true);
        view.setWebChromeClient(new android.webkit.WebChromeClient() {
            @Override public boolean onConsoleMessage(android.webkit.ConsoleMessage m) {
                if (m.messageLevel()==android.webkit.ConsoleMessage.MessageLevel.ERROR) {
                    scriptError = m.message() + " at " + m.sourceId()+":"+m.lineNumber();
                }
                return true;
            }
        });
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return !r.getUrl().toString().startsWith(site + "/");
            }

            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                if (panel.allows(r.getUrl().toString())) return PanelPrefix.intercept(v.getContext().getAssets(),panel,r);
                return new WebResourceResponse("text/plain", "utf-8", new ByteArrayInputStream(new byte[0]));
            }

            @Override public void onPageFinished(WebView v, String url) {
                if (v == view && panel.allows(url)) {
                    panel.enhance(v);
                    finished = url;
                }
            }
        });
        view.measure(View.MeasureSpec.makeMeasureSpec(873, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(1920, View.MeasureSpec.EXACTLY));
        view.layout(0, 0, 873, 1920);
        panel.start(view, stationStats ? "statistics" : "", stationStats,
                () -> started.complete(true), () -> started.complete(false));
    }

    private void close() {
        runner.runOnMainSync(() -> {
            if (view != null) {
                view.stopLoading();
                view.destroy();
                view = null;
            }
            if (session != null) {
                session.close();
                session = null;
            }
        });
    }

    private void start(String id, int site, boolean stationStats) throws Exception {
        close();
        call("select", new JSONObject().put("id", id));
        session = client.panel(id);
        origin = "http://127.0.0.1:" + (15200 + site) + session.prefix;
        check(session.allows(origin + "/web/"), "Panel origin");
        check(!session.allows("http://127.0.0.1:" + (15201 - site) + "/web/"), "Other port isolated");
        CompletableFuture<Boolean> started = new CompletableFuture<>();
        runner.runOnMainSync(() -> create(session, origin, stationStats, started));
        check(started.get(10, TimeUnit.SECONDS), "Panel start");
        check(session.isStationStats() == stationStats, "Statistics scope");
    }

    private void stationStatistics(String id, int site, String selected) throws Exception {
        start(id, site, true);
        expect("Station-wide statistics", "document.querySelector('.stats-page .metrics-grid')"
                + " && document.querySelector('.bot-selector .bot-name')?.textContent==='全部机器人'"
                + " && typeof window.__elainaCurrent==='function' && window.__elainaCurrent()===''");
        close();
        check(selected.equals(call("select", new JSONObject().put("id", id)).getString("appid")),
                "Aggregate statistics kept the selected chat bot");
    }

    private void open(String id, int site, String bot) throws Exception {
        start(id, site, false);
        expect("Dashboard", "location.pathname==='" + session.prefix + "/web/' && document.querySelector('.dash .runtime-panel')"
                + " && document.querySelector('.overview-label')");
        expect("Selected robot " + bot, "document.querySelector('.bot-selector .bot-name')?.textContent==="
                + JSONObject.quote(bot));
        expect("Navigation including plugin and module pages", "document.querySelectorAll('.sidebar-nav .nav-item').length===14"
                + " && document.querySelector('.sidebar-nav').textContent.includes('移动端测试页')");
        expect("No native mobile bridge or script-readable panel cookie",
                "typeof window.Elaina==='undefined' && !document.cookie.includes('elaina_session')");
    }

    private String documentUrl(String path) {
        return path.startsWith("custom/") ? origin + "/api/web-pages/" + path.substring(7) : session.routeUrl(path);
    }
    private void route(String path, String selector) throws Exception {
        scriptError = "";
        String address = session.routeUrl(path);
        check(address.equals(origin + "/web/" + path), "Route URL " + path);
        navigate(path, () -> view.loadUrl(address));
        expect("Panel route " + path, "document.readyState==='complete' && location.href===" + JSONObject.quote(documentUrl(path))
                + " && document.querySelector(" + JSONObject.quote(selector) + ") && typeof window.Elaina==='undefined'");
    }

    // After an in-page link the previous JS context is gone. Don't evaluate tests
    // in it while the replacement document is loading.
    private void navigate(String path, Runnable action) throws Exception {
        String address=session.routeUrl(path);
        String document=documentUrl(path);
        finished=null;
        runner.runOnMainSync(action);
        long deadline=SystemClock.elapsedRealtime()+12000;
        while (!address.equals(finished) && !document.equals(finished) && SystemClock.elapsedRealtime()<deadline) Thread.sleep(50);
        check(address.equals(finished) || document.equals(finished),"Navigation to " + path);
    }

    private void click(String selector) throws Exception {
        String b = "document.querySelector(" + JSONObject.quote(selector) + ")";
        expect("Button " + selector,b+" && !"+b+".disabled");
        eval(b+".click()");
    }

    private void expectOriginalLayout() throws Exception {
        expect("Original extension layout with one adaptation switch",
                MODE_BUTTON + "?.textContent.trim()==='适配版'"
                + " && document.querySelectorAll('[data-ec-mode-switch]').length===1"
                + " && !document.querySelector('html[data-ec-mobile],[data-ec-tabs],[data-ec-cards]')");
    }

    private void switchToAdaptedLayout() throws Exception {
        eval(MODE_BUTTON + ".click()");
        expect("Adapted extension navigation and table",
                MODE_BUTTON + "?.textContent.trim()==='原版'"
                + " && document.querySelectorAll('html[data-ec-mobile] [data-ec-tabs]').length===1"
                + " && document.querySelector('table[data-ec-cards] td[data-ec-label]')");
    }

    private void switchToOriginalLayout() throws Exception {
        eval(MODE_BUTTON + ".click()");
        expectOriginalLayout();
    }

    private void leaveDuringWrite(String label, String selector) throws Exception {
        expect(label+" started","typeof window.finishPending==='function'");
        eval("window.__elainaNavigate(false)");
        expect(label+" prompts before reload","document.querySelector('.shade [data-ok]')?.textContent==='离开'");
        click(".shade button:first-child");
        expect(label+" cancel keeps view","!document.querySelector('.shade') && document.querySelector("+JSONObject.quote(selector)+")");
        eval("window.__elainaBack(false)");
        click(".shade [data-ok]");
        expect(label+" back works","!document.querySelector("+JSONObject.quote(selector)+")");
        eval("window.finishPending();window.finishPending=null");
    }

    private void marketWrites() throws Exception {
        // Accelerate the request deadline only in this isolated page.
        eval("(()=>{const timeout=window.setTimeout,fetch=window.fetch;"
                +"window.setTimeout=(fn,ms,...args)=>timeout(fn,ms===180000?80:ms,...args);"
                +"window.fetch=(url,opts)=>{if(!url.endsWith('/market/install'))return fetch(url,opts);"
                +"return new Promise((_,reject)=>opts.signal.addEventListener('abort',()=>reject(Error('test timeout'))))};"
                +"window.restoreTimers=()=>{window.fetch=fetch;window.setTimeout=timeout}})()");
        click("[data-install]");
        click(".shade [data-ok]");
        expect("Timed out install unlocks controls","document.querySelector('#notice').textContent.includes('超时') && !document.querySelector('[data-install]').disabled");
        eval("restoreTimers();window.__elainaBack(false)");
        eval("(()=>{const fetch=window.fetch;window.fetch=(url,opts)=>{"
                +"if(url.endsWith('/market/local/read'))return Promise.resolve(new Response(JSON.stringify({files:[{name:'main.py',path:'system/main.py',content:'sample'}]})));"
                +"if(url.endsWith('/market/local/save'))return new Promise(resolve=>window.finishPending=()=>resolve(new Response('{}')));"
                +"return fetch(url,opts)}})()");
        click("[data-act=local]");
        click(".page:last-child [data-id='0']");
        click(".page:last-child [data-id='0']");
        expect("Local file opened","document.querySelector('.mk-editor textarea')?.value==='sample'");
        eval("document.querySelector('.mk-editor textarea').value='edited'");
        click(".mk-editor button");
        click(".shade [data-ok]");
        leaveDuringWrite("Local source save",".mk-editor");
    }

    private void platformWrites() throws Exception {
        eval("(()=>{const fetch=window.fetch;window.fetch=(url,opts)=>{"
                +"const reply=obj=>Promise.resolve(new Response(JSON.stringify(obj)));"
                +"if(url.endsWith('/menu-panel/targets')||url.endsWith('/whitelist/batch-add'))"
                +"return new Promise(resolve=>window.finishPending=()=>resolve(new Response('{}')));"
                +"if(url.endsWith('/whitelist'))return reply({data:{ip_list:[]}});"
                +"if(url.endsWith('/whitelist/delete-qr'))return reply({qrcode:'test',url:'https://q.qq.com/qrcode/check?code=test'});"
                +"if(url.endsWith('/whitelist/check-delete-auth'))return reply({authorized:true});"
                +"return fetch(url,opts)}})()");
        click("[data-op=add]");
        click(".shade [data-ok]");
        leaveDuringWrite("Menu association","[data-existing]");
        expect("Late association does not close panel list","document.querySelector('[data-panels]')");
        eval("window.__elainaBack(false)");
        click("[data-plat=whitelist]");
        expect("Whitelist input","document.querySelector('textarea[name=ips]')");
        eval("document.querySelector('textarea[name=ips]').value='192.0.2.1'");
        click("[data-plat=authorize]");
        click(".shade [data-ok]");
        expect("Local QR fixture","document.querySelector('[data-qr]:not([hidden])')");
        click("[data-plat=submit]");
        click(".shade [data-ok]");
        leaveDuringWrite("Whitelist submission","[data-qr]");
    }

    private void phonePages() throws Exception {
        route("plugins", ".pm-root .pm-item");
        expect("No desktop shell", "!document.querySelector('iframe,.layout-root') && document.querySelectorAll('.pm-item').length===5");
        click("[data-pm=filter][data-id=module]");
        expect("Module filter", "document.querySelectorAll('.pm-item').length===2");
        click(".pm-item[data-id='m/image_hosting']");
        expect("Module settings", "document.querySelector('.pm-detail [data-pm=edit]')");
        click(".pm-detail [data-pm=edit]");
        expect("JSON form", "document.querySelectorAll('.pm-editor [data-field]').length===5");
        click(".pm-editor [data-pm=mode][data-id=raw]");
        expect("Raw configuration", "document.querySelector('.pm-editor textarea')?.value.includes('本地存储')");
        eval("window.__elainaBack(false)");
        expect("Close unmodified file", "!document.querySelector('.pm-editor')");
        click(".pm-detail [data-pm=edit]");
        click(".pm-editor input[type=checkbox]");
        eval("window.__elainaNavigate(true)");
        expect("Confirm unsaved before dashboard", "document.querySelector('[role=dialog]')?.textContent.includes('尚未保存')");
        click(".shade button:first-child");
        eval("window.__elainaNavigate(false)");
        expect("Confirm unsaved before reload", "document.querySelector('[role=dialog]')?.textContent.includes('尚未保存')");
        click(".shade button:first-child");
        eval("window.__elainaBack(false)");
        click(".shade [data-ok]");
        expect("Discard returns to module", "!document.querySelector('.pm-editor')");
        eval("window.__elainaBack(false)");
        expect("Hardware back", "!document.querySelector('.pm-detail')");
        click("[data-pm=filter][data-id=plugin]");
        click(".pm-item");
        expect("Extension settings", "document.querySelector('.pm-detail [data-pm=file]')");
        eval("window.__elainaBack(false)");
        click(".pm-item[data-id='p/每日签到']");
        expect("Extension link", "document.querySelector('.pm-detail [data-pm=page]')");
        navigate("custom/check-in", () -> view.evaluateJavascript("document.querySelector('.pm-detail [data-pm=page]').click()",null));
        expect("Linked extension", "location.pathname.endsWith('/api/web-pages/check-in')");
        expectOriginalLayout();
        route("market", ".mk-item");
        click("[data-tab='2']");
        expect("Only modules", "document.querySelectorAll('.mk-item').length===1");
        click(".mk-item");
        click("[data-read]");
        expect("Documentation", "document.querySelector('.mk-doc')?.textContent==='测试插件说明'");
        eval("window.__elainaBack(false)");
        click("[data-install]");
        expect("Install confirmation", "document.querySelector('[role=dialog]')?.textContent.includes('image_hosting')");
        click(".shade button:first-child");
        expect("Cancel without install", "!document.querySelector('.shade') && !document.querySelector('[data-install]').disabled");
        marketWrites();
        route("tools", ".station-tools [data-tool=bot]");
        click("[data-tool=env]");
        expect("Environment", "document.querySelector('.station-env')?.textContent.includes('可写')");
        eval("window.__elainaBack(false)");
        click("[data-tool=history]");
        expect("Framework history", "document.querySelector('.station-history .st-records')?.textContent.includes('站点初始化完成')");
        route("platform", "[data-plat=targets]");
        click("[data-plat=targets]");
        click("[data-panel='0']");
        expect("Existing targets", "document.querySelector('[data-existing]')?.textContent.includes('local-member')");
        eval("document.querySelector('textarea').value='sample'");
        click("[data-op=add]");
        expect("Confirm association", "document.querySelector('[role=dialog]')?.textContent.includes('sample')");
        click(".shade button:first-child");
        platformWrites();
    }

    private void extensionRequests(int site) throws Exception {
        String base = origin + "/api/ext/fixture/";
        expect("Extension relative API and prefix", "new URL('../ext/fixture/',location.href).href==="+JSONObject.quote(base)
                +" && location.href===document.baseURI && location.pathname.startsWith(ElainaPage.prefix+'/api/web-pages/')");
        eval("(async()=>{const base=new URL('../ext/fixture/',location.href),url=p=>new URL(p,base);"
                +"const get=await (await fetch(url('settings'))).json();"
                +"const init={method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op:'状态'})};"
                +"const post=await (await fetch(new Request(url('echo'),init))).json();"
                +"const image=await (await fetch(url('image'),init)).blob();"
                +"const xhr=new XMLHttpRequest();xhr.open('GET',url('settings'));xhr.responseType='json';"
                +"xhr.onload=()=>window.fixtureSite=xhr.response.site;xhr.send();"
                +"window.fixtureResult=[get.site,post.site,post.body.op,image.type,image.size>0]})()");
        expect("Extension GET, POST, blob and XHR", "window.fixtureSite==="+site
                +" && JSON.stringify(window.fixtureResult)===JSON.stringify(["+site+","+site+",'状态','image/png',true])");
    }

    private void siteData(int site) throws Exception {
        route("logs", ".log-page .log-tabs .ui-pill");
        eval("document.querySelectorAll('.log-tabs .ui-pill')[2].click()");
        expect("Recent framework log", "document.querySelector('.log-page').textContent.includes('PANEL-SITE-" + site + "')");
        // Register independent listeners so a fast initial WS frame cannot race Vue mounting.
        eval("(()=>{const ws=new WebSocket('ws://'+location.host+'" + session.prefix + "/ws/panel'),es=new EventSource('" + session.prefix + "/api/sse/panel');"
                + "for(const [key,stream] of [['ws',ws],['sse',es]])stream.onmessage=event=>{"
                + "const m=JSON.parse(event.data);if(m.type==='new_log'){window[key+'Result']=m.data.content;stream.close()}}})()");
        expect("Authenticated WebSocket", "window.wsResult==='WS-SITE-" + site + "'");
        expect("Authenticated EventSource", "window.sseResult==='SSE-SITE-" + site + "'");
        route("custom/mobile-test", "[data-ec-mode-switch]");
        extensionRequests(site);
        expectOriginalLayout();
        expect("Mobile plugin document", "!document.querySelector('iframe,.layout-root') && "
                + "document.querySelector('#fixture').textContent==='PANEL-SITE-" + site + "'"
                + " && document.body.dataset.platform==='" + (site==0?"Windows":"Linux") + "'");
        eval("window.testDraft=document.createElement('input'); testDraft.value='未保存';"
                + "document.querySelector('main').append(testDraft)");
        switchToAdaptedLayout();
        expect("Draft survives adaptation", "window.testDraft?.isConnected && testDraft.value==='未保存'");
        click("[data-ec-tab]:nth-child(2)");
        expect("Original navigation works", "document.querySelector('#result').textContent==='ok'");
        switchToOriginalLayout();
        expect("Draft and original tab state survive restoration",
                "window.testDraft?.isConnected && testDraft.value==='未保存'"
                + " && document.querySelector('aside [data-page=\"2\"].active')"
                + " && document.querySelector('#result').textContent==='ok'");
        // A new document must open in its original mode even when the previous one was adapted.
        switchToAdaptedLayout();
        route("custom/module-test", "[data-ec-mode-switch]");
        extensionRequests(site);
        expectOriginalLayout();
        switchToAdaptedLayout();
        expect("Mobile module table", "document.querySelector('#fixture').textContent==='MODULE-SITE-" + site + "'"
                + " && document.querySelector('td[data-ec-label]') && document.documentElement.scrollWidth<=innerWidth+1");
        switchToOriginalLayout();
    }

    int run() throws Exception {
        String first = null, second = null, prefixed = null;
        try {
            first = login(15200);
            second = login(15201);
            call("choose", new JSONObject().put("id", first).put("appid", "100002"));
            call("choose", new JSONObject().put("id", second).put("appid", "100001"));
            open(first, 0, "伊蕾娜助手");
            navigate("custom/mobile-test", () -> view.evaluateJavascript(
                    "[...document.querySelectorAll('.sidebar-nav .nav-item')].find(n=>n.textContent.includes('移动端测试页')).click()",null));
            expect("Open extension from dashboard", "location.pathname.endsWith('/api/web-pages/mobile-test')");
            expectOriginalLayout();
            siteData(0);
            phonePages();
            route("database", ".database-page");
            route("openapi", ".openapi-panel .openapi-switch");
            route("messages", ".msg-page .msg-layout");
            route("statistics", ".stats-page .metrics-grid");
            expect("Single bot statistics", "window.__elainaCurrent?.()==='100002'");
            route("config", ".config-page .cfg-toolbar");
            route("update", ".upd-page");
            stationStatistics(first,0,"100002");
            open(second, 1, "星海Elaina");
            siteData(1);
            open(first, 0, "伊蕾娜助手");
            prefixed = call("login", new JSONObject().put("url", "127.0.0.1:15200/lab")
                    .put("password","mobile-demo")).getString("id");
            call("choose",new JSONObject().put("id",prefixed).put("appid","100001"));
            open(prefixed,0,"冷曦Elaina");
            siteData(0);
            phonePages();
            stationStatistics(prefixed,0,"100001");
        } finally {
            close();
            if (first != null) call("remove", new JSONObject().put("id", first));
            if (second != null) call("remove", new JSONObject().put("id", second));
            if (prefixed != null) call("remove", new JSONObject().put("id", prefixed));
        }
        return checks;
    }
}
