package cn.elaina.client;

import android.app.Instrumentation;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.View;
import android.webkit.ConsoleMessage;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Collections;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/** Uses the installed Android WebView without adding a window or opening a foreground Activity. */
final class WebViewSmoke {
    private static final String ROOT = "https://appassets.androidplatform.net/";
    private static final String QQ_IMAGE = "https://qqbot-file-upload-1251316161.cos.accelerate.myqcloud.com/auto.jpg?response-content-type=image%2Fjpeg";
    private static final String COS_IMAGE = "https://album-123.cos.ap-guangzhou.myqcloud.com/on-demand.jpg?a=1&b=2";
    private static final String RETRY_IMAGE = "https://album-123.cos.ap-shanghai.myqcloud.com/retry.jpg";
    private static final String QQ_DOWNLOAD = "https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=long_A-123&rkey=example%2Bkey%3D&spec=0";
    private static final String QQ_RETRY = "https://multimedia.nt.qq.com.cn/download?fileid=retry";
    private final ConcurrentLinkedQueue<String> imageRequests = new ConcurrentLinkedQueue<>();
    private final Instrumentation runner;
    private final SiteClient client;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService workers = Executors.newFixedThreadPool(5);
    private WebView view;
    private int checks;
    private volatile String error;
    private volatile String expectedRoute;
    private volatile boolean expectAllBots;
    private volatile boolean switchOnReturn;
    private volatile boolean checkingDraft;
    private volatile boolean fetchedRaw;
    private volatile String copiedId;

    WebViewSmoke(Instrumentation runner, SiteClient client) {
        this.runner = runner;
        this.client = client;
    }

    // Same JS contract as MainActivity. No device UI, network metadata or external image requests.
    private final class Bridge {
        @JavascriptInterface public String network() { return "WiFi"; }
        @JavascriptInterface public String insets() { return "0,0"; }
        @JavascriptInterface public void bars(boolean chat) {}
        @JavascriptInterface public void panelControl(int seq,String action,String args) {}
        @JavascriptInterface public void call(int seq, String action, String args) {
            if ("request".equals(action)) {
                if (args.contains("\"raw_id\":")) fetchedRaw = true;
                if (checkingDraft && args.contains("\"/api/message/send\"")) {
                    error = "A chat button sent a message without confirmation";
                    return;
                }
            }
            workers.execute(() -> {
                String reply;
                if ("copyId".equals(action) || "copyText".equals(action)) {
                    // Exercise the clipboard contract without replacing the device's clipboard.
                    try { copiedId = new JSONObject(args).getString("value"); }
                    catch (Exception e) { error="Malformed copy request"; return; }
                    reply="{\"ok\":true}";
                } else if ("panel".equals(action)) {
                    try {
                        JSONObject requested = new JSONObject(args);
                        PanelSession selected = client.panel(requested.getString("id"));
                        String route = requested.getString("route");
                        JSONObject bounds = requested.getJSONObject("bounds");
                        if (bounds.getDouble("width")<300 || bounds.getDouble("top")<40 || bounds.getDouble("bottom")<40)
                            throw new IllegalArgumentException("invalid embedded panel bounds");
                        if (requested.optBoolean("allBots")!=expectAllBots || !route.equals(expectedRoute)
                                || !selected.routeUrl(route).equals(selected.baseUrl + "/web/" + route))
                            throw new IllegalArgumentException("expected " + expectedRoute + ", received " + route);
                        String appid = switchOnReturn ? "100002" : selected.appid;
                        reply = "{\"ok\":true,\"data\":{\"appid\":" + JSONObject.quote(appid) + "}}";
                        expectedRoute = null;
                        switchOnReturn = false;
                    } catch (Exception failure) {
                        error = "Wrong panel route: " + failure;
                        return;
                    }
                } else reply = client.call(action,args);
                String json = JSONObject.quote(reply)
                        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029");
                String mark = "panel".equals(action) ? "window.panelFeed=document.querySelector('#shell.embedded #feed');" : "";
                main.post(() -> {
                    if (view != null) view.evaluateJavascript(mark + "window.receive(" + seq + "," + json + ")", null);
                });
            });
        }
    }

    private void create() {
        view = new WebView(runner.getTargetContext());
        WebSettings web = view.getSettings();
        web.setJavaScriptEnabled(true);
        web.setDomStorageEnabled(true);
        web.setTextZoom(100);
        web.setAllowFileAccess(false);
        web.setAllowContentAccess(false);
        web.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptCookie(false);
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) { return true; }

            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest request) {
                String url = request.getUrl().toString();
                // Record attempts before serving our local PNG. No test image ever reaches a remote host.
                String host = request.getUrl().getHost();
                if (host!=null && (host.endsWith(".myqcloud.com") || host.equals("multimedia.nt.qq.com.cn")
                        || host.equals("qqbot.ugcimg.cn") || host.equals("gchat.qpic.cn"))) {
                    if (!MainActivity.imageHost(host)) error = "Image host blocked in the app: "+host;
                    boolean fail = (RETRY_IMAGE.equals(url) || QQ_RETRY.equals(url)) && !imageRequests.contains(url);
                    imageRequests.add(url);
                    try {
                        WebResourceResponse response = new WebResourceResponse("image/png", null, fail
                                ? new ByteArrayInputStream(new byte[0]) : runner.getTargetContext().getAssets().open("elaina.png"));
                        response.setResponseHeaders(Collections.singletonMap("Cache-Control", "no-store"));
                        return response;
                    } catch (IOException e) {
                        error = "Missing test image: " + e;
                    }
                }
                if (url.startsWith(ROOT)) {
                    String file = url.substring(ROOT.length());
                    // Supply a valid local image at the fixture's virtual media URL.
                    if (file.startsWith("sites/") && file.endsWith("/api/media/0123456789abcdef0123456789abcdef.jpg"))
                        file = "elaina.png";
                    if (file.matches("[a-z0-9-]+\\.(html|css|js|png|svg)")) {
                        String kind = file.substring(file.lastIndexOf('.') + 1);
                        String mime = kind.equals("png") ? "image/png" : kind.equals("svg") ? "image/svg+xml" :
                                kind.equals("js") ? "application/javascript" : "text/" + kind;
                        try {
                            return new WebResourceResponse(mime, kind.equals("png") ? null : "utf-8",
                                    runner.getTargetContext().getAssets().open(file));
                        } catch (IOException e) {
                            error = "Missing asset: " + file;
                        }
                    }
                }
                return new WebResourceResponse("image/png", null, new ByteArrayInputStream(new byte[0]));
            }
        });
        view.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onConsoleMessage(ConsoleMessage m) {
                if (m.messageLevel() == ConsoleMessage.MessageLevel.ERROR) {
                    error = m.sourceId() + ":" + m.lineNumber() + " " + m.message();
                }
                return true;
            }
        });
        view.addJavascriptInterface(new Bridge(), "Elaina");
        sizeInDp(600,1040);
        view.loadUrl(ROOT + "index.html");
    }

    private void sizeInDp(int width, int height) {
        float density = view.getResources().getDisplayMetrics().density;
        int w = Math.round(width*density), h = Math.round(height*density);
        view.measure(View.MeasureSpec.makeMeasureSpec(w, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(h, View.MeasureSpec.EXACTLY));
        view.layout(0, 0, w, h);
    }

    private String eval(String source) throws Exception {
        CompletableFuture<String> result = new CompletableFuture<>();
        main.post(() -> view.evaluateJavascript(source, result::complete));
        return result.get(5, TimeUnit.SECONDS);
    }

    private void expect(String label, String expression) throws Exception {
        long end = SystemClock.elapsedRealtime() + 10000;
        do {
            if (error != null) throw new AssertionError(label + ": " + error);
            if ("true".equals(eval("Boolean(" + expression + ")"))) {
                checks++;
                return;
            }
            Thread.sleep(60);
        } while (SystemClock.elapsedRealtime() < end);
        throw new AssertionError(label + ": " + eval("({viewport:[innerWidth,innerHeight,devicePixelRatio],"
                + "rootFont:getComputedStyle(document.documentElement).fontSize,"
                + "shell:document.querySelector('#shell')?.getBoundingClientRect().toJSON(),"
                + "overflow:[...document.querySelectorAll('.top,.top-left,.tabline button,.contact-pager,.contact-pager .grow,.contact-pager .page-number,.nav')]"
                + ".map(el=>[el.className,el.scrollWidth-el.clientWidth,el.scrollHeight-el.clientHeight]).filter(([,x,y])=>x>1||y>1),"
                + "text:(document.querySelector('.ec-log') || document.body).innerText.slice(-300),"
                + "photos:[...document.querySelectorAll('.ec-log .ec-photo')].map(el=>{const i=el.querySelector('img');"
                + "return [el.dataset.act,i?.src,i?.naturalWidth,i?.complete,i?.loading,i?.referrerPolicy,i?.alt]})})")
                + " requests="+imageRequests);
    }

    // Programmatic click() succeeds even when a control is clipped by a zero-height shell.
    // Verify layout, meaningful size and a real hit at its center before exercising actions.
    private void visible(String selector, int minWidth, int minHeight, int maxHeight) throws Exception {
        expect("Visible " + selector, "(()=>{const el=document.querySelector(" + JSONObject.quote(selector) + ");"
                + "if (!el) return false; const r=el.getBoundingClientRect(),s=getComputedStyle(el);"
                + "const w=document.documentElement.clientWidth||window.visualViewport?.width||innerWidth,"
                + "h=document.documentElement.clientHeight||window.visualViewport?.height||innerHeight;"
                + "return w>0 && h>0 && r.left>=-1 && r.top>=-1 && r.right<=w+1 && r.bottom<=h+1"
                + " && r.width>=" + minWidth + " && r.height>=" + minHeight + " && r.height<=" + maxHeight
                + " && s.visibility==='visible' && Number(s.opacity)>0"
                + " && el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})()");
    }

    private void loginLayout(int width, int height) throws Exception {
        // Detached WebViews may publish innerHeight=0 before the first layout. Wait for the
        // document's actual size, including after a resize, rather than skipping these checks.
        expect("Laid out " + width + "x" + height, "(()=>{const doc=document.documentElement;"
                + "const w=doc.clientWidth||window.visualViewport?.width||innerWidth,"
                + "h=doc.clientHeight||window.visualViewport?.height||innerHeight;"
                + "const shell=document.getElementById('shell').getBoundingClientRect();"
                + "return Math.abs(w-" + width + ")<=2 && Math.abs(h-" + height + ")<=2"
                + " && shell.width>w*.80 && shell.height>h*.75 && shell.bottom<=h+1})()");
        visible(".login h1",140,24,75);
        visible(".login input[name=url]",120,32,92);
        visible(".login input[name=password]",120,32,92);
        visible(".login .primary",200,36,90);
    }

    private void click(String selector) throws Exception {
        String button = "document.querySelector(" + JSONObject.quote(selector) + ")";
        expect(selector, button + " && !" + button + ".disabled");
        eval(button + ".click()");
    }

    private void login(int port, String name) throws Exception {
        expect("Login form", "document.querySelector('.login form')");
        eval("(()=>{let f=document.querySelector('.login form');f.elements.url.value='127.0.0.1:" + port
                + "';f.elements.password.value='mobile-demo';f.querySelector('.primary').click()})()");
        feed(name);
    }

    private void feed(String name) throws Exception {
        expect("Conversations for " + name, "window.App && App.bot && App.bot.name==='" + name + "' && "
                + "document.querySelectorAll('#feed .dialog-row').length===11 && "
                + "new Set([...document.querySelectorAll('#feed .dialog-row[data-do=chat]')].map(el=>el.dataset.key)).size===11");
    }

    private void tabPanel(String feed, String route, int index) throws Exception {
        expectedRoute = route;
        // The tab is already selected before the call. Wait for its return, not just its initial render.
        eval("window.panelFeed=null");
        click("#feed." + feed + " [data-route='" + route + "']");
        expect("Return from /web/" + route, "window.panelFeed && !document.querySelector('#embedded-panel') && document.querySelector('#feed." + feed + "')"
                + (route.startsWith("custom/") ? " && window.panelFeed===document.querySelector('#feed')" : "")
                + " && document.querySelector(\".nav .current[data-idx='" + index + "']\")"
                + " && App.bot?.appid==='100001' && !document.querySelector('#pages .layer')");
        if (expectedRoute != null) throw new AssertionError("Panel not opened: " + route);
    }

    private void quickBotPicker() throws Exception {
        eval("avatarPointer('pointerdown')");
        expect("Long press shows this site's two bots", "document.querySelectorAll('#pages .bot-picker [data-do=choose]').length===2");
        // A WebView can synthesize a click on the header when the finger lifts.
        eval("avatarPointer('pointerup');document.querySelector('#home .top-left').click()");
        Thread.sleep(150);
        expect("No extra site list on release", "document.querySelectorAll('#pages .layer').length===1 && "
                + "document.querySelector('#pages .bot-picker') && !document.querySelector('#pages [data-site]')");
    }

    private void checkAvatarGestures() throws Exception {
        eval("window.avatarPointer=(type,dx=0)=>{const face=document.querySelector('#home .top-face'),r=face.getBoundingClientRect();"
                + "face.dispatchEvent(new PointerEvent(type,{bubbles:true,cancelable:true,pointerType:'touch',pointerId:12,"
                + "isPrimary:true,button:0,clientX:r.left+r.width/2+dx,clientY:r.top+r.height/2}))}");
        eval("avatarPointer('pointerdown');avatarPointer('pointerup')");
        click("#home .top-face");
        expect("Short tap opens sites", "document.querySelector('#pages [data-site]') && !document.querySelector('.bot-picker')");
        eval("App.back()");
        for (String event : new String[]{"pointermove","pointercancel"}) {
            eval("avatarPointer('pointerdown');avatarPointer('" + event + "',28)");
            Thread.sleep(640);
            expect("No long press after " + event, "!document.querySelector('#pages .layer')");
            eval("avatarPointer('pointerup')");
        }
        quickBotPicker();
        click(".bot-picker [data-do=choose][data-idx='0']");
        expect("Current bot keeps chart selection", "!document.querySelector('#pages .layer') && App.bot?.appid==='100001'"
                + " && document.querySelector('[data-line=msg_total]')?.textContent.includes('842 条')");
        click("[data-scope=all]");
        expect("Station scope before quick switch", "document.querySelector('.message-count b')?.textContent==='2,469'");
        quickBotPicker();
        visible(".bot-picker [data-do=choose][data-idx='1']",40,32,120);
        click(".bot-picker [data-do=choose][data-idx='1']");
        expect("Quick switch filters statistics to chosen bot", "App.bot?.appid==='100002' && !document.querySelector('#pages .layer')"
                + " && document.querySelector('[data-scope=current].selected') && document.querySelector('.message-count b')?.textContent==='823'");
    }

    private void checkDashboardTabs(boolean screenshots) throws Exception {
        click(".nav [data-idx='1']");
        expect("Statistics navigation", "document.querySelector('.nav .current')?.textContent.trim()==='统计'"
                + " && !document.querySelector('.nav .current .badge')");
        expect("Today's statistics and four sparklines", "document.querySelector('.stats-feed .message-count b')?.textContent==='1,646'"
                + " && document.querySelectorAll('.stats-feed .today .sparkline').length===4"
                + " && document.querySelector('#feed').textContent.includes('活跃用户')");
        // The period controls all five daily charts together. Both hourly charts stay available.
        String charts = "(days=>Object.entries({messages:[days,3],scenes:[days,2],active:[days,2],groups:[days,2],"
                + "friends:[days,2],hourly:[24,2],recent:[12,1]}).every(([key,[points,lines]])=>{"
                + "const card=document.querySelector('.stats-feed [data-chart='+key+']');"
                + "return card?.querySelector('.chart-date') && card.querySelector('.trend-chart svg')"
                + " && card.querySelectorAll('.trend-chart [data-point]').length===points"
                + " && card.querySelectorAll('[data-line]').length===lines"
                + " && [...card.querySelectorAll('[data-line]')].every(el=>card.querySelector('[data-curve='+el.dataset.line+']'));}))";
        expect("Five weekly and two hourly charts by default", "document.querySelector('[data-period=week].selected') && " + charts + "(7)");
        expect("Two distributions, with labelled data outside the rings",
                "document.querySelectorAll('.breakdown svg.split-bar').length===2 && "
                + "[...document.querySelectorAll('.split-row')].every(row=>row.querySelectorAll('b').length===2 && row.textContent.includes('%'))");
        if (screenshots) capture("home-analytics");
        expect("All 11 daily series", "['msg_total','msg_received','msg_sent','msg_group','msg_private','active_users','active_groups',"
                + "'ev_group_join','ev_group_leave','ev_friend_add','ev_friend_remove'].every(key=>document.querySelector('#feed [data-line='+key+']'))");
        eval("document.querySelector('[data-chart=messages] .trend-chart').scrollIntoView({block:'center'})");
        visible("#feed [data-chart=messages] .trend-chart",220,80,220);
        click("[data-line=msg_sent]");
        expect("Hide outgoing messages independently", "document.querySelector('[data-line=msg_sent][aria-pressed=false]')"
                + " && !document.querySelector('[data-curve=msg_sent]') && document.querySelector('[data-curve=msg_received]')");
        click("[data-line=msg_received]");
        expect("One message line remains", "document.querySelector('[data-curve=msg_total]') && !document.querySelector('[data-curve=msg_received]')");
        // The last legend may be disabled, so use a direct click to exercise either guard.
        eval("document.querySelector('[data-line=msg_total]').click()");
        expect("Last line stays visible", "document.querySelector('[data-line=msg_total][aria-pressed=true]') && document.querySelector('[data-curve=msg_total]')");
        click("[data-line=msg_received]");
        click("[data-line=msg_sent]");
        expect("Restore all message lines", charts + "(7)");
        expect("Full single-robot rankings", "document.querySelectorAll('[data-ranking=top_commands] .command-row').length===10"
                + " && document.querySelectorAll('[data-ranking=top_users] .command-row').length===8"
                + " && document.querySelectorAll('[data-ranking=top_groups] .command-row').length===8");
        click("[data-scope=all]");
        expect("All robots subtitle without a site prefix", "document.querySelector('.overview-header .cut')?.textContent==='全部机器人'");
        expect("All robots, unchanged chat selection", "document.querySelector('.message-count b')?.textContent==='2,469'"
                + " && App.bot.appid==='100001' && document.querySelectorAll('.command-row').length===30"
                + " && document.querySelectorAll('.population b').length===7 && document.querySelectorAll('.split-bar').length===2");
        click("[data-period=fortnight]");
        expect("14 days of station statistics", charts + "(14)");
        click("[data-period=month]");
        expect("30 days of station statistics", charts + "(30)");
        expect("Group trends", "document.querySelector('[data-chart=active] [data-line=active_groups]').textContent.includes('57 个')");
        expectAllBots=true;
        tabPanel("stats-feed","statistics",1);
        expectAllBots=false;
        expect("Station filter after closing full panel", "document.querySelector('[data-scope=all].selected')"
                + " && document.querySelector('[data-period=month].selected') && " + charts + "(30)"
                + " && document.querySelector('.message-count b')?.textContent==='2,469'");
        click("[data-period=week]");
        click("[data-scope=current]");
        expect("Current robot only", "document.querySelector('.message-count b')?.textContent==='1,646' && " + charts + "(7)");
        click("[data-chart=messages] [data-point='0']");
        expect("Selected first day", "document.querySelector('[data-line=msg_total]').textContent.includes('842 条')");
        checkAvatarGestures();
        expect("Updated robot subtitle without a site prefix", "document.querySelector('.overview-header .cut')?.textContent==='伊蕾娜助手'");
        click(".top-left");
        click("[data-do=choose][data-idx='0']");
        expect("Filtered to first bot", "App.bot?.appid==='100001' && document.querySelector('.message-count b')?.textContent==='1,646'");
        click("[data-chart=hourly] [data-point='20']");
        expect("Selected hour", "document.querySelector('[data-chart=hourly] .chart-date').textContent.includes('20:00')"
                + " && document.querySelector('[data-line=today_hourly_distribution]').textContent.includes('180 条')");
        expect("Yesterday and peak", "document.querySelector('[data-line=yesterday_hourly_distribution]').textContent.includes('122 条')"
                + " && document.querySelector('[data-chart=hourly] .peak').textContent.includes('20:00')");
        tabPanel("stats-feed", "statistics", 1);
        expect("Daily and hourly charts after return", charts + "(7)");

        click(".nav [data-idx='3']");
        expect("Plugin navigation", "document.querySelector('.nav .current')?.textContent.trim()==='插件'"
                + " && !document.querySelector('.nav .current .badge')");
        String plugin = "document.querySelector(\"#feed.plugins-feed [data-route='custom/mobile-test']\")";
        String module = "document.querySelector(\"#feed.plugins-feed [data-route='custom/module-test']\")";
        expect("Web pages from both sources", plugin + " && " + module);
        visible("#feed .plugins-main",240,50,150);
        if (screenshots) capture("home-extensions");
        click("#feed [data-kind='plugin']");
        expect("Only plugin pages", plugin + " && !" + module);
        click("#feed [data-kind='module']");
        expect("Only module pages", module + " && !" + plugin);
        tabPanel("plugins-feed", "custom/module-test", 3);
        expect("Module filter after return", module + " && !" + plugin);
        click("#feed [data-kind='all']");
        expect("All pages restored", plugin + " && " + module);
        for (String route : new String[]{"plugins", "market", "", "custom/mobile-test"})
            tabPanel("plugins-feed", route, 3);
        click(".nav [data-idx='0']");
        feed("冷曦Elaina");
    }

    private void contactList(String name, String ids) throws Exception {
        String prefix = name.equals("私聊") ? "user." : "group.";
        expect("Contacts for " + name, "document.querySelector('#feed .tabline .selected')?.textContent==='" + name + "'"
                + " && [...document.querySelectorAll('#feed .contact-main')].map(el=>el.dataset.key).sort().join(',')"
                + "==='" + prefix + ids.replace(",", "," + prefix) + "'");
    }

    private void openFriendGroups() throws Exception {
        click(".top-plus[data-do=plus]");
        click(".sheet [data-option='3']");
        expect("Separate friend groups page", "document.querySelector('.friend-groups .group-head')");
    }

    private void editQuietGroup(String previous, String updated) throws Exception {
        click("#feed .contact-main[data-key='group.G1000018']");
        expect("Open a group without recent messages", "document.querySelector('.ec-title')?.textContent.includes('" + previous + "')"
                + " && document.querySelector('.ec-earlier')?.textContent==='暂无聊天记录'");
        click(".ec-toolbar [data-act=menu]");
        expect("Quiet group does not inherit previous IDs",
                "document.querySelector('[data-last-message]')?.textContent.includes('暂无可用的消息 ID')"
                +" && !document.querySelector('[data-id-key=owner_openid] [data-copy-id]')");
        click(".ec-group-details [data-remark]");
        expect("Saved remark", "document.querySelector('.ec-sheet .ec-field input')?.value==='" + previous + "'");
        eval("document.querySelector('.ec-sheet .ec-field input').value='" + updated + "'");
        click(".ec-sheet [data-save]");
        expect("Updated group details", "!document.querySelector('.ec-sheet [data-save]')"
                + " && document.querySelector('.ec-title')?.textContent.includes('" + updated + "')");
        click(".ec-group-details [data-cancel]");
        click(".ec-toolbar [data-act=back]");
        expect("Updated contact after returning", "document.querySelector(\"#feed .contact-main[data-key='group.G1000018']\")"
                + "?.textContent.includes('" + updated + "') && !document.querySelector('.ec-chat')");
    }

    private void checkContacts(boolean screenshots) throws Exception {
        click(".nav [data-idx='2']");
        visible("#feed .tabline",250,36,90);
        expect("Only four framework filters", "[...document.querySelectorAll('#feed .tabline button')]"
                + ".map(el=>el.textContent).join(',')==='全量群,备注,群聊,私聊'"
                + " && !/频道|好友近况|特别关心|同学/.test(document.querySelector('#feed').textContent)");
        String full = "G1000010,G1000011,G1000013,G1000014,G1000016,G1000017,G1000018";
        String remarks = "G1000015,G1000018,G1000025,G1000028";
        contactList("全量群",full);
        click(".tabline [data-idx='1']");
        contactList("备注",remarks);
        expect("Site-wide remarks include groups outside the active robot", "document.querySelector('#feed').textContent.includes('助手·签到交流群')");
        editQuietGroup("周末读书会","周末夜读");
        click(".tabline [data-idx='0']");
        contactList("全量群",full);
        expect("Remark propagates to full-access list", "document.querySelector('#feed').textContent.includes('周末夜读')");
        editQuietGroup("周末夜读","周末读书会");
        click(".tabline [data-idx='1']");
        contactList("备注",remarks);
        expect("Remark restored in both lists", "document.querySelector('#feed').textContent.includes('周末读书会')"
                + " && !document.querySelector('#feed').textContent.includes('周末夜读')");
        click(".tabline [data-idx='2']");
        contactList("群聊","G1000010,G1000011,G1000012,G1000013,G1000014,G1000015,G1000016,G1000017");
        for (int[] size : new int[][]{{320,568},{600,1040},{392,840},{360,640}}) {
            runner.runOnMainSync(()->sizeInDp(size[0],size[1]));
            expect("Contact controls fit at "+size[0]+"dp",
                    "Math.abs(document.documentElement.clientWidth-"+size[0]+")<2 && "
                    + "[...document.querySelectorAll('.top,.top-left,.tabline button,.contact-pager,.contact-pager .grow,.contact-pager .page-number,.nav')]"
                    + ".every(el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1) && "
                    + "document.querySelector('.contact-pager button[aria-label=上一页]') && document.querySelector('.contact-pager button[aria-label=下一页]')");
            if (screenshots && size[0]==392) capture("home-contacts");
        }
        click(".tabline [data-idx='3']");
        contactList("私聊","U1000010,U1000011,U1000012");
        click(".shortcuts [data-do=friends]");
        expect("Friend notifications remain separate", "document.querySelector('#pages .scroll')?.textContent.includes('添加了好友')");
        click("#pages .layer [data-do=back]");
        click(".shortcuts [data-do=notices]");
        expect("Short group actions only", "[...document.querySelectorAll('.notice-kind')].map(el=>el.textContent).join(',')"
                + "==='进群,退群,进群,退群,入群申请,群通知,机器人退群,机器人进群'"
                + " && !/group_|member_|friend_/.test(document.querySelector('#pages .scroll').textContent)");
        expect("Member OpenID and raw fallback", "[...document.querySelectorAll('.notice-id')].slice(0,4)"
                + ".every(el=>/^[0-9A-F]{32}$/.test(el.textContent) && el.scrollWidth<=el.clientWidth+1)"
                + " && document.querySelectorAll('.notice-id')[5].textContent==='未记录 OpenID'");
        expect("Group and time remain separate from member ID", "document.querySelector('.notice-group').textContent.includes('猫娘群友')"
                + " && document.querySelector('.notice-meta time').textContent.length===19"
                + " && document.querySelectorAll('.notice-group')[2].textContent==='AABBCCDD4567ABCD0123456789ABCDEF'");
        click(".group-notice[data-do=event-chat]");
        expect("Notification opens the group conversation", "document.querySelector('.ec-title')?.textContent.includes('猫娘群友')");
        click(".ec-toolbar [data-act=back]");
        expect("Return to notifications", "document.querySelector('.notice-kind') && !document.querySelector('.ec-chat')");
        click("#pages .layer [data-do=back]");
        click(".tabline [data-idx='0']");
        contactList("全量群",full);
        click(".nav [data-idx='0']");
        feed("冷曦Elaina");
    }

    private void removeFirst() throws Exception {
        click(".top-left");
        click("[data-site-options='0']");
        click(".sheet .danger");
        expect("Confirmation", "document.querySelector('.sheet') && document.querySelector('.sheet').textContent.includes('确认移除')");
        click(".sheet .danger");
    }

    private void capture(String name) throws Exception {
        Thread.sleep(220);
        Bitmap frame = Bitmap.createBitmap(view.getWidth(),view.getHeight(),Bitmap.Config.ARGB_8888);
        try (FileOutputStream stream = new FileOutputStream(new File(runner.getTargetContext().getExternalFilesDir(null),name+".png"))) {
            runner.runOnMainSync(() -> view.draw(new Canvas(frame)));
            frame.compress(Bitmap.CompressFormat.PNG,100,stream);
        } finally { frame.recycle(); }
    }

    private void checkRecords(boolean screenshots) throws Exception {
        click("#feed .dialog-row[data-key='group.G1000013']");
        expect("Forward card replaces flattened event", "(()=>{const card=document.querySelector('.ec-record-card');"
                +"return card?.textContent.includes('群聊的聊天记录') && card.textContent.includes('冷曦Elaina：[图片]')"
                +" && card.textContent.includes('冷曦Elaina：我的id') && !/文件名|===|URL:|附件1/.test(card.textContent)})()");
        if (screenshots) capture("record-card");
        click(".ec-record-card");
        expect("Forward text and raw timestamps", "(()=>{const p=document.querySelector('.ec-record-page');"
                +"return p?.querySelectorAll('.ec-row').length===2 && p.querySelectorAll('.ec-photo').length===1"
                +" && p.textContent.includes('星期五 22:44') && p.textContent.includes('23:11') && p.textContent.includes('我的id')"
                +" && !p.textContent.includes('URL:') && !p.querySelector('textarea')})()");
        eval("document.querySelector('.ec-record-page img[alt=图片]').loading='eager'");
        expect("Forwarded photo is visible","document.querySelector('.ec-record-page img[alt=图片]')?.naturalWidth>0");
        if (screenshots) capture("record-details");
        click(".ec-record-page [data-act=photo]");
        expect("Forwarded photo preview","document.querySelector('.ec-preview img')");
        eval("App.back();App.back()");
        expect("Return to original conversation","!document.querySelector('.ec-record-page') && document.querySelector('.ec-record-card')");
        click(".ec-toolbar [data-act=menu]");
        expect("Union ID from a matching received event",
                "document.querySelector('[data-id-key=union_group_openid] .ec-id-value')?.textContent==='FROM_RECEIVED_EVENT'");
        click("[data-group-refresh]");
        expect("Departed group loses active indicators but keeps historical IDs",
                "document.querySelector('.ec-status')?.textContent.includes('已退群') && !document.querySelector('.ec-access.proactive')"
                +" && document.querySelector('[data-id-key=union_group_openid] .ec-id-value')?.textContent==='FROM_RECEIVED_EVENT'");
        click(".ec-group-details [data-cancel]");
        click(".ec-toolbar [data-act=back]");
    }

    private void checkGroupInfo(boolean screenshots) throws Exception {
        eval("window.infoScroll=document.querySelector('.ec-info-content');"
                +"window.infoVal=k=>infoScroll.querySelector('[data-id-key='+k+'] .ec-id-value')?.textContent;"
                +"window.authText=()=>infoScroll.querySelector('[data-group-auth]').textContent.replace(/\\s+/g,'')");
        click("[data-group-card]");
        expect("Group and owner IDs, current bot, no invented union ID",
                "infoVal('chat_id')==='G1000010' && infoVal('owner_openid')==='AA71234B8F11EA5D5CD47F0AD27840BE'"
                +" && infoVal('owner_union_openid')==='BC9861FADE40711A72D960AB7453BD08'"
                +" && infoScroll.querySelector('[data-id-key=union_group_openid]').textContent.includes('未获取')"
                +" && infoScroll.textContent.includes('100001：冷曦Elaina')");
        expect("Group authorization, receipt scope and access modes",
                "['机器人身份群成员','主动消息已开启','接收消息范围全部消息','移除成员未授权','撤回他人消息已授权',"
                +"'@全体成员已授权','全量接入','主动接入'].every(k=>authText().includes(k))");
        visible("[data-group-refresh]",35,28,70);
        if (screenshots) capture("group-ids");
        click("[data-id-key=owner_openid] [data-copy-id]");
        expect("Copy owner ID", "document.querySelector('#toast').textContent==='ID 已复制'");
        if (!"AA71234B8F11EA5D5CD47F0AD27840BE".equals(copiedId)) throw new AssertionError("Owner copy mismatch");
        eval("infoScroll.scrollTop=infoScroll.scrollHeight");
        visible("[data-reply-refresh]",35,28,70);
        expect("Complete reply ID wraps inside card", "infoVal('last_msg_id')==='ROBOT1.0_'+'5Fb2Q6.aZpYwE74K'.repeat(7)"
                +" && [...infoScroll.querySelectorAll('.ec-id-value')].every(e=>e.scrollWidth<=e.clientWidth+1)"
                +" && infoScroll.scrollWidth<=infoScroll.clientWidth+1");
        click("[data-reply-refresh]");
        expect("Refresh reply ID only preserves history", "document.querySelector('#toast').textContent==='消息 ID 已刷新'"
                +" && chatScroll.textContent.includes('历史记录 60')");
        if (screenshots) {
            eval("document.querySelector('#toast').hidden=true");
            capture("group-access");
        }
        click("[data-id-key=last_msg_id] [data-copy-id]");
        expect("Copy full message ID", "document.querySelector('#toast').textContent==='ID 已复制'");
        if (!JSONObject.quote(copiedId).equals(eval("infoVal('last_msg_id')"))) throw new AssertionError("Reply copy mismatch");
        click("[data-group-refresh]");
        expect("Explicit update changes IDs, role and switches without losing permissions",
                "infoVal('union_group_openid')==='CC32A14513E32D8FB4EF98A3DA51C33C'"
                +" && infoVal('owner_openid')==='DA10EF22AA14D620B5AA8FAF4B20CD89'"
                +" && infoVal('owner_union_openid')==='BB893DFA579C88BA54AF48EAF30E0290'"
                +" && ['管理员','未开启','仅@机器人','标准接入','撤回他人消息已授权'].every(k=>authText().includes(k))"
                +" && !authText().includes('主动接入')");
        eval("infoScroll.scrollTop=0");
    }

    private void checkPhotoSend(boolean screenshots) throws Exception {
        // Use a real local file, the native decoder and the production upload path.
        // Only the Android system picker's UI is replaced.
        File file=new File(runner.getTargetContext().getCacheDir(),"fixture.png");
        try (InputStream in=runner.getTargetContext().getAssets().open("elaina.png");
             FileOutputStream out=new FileOutputStream(file)) {
            byte[] block=new byte[8192];
            int len;
            while ((len=in.read(block))!=-1) out.write(block,0,len);
        }
        Uri uri=Uri.fromFile(file);
        String preview=MediaPicker.thumbnail(runner.getTargetContext(),uri);
        if (preview==null) throw new AssertionError("Missing native preview");
        JSONObject selection=new JSONObject().put("token",MediaPicker.issue(uri)).put("preview",preview)
                .put("mime","image/png").put("name",file.getName());
        eval("window.previousPicker=App.pickMedia;App.pickMedia=async()=>("+selection+");"
                +"const caption=document.querySelector('.ec-chat textarea');caption.value='图片回显测试';"
                +"caption.dispatchEvent(new Event('input'))");
        click(".ec-tools [data-act=image]");
        expect("Upload confirmation", "document.querySelector('.ec-sheet .ec-primary') && document.querySelector('.ec-sheet').textContent.includes('fixture.png')");
        eval("App.pickMedia=previousPicker;document.querySelector('.ec-sheet .ec-primary').click();"
                +"window.immediatePhoto=document.querySelector('.ec-log .ec-row:last-child .ec-photo img')?.src.startsWith('data:image/jpeg;base64,')");
        expect("Local thumbnail before response", "immediatePhoto && document.querySelector('.ec-log .ec-row:last-child .ec-photo img')?.naturalWidth>0");
        expect("Photo pending history", "document.querySelector('.ec-log [data-delivery]')?.textContent==='已发送'");
        expect("Loaded photo and delivery status above composer", "chatScroll.scrollHeight-chatScroll.clientHeight-chatScroll.scrollTop<2"
                +" && document.querySelector('.ec-log [data-delivery]').getBoundingClientRect().bottom<=chatScroll.getBoundingClientRect().bottom+1");
        if (screenshots) capture("photo-echo");
        expect("Photo from history replaces local thumbnail once", "!document.querySelector('.ec-log [data-delivery]')"
                +" && (document.querySelector('.ec-log').textContent.match(/图片回显测试/g)||[]).length===1"
                +" && document.querySelector('.ec-log .ec-row:last-child .ec-photo img')?.src.includes('/api/media/')");
        eval("document.querySelector('.ec-log .ec-row:last-child .ec-photo img').loading='eager'");
        expect("Confirmed image still at bottom", "document.querySelector('.ec-log .ec-row:last-child .ec-photo img')?.naturalWidth>0"
                +" && chatScroll.scrollHeight-chatScroll.clientHeight-chatScroll.scrollTop<2");
    }

    private void checkSend() throws Exception {
        eval("window.sendDemo=t=>{const el=document.querySelector('.ec-chat textarea');el.value=t;"
                +"el.dispatchEvent(new Event('input'));document.querySelector('.ec-send').click();"
                +"window.echoNow=document.querySelector('.ec-log .ec-row:last-child [data-delivery]')?.textContent}");
        for (int n=1;n<=2;n++) {
            eval("sendDemo('本地回显测试')");
            expect("Bubble appears before HTTP response","echoNow==='发送中' && !document.querySelector('.ec-chat textarea').value");
            expect("Successful send pending delayed history", "document.querySelector('.ec-log .ec-row:last-child [data-delivery]')"
                    +"?.textContent==='已发送' && (document.querySelector('.ec-log').textContent.match(/本地回显测试/g)||[]).length==="+n);
        }
        expect("Repeated sends reconciled once each", "!document.querySelector('.ec-log [data-delivery]')"
                +" && (document.querySelector('.ec-log').textContent.match(/本地回显测试/g)||[]).length===2");
        eval("sendDemo('测试发送失败')");
        expect("Failed send restores draft","document.querySelector('.ec-log [data-delivery]')?.textContent==='发送失败'"
                +" && document.querySelector('.ec-chat textarea').value==='测试发送失败'");
    }
    private void checkCosPhotos(boolean screenshots) throws Exception {
        click("#feed .dialog-row[data-key='group.G1000011']");
        String placeholder = ".ec-log .ec-photo[data-act=load-photo][data-image-src]";
        String first = placeholder + "[data-image-src*='on-demand.jpg']";
        String retry = placeholder + "[data-image-src$='retry.jpg']";
        String auto = ".ec-log .ec-photo[data-act=photo] img[src*='auto.jpg']";
        expect("Four ordinary COS placeholders, only the exact QQ upload host has an img",
                "(()=>{const buttons=[...document.querySelectorAll('" + placeholder + "')];"
                + "return buttons.length===4 && buttons.every(el=>el.textContent.includes('点击查看') && !el.querySelector('img'))"
                + " && buttons.map(el=>new URL(el.dataset.imageSrc).pathname).sort().join(',')==='/escaped.jpg,/on-demand.jpg,/retry.jpg,/second.jpg'"
                + " && document.querySelectorAll('.ec-log .ec-photo img').length===1"
                + " && document.querySelector(" + JSONObject.quote(auto) + ")?.src===" + JSONObject.quote(QQ_IMAGE) + "})()");
        // A detached WebView may never get a frame that activates native loading=lazy.
        // Only advance the existing QQ img, without ever creating an img or setting a URL.
        eval("document.querySelector(" + JSONObject.quote(auto) + ").loading='eager'");
        expect("QQ chunk upload is ready without a click",
                "document.querySelector(" + JSONObject.quote(auto) + ")?.naturalWidth>0");
        if (!imageRequests.contains(QQ_IMAGE) || imageRequests.stream().anyMatch(url -> !QQ_IMAGE.equals(url)))
            throw new AssertionError("Unexpected image requests before tapping COS: " + imageRequests);

        eval("document.querySelector(" + JSONObject.quote(first) + ").scrollIntoView({block:'center'})");
        visible(first,60,24,200);
        if (screenshots) capture("cos");
        click(first);
        String loaded = ".ec-markdown .ec-photo[data-act=photo] img[src*='on-demand.jpg']";
        expect("Inline COS load retains query, label and requested dimensions",
                "(()=>{const img=document.querySelector(" + JSONObject.quote(loaded) + ");"
                + "return img?.naturalWidth>0 && img.src===" + JSONObject.quote(COS_IMAGE)
                + " && img.alt==='示例' && img.getAttribute('width')==='176' && img.getAttribute('height')==='250'"
                + " && img.referrerPolicy==='no-referrer' && !document.querySelector('.ec-preview')"
                + " && document.querySelectorAll('" + placeholder + "').length===3})()");
        if (!imageRequests.contains(COS_IMAGE)) throw new AssertionError("COS request missing after click");
        if (screenshots) capture("cos-open");
        click(loaded);
        expect("Second tap opens full image", "document.querySelector('.ec-preview img')?.src===" + JSONObject.quote(COS_IMAGE));
        click(".ec-preview");
        expect("Preview returns to inline image", "!document.querySelector('.ec-preview') && document.querySelector("
                + JSONObject.quote(loaded) + ")?.naturalWidth>0");
        click(retry);
        expect("Failed COS load exposes retry", "document.querySelector(" + JSONObject.quote(retry) + ")?.textContent.includes('重试')");
        click(retry);
        expect("COS retry succeeds", "document.querySelector(\".ec-log .ec-photo[data-act=photo] img[src$='retry.jpg']\")?.naturalWidth>0"
                + " && document.querySelectorAll('" + placeholder + "').length===2");
        if (Collections.frequency(imageRequests,RETRY_IMAGE)!=2
                || imageRequests.stream().anyMatch(url -> !QQ_IMAGE.equals(url) && !COS_IMAGE.equals(url) && !RETRY_IMAGE.equals(url)))
            throw new AssertionError("Only explicitly selected COS images may load: " + imageRequests);
        click(".ec-toolbar [data-act=back]");
        feed("冷曦Elaina");
    }

    private void checkQqPhotos(boolean screenshots) throws Exception {
        expect("Media previews hide QQ download URLs and keep ordinary links",
                "ElainaRich.summary('配图<'+ "+JSONObject.quote(QQ_DOWNLOAD)+" +'>')==='配图[图片]'"
                +" && ElainaRich.summary("+JSONObject.quote(QQ_DOWNLOAD.substring(0,66))+")==='[图片]'"
                +" && ElainaRich.summary('https://example.org/hello')==='https://example.org/hello'");
        click("#feed .dialog-row[data-key='group.G1000012']");
        String photos = ".ec-log .ec-photo[data-act=photo] img";
        String first = photos + "[src*='long_A-123']";
        String retry = ".ec-log .ec-photo[data-act=load-photo]";
        expect("QQ media rendered inline, no long URLs in chat",
                "(()=>{const log=document.querySelector('.ec-log');"
                + "return log && log.querySelectorAll('.ec-photo').length===5"
                + " && !/multimedia\\.nt\\.qq\\.com\\.cn|qqbot\\.ugcimg\\.cn|gchat\\.qpic\\.cn|fileid=|rkey=/.test(log.textContent)"
                + " && log.querySelector('[data-act=link]')?.textContent.includes('example.org/hello')})()");
        // Activate the existing lazy images in this detached WebView, without tapping or assigning src.
        eval("document.querySelectorAll('" + photos + "').forEach(img=>img.loading='eager')");
        expect("QQ download preserves signed query and multiple attachments share the same bubble",
                "(()=>{const images=[...document.querySelectorAll('" + photos + "')];"
                + "const find=s=>images.find(img=>img.src===s);"
                + "const one=find('https://qqbot.ugcimg.cn/qqbot/one'), two=find('https://gchat.qpic.cn/gchatpic_new/two');"
                + "const md=find('https://multimedia.nt.qq.com.cn/download?fileid=md&spec=0');"
                + "return images.length===4 && images.every(img=>img.naturalWidth>0 && img.referrerPolicy==='no-referrer')"
                + " && find(" + JSONObject.quote(QQ_DOWNLOAD) + ") && one && two && one.closest('.ec-bubble')===two.closest('.ec-bubble')"
                + " && md?.alt==='示例' && md.getAttribute('width')==='160' && md.getAttribute('height')==='120'})()");
        if (!imageRequests.contains(QQ_DOWNLOAD)) throw new AssertionError("QQ download query changed");
        expect("Failed QQ media can be retried", "document.querySelector('" + retry + "')?.textContent.includes('重试')");
        click(retry);
        expect("QQ image recovered in place", "document.querySelectorAll('" + photos + "').length===5"
                + " && document.querySelector(\"" + photos + "[src$='fileid=retry']\")?.naturalWidth>0"
                + " && !document.querySelector('" + retry + "')");
        if (Collections.frequency(imageRequests,QQ_RETRY)!=2) throw new AssertionError("QQ retry request count");

        // The first message sits below the floating group announcement at scrollTop 0.
        eval("document.querySelector('.ec-scroll').scrollTop=0");
        visible(first,60,60,310);
        if (screenshots) capture("qq-images");
        click(first);
        expect("QQ photo opens in app", "document.querySelector('.ec-preview img')?.src===" + JSONObject.quote(QQ_DOWNLOAD)
                + " && document.querySelector('.ec-preview img').naturalWidth>0");
        click(".ec-preview");
        expect("QQ preview returns to chat", "!document.querySelector('.ec-preview') && document.querySelector("
                + JSONObject.quote(first) + ")?.naturalWidth>0");
        click(".ec-toolbar [data-act=back]");
        feed("冷曦Elaina");
    }

    private void checkRichChat() throws Exception {
        expect("Markdown photo", "document.querySelector('.ec-markdown .ec-photo img')?.src"
                + ".endsWith('/api/media/0123456789abcdef0123456789abcdef.jpg')");
        expect("Rich quote and mention", "document.querySelector('.ec-markdown strong')?.textContent==='中野三玖'"
                + " && document.querySelector('.ec-markdown blockquote')?.textContent.includes('消耗10积分')"
                + " && !document.querySelector('.ec-log').textContent.includes('<@U1000010>')");
        expect("Inline links and QQ commands", "document.querySelector('.ec-markdown [data-act=link]')?.textContent.includes('聊天群')"
                + " && document.querySelector('.ec-markdown [data-act=command]')?.textContent.includes('五等分的花嫁')");
        expect("Labels remain visible without raw actions", "(()=>{const k=[...document.querySelectorAll('.ec-keyboard')]"
                + ".find(el=>el.textContent.includes('签到'));return k && k.getBoundingClientRect().height>0"
                + " && ['🔖签到','🎲换','✨拓展'].every(s=>k.textContent.includes(s))"
                + " && !k.querySelector('[data-act=command],[data-act=link]')"
                + " && !document.querySelector('.ec-log').textContent.includes('[keyboard]')})()");
        checkingDraft = true;
        click(".ec-markdown [data-act=command]");
        expect("Inline command is a draft", "document.querySelector('.ec-chat textarea').value==='老婆列表'"
                + " && !document.querySelector('.ec-send').disabled");
        String clear = "(()=>{const input=document.querySelector('.ec-chat textarea');input.blur();input.value='';"
                + "input.dispatchEvent(new Event('input'))})()";
        eval(clear);
        eval("[...document.querySelectorAll('.ec-row')].find(el=>el.textContent.includes('按钮测试'))"
                + "?.scrollIntoView({block:'center'})");
        expect("Live keyboard rows", "(()=>{const key=document.querySelector('.ec-keyboard [data-act=command]');"
                + "if(!key) return false;const rows=key.closest('.ec-keyboard').querySelectorAll('.ec-keyrow');"
                + "return rows.length===2 && rows[0].contains(key) && key.textContent.includes('查积分')"
                + " && rows[0].querySelector('[data-act=link]')?.textContent.includes('打开说明')"
                + " && rows[1].querySelectorAll('[data-act=qq-only]').length===2})()");
        if (!fetchedRaw) throw new AssertionError("Keyboard actions should be obtained from raw_id");
        click(".ec-keyboard [data-act=command]");
        expect("Keyboard enter action only fills a draft", "document.querySelector('.ec-chat textarea').value==='查询积分'"
                + " && !document.querySelector('.ec-send').disabled");
        eval(clear);
        checkingDraft = false;
    }

    private void holdBubble(String text) throws Exception {
        eval("startHold("+JSONObject.quote(text)+")");
        expect("Hold "+text, "document.querySelector('.ec-action-menu [data-action=copy]') && document.querySelector('.ec-selected')");
        eval("heldPointer('pointerup')");
        expect("Menu remains after release","document.querySelector('.ec-action-menu') && !document.querySelector('.ec-sheet')");
        String boxes="(()=>{const a=document.querySelector('.ec-selected').getBoundingClientRect(),"
                +"b=document.querySelector('.ec-action-menu').getBoundingClientRect();";
        if (!"true".equals(eval(boxes+"return a.bottom+5<b.top || a.top-5>b.bottom})()")))
            throw new AssertionError("Overlapping message menu: "+eval(boxes+"return [a,b,document.querySelector('.ec-action-menu').style.cssText,"
                    +"document.querySelector('.ec-action-layer').getBoundingClientRect(),document.querySelector('.ec-scroll').scrollTop]})()"));
    }

    private void checkMessageActions(boolean screenshots) throws Exception {
        click("#feed .dialog-row[data-key='group.G1000015']");
        expect("Moderator test conversation", "document.querySelector('.ec-log')?.textContent.includes('可以直接引用这条消息吗？')");
        eval("window.startHold=text=>{const b=[...document.querySelectorAll('.ec-log .ec-bubble')].find(e=>e.textContent===text);"
                +"b.scrollIntoView({block:'center'});b.closest('.ec-scroll').dispatchEvent(new Event('scroll'));const r=b.getBoundingClientRect();"
                +"window.heldPointer=(type,dy=0)=>b.dispatchEvent(new PointerEvent(type,{bubbles:true,isPrimary:true,"
                +"pointerId:21,pointerType:'touch',button:0,clientX:r.x+r.width/2,clientY:r.y+r.height/2+dy}));"
                +"heldPointer('pointerdown')}");
        String text="可以直接引用这条消息吗？";
        eval("startHold('"+text+"');heldPointer('pointermove',25)");
        Thread.sleep(570);
        expect("Swipe cancels hold","!document.querySelector('.ec-action-layer')");
        eval("heldPointer('pointerup')");
        holdBubble(text);
        expect("Five administrator actions", "document.querySelector('.ec-action-menu').dataset.keys==='copy,quote,recall,mute,more'");
        visible(".ec-action-menu [data-action=mute]",38,35,82);
        visible(".ec-action-menu [data-action=recall]",38,35,82);
        if (screenshots) capture("message-actions");
        click(".ec-action-menu [data-action=copy]");
        expect("Message copied", "document.querySelector('#toast').textContent==='已复制' && !document.querySelector('.ec-selected')");
        if (!text.equals(copiedId)) throw new AssertionError("Message copy mismatch");
        holdBubble("这个要怎么操作？");
        if (screenshots) capture("message-center");
        click(".ec-action-layer");
        holdBubble(text);
        click(".ec-action-menu [data-action=quote]");
        expect("Quote inserted, nothing sent","!document.querySelector('.ec-quote').hidden"
                +" && document.querySelector('.ec-quote').textContent.includes('"+text+"') && !document.querySelector('.ec-compose textarea').value");
        click("[data-act=unquote]");
        for (String protectedText : new String[]{"今天讨论一下消息回复","大家可以在群里试一下","已开启自动回复","长按消息就能看到菜单"}) {
            holdBubble(protectedText);
            expect("No mute for protected or own messages","!document.querySelector('.ec-action-menu [data-action=mute]')");
            eval("App.back()");
        }
        holdBubble(text);
        click(".ec-action-menu [data-action=mute]");
        expect("Default mute 30 minutes","document.querySelector('.ec-moderation input')?.value==='30'");
        eval("document.querySelector('.ec-moderation input').value='43201'");
        click(".ec-moderation [data-mute]");
        expect("Invalid duration rejected","!document.querySelector('[data-confirm]') && document.querySelector('#toast').textContent.includes('43200')");
        click("[data-minutes='60']");
        eval("document.querySelector('#toast').hidden=true");
        if (screenshots) capture("message-mute");
        click(".ec-moderation [data-mute]");
        expect("Explicit mute confirmation","document.querySelector('.ec-sheet [data-confirm]')?.closest('.ec-sheet').textContent.includes('60 分钟')");
        click(".ec-sheet [data-confirm]");
        expect("Fixture accepts target and duration","document.querySelector('.ec-moderation')?.textContent.includes('已禁言 60 分钟')");
        eval("App.back()");
        holdBubble(text);
        click(".ec-action-menu [data-action=recall]");
        expect("Recall confirmation","document.querySelector('[data-confirm]')?.textContent==='确认撤回'");
        click(".ec-sheet [data-cancel]");
        expect("Cancelled recall keeps original","document.querySelector('.ec-log').textContent.includes('"+text+"')");
        holdBubble(text);
        click(".ec-action-menu [data-action=recall]");
        click(".ec-sheet [data-confirm]");
        expect("Recalled incoming message replaced with notice","document.querySelector('.ec-log').textContent.includes('撤回了一条消息')"
                +" && !document.querySelector('.ec-log').textContent.includes('"+text+"')");
        click(".ec-toolbar [data-act=back]");
        click("#feed .dialog-row[data-key='group.G1000017']");
        expect("Explicitly denied recall group","document.querySelector('.ec-log')?.textContent.includes('欢迎加入')");
        holdBubble("欢迎加入");
        expect("Group can grant mute but deny recall", "document.querySelector('.ec-action-menu [data-action=mute]')"
                +" && !document.querySelector('.ec-action-menu [data-action=recall]')");
        eval("App.back()");
        click(".ec-toolbar [data-act=back]");
    }

    private void checkReadingPosition() throws Exception {
        // Explicit scroll events also work in a detached WebView without compositor frames.
        eval("window.chatScroll=document.querySelector('.ec-scroll');chatScroll.scrollTop=chatScroll.scrollHeight;"
                + "chatScroll.dispatchEvent(new Event('scroll'));chatScroll.scrollTop-=10;chatScroll.dispatchEvent(new Event('scroll'))");
        expect("Small upward scroll stays put", "Math.abs(chatScroll.scrollHeight-chatScroll.clientHeight-chatScroll.scrollTop-10)<2");
        eval("chatScroll.scrollTop=140;chatScroll.dispatchEvent(new Event('scroll'));"
                + "window.readingRow=[...chatScroll.querySelectorAll('[data-message]')].find(el=>"
                + "el.getBoundingClientRect().top>chatScroll.getBoundingClientRect().top+80);"
                + "window.readingKey=readingRow.dataset.message;window.readingTop=readingRow.getBoundingClientRect().top");
        String sameRow = "Math.abs([...chatScroll.querySelectorAll('[data-message]')].find(el=>el.dataset.message===readingKey)"
                + "?.getBoundingClientRect().top-readingTop)<2";
        click(".ec-earlier");
        expect("Reading position after prepending history", "chatScroll.textContent.includes('历史记录 60') && " + sameRow);
        // Simulate a second client writing to the in-memory group, then foreground the chat.
        eval("App.api('/api/message/send',{appid:App.bot.appid,chat_type:'group',chat_id:'G1000010',"
                + "msg_type:'text',content:'翻看历史期间的新消息'}).then(()=>{"
                + "Object.defineProperty(document,'hidden',{value:false,configurable:true});"
                + "document.dispatchEvent(new Event('visibilitychange'));delete document.hidden})");
        expect("Refresh keeps old messages visible", "chatScroll.textContent.includes('翻看历史期间的新消息') && " + sameRow);
        click(".ec-float");
        expect("Explicit jump to latest", "chatScroll.scrollHeight-chatScroll.clientHeight-chatScroll.scrollTop<2");
    }

    int run(boolean screenshots) throws Exception {
        try {
            runner.runOnMainSync(this::create);
            expect("Packaged assets", "window.App && window.openChat && document.styleSheets.length>=2 && "
                    + "[...document.querySelectorAll('link[rel=stylesheet]')].every(link=>link.sheet) && "
                    + "document.querySelector('.login-art img') && document.querySelector('.login-art img').naturalWidth>0");
            loginLayout(600,1040);
            runner.runOnMainSync(()->sizeInDp(360,640));
            loginLayout(360,640);
            if (screenshots) capture("home-login");
            login(15200, "冷曦Elaina");
            visible(".nav",260,36,86);
            visible("#feed .dialog-row[data-do=chat]",240,46,105);
            if (screenshots) capture("home-messages");
            checkDashboardTabs(screenshots);
            checkContacts(screenshots);
            checkCosPhotos(screenshots);
            checkQqPhotos(screenshots);
            checkRecords(screenshots);
            checkMessageActions(screenshots);
            expect("Search leads directly to conversations without helper, host row or verification icons",
                    "document.querySelector('#feed .msg-search + .dialog-row[data-do=chat]') && "
                    + "!document.querySelector('#feed [data-do=assistant],#feed .helper,#feed .host-line,#feed .v-mark,#feed .dialog-title svg')"
                    + " && !/已登录|群助手/.test(document.querySelector('#feed').textContent)");
            click(".top-plus[data-do=plus]");
            click(".sheet [data-option='0']");
            expect("Management center and plugin discovery", "document.querySelectorAll('.admin-grid button').length===9"
                    + "&&document.querySelector('.admin-stats').textContent.includes('316')"
                    + "&&document.querySelector('.admin-pages').textContent.includes('移动端测试页')");
            expect("Device information is accessible in management", "document.querySelector('.admin-status')?.textContent.includes('CPU 使用率')");
            expectedRoute = "custom/mobile-test";
            switchOnReturn = true;
            click(".admin-pages [data-route='custom/mobile-test']");
            feed("伊蕾娜助手");
            expect("Returned from panel to updated center","document.querySelector('.admin-identity').textContent.includes('伊蕾娜助手')");
            click(".admin-identity");
            click("[data-do=choose][data-idx='0']");
            feed("冷曦Elaina");
            click("#feed .dialog-row[data-do=chat]");
            expect("Group history", "document.querySelector('.ec-log') && document.querySelector('.ec-log').textContent.includes('必须要下个模拟器吗')");
            expect("Group announcement", "document.querySelector('.ec-todo:not([hidden])')");
            expect("Group title keeps receive indicator without verification icon",
                    "!document.querySelector('.ec-title .ec-gold') && document.querySelector('.ec-title [aria-label=消息接收范围]')");
            visible(".ec-toolbar",260,36,86);
            visible(".ec-chat textarea",140,26,120);
            visible(".ec-send",44,26,90);
            checkRichChat();
            checkReadingPosition();
            click(".ec-toolbar [data-act=menu]");
            expect("Chat information with real member preview and announcement",
                    "document.querySelectorAll('.ec-group-details [data-preview-member]').length===8"
                    +" && document.querySelector('.ec-group-details .ec-announce-summary')?.textContent.includes('取消注册门禁')");
            if (screenshots) capture("chat-info");
            checkGroupInfo(screenshots);
            click("[data-members]");
            click(".ec-members [data-member]");
            expect("Member details", "document.querySelector('.ec-profile .ec-meta')");
            click(".ec-profile [data-user-groups]");
            expect("User groups", "document.querySelector('.ec-user-groups .ec-meta')");
            eval("for (let i=0;i<4;i++)App.back()");
            expect("Back to chat", "document.querySelector('.ec-log')");
            checkSend();
            eval("(()=>{let el=document.querySelector('.ec-chat textarea');el.value='Android WebView 测试';el.dispatchEvent(new Event('input'))})()");
            click(".ec-send");
            expect("Text round trip", "document.querySelector('.ec-log').textContent.includes('Android WebView 测试')"
                    +" && !document.querySelector('.ec-log .ec-row:last-child [data-delivery]')");
            checkPhotoSend(screenshots);
            click(".ec-toolbar [data-act=back]");
            click(".nav [data-idx='2']");
            expect("Shortcuts above tabs", "document.querySelector('.tabline').getBoundingClientRect().top > document.querySelector('#feed').getBoundingClientRect().top");
            openFriendGroups();
            expect("Only the populated directory group", "document.querySelectorAll('.friend-groups .group-head').length===1 && "
                    + "document.querySelector('.friend-groups .group-head .grow').textContent==='未分组' && "
                    + "document.querySelector('.friend-groups .counts').textContent==='8 人'");
            click(".friend-groups .group-head");
            expect("Expanded group", "document.querySelectorAll('.friend-groups .contact-row').length===8");
            click(".friend-groups .contact-row .options");
            click(".sheet [data-option='1']");
            click(".sheet [data-option='1']");
            eval("document.querySelector('.sheet .field input').value='本地分组'");
            click(".sheet .sky-action");
            expect("Create a group and move one friend", "document.querySelectorAll('.friend-groups .counts').length===2 && "
                    + "document.querySelector('.friend-groups .group-head .grow').textContent==='本地分组' && "
                    + "document.querySelector('.friend-groups .counts').textContent==='1 人' && document.querySelectorAll('.friend-groups .counts')[1].textContent==='7 人'");
            click(".friend-groups [data-do=back]");
            eval("document.querySelector('#feed').scrollTop = document.querySelector('.shortcuts').offsetHeight + 20");
            expect("Sticky tabs", "Math.abs(document.querySelector('.tabline').getBoundingClientRect().top - document.querySelector('#feed').getBoundingClientRect().top) < 2");
            click(".tabline [data-idx='2']");
            expect("Group list", "document.querySelector('#feed .contact-main')?.textContent.includes('猫娘群友')");
            click(".top-left");
            expect("Robot switcher is accessible from contacts", "document.querySelectorAll('#pages [data-do=choose]').length===2");
            click("[data-do=choose][data-idx='1']");
            feed("伊蕾娜助手");
            click(".nav [data-idx='2']");
            contactList("全量群","G1000020,G1000021,G1000023,G1000024,G1000026,G1000027,G1000028");
            click(".top-left");
            click("[data-do=add-site]");
            login(15201, "星海Elaina");
            click(".nav [data-idx='1']");
            expect("Second site, same bot ID", "App.bot?.appid==='100001' && document.querySelector('.message-count b')?.textContent==='3,292'");
            click(".top-left");
            click("[data-site='0']");
            expect("First site statistics restored", "App.bot?.appid==='100002' && document.querySelector('.message-count b')?.textContent==='823'");
            click(".top-left");
            click("[data-site='1']");
            expect("Second site statistics restored", "App.bot?.appid==='100001' && document.querySelector('.message-count b')?.textContent==='3,292'");
            click(".nav [data-idx='2']");
            expect("Second site's full-access groups", "document.querySelector('#feed .contact-main')?.textContent.includes('星海·猫娘群友')");
            openFriendGroups();
            expect("Isolated groups on second site", "document.querySelectorAll('.friend-groups .counts').length===1 && "
                    + "document.querySelector('.friend-groups .counts').textContent==='8 人'");
            click(".friend-groups [data-do=back]");
            click(".top-left");
            click("[data-site='0']");
            feed("伊蕾娜助手");
            click(".top-left");
            click("[data-do=choose][data-idx='0']");
            feed("冷曦Elaina");
            click(".nav [data-idx='2']");
            openFriendGroups();
            expect("Local contact group restored", "document.querySelectorAll('.friend-groups .counts').length===2 && "
                    + "document.querySelector('.friend-groups .counts').textContent==='1 人'");
            click(".friend-groups [data-do=back]");
            // Simulate an upgrade with a renamed default, an assigned default, and a custom group.
            click(".top-left");
            eval("(()=>{const key=Object.keys(localStorage).find(k=>k.startsWith('prefs.') && localStorage[k].includes('本地分组'));"
                    + "const prefs=JSON.parse(localStorage[key]); delete prefs.groupVersion;"
                    + "prefs.groups=['特别关心','测试改名','同学','朋友','网友','嘿壳好友','二次元好友','科技好友','本地分组','暂未排列'];"
                    + "prefs.assign[Object.keys(prefs.assign)[0]]=3; localStorage[key]=JSON.stringify(prefs)})()");
            click("[data-site='0']");
            feed("冷曦Elaina");
            click(".nav [data-idx='2']");
            openFriendGroups();
            expect("Preserve custom names and remap legacy assignments", "[...document.querySelectorAll('.friend-groups .group-head .grow')].map(n=>n.textContent).join(',')==='测试改名,朋友,本地分组,未分组'"
                    + " && [...document.querySelectorAll('.friend-groups .counts')].map(n=>n.textContent).join(',')==='0 人,1 人,0 人,7 人'");
            click(".friend-groups [data-do=back]");
            removeFirst();
            feed("星海Elaina");
            removeFirst();
            expect("Logged out", "document.querySelector('#home.login form')");
            return checks;
        } finally {
            runner.runOnMainSync(() -> {
                if (view != null) {
                    view.removeJavascriptInterface("Elaina");
                    view.destroy();
                    view = null;
                }
            });
            workers.shutdownNow();
        }
    }
}
