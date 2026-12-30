package cn.elaina.client;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import org.json.JSONObject;
import java.io.ByteArrayInputStream;
import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class MainActivity extends Activity {
    static final String HOST = "appassets.androidplatform.net";
    private final ExecutorService workers = Executors.newFixedThreadPool(5);
    private WebView view;
    private SiteClient client;
    private VoicePlayer voice;
    private MessageStream messages;
    private int picking = -1;
    private GroupFile saving;
    private int saveSeq;
    private BackSwipeLayout screen;
    private FrameLayout panelArea;
    private PanelHost panel;
    private int panelSeq = -1;
    private boolean paused, rootPage;
    private volatile int bottomInset;
    private final MediaPicker.Picker picker = new MediaPicker.Picker();

    @Override @SuppressLint("SetJavaScriptEnabled")
    protected void onCreate(Bundle savedState) {
        super.onCreate(savedState);
        client = new SiteClient(getApplicationContext());
        view = new WebView(this);
        voice = new VoicePlayer(view,client,workers);
        view.setBackgroundColor(0xffeff3ff);
        view.setOverScrollMode(View.OVER_SCROLL_NEVER);
        view.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings web = view.getSettings();
        web.setJavaScriptEnabled(true);
        web.setDomStorageEnabled(true);
        web.setTextZoom(100);
        web.setAllowFileAccess(false);
        web.setAllowContentAccess(false);
        web.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.setJavaScriptCanOpenWindowsAutomatically(false);
        // SILK decoding finishes asynchronously after tapping a voice bubble.
        // Video playback is also started explicitly by the chat play button.
        web.setMediaPlaybackRequiresUserGesture(false);
        CookieManager.getInstance().setAcceptCookie(false);
        view.setWebViewClient(new Assets());
        view.addJavascriptInterface(new Bridge(), "Elaina");
        messages = new MessageStream(view,client,workers);
        screen = new BackSwipeLayout(this);
        screen.addView(view,new FrameLayout.LayoutParams(-1,-1));
        setContentView(screen);
        view.setOnApplyWindowInsetsListener((v, bars) -> {
            WindowInsets root = v.getRootWindowInsets();
            if (root != null) bottomInset = root.getStableInsetBottom();
            return v.onApplyWindowInsets(bars);
        });
        view.loadUrl("https://" + HOST + "/index.html");
    }

    static boolean imageHost(String host) {
        return host.equals("multimedia.nt.qq.com.cn") || host.equals("qqbot.ugcimg.cn") || host.equals("t.lala.fan")
                || host.matches("[A-Za-z0-9.-]+\\.(qq\\.com|qpic\\.cn|qlogo\\.cn|myqcloud\\.com|gtimg\\.cn)");
    }

    // Only bundled code can reach the native bridge. Remote content is limited to media.
    private final class Assets extends WebViewClient {
        private WebResourceResponse blocked() {
            return new WebResourceResponse("text/plain","utf-8",403,"Forbidden",
                Collections.emptyMap(),new ByteArrayInputStream(new byte[0]));
        }
        @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
            return true;
        }
        @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest request) {
            Uri uri = request.getUrl();
            String host = uri.getHost(), path = uri.getPath();
            if (!"https".equals(uri.getScheme()) || host == null || path == null ||
                !"GET".equals(request.getMethod()) || uri.getUserInfo() != null || uri.getPort() != -1) return blocked();
            if (!HOST.equals(host)) {
                if (!request.isForMainFrame() && imageHost(host))
                    return null;
                return blocked();
            }
            try {
                if (path.equals("/web/assets/silk.wasm"))
                    return new WebResourceResponse("application/wasm",null,getAssets().open("silk.wasm"));
                if (path.startsWith("/voice/")) {
                    byte[] bytes = voice.decoderInput(path);
                    if (bytes==null) return blocked();
                    return new WebResourceResponse("application/octet-stream",null,200,"OK",
                            Collections.singletonMap("Cache-Control","no-store"),new ByteArrayInputStream(bytes));
                }
                if (path.matches("/[a-z0-9-]+\\.(html|js|css|png|svg)")) {
                    String kind = path.substring(path.lastIndexOf('.') + 1);
                    String mime = kind.equals("png") ? "image/png" : kind.equals("svg") ? "image/svg+xml" :
                            kind.equals("js") ? "application/javascript" : "text/" + kind;
                    return new WebResourceResponse(mime, kind.equals("png") ? null : "utf-8",
                            getAssets().open(path.substring(1)));
                }
                if (!request.isForMainFrame() && uri.getQuery()==null &&
                        path.matches("/sites/[A-Za-z0-9_-]+/(api/media/[^/]+\\.mp4|video/[^/]+)")) {
                    int split = path.indexOf('/',7);
                    String range = null;
                    for (String key : request.getRequestHeaders().keySet()) {
                        if ("Range".equalsIgnoreCase(key)) range = request.getRequestHeaders().get(key);
                    }
                    WebResourceResponse video = client.video(path.substring(7,split),path.substring(split),range);
                    return video != null ? video : blocked();
                }
                if (path.matches("/sites/[A-Za-z0-9_-]+/api/media/[0-9a-fA-F]{32}\\.(jpg|jpeg|png|gif|webp)")) {
                    int begin = path.indexOf("/api/");
                    byte[] bytes = client.image(path.substring(7,begin), path.substring(begin));
                    if (bytes != null) return new WebResourceResponse("image/" +
                        path.substring(path.lastIndexOf('.') + 1).replace("jpg","jpeg"), null,
                        200, "OK", Collections.singletonMap("Cache-Control","no-store"),new ByteArrayInputStream(bytes));
                }
            } catch (Exception ignored) { }
            return blocked();
        }
    }

    private void deliver(int seq, String result) {
        runOnUiThread(() -> {
            if (!isDestroyed()) view.evaluateJavascript("window.receive(" + seq + "," +
                JSONObject.quote(result).replace("\u2028","\\u2028").replace("\u2029","\\u2029") + ")", null);
        });
    }
    // Keep external pages out of the WebView that holds the app bridge.
    private void openExternal(int seq, String args) {
        final String failure = "{\"ok\":false,\"message\":\"该链接无法打开\"}";
        final String done = "{\"ok\":true}";
        try {
            Uri uri = Uri.parse(new JSONObject(args).getString("url"));
            deliver(seq, !paused && panel == null && LinkActivity.open(this,uri,null) ? done : failure);
        } catch (Exception e) { deliver(seq, failure); }
    }
    private void saveGroupFile(int seq, String args) {
        if (paused || panel!=null || saving!=null || picking!=-1 || isFinishing() || isDestroyed()) {
            deliver(seq,"{\"ok\":false,\"message\":\"请先完成当前文件操作\"}");
            return;
        }
        try {
            saving=new GroupFile(new JSONObject(args));
            saveSeq=seq;
            startActivityForResult(saving.saveAs(),GroupFile.REQUEST);
        } catch (Exception e) {
            saving=null;
            deliver(seq,"{\"ok\":false,\"message\":\"无法保存，请检查链接或系统文件选择器\"}");
        }
    }
    private void finishSave(int result, Intent data) {
        GroupFile file=saving;
        if (file==null) return;
        int seq=saveSeq;
        Uri target=data==null ? null : data.getData();
        if (result!=RESULT_OK || target==null || !"content".equals(target.getScheme()) ||
                target.getAuthority()==null || target.getAuthority().startsWith(getPackageName()+".")) {
            saving=null;
            deliver(seq,"{\"ok\":true,\"data\":false}");
            return;
        }
        workers.execute(()->{
            boolean saved;
            try {
                file.save(getContentResolver(),target);
                saved=true;
            } catch (Exception e) { saved=false; }
            String response=saved ? "{\"ok\":true,\"data\":true}" :
                    "{\"ok\":false,\"message\":\"群文件保存失败，请检查链接是否过期或存储空间是否充足\"}";
            runOnUiThread(()->{ saving=null; deliver(seq,response); });
        });
    }
    // The local shell owns the header and bottom bar. Measure their margins
    // in its actual CSS pixel scale, including the device's system insets.
    private void positionPanel(JSONObject rect) throws Exception {
        double scale = view.getWidth() / rect.getDouble("width");
        if (!Double.isFinite(scale) || scale <= 0) throw new IllegalArgumentException();
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-1,-1);
        lp.setMargins((int)Math.round(rect.getDouble("left")*scale),
                      (int)Math.round(rect.getDouble("top")*scale),
                      (int)Math.round(rect.getDouble("right")*scale),
                      (int)Math.round(rect.getDouble("bottom")*scale));
        if (lp.leftMargin < 0 || lp.rightMargin < 0 || lp.topMargin < 1 || lp.bottomMargin < 1)
            throw new IllegalArgumentException();
        panelArea.setLayoutParams(lp);
    }
    private void startPanel(int seq, String args) {
        final String failure = "{\"ok\":false,\"message\":\"无法打开内嵌页面，请检查站点登录状态\"}";
        if (panelSeq != -1 || isFinishing() || isDestroyed()) { deliver(seq,failure); return; }
        panelSeq = seq;
        try {
            JSONObject params = new JSONObject(args);
            panelArea = new FrameLayout(this);
            positionPanel(params.getJSONObject("bounds"));
            workers.execute(() -> {
                try {
                    PanelSession session = client.panel(params.getString("id"));
                    runOnUiThread(() -> {
                        if (panelSeq != seq || isFinishing() || isDestroyed()) return;
                        try {
                            screen.addView(panelArea);
                            screen.setBackAction(this::onBackPressed);
                            panel = new PanelHost(this,panelArea,session,params.optString("route"),
                                params.optBoolean("allBots"),new PanelHost.Listener() {
                                    @Override public void onStay() {
                                        if (panelSeq == seq) screen.revealDestination();
                                    }
                                    @Override public void onTitle(String title) {
                                        if (panelSeq == seq && !isDestroyed()) {
                                            String text = JSONObject.quote(title).replace("\u2028","\\u2028").replace("\u2029","\\u2029");
                                            view.evaluateJavascript("window.panelTitle("+seq+","+text+")",null);
                                        }
                                    }
                                    @Override public void onClose(String appid) {
                                        finishPanel(seq,"{\"ok\":true,\"data\":{\"appid\":"+JSONObject.quote(appid)+"}}");
                                    }
                                });
                            if (paused) panel.pause();
                        } catch (Exception e) {
                            session.close();
                            finishPanel(seq,failure);
                        }
                    });
                } catch (Exception e) { runOnUiThread(() -> finishPanel(seq,failure)); }
            });
        } catch (Exception e) { finishPanel(seq,failure); }
    }
    private void removePanel() {
        screen.setBackAction(rootPage ? this::onBackPressed : null);
        panelSeq = -1;
        if (panel != null) panel.destroy();
        if (panelArea != null) screen.removeView(panelArea);
        panel = null;
        panelArea = null;
    }
    private void finishPanel(int seq, String response) {
        if (panelSeq != seq) return;
        removePanel();
        deliver(seq,response);
    }
    private void panelCommand(int seq, String action, String args) {
        if (panelSeq != seq || panelArea == null || isFinishing() || isDestroyed()) return;
        boolean exit = "close".equals(action) || "back".equals(action);
        if ("resize".equals(action)) {
            try { positionPanel(new JSONObject(args)); } catch (Exception ignored) {}
        } else if ("dismiss".equals(action) || (panel == null && exit)) {
            finishPanel(seq,"{\"ok\":true}");
        } else if (panel == null) {
            return;
        } else if (exit) {
            panel.requestExit("close".equals(action));
        } else if ("refresh".equals(action)) {
            panel.navigate(false);
        } else if ("more".equals(action)) {
            new AlertDialog.Builder(this).setItems(new String[]{"返回仪表盘","查看站点地址","关闭页面"},(dialog,item) -> {
                if (panelSeq != seq || panel == null) return;
                if (item == 0) panel.navigate(true);
                if (item == 1) new AlertDialog.Builder(this).setTitle("站点地址").setMessage(args)
                    .setPositiveButton("知道了",null).show();
                if (item == 2) panel.requestExit(true);
            }).show();
        }
    }
    private final class Bridge {
        // A long press runs from a WebView timer. Focusing the editable region
        // moves the caret but some keyboards still need an explicit IME request.
        @JavascriptInterface public void showKeyboard() {
            runOnUiThread(() -> {
                if (paused || panel != null || isFinishing() || isDestroyed() || !view.hasWindowFocus()) return;
                view.requestFocus();
                view.evaluateJavascript("document.activeElement?.matches('.ec-draft') === true", focused -> {
                    if ("true".equals(focused) && !paused && panel == null && view.hasWindowFocus())
                        getSystemService(InputMethodManager.class).showSoftInput(view,InputMethodManager.SHOW_IMPLICIT);
                });
            });
        }
        @JavascriptInterface public void playVoice(int ticket, String site, String source) {
            runOnUiThread(() -> {
                if (isDestroyed() || isFinishing()) return;
                if (ticket==0) voice.stop();
                else if (!paused && panel==null) voice.play(ticket,site,source);
            });
        }
        @JavascriptInterface public void panelControl(int seq, String action, String args) {
            runOnUiThread(() -> panelCommand(seq,action,args));
        }
        @JavascriptInterface public void call(int seq, String action, String args) {
            if ("external".equals(action)) {
                runOnUiThread(() -> openExternal(seq, args));
            } else if ("saveGroupFile".equals(action)) {
                runOnUiThread(() -> saveGroupFile(seq,args));
            } else if ("copyId".equals(action) || "copyText".equals(action)) {
                runOnUiThread(() -> {
                    try {
                        boolean id = "copyId".equals(action);
                        String value = new JSONObject(args).getString("value");
                        if (paused || panel != null || value.isEmpty() || value.length()>(id ? 8192 : 131072))
                            throw new IllegalArgumentException();
                        getSystemService(ClipboardManager.class).setPrimaryClip(
                            ClipData.newPlainText(id ? "Elaina ID" : "Elaina 消息",value));
                        deliver(seq,"{\"ok\":true}");
                    } catch (Exception e) {
                        deliver(seq,"{\"ok\":false,\"message\":\"复制失败，请尝试手动选择文字\"}");
                    }
                });
            } else if ("panel".equals(action)) {
                runOnUiThread(() -> startPanel(seq,args));
            } else if ("pick".equals(action)) {
                runOnUiThread(() -> {
                    try {
                        if (picking != -1) throw new IllegalStateException();
                        picker.start(MainActivity.this, new JSONObject(args).getString("kind"));
                        picking = seq;
                    } catch (Exception e) {
                        deliver(seq,"{\"ok\":false,\"message\":\"未找到可用的系统应用\"}");
                    }
                });
            } else {
                workers.execute(() -> {
                    try { deliver(seq,client.call(action,args)); }
                    catch (Exception ex) { deliver(seq,"{\"ok\":false,\"message\":\"请求未完成，请重试\"}"); }
                });
            }
        }
        @JavascriptInterface public int bottomInset() { return bottomInset; }
        @JavascriptInterface public String network() {
            ConnectivityManager mgr = (ConnectivityManager)getSystemService(Context.CONNECTIVITY_SERVICE);
            NetworkCapabilities nc = mgr.getNetworkCapabilities(mgr.getActiveNetwork());
            if (nc == null) return "";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return "WiFi";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) return "移动网络";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) return "以太网";
            return "网络";
        }
        @JavascriptInterface public void bars(boolean chat, boolean root, String surface) {
            runOnUiThread(() -> {
                // The shell animates its own stack. Only the root and web documents
                // need native edge navigation, using the normal Android back path.
                rootPage = root;
                if (panelArea == null) screen.setBackAction(root ? MainActivity.this::onBackPressed : null);
                boolean media = "media".equals(surface);
                int status = chat ? 0xfff1f1f1 : 0xffeff3ff;
                // Continue the sheet's #1320394f scrim through the native status bar.
                if ("sheet".equals(surface)) status = chat ? 0xffacb0b8 : 0xffabb2c2;
                getWindow().setStatusBarColor(media ? Color.BLACK : status);
                getWindow().setNavigationBarColor(media ? Color.BLACK : chat ? 0xfff7f7f7 : 0xfff4f5f9);
                View decor = getWindow().getDecorView();
                int light = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                int flags = decor.getSystemUiVisibility();
                decor.setSystemUiVisibility(media ? flags & ~light : flags | light);
            });
        }
    }
    @Override protected void onActivityResult(int request, int result, Intent data) {
        if (request==GroupFile.REQUEST) { finishSave(result,data); return; }
        if (panel != null && panel.onActivityResult(request,result,data)) return;
        super.onActivityResult(request,result,data);
        if (request != MediaPicker.REQUEST || picking < 0) return;
        int seq = picking;
        workers.execute(() -> {
            String response;
            try {
                JSONObject picked = picker.complete(this,result,data);
                response = new JSONObject().put("ok",true).put("data",picked).toString();
            } catch (MediaPicker.TooLarge failure) {
                response = "{\"ok\":false,\"message\":" + JSONObject.quote(MediaPicker.SIZE_ERROR) + "}";
            } catch (Exception failure) {
                response = "{\"ok\":false,\"message\":\"无法读取附件，请重新选择文件\"}";
            }
            String reply = response;
            runOnUiThread(() -> { picking = -1; deliver(seq,reply); });
        });
    }
    @Override public void onBackPressed() {
        view.evaluateJavascript("!!(window.App && App.back())", result -> {
            if (!"true".equals(result)) {
                if (!moveTaskToBack(true)) screen.revealDestination();
            } else if (panel == null) screen.revealDestination();
        });
    }
    @Override protected void onResume() {
        super.onResume();
        screen.revealDestination();
        paused = false;
        messages.resume();
        view.onResume();
        if (panel != null) panel.resume();
    }
    @Override protected void onPause() {
        paused = true;
        messages.pause();
        voice.stop();
        view.evaluateJavascript("window.ElainaVideo && ElainaVideo.pause();window.ElainaVoice && ElainaVoice.stop()",null);
        if (panel != null) panel.pause();
        view.onPause();
        super.onPause();
    }
    @Override protected void onDestroy() {
        messages.close();
        voice.stop();
        removePanel();
        workers.shutdownNow();
        view.removeJavascriptInterface("Elaina");
        screen.removeView(view);
        view.destroy();
        super.onDestroy();
    }
}
