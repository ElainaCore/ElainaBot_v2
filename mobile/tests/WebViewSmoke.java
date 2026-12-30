package cn.elaina.client;

import android.app.Instrumentation;
import android.content.Intent;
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

import org.json.JSONArray;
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
    private static final String QQ_VIDEO = "https://multimedia.nt.qq.com.cn/download?fileid=clip&rkey=test%2Bkey%3D&spec=0";
    private volatile boolean requestedVideo;
    private static final String FILE_VIDEO = "https://njc-download.ftn.qq.com/ftn_handler/demo?fname=SVID_20261106_102422_1.mp4&key=a%2Bb";
    private static final String FILE_PHOTO = "https://njc-download.ftn.qq.com/ftn_handler/pic?fname=photo.PNG";
    private static final String FILE_AUDIO = "https://njc-download.ftn.qq.com/ftn_handler/sound?fname=voice.WAV&key=a%2Bb";
    private volatile boolean requestedFileAudio;
    private volatile boolean requestedFileVideo;
    private volatile JSONObject groupDownload;
    private final ConcurrentLinkedQueue<String> imageRequests = new ConcurrentLinkedQueue<>();
    private final Instrumentation runner;
    private final SiteClient client;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService workers = Executors.newFixedThreadPool(5);
    private WebView view;
    private CompletableFuture<Void> reloadFinished;
    private MessageStream stream;
    private int checks;
    private volatile String error;
    private volatile String expectedRoute;
    private volatile boolean expectAllBots;
    private volatile boolean switchOnReturn;
    private volatile boolean checkingDraft;
    private volatile int keyboardRequests;
    private volatile JSONObject lastSend;
    private volatile boolean fetchedRaw;
    private volatile String copiedId;

    WebViewSmoke(Instrumentation runner, SiteClient client) {
        this.runner = runner;
        this.client = client;
    }

    // Same JS contract as MainActivity. No device UI, network metadata or external image requests.
    private final class Bridge {
        @JavascriptInterface public String network() { return "WiFi"; }
        @JavascriptInterface public int bottomInset() { return 0; }
        @JavascriptInterface public void bars(boolean chat, boolean root, String surface) {}
        @JavascriptInterface public void showKeyboard() { keyboardRequests++; }
        @JavascriptInterface public void panelControl(int seq,String action,String args) {}
        @JavascriptInterface public void call(int seq, String action, String args) {
            if ("request".equals(action)) {
                if (args.contains("\"raw_id\":")) fetchedRaw = true;
                if (args.contains("\"/api/message/send\"")) {
                    if (checkingDraft) {
                        error = "A chat button sent a message without confirmation";
                        return;
                    }
                    try { lastSend = new JSONObject(args).getJSONObject("body"); }
                    catch (Exception e) { error="Malformed send request"; return; }
                }
            }
            workers.execute(() -> {
                String reply;
                if ("saveGroupFile".equals(action)) {
                    try {
                        JSONObject file=new JSONObject(args);
                        Intent intent=new GroupFile(file).saveAs();
                        if (!Intent.ACTION_CREATE_DOCUMENT.equals(intent.getAction())
                                || !file.getString("filename").equals(intent.getStringExtra(Intent.EXTRA_TITLE)))
                            throw new IOException("Missing file name or save dialog");
                        groupDownload=file;
                    } catch (Exception e) { error="Invalid save request: "+e; return; }
                    reply="{\"ok\":true,\"data\":true}";
                } else if ("copyId".equals(action) || "copyText".equals(action)) {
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
                String mark = "panel".equals(action)
                        ? "window.panelFeed=document.querySelector('#shell.embedded #feed');"
                        + "window.panelTop=document.querySelector('#embedded-panel .panel-bar')?.getBoundingClientRect().top;" : "";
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
        web.setMediaPlaybackRequiresUserGesture(false);
        web.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptCookie(false);
        view.setWebViewClient(new WebViewClient() {
            @Override public void onPageFinished(WebView v, String url) {
                if (reloadFinished!=null) reloadFinished.complete(null);
            }

            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) { return true; }

            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest request) {
                String url = request.getUrl().toString();
                if (FILE_AUDIO.equals(url)) {
                    requestedFileAudio=true;
                    try {
                        String site=new JSONObject(client.call("sites","{}")).getJSONObject("data").getString("active");
                        byte[] wav=client.voice(site,"/api/media/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.silk");
                        return new WebResourceResponse("application/octet-stream",null,new ByteArrayInputStream(wav));
                    } catch (Exception e) { error="Audio fixture failed: "+e; }
                }
                if (QQ_VIDEO.equals(url) || FILE_VIDEO.equals(url)) {
                    if (QQ_VIDEO.equals(url)) requestedVideo=true;
                    else requestedFileVideo=true;
                    // Only the test URL is remote. Return the local fixture's silent MP4.
                    try {
                        for (String key : request.getRequestHeaders().keySet())
                            if (key.equalsIgnoreCase("Cookie") || key.equalsIgnoreCase("Referer"))
                                error="Unexpected credentials or referrer on QQ video";
                        String site=new JSONObject(client.call("sites","{}")).getJSONObject("data").getString("active");
                        WebResourceResponse clip=client.video(site,"/api/media/dddddddddddddddddddddddddddddddd.mp4",null);
                        if (clip!=null) {
                            if (FILE_VIDEO.equals(url)) clip.setMimeType("application/octet-stream");
                            return clip;
                        }
                        error="Video fixture is missing";
                    } catch (Exception e) { error="Video fixture failed: "+e; }
                }
                // Record attempts before serving our local PNG. No test image ever reaches a remote host.
                String host = request.getUrl().getHost();
                boolean avatar = url.startsWith("https://q.qlogo.cn/qqapp/100001/");
                if (host!=null && (avatar || FILE_PHOTO.equals(url) || host.endsWith(".myqcloud.com") || host.equals("multimedia.nt.qq.com.cn")
                        || host.equals("qqbot.ugcimg.cn") || host.equals("gchat.qpic.cn") || host.equals("t.lala.fan"))) {
                    if (!MainActivity.imageHost(host)) error = "Image host blocked in the app: "+host;
                    boolean fail = (RETRY_IMAGE.equals(url) || QQ_RETRY.equals(url)) && !imageRequests.contains(url);
                    if (!avatar) imageRequests.add(url);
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
        stream = new MessageStream(view,client,workers);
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
                + "tex:[...document.querySelectorAll('.ec-tex-text b,.ec-tex-math')].map(el=>{const s=getComputedStyle(el);"
                + "return [el.className,el.title,s.color,s.fontWeight,el.getClientRects().length,el.scrollWidth,el.clientWidth]}),"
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
                + " && Math.abs(shell.top)<=1 && Math.abs(shell.left)<=1"
                + " && Math.abs(shell.right-w)<=1 && Math.abs(shell.bottom-h)<=1})()");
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

    private void expectAvatar(String selector, String openId) throws Exception {
        String url = "https://q.qlogo.cn/qqapp/100001/" + Uri.encode(openId) + "/0";
        expect("Sender avatar for " + selector + " uses " + url,
                "(()=>{const img=document.querySelector(" + JSONObject.quote(selector + " .face img") + ");"
                +"if(img?.src!==" + JSONObject.quote(url) + ")return false;"
                +"img.loading='eager';return img.naturalWidth>0})()");
    }

    private void expectMemberMenu(String uid) throws Exception {
        expect("Member menu before opening a private chat with "+uid,
                "document.querySelectorAll('.ec-chat').length===1"
                +" && document.querySelector('#pages > :last-child.ec-profile .ec-meta')?.textContent.includes('"+uid+"')"
                +" && document.querySelector('.ec-profile [data-private-chat]')?.textContent==='进入私聊'"
                +" && document.querySelector('.ec-profile [data-user-groups]')");
    }

    private void checkMessageStream(boolean screenshots) throws Exception {
        String send="text=>App.api('/api/message/send',{appid:App.bot.appid,chat_type:'group',"
                +"chat_id:'G1000014',msg_type:'text',content:text})";
        String row=".dialog-row[data-key='group.G1000014']";
        eval("(()=>{const receive=window.receiveMessages;window.receiveMessages=(token,json)=>{"
                +"if(typeof json==='string'){window.feedToken=token;window.receiveMessages=receive}receive(token,json)}})();"
                +"window.pushFixture="+send+";window.started=performance.now();pushFixture('实时预览测试')");
        expect("A bot reply preserves the unread badge before the database flush",
                "document.querySelector(\""+row+"\")?.textContent.includes('自动引用回复')"
                +" && document.querySelector(\""+row+" .badge\") && !document.body.textContent.includes('其他机器人推送')");
        long previewMs=Math.round(Double.parseDouble(eval("performance.now()-started")));
        click(row);
        expect("Opening a new preview retains its message and quoted reply across the initial history response",
                "document.querySelector('.ec-log .ec-mine:last-child blockquote')?.textContent.includes('实时预览测试')"
                +" && !document.querySelector('.ec-earlier').textContent.includes('正在加载')");
        click(".ec-log .ec-mine:last-child blockquote > button");
        expect("Jump to a live message before its database row arrives",
                "document.querySelector('.ec-located .ec-bubble')?.textContent==='实时预览测试'");
        expectAvatar(".ec-log [data-message*='/live-']:not(.ec-mine)", "member+0/4");
        click(".ec-log [data-message*='/live-']:not(.ec-mine) > .face");
        expectMemberMenu("U1000010");
        click(".ec-profile [data-private-chat]");
        expect("Private chat from an unflushed message opens the sender's own history",
                "document.querySelector('#pages > :last-child .ec-log')?.textContent.includes('你好，冷曦Elaina')");
        expectAvatar("#pages > :last-child .ec-log .ec-row:not(.ec-mine)", "private+0");
        lastSend=null;
        watchSendEcho("仅私聊可见");
        fill("#pages > :last-child .ec-draft","仅私聊可见");
        click("#pages > :last-child .ec-send");
        expect("Private reply is reconciled only in the member chat",
                "document.querySelector('#pages > :last-child .ec-mine .ec-bubble')?.textContent.includes('仅私聊可见')"
                +" && !document.querySelector('.ec-log [data-delivery]') && !document.querySelector('.ec-log').textContent.includes('仅私聊可见')");
        checkSendEcho(1);
        if (lastSend==null || !"user".equals(lastSend.optString("chat_type")) || !"U1000010".equals(lastSend.optString("chat_id"))
                || !"100001".equals(lastSend.optString("appid")) || lastSend.optString("msg_id").isEmpty())
            throw new AssertionError("Private reply target mismatch: "+lastSend);
        eval("window.started=performance.now();pushFixture('实时聊天测试')");
        expect("One bubble per incoming message before the database flush",
                "document.querySelector('.ec-log').textContent.split('实时聊天测试').length===2"
                +" && document.querySelectorAll('.ec-log [data-message*=\"/live-\"]').length===3"
                +" && !document.body.textContent.includes('其他机器人推送')");
        long chatMs=Math.round(Double.parseDouble(eval("performance.now()-started")));
        String album = "(()=>{const b=[...document.querySelectorAll('.ec-log .ec-bubble')].find(b=>b.textContent.includes('实时聊天测试'));"
                +"return b && b.textContent.trim().startsWith('实时聊天测试') && b.querySelectorAll('.ec-file-card').length===1"
                +" && b.querySelector('.ec-file-title').textContent==='album.zip' && [...b.querySelectorAll('.ec-photo img')]"
                +".map(img=>new URL(img.src).searchParams.get('fileid')).join(',')==='album1,album2'})()";
        expect("Live attachments keep order and caption without duplicating the first image",album);
        expect("Group push does not enter the private chat",
                "!document.querySelector('#pages > :last-child .ec-log').textContent.includes('实时聊天测试')");
        click("#pages > :last-child .ec-toolbar [data-act=back]");
        expect("The original group is still active", "document.querySelectorAll('.ec-chat').length===1"
                +" && document.querySelector('#pages > :last-child .ec-log').textContent.includes('实时聊天测试')");
        if (previewMs>=1500 || chatMs>=1500) throw new AssertionError("Delayed push: "+previewMs+"/"+chatMs);
        android.util.Log.i("ElainaStreamTest","preview="+previewMs+"ms chat="+chatMs+"ms");
        eval("pushFixture('提交推送记录').then(()=>document.dispatchEvent(new Event('visibilitychange')))");
        expect("History replaces temporary rows without duplicates or lost references",
                "!document.querySelector('.ec-log [data-message*=\"/live-\"]')"
                +" && [...document.querySelectorAll('.ec-log blockquote')].some(b=>b.textContent.includes('实时预览测试'))"
                +" && ['自动引用回复','实时聊天测试'].every(s=>document.querySelector('.ec-log').textContent.split(s).length===2)");
        expect("Both images survive promotion to compact history",album);
        expectAvatar(".ec-log .ec-row:last-child", "member+0/4");
        click(".ec-toolbar [data-act=back]");
        expect("Read state survives replacement by the database ID",
                "document.querySelector(\""+row+"\")?.textContent.includes('实时聊天测试') && !document.querySelector(\""+row+" .badge\")");
        click(row);
        expect("Reopening legacy history recovers the full album from raw_id",album);
        expectAvatar(".ec-log .ec-row:last-child", "member+0/4");
        expectAvatar(".ec-log .ec-row:not(.ec-mine)", "U1000010");
        eval("document.querySelectorAll('.ec-log .ec-photo img').forEach(img=>img.loading='eager')");
        expect("Both album images load in the same bubble",
                "[...document.querySelectorAll('.ec-log img[src*=album]')].filter(img=>img.naturalWidth>0).length===2");
        if (screenshots) capture("photo-album");
        for (String id : new String[]{"album1","album2"}) {
            click(".ec-log img[src*="+id+"]");
            expect("Preview opens the selected attachment "+id,
                    "document.querySelector('.ec-preview img')?.src.endsWith('fileid="+id+"&rkey=test%2Bkey%3D&spec=0')");
            eval("App.back()");
        }
        eval("receiveMessages(feedToken,JSON.stringify([{log_type:'message',appid:App.bot.appid,group_id:'G1000014',"
                +"user_id:'U1000010',timestamp:'2099-01-01 18:22:00',message_id:'live-file',content:'[群文件]',"
                +"group_files:[{content_type:'file',filename:'live.jpg',size:23,url:"+JSONObject.quote(FILE_PHOTO)+"}]}]))");
        expect("Compact live group file works when raw logging is disabled",
                "document.querySelector('.ec-log .ec-row:last-child .ec-file-title')?.textContent==='live.jpg'");
        click(".ec-toolbar [data-act=back]");
        checkFeedUpdates(row);
    }

    private void checkFeedUpdates(String selector) throws Exception {
        // Deliver on the same bridge as the stream. No network or sleep between the pushes.
        eval("(()=>{const row=()=>document.querySelector(\""+selector+"\"),button=row(),face=button.querySelector('.face'),"
                +"tab=document.querySelector('.nav [data-idx=\"2\"]'),height=button.offsetHeight;"
                +"const push=i=>receiveMessages(feedToken,JSON.stringify([{log_type:'message',appid:App.bot.appid,"
                +"group_id:'G1000014',user_id:'U1000010',timestamp:'2099-01-01 18:23:00',message_id:'burst-'+i,content:'实时聊天测试 #'+i}]));"
                +"const stats=window.feedStats={removed:0},observer=new MutationObserver(records=>{for(const r of records)"
                +"for(const n of r.removedNodes)if(n.matches?.('.dialog-swipe'))stats.removed++});"
                +"observer.observe(document.querySelector('#feed'),{childList:true});"
                +"const t=performance.now();for(let i=1;i<=40;i++)push(i);stats.syncMs=Math.round(performance.now()-t);"
                +"const painted=()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));"
                +"(async()=>{await painted();observer.disconnect();stats.latest=row().textContent.includes('#40') && !!row().querySelector('.badge');"
                +"stats.stable=button===row() && face.isConnected && tab.isConnected && height===row().offsetHeight;"
                +"const wrap=row().parentElement,scroll=x=>{wrap.scrollLeft=x;wrap.dispatchEvent(new Event('scroll'))};"
                +"scroll(wrap.scrollWidth);stats.open=wrap.scrollLeft>0;push(41);await painted();"
                +"stats.held=wrap.isConnected && wrap.scrollLeft>0 && !row().textContent.includes('#41');scroll(0);"
                +"await painted();stats.resumed=row().textContent.includes('#41');"
                +"const press=type=>row().dispatchEvent(new PointerEvent(type,{pointerId:97,pointerType:'touch',isPrimary:true,bubbles:true}));"
                +"press('pointerdown');push(42);await painted();stats.pressed=row().textContent.includes('#41');"
                +"press('pointerup');await painted();stats.released=row().textContent.includes('#42');stats.done=true})()})()");
        expect("Feed stress probe completed","feedStats.done");
        android.util.Log.i("ElainaStreamTest","feed="+eval("feedStats"));
        expect("Batched preview keeps the latest message, pressed controls and avatars",
                "feedStats.latest && feedStats.stable && feedStats.removed===0");
        expect("Reveal actions hold updates until closed, then repaint without a poll",
                "feedStats.open && feedStats.held && feedStats.resumed");
        expect("Hold the tapped row in place until pointer release", "feedStats.pressed && feedStats.released");
    }

    private void checkGroupAvatars() throws Exception {
        expectAvatar(".dialog-row[data-key='user.U1000010']", "private+0");
        expect("Group badges stay on the lower right, private avatars have none",
                "(()=>{const face=document.querySelector(\".dialog-row[data-key='group.G1000010'] .group-face\");"
                +"const box=face.getBoundingClientRect(), dots=face.querySelector('.group-status').getBoundingClientRect();"
                +"return face.querySelector('.ico svg') && face.querySelector('.full-access-dot.enabled + .proactive-dot.enabled')"
                +" && dots.width>0 && dots.right>=box.right && dots.bottom>=box.bottom && dots.top>box.top+box.height/2"
                +" && document.querySelector(\".dialog-row[data-key='group.G1000012'] .full-access-dot:not(.enabled) + .proactive-dot.enabled\")"
                +" && !document.querySelector(\".dialog-row[data-key^='user.'] .group-status\")})()");
        expect("Real group photos, string flags, older group profiles and departed groups",
                "(()=>{const template=document.createElement('template');"
                +"const render=fields=>{template.innerHTML=App.avatar({type:'group',chat_id:'test',...fields});return template.content};"
                +"const photo=render({group_qq:'123456',is_full_access:'1',allow_proactive_msg:'0'});"
                +"return photo.querySelector('img + .group-status .full-access-dot.enabled + .proactive-dot:not(.enabled)')"
                +" && render({recv_msg_setting:'all'}).querySelector('.full-access-dot.enabled')"
                +" && !render({in_group:'0',is_full_access:1,allow_proactive_msg:1}).querySelector('.enabled')})()");
    }

    private void reload() throws Exception {
        // A script submitted to the outgoing document can lose its callback during navigation.
        CompletableFuture<Void> finished = new CompletableFuture<>();
        runner.runOnMainSync(()->{ reloadFinished=finished; view.reload(); });
        finished.get(10,TimeUnit.SECONDS);
    }

    private void checkPinnedDialogs() throws Exception {
        String group = ".dialog-pin[data-key='group.G1000014']", user = ".dialog-pin[data-key='user.U1000010']";
        String order = "[...document.querySelectorAll('#feed .dialog-row')].map(b=>b.dataset.key).join(',')";
        click(group);
        click(user);
        expect("Pins keep message order across groups and private chats",
                order+".startsWith('group.G1000014,user.U1000010,group.G1000010,')"
                +" && document.querySelectorAll('.dialog-row.is-pinned').length===2");
        eval("window.beforePinReload=true");
        reload();
        expect("Fresh WebView document","!window.beforePinReload && window.App");
        feed("冷曦Elaina");
        expect("Both pins restored after reload",order+".startsWith('group.G1000014,user.U1000010,group.G1000010,')");
        eval("App.api('/api/message/send',{appid:App.bot.appid,chat_type:'user',chat_id:'U1000012',"
                +"msg_type:'text',content:'会话排序测试'}).then(()=>document.querySelector('.nav .current').click())");
        expect("New unpinned message stays below pins with unread badge",
                order+".startsWith('group.G1000014,user.U1000010,user.U1000012,')"
                +" && document.querySelector(\".dialog-row[data-key='user.U1000012'] .badge\")");
        click(group);
        click(user);
        expect("Unpin restores newest first and keeps badges",order+".startsWith('user.U1000012,group.G1000010,')"
                +" && !document.querySelector('.dialog-row.is-pinned') && document.querySelector('.nav .badge')");
        String key="[data-key='user.U1000012']";
        click(".dialog-read"+key);
        expect("Read clears both badges without opening chat","!document.querySelector('.nav .badge,.ec-chat')"
                +" && !document.querySelector(\".dialog-row"+key+" .badge\")");
        click(".dialog-delete"+key);
        click(".sheet [data-back]");
        expect("Cancel deletion retains conversation",order+".startsWith('user.U1000012,')");
        click(".dialog-delete"+key);
        click(".sheet .danger");
        expect("Confirmed removal hides row","!"+order+".includes('user.U1000012')");
        eval("window.beforeDeleteReload=true");
        reload();
        expect("Deletion survives reload","!window.beforeDeleteReload && document.querySelectorAll('#feed .dialog-row').length===10"
                +" && "+order+".includes('group.G1000010') && !"+order+".includes('user.U1000012')");
        eval("App.api('/api/message/send',{appid:App.bot.appid,chat_type:'user',chat_id:'U1000012',"
                +"msg_type:'text',content:'新消息恢复会话'}).then(()=>document.querySelector('.nav .current').click())");
        expect("Only a new message brings the row back unread","document.querySelector(\".dialog-row"+key+" .badge\")"
                +" && document.querySelector('.nav .badge')");
    }

    private void tabPanel(String feed, String route, int index) throws Exception {
        expectedRoute = route;
        // The tab is already selected before the call. Wait for its return, not just its initial render.
        eval("window.panelFeed=null; window.panelTop=undefined");
        click("#feed." + feed + " [data-route='" + route + "']");
        expect("Return from /web/" + route, "window.panelFeed && !document.querySelector('#embedded-panel') && document.querySelector('#feed." + feed + "')"
                + (route.startsWith("custom/") ? " && window.panelFeed===document.querySelector('#feed')" : "")
                + " && document.querySelector(\".nav .current[data-idx='" + index + "']\")"
                + " && App.bot?.appid==='100001' && !document.querySelector('#pages .layer')");
        expect("Embedded toolbar starts at the WebView top for " + route, "Math.abs(window.panelTop)<=1");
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

    // Android positions the WebView below the status bar. Reserve no second status bar in HTML.
    private void checkToolbarAtTop(String selector) throws Exception {
        expect("Toolbar starts at the WebView top: " + selector,
                "(()=>{const r=document.querySelector(" + JSONObject.quote(selector) + ")?.getBoundingClientRect();"
                + "return r && Math.abs(r.top)<=1 && r.height>=36})()");
    }

    private void checkHomeTheme(String label) throws Exception {
        checkToolbarAtTop("#home .top");
        expect(label, "(()=>{const home=document.querySelector('#home'),current=home.querySelector('.nav .current');"
                + "return !home.querySelector('.top .eyebrow') && getComputedStyle(home).backgroundColor==='rgb(239, 243, 255)'"
                + " && !home.querySelector('.top .wheel,.bot-receive') && !home.querySelector('.top').textContent.includes('接收中')"
                + " && getComputedStyle(home).backgroundImage.includes('gradient')"
                + " && getComputedStyle(home.querySelector('.nav')).boxShadow!=='none'"
                + " && current && getComputedStyle(current).color==='rgb(0, 123, 212)'})()");
    }

    private void checkRankingLayout(boolean screenshots) throws Exception {
        String previous = eval("document.querySelector('#feed').scrollTop");
        try {
            for (int[] size : new int[][]{{392,840,2},{600,1040,3}}) {
                runner.runOnMainSync(()->sizeInDp(size[0],size[1]));
                expect("Rankings use "+size[2]+" columns in descending order at "+size[0]+"dp",
                        "(()=>{const cols="+size[2]+",feed=document.querySelector('#feed');"
                        +"const counts={top_commands:[186,116,64,48,32,24,18,14,10,6],"
                        +"top_users:[48,40,36,28,22,16,12,6],top_groups:[296,190,122,86,58,36,24,14]};"
                        +"const fits=el=>el.scrollWidth<=el.clientWidth+1;"
                        +"return Math.abs(document.documentElement.clientWidth-"+size[0]+")<2 && fits(feed)"
                        +" && Object.entries(counts).every(([key,values])=>{"
                        +"const card=feed.querySelector('[data-ranking='+key+']'),cells=[...card.querySelectorAll('.command-row')];"
                        +"const boxes=cells.map(el=>el.getBoundingClientRect());"
                        +"return fits(card) && cells.length===values.length && !card.querySelector('.command-row i')"
                        +" && cells.every((el,i)=>{const r=boxes[i],col=i%cols,b=el.querySelector('b');"
                        +"return r.width>0 && r.height>0 && fits(el) && fits(b) && Number(b.textContent)===values[i]"
                        +" && el.querySelector('.rank-name').textContent.trim() && Math.abs(r.left-boxes[col].left)<1"
                        +" && (col ? r.left>=boxes[i-1].right-1 && Math.abs(r.top-boxes[i-1].top)<1"
                        +" : !i || r.top>=boxes[i-cols].bottom-1)})})})()");
                if (screenshots) {
                    eval("document.querySelector('[data-ranking=top_commands]').scrollIntoView({block:'start'})");
                    capture(size[2]==2 ? "ranks-phone" : "ranks-wide");
                }
            }
            String group = "[data-ranking=top_groups] .command-row:first-child";
            String name = eval("document.querySelector('"+group+" .rank-name').textContent");
            click(group);
            expect("Ranking detail retains the full name, position and count",
                    "document.querySelector('.sheet-title')?.textContent==="+name+"+'　·　第 1 名　·　消息数 296'");
            click(".sheet [data-option='0']");
            expect("Copy ranking name closes the sheet","!document.querySelector('.sheet') && document.querySelector('#toast').textContent==='已复制'");
            if (!name.equals(JSONObject.quote(copiedId))) throw new AssertionError("Ranking name copy mismatch");
        } finally {
            runner.runOnMainSync(()->sizeInDp(360,640));
            expect("Restore display after ranking checks","Math.abs(document.documentElement.clientWidth-360)<2");
            eval("document.querySelector('#feed').scrollTop="+previous);
        }
    }

    private void checkDashboardTabs(boolean screenshots) throws Exception {
        click(".nav [data-idx='1']");
        expect("Statistics navigation", "document.querySelector('.nav .current')?.textContent.trim()==='统计'"
                + " && !document.querySelector('.nav .current .badge')");
        checkHomeTheme("Statistics keeps the blue and white theme");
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
        expect("Statistics uses the original bars, labels and rounded white cards",
                "document.querySelectorAll('.breakdown div.split-bar > i').length===2 && !document.querySelector('.stats-feed [data-caption]')"
                + " && [...document.querySelectorAll('.split-row')].every(row=>row.querySelectorAll('span').length===2 && row.textContent.includes('%'))"
                + " && getComputedStyle(document.querySelector('.today')).backgroundColor==='rgb(255, 255, 255)'"
                + " && parseFloat(getComputedStyle(document.querySelector('.today')).borderRadius)>13");
        if (screenshots) {
            runner.runOnMainSync(()->sizeInDp(392,840));
            try {
                expect("Complete first plot on portrait display", "Math.abs(document.documentElement.clientWidth-392)<2"
                        + " && document.querySelector('[data-chart=messages] .trend-chart').getBoundingClientRect().bottom"
                        + " <= document.querySelector('#feed').getBoundingClientRect().bottom+1");
                capture("home-analytics");
            } finally {
                runner.runOnMainSync(()->sizeInDp(360,640));
            }
            expect("Restore display after statistics capture","Math.abs(document.documentElement.clientWidth-360)<2");
        }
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
        checkRankingLayout(screenshots);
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
        checkHomeTheme("Plugins use the same QQ header and blue navigation");
        String plugin = "document.querySelector(\"#feed.plugins-feed [data-route='custom/mobile-test']\")";
        String module = "document.querySelector(\"#feed.plugins-feed [data-route='custom/module-test']\")";
        expect("Web pages from both sources", plugin + " && " + module);
        visible("#feed .plugins-main",240,50,150);
        expect("Blue plugin management shortcut and white Web page list",
                "(()=>{const action=document.querySelector('#feed .plugins-main[data-route=plugins]'),"
                + "list=document.querySelector('#feed .registry');"
                + "return document.querySelector('.overview-header .top-name')?.textContent.trim()==='插件与模块'"
                + " && action && getComputedStyle(action).backgroundImage.includes('rgb(19, 141, 242)')"
                + " && getComputedStyle(action).color==='rgb(255, 255, 255)'"
                + " && list && getComputedStyle(list).backgroundColor==='rgb(255, 255, 255)'})()");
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
        checkHomeTheme("Returning from plugins keeps the QQ message theme");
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

    private void checkContactFrames() throws Exception {
        // Sample the group name at the recording's frame rate. Leave the asynchronous avatar out.
        JSONArray box = new JSONArray(eval("(()=>{const r=firstContact.querySelector('.contact-name').getBoundingClientRect();"
                +"return [r.left,r.top,r.width,r.height].map(n=>Math.round(n*devicePixelRatio))})()"));
        int x=box.getInt(0), y=box.getInt(1);
        Bitmap baseline=Bitmap.createBitmap(box.getInt(2),box.getInt(3),Bitmap.Config.ARGB_8888);
        Bitmap current=Bitmap.createBitmap(baseline.getWidth(),baseline.getHeight(),Bitmap.Config.ARGB_8888);
        try {
            // The DOM can report the row before the detached WebView paints its name.
            // Only wait for the initial paint. Once visible, compare all 40 frames.
            int pending=0;
            for (int i=0;i<40;) {
                Thread.sleep(33);
                Bitmap frame=i==0?baseline:current;
                runner.runOnMainSync(()->{
                    frame.eraseColor(0);
                    Canvas canvas=new Canvas(frame);
                    canvas.translate(-x,-y);
                    view.draw(canvas);
                });
                if (i==0) {
                    int ink=0;
                    for(int row=0;row<baseline.getHeight() && ink<15;row++) for(int col=0;col<baseline.getWidth();col++){
                        int pixel=baseline.getPixel(col,row);
                        if((pixel>>>24)>200 && (pixel&255)<160) ink++;
                    }
                    if (ink<15) {
                        if (++pending>=30) throw new AssertionError("Contact name is blank");
                        continue;
                    }
                } else if (!baseline.sameAs(frame)) throw new AssertionError("Contact name changed at frame "+i);
                i++;
            }
            checks++;
        } finally { baseline.recycle(); current.recycle(); }
    }

    private void checkRemarkRefresh(boolean screenshots) throws Exception {
        // Delay the first reply, then exercise one row, a transient empty index and a completed refresh.
        eval("window.bookFeed=document.querySelector('#feed');window.bookControls=bookFeed.querySelector('.contact-controls');"
                +"window.bookReceive=window.receive;window.receive=(seq,json)=>{const r=JSON.parse(json),d=r.data;"
                +"if(!d?.chats?.some(c=>c.chat_id==='G1000025'))return bookReceive(seq,json);"
                +"window.replyRemarks=(count,indexing)=>{window.replyRemarks=null;d.chats=d.chats.slice(0,count);"
                +"d.total=d.chats.length;d.indexing=indexing;bookReceive(seq,JSON.stringify(r))}}");
        click(".tabline [data-idx='1']");
        expect("Delayed load keeps contact controls", "window.replyRemarks && bookControls.isConnected"
                +" && bookControls.textContent.includes('正在加载会话') && !bookFeed.querySelector('.contact-main')");
        eval("replyRemarks(1,false)");
        expect("One loaded group", "bookFeed.isConnected && bookFeed.querySelectorAll('.contact-main').length===1"
                +" && bookControls.textContent.includes('共 1 个会话') && !bookFeed.textContent.includes('正在加载')");
        eval("window.firstContact=bookFeed.querySelector('.contact-main');window.lostContact=false;"
                +"window.watchContacts=new MutationObserver(changes=>{if(!firstContact.isConnected || !bookControls.isConnected"
                +" || bookFeed.textContent.includes('正在加载会话'))window.lostContact=true});"
                +"watchContacts.observe(document.querySelector('#home'),{subtree:true,childList:true})");
        if (screenshots) capture("contact-remark");
        checkContactFrames();
        click(".tabline [data-idx='1']");
        expect("Background contact refresh pending","window.replyRemarks && firstContact.isConnected");
        eval("replyRemarks(0,true)");
        expect("Indexing never blanks a cached page","bookControls.textContent.includes('正在整理') && firstContact.isConnected");
        click(".tabline [data-idx='1']");
        expect("Final contact refresh pending","window.replyRemarks && firstContact.isConnected");
        eval("replyRemarks(4,false);window.receive=bookReceive");
        expect("New contacts keep existing row and scroll surface", "!lostContact && bookControls.isConnected"
                +" && bookFeed.querySelectorAll('.contact-main').length===4 && firstContact===bookFeed.querySelector('.contact-main')");
        eval("watchContacts.disconnect()");
    }

    private void checkContacts(boolean screenshots) throws Exception {
        click(".nav [data-idx='2']");
        visible("#feed .tabline",250,36,90);
        checkHomeTheme("Contacts retain the QQ header and blue navigation");
        expect("Only four framework filters", "[...document.querySelectorAll('#feed .tabline button')]"
                + ".map(el=>el.textContent).join(',')==='全量群,备注,群聊,私聊'"
                + " && !/频道|好友近况|特别关心|同学/.test(document.querySelector('#feed').textContent)");
        String full = "G1000010,G1000011,G1000013,G1000014,G1000016,G1000017,G1000018";
        String remarks = "G1000015,G1000018,G1000025,G1000028";
        contactList("全量群",full);
        expect("Directory shows access flags on group avatars",
                "document.querySelectorAll('#feed .contact-main .full-access-dot.enabled + .proactive-dot.enabled').length===7");
        checkRemarkRefresh(screenshots);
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
            if (screenshots && size[0]==392) {
                expect("Remark confirmation dismissed before contact capture","document.querySelector('#toast').hidden");
                capture("home-contacts");
            }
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

    private void checkLatex(boolean screenshots) throws Exception {
        String row = "#feed .dialog-row[data-key='group.G1000014']";
        expect("Conversation shows readable plugin warning", "(()=>{const el=document.querySelector("
                + JSONObject.quote(row) + ");return el?.textContent.includes('请打劫指定玩家：打劫 @对方')"
                + " && !el.textContent.includes('textcolor')})()");
        String warning = JSONObject.quote("$\\textcolor{#E74C3C}{\\text{\\textbf{对方未创建角色！}}}$");
        expect("Text formula in summary and standalone message", "(()=>{const raw="+warning+",el=document.createElement('div');"
                + "el.innerHTML=ElainaRich.body({},raw,new Map());return ElainaRich.summary(raw)==='对方未创建角色！'"
                + " && el.querySelector('.ec-tex-text b')?.textContent==='对方未创建角色！'})()");
        expect("Currency, code and unterminated formulas stay literal", "(()=>{const raw="+warning+",el=document.createElement('div');"
                + "const render=s=>{el.innerHTML=ElainaRich.body({},s,new Map());return el.textContent};"
                + "const tick=String.fromCharCode(96);return render(tick+raw+tick)===raw && !!el.querySelector('code')"
                + " && ['费用 $12.50 到 $30',raw.slice(0,-1)].every(s=>render(s)===s"
                + " && !el.querySelector('.ec-tex-text,[data-message-latex]'))})()");
        runner.runOnMainSync(()->sizeInDp(360,800));
        click(row);
        expect("Colored bold plugin text can wrap at phone width", "(()=>{const bold=[...document.querySelectorAll('.ec-log .ec-tex-text b')];"
                + "if(bold.length!==2)return false;const box=bold[1].closest('.ec-bubble'),width=box.style.width;"
                + "box.style.width='9em';const wraps=bold[1].getClientRects().length>=2;box.style.width=width;"
                + "return wraps && bold[0].textContent==='对方未创建角色！' && bold[1].textContent==='请打劫指定玩家：打劫 @对方'"
                + " && bold.every(b=>{const s=getComputedStyle(b),bubble=b.closest('.ec-bubble');"
                + "const area=b.closest('.ec-markdown'),bounds=bubble.getBoundingClientRect();"
                + "return s.color==='rgb(231, 76, 60)' && Number(s.fontWeight)>=600 && area.scrollWidth<=area.clientWidth+1"
                + " && [...b.getClientRects()].every(r=>r.left>=bounds.left-1 && r.right<=bounds.right+1)"
                + " && bubble.textContent.includes('❌') && bubble.textContent.includes('挑战精灵 财富榜 精灵菜单')"
                + " && !bubble.textContent.includes('textcolor')})})()");
        expect("Inline and display math fit their bubbles", "(()=>{const math=[...document.querySelectorAll('.ec-log .md-latex-rendered')];"
                + "return math.length===2 && !math[0].classList.contains('md-latex-display') && math[1].classList.contains('md-latex-display')"
                + " && math.every(el=>{const r=el.querySelector('svg')?.getBoundingClientRect(),b=el.closest('.ec-bubble');"
                + "return r?.height>5 && r.width>10 && b.scrollWidth<=b.clientWidth+1})})()");
        if (screenshots) capture("latex");
        checkSendTypes(screenshots);
        click(".ec-toolbar [data-act=back]");
        click(row);
        expect("Plugin and sent quotes survive reopening from ID-only history",
                "[...document.querySelectorAll('.ec-log .ec-mine .ec-bubble > blockquote')].map(el=>el.textContent).join('|')"
                +"==='江山雾笼烟雨瑶　打劫|江山雾笼烟雨瑶　打劫 ID'");
        click(".ec-log .ec-mine blockquote > button");
        expect("REFIDX selects the exact command without opening its reply menu",
                "document.querySelector('.ec-located .ec-bubble')?.textContent==='打劫' && !document.querySelector('.ec-sheet')");
        click(".ec-toolbar [data-act=back]");
        runner.runOnMainSync(()->sizeInDp(360,640));
        feed("冷曦Elaina");
    }

    private void fill(String selector, String value) throws Exception {
        String el="document.querySelector("+JSONObject.quote(selector)+")";
        expect("Editable "+selector,el+" && !"+el+".disabled");
        eval("(()=>{const el="+el+";el[el.isContentEditable?'textContent':'value']="+JSONObject.quote(value)+";"
                +"for(const event of ['input','change'])el.dispatchEvent(new Event(event,{bubbles:true}))})()");
    }

    // Require the local bubble to be reconciled with exactly one new history row.
    private JSONObject sent(String type, int count) throws Exception {
        expect(type+" delivery", "document.querySelectorAll('.ec-log .ec-row').length==="+count
                +" && !document.querySelector('.ec-log [data-delivery],.ec-sheet')");
        JSONObject body=lastSend;
        if (body==null || !type.equals(body.optString("msg_type")) || !"G1000014".equals(body.optString("chat_id")))
            throw new AssertionError("Wrong send payload for "+type+": "+body);
        lastSend=null;
        return body;
    }

    private void checkSendTypes(boolean screenshots) throws Exception {
        final String button=".ec-tools > [data-act=format]:last-child", input=".ec-draft";
        int count=Integer.parseInt(eval("document.querySelectorAll('.ec-log .ec-row').length"));
        visible(button,28,24,72);
        expect("Bottom-right type selector defaults to Markdown","document.querySelector('"+button+"').dataset.type==='markdown'"
                +" && document.querySelector('"+button+" svg circle') && document.querySelector('"+button+" svg path')"
                +" && !document.querySelector('"+button+"').textContent.trim() && !document.querySelector('.ec-compose-line [data-act=format]')");
        eval("window.initialTypeIcon=document.querySelector('"+button+" svg').outerHTML");
        if (screenshots) capture("send-toolbar");
        eval("[...document.querySelectorAll('.ec-log .ec-bubble')].find(el=>el.textContent==='打劫 ID').click()");
        click(".ec-sheet [data-quote]");
        fill(input,"**已收到**");
        click(button);
        expect("Format opens directly","document.querySelector('.ec-sheet h3')?.textContent==='选择消息类型'"
                +" && document.querySelector('[data-format=markdown][aria-pressed=true]')");
        click(".ec-type-actions [data-advanced]");
        expect("Advanced options still accessible","document.querySelector('.ec-editor [name=type]')?.value==='markdown'");
        click(".ec-sheet [data-cancel]");
        eval("window.savedPick=App.pickMedia;App.pickMedia=async kind=>{window.pickedKind=kind;return null}");
        click(button);
        click(".ec-type-actions [data-file]");
        expect("Cancel picking a file preserves quote and draft","window.pickedKind==='file' && !document.querySelector('.ec-sheet')"
                +" && !document.querySelector('.ec-quote').hidden && document.querySelector('"+input+"').textContent==='**已收到**'");
        eval("App.pickMedia=savedPick");
        click(".ec-send");
        JSONObject md=sent("markdown",++count);
        if (!"**已收到**".equals(md.getString("content")) || !"REFIDX_command0".equals(md.optString("message_reference_id")))
            throw new AssertionError("Markdown lost text or quote");
        expect("Markdown and quote returned by history", "document.querySelector('.ec-log .ec-row:last-child strong')?.textContent==='已收到'"
                +" && document.querySelector('.ec-log .ec-row:last-child .ec-bubble > blockquote')?.textContent==='江山雾笼烟雨瑶　打劫 ID'");

        checkingDraft=true;
        fill(input,"**明天见**");
        click(button);
        for (String type : new String[]{"markdown","text","media","ark","card"}) visible("[data-format="+type+"]",42,25,118);
        if (screenshots) capture("send-types");
        click("[data-format=text]");
        expect("Switch to text preserves draft","document.querySelector('"+button+"').dataset.type==='text'"
                +" && document.querySelector('"+button+" svg').outerHTML===initialTypeIcon"
                +" && document.querySelector('"+button+"').getAttribute('aria-label').includes('文本')"
                +" && document.querySelector('"+input+"').textContent==='**明天见**' && !document.querySelector('.ec-sheet')");
        checkingDraft=false;
        eval("document.querySelector('"+input+"').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',ctrlKey:true,bubbles:true}))");
        if (!"**明天见**".equals(sent("text",++count).getString("content"))) throw new AssertionError("Ctrl+Enter draft mismatch");
        expect("Explicit text stays literal", "document.querySelector('.ec-log .ec-row:last-child .ec-bubble')?.textContent==='**明天见**'");

        click(button);
        click("[data-format=ark]");
        expect("Default link template", "document.querySelector('.ec-sheet [name=template]')?.value==='23'");
        fill(".ec-sheet [name=template]","24");
        fill(".ec-sheet [data-field='#TITLE#']","活动预告");
        if (screenshots) capture("send-ark");
        click(".ec-sheet [data-special]");
        JSONObject ark=sent("ark",++count);
        JSONArray kv=new JSONArray(ark.getString("content"));
        boolean title=false;
        for (int i=0;i<kv.length();i++) {
            JSONObject item=kv.getJSONObject(i);
            if ("#TITLE#".equals(item.optString("key")) && "活动预告".equals(item.optString("value"))) title=true;
        }
        if (!title || ark.getInt("ark_template_id")!=24) throw new AssertionError("Invalid ARK template or fields");
        expect("Readable ARK preview", "document.querySelector('.ec-log .ec-row:last-child .ec-card-preview b')?.textContent==='活动预告'");
        click(button);
        click("[data-format=card]");
        fill(".ec-sheet [data-field=title]","本周活动");
        fill(".ec-sheet [data-field=description]","本周五晚八点，一起看星星。");
        fill(".ec-sheet [data-field=url]","https://example.invalid/info");
        click(".ec-sheet [data-special]");
        JSONObject card=sent("card",++count), fields=new JSONObject(card.getString("content"));
        if (!"tuwen".equals(card.getString("card_type")) || !"本周活动".equals(fields.getString("title"))
                || !"https://example.invalid/info".equals(fields.getString("url"))) throw new AssertionError("Invalid card payload");
        expect("Card preview with internal link", "document.querySelector('.ec-log .ec-row:last-child .ec-card-preview [data-act=link]')"
                +"?.dataset.value==='https://example.invalid/info'");
        if (screenshots) capture("sent-cards");

        click(button);
        click("[data-format=media]");
        fill(".ec-sheet [name=media-type]","2");
        String url=QQ_VIDEO;
        fill(".ec-sheet [name=media-url]",url);
        if (screenshots) capture("send-media");
        checkingDraft=true;
        fill(".ec-sheet [name=media-url]","无效地址");
        click(".ec-sheet [data-special]");
        expect("Media input checked before send","document.querySelector('.ec-sheet [data-special]')?.disabled===false"
                +" && document.querySelector('#toast').textContent.includes('网络地址')");
        checkingDraft=false;
        fill(".ec-sheet [name=media-url]",url);
        click(".ec-sheet [data-special]");
        JSONObject media=sent("media",++count);
        if (media.getInt("media_file_type")!=2 || !url.equals(media.getString("content")) || media.has("file_token"))
            throw new AssertionError("Video URL must be sent directly to the local fixture");
        String video=".ec-log .ec-row:last-child .ec-video[data-act=play-video]";
        expect("Keep the original signed URL out of the visible message",
                "document.querySelector('"+video+"')?.dataset.video==='"+url+"'"
                +" && !document.querySelector('.ec-log .ec-row:last-child').textContent.includes('rkey')");
        if (requestedVideo) throw new AssertionError("Video was requested before tapping");
        click(video);
        expect("Play QQ attachment without a filename extension",
                "document.querySelector('.ec-player video')?.currentTime>0");
        if (!requestedVideo) throw new AssertionError("Missing QQ video request");
        click(".ec-video-close");
        expect("Other video hosts use isolated links without displaying the URL",
                "(()=>{const d=document.createElement('div');d.innerHTML=ElainaVideo.render('https://example.invalid/clip.mp4');"
                +"return d.querySelector('[data-act=link]')?.dataset.value==='https://example.invalid/clip.mp4'"
                +" && !d.textContent.includes('clip.mp4')})()");
        expect("QQ videos stay private until tapped even in Markdown and forwarded records",
                "(()=>{const url='http://multimedia.nt.qq.com.cn/download?fileid=clip&amp;spec=1',"
                +"d=document.createElement('div'),r=ElainaRecords.parse('[群聊的聊天记录]\\n=== 消息 1 ===\\n[附件1] 类型:视频 URL:'+url);"
                +"ElainaRecords.enrich(r,{msg_nodes:[{attachments:[{content_type:'video/mp4',url}]}]});"
                +"d.innerHTML=ElainaRich.body({},'[视频][视频]<'+url+'>\\n配文',new Map(),()=>'<img>')+ElainaRecords.details(r,()=>'<img>');"
                +"return d.querySelectorAll('.ec-video[data-act=play-video]').length===2 && !d.querySelector('video,img')"
                +" && [...d.querySelectorAll('.ec-video')].every(b=>b.dataset.video==='https://multimedia.nt.qq.com.cn/download?fileid=clip&spec=1')"
                +" && d.textContent.includes('配文') && !d.textContent.includes('fileid')"
                +" && !ElainaVideo.render('https://user@multimedia.nt.qq.com.cn/clip').includes('data-act')"
                +" && !ElainaVideo.render('/api/media/../../anything.mp4').includes('data-act')})()");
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

    private void checkGroupManagement(boolean refreshed, boolean screenshots) throws Exception {
        expect("Authorization rows absent from chat information",
                "!infoScroll.querySelector('[data-group-auth]') && !infoScroll.textContent.includes('群主授权')"
                +" && ![...infoScroll.querySelectorAll('.ec-info-pair > span:first-child')].some(el=>"
                +"['机器人身份','主动消息','接收消息范围','移除成员','撤回他人消息','@全体成员'].includes(el.textContent))");
        eval("infoScroll.querySelector('[data-manage-group]').scrollIntoView({block:'center'})");
        visible("[data-manage-group]",200,32,80);
        click("[data-manage-group]");
        String state = refreshed ? "'机器人身份管理员','主动消息未开启','接收消息范围仅@机器人'"
                : "'机器人身份群成员','主动消息已开启','接收消息范围全部消息'";
        expect("Group management shows current role, scope and grants",
                "(()=>{const sheet=document.querySelector('.ec-sheet'),rows=[...document.querySelectorAll('.ec-sheet .ec-meta > div')]"
                +".map(el=>el.textContent.replace(/\\s+/g,''));"
                +"return sheet?.querySelector('h3')?.textContent==='群管理' && sheet.querySelector('[data-manage-members]')"
                +" && ["+state+",'移除成员未授权','撤回他人消息已授权','@全体成员已授权'].every(k=>rows.includes(k))})()");
        if (screenshots) capture("group-management");
        click(".ec-sheet [data-cancel]");
        expect("Close management and keep group information", "infoScroll.isConnected && !document.querySelector('.ec-sheet')");
    }

    private void checkGroupInfo(boolean screenshots) throws Exception {
        eval("window.infoScroll=document.querySelector('.ec-info-content');"
                +"window.infoVal=k=>infoScroll.querySelector('[data-id-key='+k+'] .ec-id-value')?.textContent;"
                +"window.accessText=()=>infoScroll.querySelector('[data-group-profile] .ec-status')?.textContent || ''");
        checkGroupManagement(false,screenshots);
        click("[data-group-card]");
        expect("Group and owner IDs, current bot, no invented union ID",
                "infoVal('chat_id')==='G1000010' && infoVal('owner_openid')==='AA71234B8F11EA5D5CD47F0AD27840BE'"
                +" && infoVal('owner_union_openid')==='BC9861FADE40711A72D960AB7453BD08'"
                +" && infoScroll.querySelector('[data-id-key=union_group_openid]').textContent.includes('未获取')"
                +" && infoScroll.textContent.includes('100001：冷曦Elaina')");
        expect("Access modes remain in the group profile",
                "['全量接入','主动接入'].every(k=>accessText().includes(k))"
                +" && infoScroll.querySelectorAll('[data-group-card] .group-status .enabled').length===2");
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
        expect("Explicit update changes IDs and access modes",
                "infoVal('union_group_openid')==='CC32A14513E32D8FB4EF98A3DA51C33C'"
                +" && infoVal('owner_openid')==='DA10EF22AA14D620B5AA8FAF4B20CD89'"
                +" && infoVal('owner_union_openid')==='BB893DFA579C88BA54AF48EAF30E0290'"
                +" && accessText().includes('标准接入') && !accessText().includes('主动接入')"
                +" && infoScroll.querySelectorAll('[data-group-card] .group-status span:not(.enabled)').length===2");
        checkGroupManagement(true,false);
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
                +"const caption=document.querySelector('.ec-draft');caption.textContent='图片回显测试';"
                +"caption.dispatchEvent(new Event('input'))");
        click(".ec-tools [data-act=image]");
        expect("Upload confirmation", "document.querySelector('.ec-sheet .ec-primary') && document.querySelector('.ec-sheet').textContent.includes('fixture.png')");
        eval("App.pickMedia=previousPicker;document.querySelector('.ec-sheet .ec-primary').click();"
                +"window.immediatePhoto=document.querySelector('.ec-log .ec-row:last-child .ec-photo img')?.src.startsWith('data:image/jpeg;base64,')");
        expect("Local thumbnail before response", "immediatePhoto && document.querySelector('.ec-log .ec-row:last-child .ec-photo img')?.naturalWidth>0");
        expect("Photo pending history", "document.querySelector('.ec-log [data-delivery]')?.textContent==='已发送'");
        if (!"media".equals(lastSend.getString("msg_type")) || lastSend.getInt("media_file_type")!=1 || !lastSend.has("file_token"))
            throw new AssertionError("Local photo lost the media attachment");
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

    // Count immediately after each push. Waiting only for the final history would miss a flash of duplicates.
    private void watchSendEcho(String text) throws Exception {
        eval("window.echoCounts=[];window.originalReceive=window.receiveMessages;"
                +"window.receiveMessages=(token,json)=>{originalReceive(token,json);"
                +"const text="+JSONObject.quote(text)+";"
                +"if(typeof json==='string' && JSON.parse(json).some(m=>m.content===text && m.direction==='send'))"
                +"echoCounts.push([...document.querySelectorAll('#pages > :last-child .ec-log .ec-mine .ec-bubble')]"
                +".filter(b=>b.textContent===text).length)}");
    }

    private void checkSendEcho(int sends) throws Exception {
        expect("Each outgoing echo reached the WebView","echoCounts.length>="+sends);
        String counts=eval("echoCounts");
        boolean matched="true".equals(eval("echoCounts.length==="+sends+" && echoCounts.every((count,i)=>count===i+1)"));
        eval("window.receiveMessages=originalReceive;delete window.originalReceive");
        if (!matched) throw new AssertionError("Unexpected outgoing bubble counts after each push: "+counts);
    }

    private void checkSend() throws Exception {
        watchSendEcho("本地回显测试");
        eval("window.sendDemo=t=>{const el=document.querySelector('.ec-draft');el.textContent=t;"
                +"el.dispatchEvent(new Event('input'));document.querySelector('.ec-send').click();"
                +"window.echoNow=document.querySelector('.ec-log .ec-row:last-child [data-delivery]')?.textContent}");
        for (int n=1;n<=2;n++) {
            eval("sendDemo('本地回显测试')");
            expect("Bubble appears before HTTP response","echoNow==='发送中' && !document.querySelector('.ec-draft').textContent");
            if (n==1) expect("An unrelated WebPanel send stays visible while ours is pending",
                    "document.querySelector('.ec-log [data-message*=\"/live-\"] .ec-bubble')?.textContent==='其他设备发出的消息'");
            expect("Successful send pending delayed history", "document.querySelector('.ec-log .ec-row:last-child [data-delivery]')"
                    +"?.textContent==='已发送' && (document.querySelector('.ec-log').textContent.match(/本地回显测试/g)||[]).length==="+n);
        }
        expect("Repeated sends reconciled once each", "!document.querySelector('.ec-log [data-delivery]')"
                +" && (document.querySelector('.ec-log').textContent.match(/本地回显测试/g)||[]).length===2");
        checkSendEcho(2);
        eval("sendDemo('测试发送失败')");
        expect("Failed send restores draft","document.querySelector('.ec-log [data-delivery]')?.textContent==='发送失败'"
                +" && document.querySelector('.ec-draft').textContent==='测试发送失败'"
                +" && document.querySelector('.ec-chat [data-act=format]').dataset.type==='markdown'");
        if (!"markdown".equals(lastSend.getString("msg_type"))) throw new AssertionError("Markdown default not reset for new chat");
    }
    private void checkCosPhotos(boolean screenshots) throws Exception {
        click("#feed .dialog-row[data-key='group.G1000011']");
        String placeholder = ".ec-log .ec-photo[data-act=load-photo][data-image-src]:not([data-image-src*=thumb-])";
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
        visible(first,175,249,251);
        if (screenshots) capture("cos");
        click(first);
        String loaded = ".ec-markdown .ec-photo[data-act=photo] img[src*='on-demand.jpg']";
        expect("Inline COS load retains query, label and requested dimensions",
                "(()=>{const img=document.querySelector(" + JSONObject.quote(loaded) + ");"
                + "return img?.naturalWidth>0 && img.src===" + JSONObject.quote(COS_IMAGE)
                + " && img.alt==='示例' && img.getAttribute('width')==='176' && img.getAttribute('height')==='250'"
                + " && img.offsetWidth===176 && img.offsetHeight===250"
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
        String thumb = ".ec-log .ec-photo[data-image-src*=thumb-]";
        String inline = "(()=>{const photos=[...document.querySelectorAll('"+thumb+"')];"
                + "if(photos.length!==4)return false;const box=photos[0].closest('.ec-bubble');"
                + "const commands=box.querySelectorAll('[data-act=command]');"
                + "return commands.length===4 && box.scrollWidth<=box.clientWidth+5"
                + " && photos[2].offsetTop>photos[0].offsetTop"
                + " && photos.every((el,i)=>{const r=el.getBoundingClientRect(),c=commands[i].getBoundingClientRect();"
                + "return Math.abs(r.width-35)<1 && Math.abs(r.height-35)<1"
                + " && el.offsetTop===photos[i-i%2].offsetTop && c.left>=r.right && c.top<r.bottom && c.bottom>r.top})})()";
        eval("document.querySelector('"+thumb+"').scrollIntoView({block:'center'})");
        expect("Two inline COS thumbnails per line before loading", inline);
        if (screenshots) capture("inline-cos");
        click(thumb);
        expect("Only the selected thumbnail loads", "document.querySelector('"+thumb+" img')?.naturalWidth>0"
                + " && document.querySelectorAll('"+thumb+" img').length===1"
                + " && document.querySelector('"+thumb+" img').offsetWidth===35"
                + " && document.querySelector('"+thumb+" img').offsetHeight===35");
        expect("Thumbnail dimensions and inline commands survive loading", inline);
        if (screenshots) capture("inline-cos-open");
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
                + "return log && log.querySelectorAll('.ec-photo').length===6"
                + " && !/multimedia\\.nt\\.qq\\.com\\.cn|qqbot\\.ugcimg\\.cn|gchat\\.qpic\\.cn|fileid=|rkey=/.test(log.textContent)"
                + " && log.querySelector('[data-act=link]')?.textContent.includes('example.org/hello')})()");
        // Activate the existing lazy images in this detached WebView, without tapping or assigning src.
        eval("document.querySelectorAll('" + photos + "').forEach(img=>img.loading='eager')");
        expect("QQ download preserves signed query and multiple attachments share the same bubble",
                "(()=>{const images=[...document.querySelectorAll('" + photos + "')];"
                + "const find=s=>images.find(img=>img.src===s);"
                + "const one=find('https://qqbot.ugcimg.cn/qqbot/one'), two=find('https://gchat.qpic.cn/gchatpic_new/two');"
                + "const md=find('https://multimedia.nt.qq.com.cn/download?fileid=md&spec=0');"
                + "return images.length===5 && images.every(img=>img.naturalWidth>0 && img.referrerPolicy==='no-referrer')"
                + " && find(" + JSONObject.quote(QQ_DOWNLOAD) + ") && one && two && one.closest('.ec-bubble')===two.closest('.ec-bubble')"
                + " && md?.alt==='示例' && md.getAttribute('width')==='160' && md.getAttribute('height')==='120'"
                + " && md.offsetWidth===160 && md.offsetHeight===120})()");
        if (!imageRequests.contains(QQ_DOWNLOAD)) throw new AssertionError("QQ download query changed");
        String portrait = "https://t.lala.fan/imgs/jltj/%E5%90%BE%E7%8E%8B.jpg";
        expect("Escaped Markdown with dimensions alone keeps its URL and aspect ratio",
                "(()=>{const img=[...document.querySelectorAll('" + photos + "')].find(i=>i.src===" + JSONObject.quote(portrait) + ");"
                + "return img?.alt==='图片' && img.getAttribute('width')==='640' && img.getAttribute('height')==='901'"
                + " && img.offsetWidth>0 && Math.abs(img.offsetWidth*901/640-img.offsetHeight)<2"
                + " && !img.closest('.ec-bubble').textContent.trim()})()");
        if (!imageRequests.contains(portrait)) throw new AssertionError("Missing image request for size-only Markdown");
        expect("Failed QQ media can be retried", "document.querySelector('" + retry + "')?.textContent.includes('重试')");
        click(retry);
        expect("QQ image recovered in place", "document.querySelectorAll('" + photos + "').length===6"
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
        eval("window.pinch=(type,id,x,y=210)=>document.querySelector('.ec-preview').dispatchEvent(new PointerEvent(type,"
                +" {pointerType:'touch',pointerId:id,isPrimary:id===1,button:0,bubbles:true,clientX:x,clientY:y}));"
                +"pinch('pointerdown',1,115);pinch('pointerdown',2,185);pinch('pointermove',1,45);pinch('pointermove',2,255)");
        expect("Pinch triples image size without navigation","document.querySelector('.ec-preview.zoomed output')?.textContent==='300%'"
                +" && !document.querySelector('.chat-sliding')");
        eval("pinch('pointerup',2,255);pinch('pointermove',1,245);pinch('pointerup',1,245);document.querySelector('.ec-preview').click()");
        expect("Panning stays in preview without dismissing","document.querySelector('.ec-preview.zoomed') && !document.querySelector('.chat-shade')");
        eval("pinch('pointerdown',1,35);pinch('pointerdown',2,275);pinch('pointermove',1,144);pinch('pointermove',2,151);"
                +"pinch('pointerup',2,151);pinch('pointerup',1,144)");
        expect("Pinch back to fitted size","document.querySelector('.ec-preview:not(.zoomed) output')?.hidden");
        eval("pinch('pointerdown',1,130);pinch('pointerup',1,130)");
        click(".ec-preview");
        expect("QQ preview returns to chat", "!document.querySelector('.ec-preview') && document.querySelector("
                + JSONObject.quote(first) + ")?.naturalWidth>0");
        checkGroupFiles(screenshots);
        click(".ec-toolbar [data-act=back]");
        feed("冷曦Elaina");
    }

    private void checkGroupFiles(boolean screenshots) throws Exception {
        eval("document.querySelector('.ec-scroll').scrollTop=document.querySelector('.ec-scroll').scrollHeight");
        expect("Group files from legacy history and compact multi-file messages",
                "(()=>{const cards=[...document.querySelectorAll('.ec-log .ec-group-file')];"
                +"return cards.map(f=>f.querySelector('.ec-file-title').textContent).join(',')==='SVID_20261106_102422_1.mp4,风景.PNG,base.apk.1,会议录音.WAV'"
                +" && cards[0].querySelector('.ec-file-size').textContent==='8.35 MB'"
                +" && getComputedStyle(cards[0].querySelector('.ec-file-size')).textAlign==='left'"
                +" && cards.every(f=>f.querySelector('.ec-file-tag').textContent==='群文件' && f.querySelector('.ec-file-save')"
                +" && !/ftn_handler|到期|\\[群文件\\]|\\[消息\\]/.test(f.closest('.ec-bubble').textContent)"
                +" && f.getBoundingClientRect().right<=innerWidth && f.getBoundingClientRect().left>=0)})()");
        eval("document.querySelector('.ec-scroll').scrollTop=document.querySelector('.ec-scroll').scrollHeight");
        if (screenshots) capture("group-files");
        if (requestedFileVideo || requestedFileAudio || imageRequests.contains(FILE_PHOTO) || groupDownload!=null)
            throw new AssertionError("Group file fetched before tapping");
        String video=".ec-file-card[aria-label^='播放视频']";
        click(video);
        expect("Group file video plays in the app", "document.querySelector('.ec-player video')?.currentTime>0");
        if (!requestedFileVideo) throw new AssertionError("Signed file URL changed");
        click(".ec-video-close");
        click(".ec-file-card[aria-label^='预览图片']");
        expect("Group file image opens in zoom viewer", "document.querySelector('.ec-preview img')?.src==="
                + JSONObject.quote(FILE_PHOTO)+" && document.querySelector('.ec-preview img').naturalWidth>0");
        click(".ec-preview");
        if (groupDownload!=null) throw new AssertionError("Preview started a save");
        click(video+" + .ec-file-save");
        expect("Video download finishes without opening the player again",
                "!document.querySelector('.ec-file-save[aria-busy],.ec-player,.ec-preview') && document.querySelector('.ec-file-title').textContent.endsWith('.mp4')");
        if (groupDownload==null || !FILE_VIDEO.equals(groupDownload.getString("url")) || groupDownload.getLong("size")!=8760562)
            throw new AssertionError("Wrong video selected");
        click(".ec-file-card[aria-label^='预览图片'] + .ec-file-save");
        expect("Photo save is independent of preview", "!document.querySelector('.ec-file-save[aria-busy],.ec-preview')");
        if (!FILE_PHOTO.equals(groupDownload.getString("url"))) throw new AssertionError("Wrong image selected");
        click(".ec-file-card[aria-label^='查看文件']");
        expect("Other files show details without opening an external app",
                "document.querySelector('.ec-sheet [data-save]') && document.querySelector('.ec-sheet').textContent.includes('base.apk.1')");
        click(".ec-sheet [data-cancel]");
        click(".ec-file-card[aria-label^='查看文件'] + .ec-file-save");
        expect("Generic file download finishes", "!document.querySelector('.ec-file-save[aria-busy]')");
        if (!"base.apk.1".equals(groupDownload.getString("filename"))) throw new AssertionError("Wrong file selected");
        String sound=".ec-file-card[aria-label$='会议录音.WAV']";
        click(sound+" + .ec-file-save");
        expect("Audio download leaves playback idle","!document.querySelector('.ec-file-save[aria-busy],.ec-group-file audio')");
        if (requestedFileAudio || !FILE_AUDIO.equals(groupDownload.getString("url"))
                || !"会议录音.WAV".equals(groupDownload.getString("filename"))) throw new AssertionError("Wrong audio download");
        groupDownload=null;
        click(sound);
        expect("Play a group file directly without leaving the chat",
                "document.querySelector('.ec-group-file audio')?.currentTime>0 && document.querySelector('.ec-file-card[aria-pressed=true] + .ec-file-save')");
        if (screenshots) capture("group-audio");
        click(sound);
        expect("Pause group audio from its card",
                "document.querySelector('.ec-group-file audio').paused && document.querySelector('.ec-file-card[aria-pressed=false]')");
        eval("window.audioPosition=document.querySelector('.ec-group-file audio').currentTime");
        click(sound);
        expect("Resume without restarting or adding a second player",
                "document.querySelectorAll('.ec-group-file audio').length===1 && document.querySelector('.ec-group-file audio').currentTime>audioPosition");
        eval("ElainaVoice.stop()");
        expect("Background and voice playback pause group audio", "document.querySelector('.ec-group-file audio').paused");
        if (!requestedFileAudio || groupDownload!=null) throw new AssertionError("Audio preview must not download");
        expect("Audio extension from filename or fallback query parameter",
                "['Mp3','m4a','aac','wav','ogg','opus','FLAC'].every(ext=>ElainaGroupFiles.read([{content_type:'file',"
                +"url:'https://njc-download.ftn.qq.com/ftn_handler/sample?fname=test.'+ext}])[0].kind==='audio')");
        expect("Only top-level files are cards, filename fallback and unavailable links are safe",
                "(()=>{const files=ElainaGroupFiles.read([null,{content_type:'image/png'},"
                +"{content_type:'file',url:'https://njc-download.ftn.qq.com/ftn_handler/test?fname=a.MP4'},"
                +"{content_type:'file',url:'https://example.org/test',filename:'<img src=x>.zip'}]);"
                +"const el=document.createElement('div');el.innerHTML='<div class=ec-bubble><blockquote>引用</blockquote>[群文件]</div>';"
                +"ElainaGroupFiles.append(el,files);return files.length===2 && files[0].kind==='video' && !files[1].url"
                +" && !el.querySelector('img') && !el.textContent.includes('[群文件]') && el.textContent.includes('引用')"
                +" && el.querySelector('.ec-file-save:disabled')})()");
        android.content.Context context=runner.getTargetContext();
        File temp=File.createTempFile("group-file-",".bin",context.getCacheDir());
        byte[] bytes=new byte[65539];
        bytes[65538]=17;
        try {
            GroupFile.write(context.getContentResolver(),Uri.fromFile(temp),new ByteArrayInputStream(bytes),bytes.length);
            if (!java.util.Arrays.equals(bytes,java.nio.file.Files.readAllBytes(temp.toPath())))
                throw new AssertionError("Group file bytes changed");
            try {
                GroupFile.write(context.getContentResolver(),Uri.fromFile(temp),new ByteArrayInputStream(bytes),bytes.length+1);
                throw new AssertionError("Truncated group file accepted");
            } catch (IOException expected) {
                if (temp.length()!=0) throw new AssertionError("Partial file was not cleared");
            }
        } finally { temp.delete(); }
    }

    private void checkPrivateSwipe() throws Exception {
        click("#feed .msg-search");
        click(".search-page .contact-main[data-key='user.U1000010']");
        expect("Private conversation above search", "document.querySelector('.ec-log .ec-bubble')");
        eval("(()=>{const field=document.querySelector('.ec-draft');field.focus();document.execCommand('insertText',false,'@杰')})()");
        expect("Private @ stays ordinary text","!document.querySelector('.ec-at-picker,.ec-draft-mention')"
                +" && document.querySelector('.ec-draft').textContent==='@杰'");
        fill(".ec-draft","");
        eval("window.chatPointer=(type,x,y,selector='.ec-scroll',primary=true)=>document.querySelector(selector)"
                + ".dispatchEvent(new PointerEvent(type,{pointerType:'touch',pointerId:primary?31:32,isPrimary:primary,"
                + "button:0,bubbles:true,clientX:x,clientY:y}))");
        for (String gesture : new String[]{
                "chatPointer('pointerdown',70,150);chatPointer('pointermove',62,210);chatPointer('pointermove',280,230)",
                "chatPointer('pointerdown',210,150);chatPointer('pointermove',20,145)",
                "chatPointer('pointerdown',40,200,'.ec-draft');chatPointer('pointermove',230,200,'.ec-draft')"}) {
            eval(gesture+";chatPointer('pointerup',240,210)");
            expect("Vertical scrolling, left drags and editing stay in chat",
                    "document.querySelector('.ec-chat') && !document.querySelector('.chat-sliding')");
        }
        eval("chatPointer('pointerdown',30,200);chatPointer('pointermove',245,201);"
                + "chatPointer('pointerdown',290,200,'.ec-scroll',false);chatPointer('pointerup',245,201)");
        expect("A second finger cancels the swipe","!document.querySelector('.chat-sliding') && document.querySelector('.ec-chat')");
        eval("window.departing=document.querySelector('#pages .layer:last-child');window.keptFeed=document.querySelector('#feed');"
                +"chatPointer('pointerdown',50,200);chatPointer('pointermove',260,201);chatPointer('pointerup',260,201)");
        expect("Swipe bypasses search and restores the home page","!document.querySelector('#pages .layer,.chat-shade')"
                + " && document.querySelector('#feed .dialog-row') && !document.querySelector('#home').style.transform"
                + " && !departing.isConnected && departing.style.transform && keptFeed===document.querySelector('#feed')");
        eval("window.swipePage=sel=>{chatPointer('pointerdown',35,205,sel);chatPointer('pointermove',263,207,sel);"
                +"chatPointer('pointerup',263,207,sel)}");
        click(".nav [data-idx='2']");
        click(".top-plus");
        eval("swipePage('.sheet')");
        expect("Swipe only dismisses the active sheet","!document.querySelector('#pages .layer') && document.querySelector('.nav .current[data-idx=\"2\"]')");
        eval("swipePage('#home .top');window.swipeFeed=document.querySelector('#preview-feed')||document.querySelector('#feed')");
        expect("Secondary tab reuses the visible message list","document.querySelector('#feed .dialog-row')"
                +" && swipeFeed===document.querySelector('#feed') && !document.querySelector('.home-preview,.slide-front')");
        click("#feed .msg-search");
        eval("swipePage('.search-page .scroll');window.immediateTap=(()=>{const sel='#home .top-plus',"
                +"b=document.querySelector(sel),r=b.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;"
                +"if(!b.contains(document.elementFromPoint(x,y)))return false;"
                +"chatPointer('pointerdown',x,y,sel);chatPointer('pointerup',x,y,sel);b.click();return true})()");
        expect("First tap during the return animation opens the requested menu",
                "immediateTap && document.querySelector('.sheet') && !document.querySelector('.search-page,.chat-shade,.slide-front')");
        eval("App.back();delete window.departing;delete window.keptFeed;delete window.swipeFeed");
    }

    private void checkBotMentions(boolean screenshots) throws Exception {
        String chat = "#feed .dialog-row[data-key='group.G1000016']";
        expect("Group preview uses the active bot name", "document.querySelector("+JSONObject.quote(chat)+")?.textContent.includes('@冷曦Elaina 查询积分')");
        click(chat);
        expect("Profile, union, cached group and old virtual mentions", "(()=>{"
                + "const labels=[...document.querySelectorAll('.ec-log [data-act=mention]')];"
                + "return labels.slice(1).map(el=>el.textContent).join(',')==='@冷曦Elaina,@冷曦Elaina,@OTHERBOT,@冷曦Elaina,@江山雾笼烟雨瑶,@冷曦Elaina,@冷曦Elaina,@冷曦Elaina'"
                + " && labels[7].dataset.value==='16BD900000000000000000000000C68F'"
                + " && document.querySelector('.ec-bubble > blockquote')?.textContent.includes('@冷曦Elaina 余额')})()");
        eval("Object.defineProperty(document,'hidden',{value:false,configurable:true});"
                + "document.dispatchEvent(new Event('visibilitychange'));delete document.hidden");
        expect("A newly learned alias updates an unchanged row",
                "document.querySelector('[data-value=LATE100001]')?.textContent==='@冷曦Elaina'");
        expect("No guess for ambiguous, malformed or unrelated events",
                "(()=>{const check=(mentions,group_id='G')=>ElainaRich.botMentions({mentions,group_id},'<@other> <@user>','G').length===0;"
                + "return check([{is_you:true}]) && check([{bot:true,id:'other'}]) && check([{is_you:'true',id:'other'}])"
                + " && check([{is_you:true,id:'other'}],'other-group') && !ElainaRich.botMentions('{','<@other>','G').length})()");
        if (screenshots) capture("bot-mention");
        click(".ec-log .ec-bubble > blockquote > button");
        expect("A text-only quote never guesses the target from matching text",
                "document.querySelector('#toast').textContent.includes('无法定位') && !document.querySelector('.ec-located,.ec-sheet')");
        click(".ec-log [data-act=mention][data-value=LATE100001]");
        expect("The active bot has no private chat action",
                "document.querySelector('.ec-profile .ec-meta') && !document.querySelector('.ec-profile [data-private-chat]')");
        eval("App.back()");
        click(".ec-toolbar [data-act=back]");
    }

    private void checkRichChat(boolean screenshots) throws Exception {
        expect("Markdown photo", "document.querySelector('.ec-markdown .ec-photo img')?.src"
                + ".endsWith('/api/media/0123456789abcdef0123456789abcdef.jpg')");
        expect("Rich quote and mention", "document.querySelector('.ec-markdown strong')?.textContent==='中野三玖'"
                + " && document.querySelector('.ec-markdown blockquote')?.textContent.includes('消耗10积分')"
                + " && !document.querySelector('.ec-log').textContent.includes('<@U1000010>')");
        expect("Inline links and QQ commands", "document.querySelector('.ec-markdown [data-act=link]')?.textContent.includes('聊天群')"
                + " && document.querySelector('.ec-markdown [data-act=command]')?.textContent.includes('五等分的花嫁')");
        expect("Labels remain visible without raw actions", "(()=>{const k=[...document.querySelectorAll('.ec-keyboard')]"
                + ".find(el=>el.textContent.includes('签到'));return k && k.getBoundingClientRect().height>0"
                + " && k.children.length===1 && k.firstElementChild.children.length===5"
                + " && new Set([...k.querySelectorAll('button')].map(b=>b.offsetTop)).size===1"
                + " && ['🔖签到','🎲换','✨拓展','收藏','返回'].every(s=>k.textContent.includes(s))"
                + " && !k.querySelector('[data-act=command],[data-act=link]')"
                + " && !document.querySelector('.ec-log').textContent.includes('[keyboard]')})()");
        expect("Label-only keyboard respects plugin rows", "(()=>{const k=[...document.querySelectorAll('.ec-keyboard')]"
                + ".find(el=>el.textContent.includes('查看评论'));if(!k || k.children.length!==2)return false;"
                + "const [a,b]=k.children;return a.children.length===3 && b.children.length===2"
                + " && a.textContent==='✅按下✏️评论❌不按' && b.textContent==='📖查看评论🎀群友老婆'"
                + " && b.offsetTop>a.offsetTop && [a,b].every(row=>row.scrollWidth<=row.clientWidth+1"
                + " && new Set([...row.children].map(key=>key.offsetTop)).size===1)})()");
        if (screenshots) {
            eval("[...document.querySelectorAll('.ec-row')].find(el=>el.textContent.includes('查看评论')).scrollIntoView({block:'center'})");
            capture("keyboard-rows");
        }
        checkingDraft = true;
        click(".ec-markdown [data-act=command]");
        expect("Inline command is a draft", "document.querySelector('.ec-draft').textContent==='老婆列表'"
                + " && !document.querySelector('.ec-send').disabled");
        String clear = "(()=>{const input=document.querySelector('.ec-draft');input.blur();input.textContent='';"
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
        expect("Keyboard enter action only fills a draft", "document.querySelector('.ec-draft').textContent==='查询积分'"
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

    private void checkRoleBadges(String area, String name) throws Exception {
        expect("Role badges precede nicknames in "+area,
                "(()=>{const valid=(role,label,color)=>{"
                +"const badge=document.querySelector('"+area+" .ec-role.'+role),nick=badge?.nextElementSibling;"
                +"if(!nick?.matches('"+name+"') || badge.textContent!==label) return false;"
                +"const style=getComputedStyle(badge),b=badge.getBoundingClientRect(),n=nick.getBoundingClientRect();"
                +"return style.backgroundColor===color && style.color==='rgb(255, 255, 255)'"
                +" && b.width>b.height && b.right<n.left && Math.abs(b.top+b.height/2-n.top-n.height/2)<2};"
                +"return valid('owner','群主','rgb(255, 197, 46)') && valid('admin','管理员','rgb(80, 214, 200)')})()");
        expect("Only the bot admin has an icon immediately after its name in "+area,
                "(()=>{const icon=document.querySelector('"+area+" .ec-role.admin + "+name+" + svg.ec-bot-badge');"
                +"if(!icon || icon.getAttribute('aria-label')!=='机器人' || document.querySelector('"+area+" .owner ~ .ec-bot-badge')) return false;"
                +"const nick=icon.previousElementSibling,r=icon.getBoundingClientRect(),n=nick.getBoundingClientRect();"
                +"return getComputedStyle(icon).color==='rgb(0, 133, 255)' && r.width>0 && r.left>=n.right"
                +" && r.left-n.right<r.width && Math.abs(r.top+r.height/2-n.top-n.height/2)<2})()");
    }

    private void checkMentionPicker(boolean screenshots) throws Exception {
        click("#feed .dialog-row[data-key='group.G1000015']");
        expect("Group history ready for picker","document.querySelector('.ec-log .ec-bubble')");
        checkRoleBadges(".ec-log .ec-name",".ec-nick");
        expect("Own group messages and incoming bots both show icons",
                "document.querySelector('.ec-log .ec-mine .ec-nick + .ec-bot-badge')"
                +" && [...document.querySelectorAll('.ec-log .ec-nick')].some(n=>n.textContent==='晚风' && n.nextElementSibling?.matches('.ec-bot-badge'))"
                +" && ![...document.querySelectorAll('.ec-log .ec-nick')].some(n=>n.textContent==='江山雾笼烟雨瑶' && n.nextElementSibling)");
        String field=".ec-draft";
        eval("window.atBox=document.querySelector('.ec-draft');window.typeAt=text=>document.execCommand('insertText',false,text);"
                +"atBox.focus();typeAt('@')");
        expect("Typing @ lists members without losing focus","document.activeElement===atBox && atBox.textContent==='@'"
                +" && document.querySelectorAll('.ec-at-list [data-at-index]').length>=8"
                +" && document.querySelector('.ec-at-list .admin') && document.querySelector('.ec-at-list .owner')");
        String roleOrder = "document.querySelector('.ec-at-list button:first-child .owner')"
                +" && document.querySelector('.ec-at-list button:nth-child(2) .admin')"
                +" && !document.querySelector('.ec-at-list button:nth-child(n+3) :is(.owner,.admin)')";
        expect("Owner and admin from beyond the first 50 precede ordinary members",
                "document.querySelector('.ec-at-list').childElementCount===50 && "+roleOrder);
        checkRoleBadges(".ec-at-list",".cut");
        expect("Long names truncate before the robot icon","(()=>{const n=document.querySelector('.ec-at-list .admin + .cut'),old=n.textContent;"
                +"try{n.textContent=old.repeat(20);const r=n.nextElementSibling.getBoundingClientRect();"
                +"return n.scrollWidth>n.clientWidth && r.width>0 && r.right<=n.parentElement.getBoundingClientRect().right}"
                +"finally{n.textContent=old}})()");
        if(screenshots) {
            eval("document.querySelector('.ec-at-picker section').getAnimations().forEach(a=>a.finish())");
            capture("mention-picker");
        }
        eval("window.atList=document.querySelector('.ec-at-list');atList.scrollTop=atList.scrollHeight");
        expect("Scrolling loads all remaining members","atList.childElementCount===parseInt(document.querySelector('.ec-at-picker header span').textContent)");
        expect("Paging preserves role order and numeric nickname order within ordinary members",roleOrder
                +" && atList.textContent.indexOf('群友2')>=0 && atList.textContent.indexOf('群友2')<atList.textContent.indexOf('群友10')");
        eval("typeAt('U100001')");
        expect("Matching members keep the same role order","atList.childElementCount===8 && "+roleOrder);
        eval("for(let i=0;i<7;i++)document.execCommand('delete')");
        expect("Clearing the filter restores the first page","atBox.textContent==='@' && atList.childElementCount===50 && "+roleOrder);
        eval("atBox.dispatchEvent(new CompositionEvent('compositionstart'));typeAt('杰');"
                +"atBox.dispatchEvent(new CompositionEvent('compositionend'))");
        expect("Chinese IME narrows to a single member","document.querySelectorAll('[data-at-index]').length===1"
                +" && document.querySelector('[data-at-index]').textContent.includes('杰宝软糖喵') && document.activeElement===atBox");
        expectAvatar("[data-at-index]", "member+1/5");
        if(screenshots) capture("mention-filter");
        lastSend=null;
        click(".ec-send");
        expect("Sending a matching query without selection keeps it literal","!atBox.textContent && !document.querySelector('.ec-at-picker,[data-delivery]')"
                +" && document.querySelector('.ec-log').textContent.includes('@杰')");
        if(lastSend==null || !"@杰".equals(lastSend.getString("content"))) throw new AssertionError("Unexpected implicit mention: "+lastSend);
        eval("atBox.focus();typeAt('@未匹配');");
        expect("No match does not edit the draft","document.querySelector('.ec-at-list')?.textContent.includes('没有匹配')");
        eval("App.back()");
        expect("Back only closes picker","atBox.isConnected && !document.querySelector('.ec-at-picker') && atBox.textContent==='@未匹配'");
        eval("typeAt('继续打字')");
        expect("Dismissed query stays plain","!document.querySelector('.ec-at-picker') && atBox.textContent==='@未匹配继续打字'");
        eval("typeAt('＠晚风')");
        expect("Full-width @ starts a fresh query","document.querySelectorAll('[data-at-index]').length===1"
                +" && document.querySelector('[data-at-index]').textContent.includes('晚风')");
        click("[data-at-cancel]");
        expect("Cancel preserves full-width text","atBox.textContent==='@未匹配继续打字＠晚风' && !document.querySelector('.ec-at-picker')");
        eval("typeAt('@');swipePage('.ec-at-picker')");
        expect("Swiping the member list leaves the chat and draft open","atBox.isConnected && atBox.textContent.endsWith('@')"
                +" && !document.querySelector('.ec-at-picker,.chat-shade')");
        fill(field,"前后");
        eval("atBox.focus();getSelection().collapse(atBox.firstChild,1);typeAt('@杰')");
        expect("Query at caret excludes trailing text","document.querySelectorAll('[data-at-index]').length===1");
        click("[data-at-index]");
        expect("Selection replaces only the query","atBox.textContent==='前@杰宝软糖喵后' && !document.querySelector('.ec-at-picker')"
                +" && document.activeElement===atBox && atBox.querySelector('.ec-draft-mention')?.dataset.mention==='<@U1000011>'");
        eval("typeAt('和@晚风')");
        expect("Another query after the chip","document.querySelectorAll('[data-at-index]').length===1"
                +" && document.querySelector('[data-at-index]').textContent.includes('晚风')");
        click("[data-at-index]");
        expect("Two different chips surrounded by text","atBox.querySelectorAll('.ec-draft-mention').length===2"
                +" && atBox.textContent==='前@杰宝软糖喵和@晚风后'");
        if(screenshots) capture("mention-selected");
        lastSend=null;
        click(".ec-send");
        expect("Two chips delivered","!atBox.textContent && !document.querySelector('[data-delivery]')");
        if(lastSend==null || !"前<@U1000011>和<@U1000013>后".equals(lastSend.getString("content")))
            throw new AssertionError("Selected IDs were not preserved: "+lastSend);
        eval("atBox.focus();typeAt('@');document.execCommand('delete')");
        expect("Backspace cancels lookup","!document.querySelector('.ec-at-picker') && !atBox.textContent");
        click(".ec-toolbar [data-act=back]");
    }

    private void checkMessageActions(boolean screenshots) throws Exception {
        click("#feed .dialog-row[data-key='group.G1000015']");
        expect("Moderator test conversation", "document.querySelector('.ec-log')?.textContent.includes('可以直接引用这条消息吗？')");
        expectAvatar(".ec-log .ec-row", "member+2/5");
        eval("window.startHold=(text,avatar=false)=>{const bubble=[...document.querySelectorAll('.ec-log .ec-bubble')].find(e=>e.textContent===text);"
                +"const b=avatar?bubble.closest('.ec-row').querySelector('.face'):bubble;"
                +"b.scrollIntoView({block:'center'});b.closest('.ec-scroll').dispatchEvent(new Event('scroll'));const r=b.getBoundingClientRect();"
                +"window.heldClick=()=>b.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,detail:1}));"
                +"window.heldPointer=(type,dy=0)=>b.dispatchEvent(new PointerEvent(type,{bubbles:true,isPrimary:true,"
                +"pointerId:21,pointerType:'touch',button:0,clientX:r.x+r.width/2,clientY:r.y+r.height/2+dy}));"
                +"heldPointer('pointerdown')}");
        String text="可以直接引用这条消息吗？";
        checkingDraft=true;
        fill(".ec-draft","你好 ，收到啦");
        String avatar="startHold('"+text+"',true);";
        String draft="document.querySelector('.ec-draft')";
        eval("window.box="+draft+";box.focus();getSelection().collapse(box.firstChild,3);"+avatar+"heldPointer('pointermove',25)");
        Thread.sleep(570);
        eval("heldPointer('pointerup')");
        expect("Avatar swipe preserves draft",draft+".textContent==='你好 ，收到啦'");
        eval(avatar);
        expect("Hold inserts one indivisible nickname at caret",draft+".textContent==='你好 @江山雾笼烟雨瑶，收到啦'"
                +" && box.querySelector('.ec-draft-mention[contenteditable=false]')?.dataset.mention==='<@U1000010>'");
        eval("heldPointer('pointerup');heldClick()");
        expect("Release keeps the draft ready without opening a sheet","getSelection().isCollapsed && getSelection().focusNode===box"
                +" && box.childNodes[getSelection().focusOffset-1]?.classList?.contains('ec-draft-mention')"
                +" && !document.querySelector('.ec-send').disabled && !document.querySelector('.ec-sheet,.ec-action-layer')");
        if (screenshots) capture("avatar-mention");
        for (String format : new String[]{"text","markdown"}) {
            click(".ec-tools [data-act=format]");
            click(".ec-sheet [data-format="+format+"]");
            expect("Mention survives format switch to "+format, draft+".textContent==='你好 @江山雾笼烟雨瑶，收到啦'"
                    +" && document.querySelector('.ec-tools [data-act=format][data-type="+format+"] svg circle')"
                    +" && !document.querySelector('.ec-send').disabled && !document.querySelector('.ec-sheet')");
        }
        eval("box.focus();getSelection().collapse(box,2);document.execCommand('delete')");
        expect("A single backspace removes the entire mention","box.textContent==='你好 ，收到啦' && !box.querySelector('.ec-draft-mention')");
        eval(draft+".blur();"+avatar+"heldPointer('pointerup');window.groupY=document.querySelector('.ec-scroll').scrollTop;heldClick()");
        expectMemberMenu("U1000010");
        expect("Avatar menu keeps all permitted moderation actions",
                "['mute','unmute','remove-member','blacklist'].every(key=>document.querySelector('.ec-profile [data-'+key+']'))");
        if (screenshots) capture("member-actions");
        click(".ec-profile [data-private-chat]");
        expect("Choosing private chat opens a separate composer",
                "document.querySelectorAll('.ec-chat').length===2 && !document.querySelector('.ec-profile')"
                +" && document.querySelector('#pages > :last-child .ec-title span')?.textContent==='江山雾笼烟雨瑶'"
                +" && !document.querySelector('#pages > :last-child .ec-draft').textContent"
                +" && document.querySelector('#pages > :last-child .ec-log').textContent.includes('你好，冷曦Elaina')");
        if (screenshots) capture("avatar-private");
        eval("swipePage('#pages > :last-child .ec-scroll')");
        expect("Swiping back restores the same group, draft and reading position",
                "document.querySelectorAll('.ec-chat').length===1 && box.isConnected && box.textContent==='你好 ，收到啦'"
                +" && Math.abs(document.querySelector('.ec-scroll').scrollTop-groupY)<2");
        eval("[...document.querySelectorAll('.ec-log .ec-bubble')].find(e=>e.textContent==='"+text+"')"
                +".closest('.ec-row').querySelector('.ec-nick').click()");
        expectMemberMenu("U1000010");
        click(".ec-profile [data-cancel]");
        expect("Dismissing member actions stays in the group",
                "!document.querySelector('.ec-profile') && document.querySelectorAll('.ec-chat').length===1 && box.textContent==='你好 ，收到啦'");
        fill(".ec-draft","");
        eval("startHold('长按消息就能看到菜单',true)");
        Thread.sleep(570);
        eval("heldPointer('pointerup')");
        expect("Own avatar does not mention the recipient","!"+draft+".textContent && !document.querySelector('.ec-action-layer')");
        int beforeKeyboard=keyboardRequests;
        eval("box.blur();"+avatar);
        expect("Hold focuses an inactive composer","box.querySelector('.ec-draft-mention') && document.activeElement===box"
                +" && !document.querySelector('.ec-at-picker')");
        eval("box.blur();heldPointer('pointerup')");
        expect("Release restores focus after native context menu blur","document.activeElement===box"
                +" && box.querySelectorAll('.ec-draft-mention').length===1 && getSelection().isCollapsed");
        if(keyboardRequests!=beforeKeyboard+1) throw new AssertionError("Avatar hold did not request the keyboard");
        eval("window.lineHeight=parseFloat(getComputedStyle(box).lineHeight);window.oneLine=box.offsetHeight;"
                +"window.enterKey=(type,more={})=>box.dispatchEvent(new KeyboardEvent(type,{key:'Enter',cancelable:true,...more}));"
                +"window.breakInput=kind=>box.dispatchEvent(new InputEvent('beforeinput',{inputType:kind,cancelable:true}));"
                +"enterKey('keydown',{isComposing:true});enterKey('keyup')");
        expect("IME confirmation keeps the draft on one line","box.offsetHeight===oneLine && !box.textContent.includes('\\n')");
        eval("enterKey('keydown');breakInput('insertParagraph');breakInput('insertLineBreak');enterKey('keyup')");
        expect("One Enter adds exactly one visual line","box.textContent==='@江山雾笼烟雨瑶\\n' && Math.abs(box.offsetHeight-oneLine-lineHeight)<2");
        eval("document.execCommand('insertText',false,'第二行');breakInput('insertLineBreak');document.execCommand('insertText',false,'第三行')");
        expect("Soft keyboard adds one further line","box.textContent==='@江山雾笼烟雨瑶\\n第二行\\n第三行'"
                +" && Math.abs(box.offsetHeight-oneLine-2*lineHeight)<2");
        if (screenshots) capture("mention-lines");
        checkingDraft=false;
        lastSend=null;
        holdBubble(text);
        click(".ec-action-menu [data-action=quote]");
        click(".ec-send");
        expect("Mention submitted and draft cleared","!box.textContent && !document.querySelector('.ec-log [data-delivery]')"
                +" && document.querySelector('.ec-log').textContent.includes('第三行')");
        if (lastSend==null || !"<@U1000010>\n第二行\n第三行".equals(lastSend.getString("content")))
            throw new AssertionError("Mention or newline payload mismatch: "+lastSend);
        if (lastSend.optString("quote_message_id").isEmpty()) throw new AssertionError("Missing message ID fallback");
        String sentQuote = "document.querySelector('.ec-log .ec-row:last-child .ec-bubble > blockquote')?.textContent";
        expect("Local quote survives history without raw logs", sentQuote+".includes('"+text+"')");
        eval("startHold('"+text+"');heldPointer('pointermove',25)");
        Thread.sleep(570);
        expect("Swipe cancels hold","!document.querySelector('.ec-action-layer')");
        eval("heldPointer('pointerup')");
        holdBubble(text);
        expect("Five administrator actions", "document.querySelector('.ec-action-menu').dataset.keys==='copy,quote,recall,manage,more'");
        visible(".ec-action-menu [data-action=manage]",38,35,82);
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
                +" && document.querySelector('.ec-quote').textContent.includes('"+text+"') && !document.querySelector('.ec-draft').textContent");
        click("[data-act=unquote]");
        for (String protectedText : new String[]{"今天讨论一下消息回复","大家可以在群里试一下","已开启自动回复","长按消息就能看到菜单"}) {
            holdBubble(protectedText);
            expect("No management for protected or own messages","!document.querySelector('.ec-action-menu [data-action=manage]')");
            eval("App.back()");
        }
        holdBubble(text);
        click(".ec-action-menu [data-action=manage]");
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
        click(".ec-moderation [data-unmute]");
        expect("Unmute confirmation identifies the member","document.querySelector('[data-confirm]')?.textContent==='确认解除禁言'"
                +" && document.querySelector('[data-confirm]').closest('.ec-sheet').textContent.includes('U1000010')");
        click("[data-confirm]");
        expect("Unmute the same member","document.querySelector('.ec-moderation [data-status]')?.textContent==='已解除禁言'");
        click(".ec-moderation [data-blacklist]");
        expect("Block confirmation identifies this group and member", "document.querySelector('[data-confirm]')?.textContent==='确认拉黑'"
                +" && document.querySelector('[data-confirm]').closest('.ec-sheet').textContent.includes('U1000010')"
                +" && document.querySelector('[data-confirm]').closest('.ec-sheet').textContent.includes('本群黑名单')");
        if (screenshots) capture("member-blacklist");
        eval("App.back()");
        click(".ec-moderation [data-blacklist]");
        click("[data-confirm]");
        expect("Blacklist does not remove the member","document.querySelector('[data-blacklist]')?.disabled"
                +" && document.querySelector('.ec-moderation [data-status]')?.textContent.includes('已加入本群黑名单')"
                +" && document.querySelector('[data-remove-member]') && document.querySelector('.ec-title').textContent.includes('(949)')");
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
        expect("Recall also hides the quoted text",sentQuote+".includes('[原消息已撤回]')");
        click(".ec-log .ec-row:last-child blockquote > button");
        expect("Recalled target stays hidden", "document.querySelector('#toast').textContent==='原消息已撤回'"
                +" && !document.querySelector('.ec-located,.ec-sheet')");
        click(".ec-toolbar [data-act=menu]");
        String topMembers = "'U1000012,U1000011,U1000010'";
        expect("Owner and admin precede members in the 15 previews",
                "[...document.querySelectorAll('[data-preview-member]')].slice(0,3).map(el=>el.dataset.previewMember).join(',')==="+topMembers);
        expect("Group preview labels the bot after its nickname",
                "document.querySelector('[data-preview-member=U1000011] .cut + .ec-bot-badge')");
        expectAvatar("[data-preview-member=U1000011]", "member+1/5");
        click("[data-preview-member=U1000011] .face");
        expectMemberMenu("U1000011");
        expect("Profile title keeps the robot icon","document.querySelector('.ec-profile h3 .ec-bot-badge')");
        expect("Administrator profile offers private chat without moderation","!document.querySelector('.ec-profile [data-mute]')");
        click(".ec-profile [data-private-chat]");
        expect("Preview avatar selects the right member",
                "document.querySelector('#pages > :last-child .ec-title span')?.textContent==='杰宝软糖喵'");
        eval("App.back()");
        expect("Back restores group details","document.querySelector('#pages > :last-child.ec-group-details')");
        click("[data-manage-group]");
        click("[data-group-blacklist]");
        click("[data-unblacklist=U1000010]");
        expect("Unblock has its own confirmation", "document.querySelector('[data-confirm]')?.textContent==='确认解除拉黑'");
        click("[data-confirm]");
        expect("Empty blacklist after unblock", "document.querySelector('.ec-members')?.textContent==='本群黑名单为空'");
        eval("App.back();App.back()");
        click("[data-members]");
        String order="[...document.querySelectorAll('.ec-members [data-member]')].slice(0,3).map(el=>el.dataset.member).join(',')==="+topMembers;
        expect("Role sort precedes pagination", "document.querySelectorAll('.ec-members [data-member]').length===50 && "+order);
        expectAvatar("[data-member=U1000010]", "member+0/5");
        checkRoleBadges(".ec-members",".grow");
        expect("No duplicate role labels or badges on ordinary members",
                "document.querySelectorAll('.ec-members .ec-role').length===2 && !document.querySelector('.ec-members .ec-role ~ small')");
        if (screenshots) capture("member-order");
        click(".ec-members + [data-more]");
        expect("No duplicate members across pages","new Set([...document.querySelectorAll('.ec-members [data-member]')].map(el=>el.dataset.member)).size===63");
        fill(".ec-member-search","U100001");
        expect("Member filtering keeps the same role order","document.querySelectorAll('.ec-members [data-member]').length===8 && "+order);
        click(".ec-members [data-member=U1000014] .face");
        expectMemberMenu("U1000014");
        click(".ec-profile [data-private-chat]");
        expect("Filtered member menu starts a chat with no prior conversation",
                "document.querySelector('#pages > :last-child .ec-title span')?.textContent==='星海'"
                +" && document.querySelector('#pages > :last-child .ec-earlier').textContent==='暂无聊天记录'");
        eval("App.back()");
        expect("Search survives leaving the conversation","document.querySelector('#pages > :last-child .ec-member-search')?.value==='U100001'");
        click(".ec-members [data-member=U1000012]");
        expect("Owner has no blacklist controls", "document.querySelector('.ec-profile-data')?.textContent.includes('群主') && !document.querySelector('[data-blacklist]')");
        eval("App.back()");
        click(".ec-members [data-member=U1000010]");
        expect("Block also available in ordinary member profile","document.querySelector('.ec-profile [data-blacklist]')");
        click(".ec-profile [data-remove-member]");
        expect("Removal identifies member and excludes blacklisting","document.querySelector('[data-confirm]')?.textContent==='确认移出本群'"
                +" && document.querySelector('[data-confirm]').closest('.ec-sheet').textContent.includes('U1000010')"
                +" && document.querySelector('[data-confirm]').closest('.ec-sheet').textContent.includes('不会将对方加入黑名单')");
        if (screenshots) capture("message-remove");
        click(".ec-sheet button[data-confirm] + [data-cancel]");
        expect("Cancel keeps member", "document.querySelector('.ec-members [data-member=U1000010]') && !document.querySelector('[data-confirm]')");
        click(".ec-profile [data-remove-member]");
        click("[data-confirm]");
        expect("Remove updates open lists, count and actions","document.querySelector('.ec-moderation')?.textContent==='已移出本群'"
                +" && !document.querySelector('[data-preview-member=U1000010], [data-member=U1000010], [data-remove-member]')"
                +" && document.querySelector('.ec-title').textContent.includes('(948)')");
        eval("for(let i=0;i<3;i++)App.back()");
        holdBubble("这个要怎么操作？");
        expect("Past messages remain without management actions","!document.querySelector('.ec-action-menu [data-action=manage]')");
        eval("App.back()");
        click(".ec-toolbar [data-act=back]");
        click("#feed .dialog-row[data-key='group.G1000017']");
        expect("Explicitly denied recall group","document.querySelector('.ec-log')?.textContent.includes('欢迎加入')");
        holdBubble("欢迎加入");
        expect("Group can grant mute but deny recall", "document.querySelector('.ec-action-menu [data-action=manage]')"
                +" && !document.querySelector('.ec-action-menu [data-action=recall]')");
        click(".ec-action-menu [data-action=manage]");
        expect("Denied removal stays hidden without blocking unmute","document.querySelector('[data-unmute]') && !document.querySelector('[data-remove-member]')");
        eval("App.back()");
        click(".ec-toolbar [data-act=back]");
        click("#feed .dialog-row[data-key='group.G1000011']");
        click(".ec-toolbar [data-act=menu]");
        click("[data-preview-member=U1000010]");
        expect("Older server keeps mute and explains the upgrade","document.querySelector('[data-mute]')"
                +" && !document.querySelector('[data-unmute], [data-remove-member], [data-blacklist]')"
                +" && document.querySelector('.ec-moderation').textContent.includes('更新并重启服务端')");
        eval("App.back();App.back()");
        click(".ec-toolbar [data-act=back]");
    }

    private void checkIncomingQuotes() throws Exception {
        click("#feed .dialog-row[data-key='group.G1000017']");
        expect("Incoming reply fixtures", "document.querySelectorAll('#pages .ec-log blockquote[data-act=locate]').length===7");
        String first="document.querySelector('.ec-located .ec-nick')?.textContent==='江山雾笼烟雨瑶'";
        String second="document.querySelector('.ec-located .ec-nick')?.textContent==='杰宝软糖喵'";
        for (int i=0;i<7;i++) {
            eval("document.querySelectorAll('#pages .ec-log blockquote[data-act=locate] button')["+i+"].click()");
            if (i==4 || i==6) {
                expect("Ambiguous identical messages are not guessed",
                        "document.querySelector('#toast').textContent.includes('有多条相同') && !document.querySelector('.ec-located,blockquote[aria-busy]')");
                eval("document.querySelector('#toast').textContent=''");
            } else if (i==5) {
                expect("Timestamp selects the earlier of two identical messages from one sender",
                        "document.querySelector('.ec-located')?.dataset.message===window.firstQuoteKey");
            } else {
                expect("Incoming quote resolves before pagination "+i, (i%2==0?first:second)
                        +" && document.querySelector('.ec-located .ec-bubble').textContent==='ai'"
                        +" && document.querySelectorAll('#pages .ec-log [data-message]').length===60"
                        +" && !document.querySelector('blockquote[aria-busy]')");
                if (i==0) eval("window.firstQuoteKey=document.querySelector('.ec-located').dataset.message");
            }
        }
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
        String quote = "document.querySelector('.ec-log .ec-mine .ec-bubble > blockquote')?.textContent";
        expect("Unloaded quote still has a preview", quote+"==='引用消息　[原消息未加载]'");
        click(".ec-earlier");
        expect("Reading position after prepending history", "chatScroll.textContent.includes('历史记录 60') && " + sameRow);
        expect("Quote is still beyond the manually loaded page", quote+"==='引用消息　[原消息未加载]'");
        // Simulate a second client writing to the in-memory group, then foreground the chat.
        eval("App.api('/api/message/send',{appid:App.bot.appid,chat_type:'group',chat_id:'G1000010',"
                + "msg_type:'text',content:'翻看历史期间的新消息'}).then(()=>{"
                + "Object.defineProperty(document,'hidden',{value:false,configurable:true});"
                + "document.dispatchEvent(new Event('visibilitychange'));delete document.hidden})");
        expect("Refresh keeps old messages visible", "chatScroll.textContent.includes('翻看历史期间的新消息') && " + sameRow);
        click(".ec-float");
        expect("Explicit jump to latest", "chatScroll.scrollHeight-chatScroll.clientHeight-chatScroll.scrollTop<2");
        String reference = ".ec-log .ec-mine .ec-bubble > blockquote > button";
        eval("document.querySelector('"+reference+"').scrollIntoView({block:'center'})");
        visible(reference,60,12,100);
        click(reference);
        expect("Quote loads older pages by message ID", quote+"==='江山雾笼烟雨瑶　历史记录 180'");
        expect("The highlighted original is visible below the announcement", "(()=>{"
                +"const el=chatScroll.querySelector('.ec-located .ec-bubble'),r=el?.getBoundingClientRect();"
                +"return el?.textContent==='历史记录 180' && r.top>=document.querySelector('.ec-todo').getBoundingClientRect().bottom"
                +" && r.bottom<=chatScroll.getBoundingClientRect().bottom && !document.querySelector('.ec-sheet')})()");
        click(".ec-float");
        expect("Return to latest after locating a quote", "chatScroll.scrollHeight-chatScroll.clientHeight-chatScroll.scrollTop<2");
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
            checkHomeTheme("QQ message theme on login");
            checkGroupAvatars();
            if (screenshots) capture("home-messages");
            checkPinnedDialogs();
            checkDashboardTabs(screenshots);
            checkContacts(screenshots);
            checkCosPhotos(screenshots);
            checkQqPhotos(screenshots);
            checkRecords(screenshots);
            checkLatex(screenshots);
            checkBotMentions(screenshots);
            checkIncomingQuotes();
            checkPrivateSwipe();
            checkMentionPicker(screenshots);
            checkMessageActions(screenshots);
            expect("Search leads directly to conversations without helper, host row or verification icons",
                    "document.querySelector('#feed .msg-search + .dialog-swipe > .dialog-row[data-do=chat]') && "
                    + "!document.querySelector('#feed [data-do=assistant],#feed .helper,#feed .host-line,#feed .v-mark,#feed .dialog-title svg')"
                    + " && !/已登录|群助手/.test(document.querySelector('#feed').textContent)");
            click(".top-plus[data-do=plus]");
            click(".sheet [data-option='0']");
            expect("Management center and plugin discovery", "document.querySelectorAll('.admin-grid button').length===9"
                    + "&&document.querySelector('.admin-stats').textContent.includes('316')"
                    + "&&document.querySelector('.admin-pages').textContent.includes('移动端测试页')");
            expect("Device information is accessible in management", "document.querySelector('.admin-status')?.textContent.includes('CPU 使用率')");
            checkToolbarAtTop(".admin-center .page-title");
            expectedRoute = "custom/mobile-test";
            switchOnReturn = true;
            click(".admin-pages [data-route='custom/mobile-test']");
            feed("伊蕾娜助手");
            expect("Returned from panel to updated center","document.querySelector('.admin-identity').textContent.includes('伊蕾娜助手')");
            click(".admin-identity");
            click("[data-do=choose][data-idx='0']");
            feed("冷曦Elaina");
            click("#feed .dialog-row[data-key='group.G1000010']");
            expect("Group history", "document.querySelector('.ec-log') && document.querySelector('.ec-log').textContent.includes('必须要下个模拟器吗')");
            expect("Group announcement", "document.querySelector('.ec-todo:not([hidden])')");
            expect("Conversation and toolbar share the translucent theme",
                    "(()=>{const chat=document.querySelector('.ec-chat');"
                    + "return !chat.querySelector('.eyebrow') && [chat,chat.querySelector('.ec-compose'),chat.querySelector('.ec-toolbar')]"
                    + ".every(el=>el && getComputedStyle(el).backgroundImage.includes('gradient'))})()");
            expect("Group title keeps receive indicator without verification icon",
                    "!document.querySelector('.ec-title .ec-gold') && document.querySelector('.ec-title [aria-label=消息接收范围]')");
            checkToolbarAtTop(".ec-toolbar");
            visible(".ec-toolbar",260,36,86);
            visible(".ec-draft",140,26,120);
            visible(".ec-send",44,26,90);
            checkRichChat(screenshots);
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
            eval("(()=>{let el=document.querySelector('.ec-draft');el.textContent='Android WebView 测试';el.dispatchEvent(new Event('input'))})()");
            click(".ec-send");
            expect("Text round trip", "document.querySelector('.ec-log').textContent.includes('Android WebView 测试')"
                    +" && !document.querySelector('.ec-log .ec-row:last-child [data-delivery]')");
            checkPhotoSend(screenshots);
            click(".ec-toolbar [data-act=back]");
            checkMessageStream(screenshots);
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
            click(".tabline [data-idx='0']");
            click(".options[data-key='group.G1000018']");
            expect("Pin a quiet group from contacts","document.querySelector('.sheet [data-option=\"2\"]')?.textContent==='置顶'");
            click(".sheet [data-option='2']");
            click(".tabline [data-idx='2']");
            expect("The group with the newest message leads the group list",
                    "document.querySelector('#feed .contact-main')?.textContent.includes('实时聊天测试')");
            click(".top-left");
            expect("Robot switcher is accessible from contacts", "document.querySelectorAll('#pages [data-do=choose]').length===2");
            click("[data-do=choose][data-idx='1']");
            feed("伊蕾娜助手");
            expect("No pins from another bot","!document.querySelector('.dialog-row.is-pinned')");
            expect("No mention names from another bot", "ElainaRich.summary('<@GROUP100001> <@MEMBER100001>')==='@GROUP100001 @MEMBER100001'");
            click(".nav [data-idx='2']");
            contactList("全量群","G1000020,G1000021,G1000023,G1000024,G1000026,G1000027,G1000028");
            click(".top-left");
            click("[data-do=add-site]");
            login(15201, "星海Elaina");
            expect("Same bot ID, separate site pins","!document.querySelector('.dialog-row.is-pinned')");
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
            expect("Saved pin stays accessible without messages today",
                    "document.querySelectorAll('.dialog-row').length===12 && document.querySelector('.dialog-row').dataset.key==='group.G1000018'"
                    +" && document.querySelector('.dialog-row.is-pinned')?.textContent.includes('周末读书会')"
                    +" && !document.querySelector('.is-pinned .badge')");
            click(".dialog-pin[data-key='group.G1000018']");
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
                    stream.close();
                    view.removeJavascriptInterface("Elaina");
                    view.destroy();
                    view = null;
                }
            });
            workers.shutdownNow();
        }
    }
}
