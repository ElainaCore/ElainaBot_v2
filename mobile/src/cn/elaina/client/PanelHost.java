package cn.elaina.client;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.os.Message;
import android.view.Gravity;
import android.view.View;
import android.webkit.ValueCallback;
import android.webkit.WebBackForwardList;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.Toast;

import org.json.JSONTokener;

import java.io.ByteArrayInputStream;
import java.util.Collections;

/** A station document inside the app's content slot. The app's JS bridge stays on the shell WebView. */
final class PanelHost {
    interface Listener {
        void onClose(String appid);
        void onTitle(String title);
        void onStay();
    }

    private static final String TITLE_PREFIX = "Elaina · ";
    private final Activity activity;
    private final FrameLayout container;
    private final PanelSession session;
    private final Listener listener;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final WebView browser;
    private final ProgressBar progress;
    private final PanelFiles files;
    private final String entry;
    private WebView popup;
    private AlertDialog prompt;
    private boolean ready, leaving, notified, paused;
    private Runnable backTimeout;
    private volatile boolean destroyed;

    @SuppressLint("SetJavaScriptEnabled")
    PanelHost(Activity activity, FrameLayout container, PanelSession session, String route,
              boolean allBots, Listener listener) {
        this.activity = activity;
        this.container = container;
        this.session = session;
        this.listener = listener;
        entry = session.routeUrl(route);

        browser = new WebView(activity);
        browser.setBackgroundColor(0xffeff3ff);
        browser.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings web = browser.getSettings();
        web.setJavaScriptEnabled(true);
        web.setDomStorageEnabled(true);
        web.setAllowFileAccess(false);
        web.setAllowContentAccess(false);
        web.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.setSupportMultipleWindows(true);
        web.setJavaScriptCanOpenWindowsAutomatically(false);
        web.setBuiltInZoomControls(true);
        web.setDisplayZoomControls(false);
        web.setUseWideViewPort(true);
        web.setTextZoom(100);
        browser.setWebViewClient(new PanelClient());
        files = new PanelFiles(activity,browser,session);
        browser.setWebChromeClient(new Chrome());
        container.addView(browser,new FrameLayout.LayoutParams(-1,-1));

        progress = new ProgressBar(activity,null,android.R.attr.progressBarStyleHorizontal);
        progress.setIndeterminate(true);
        int thickness = Math.max(1, Math.round(2 * activity.getResources().getDisplayMetrics().density));
        container.addView(progress,new FrameLayout.LayoutParams(-1,thickness,Gravity.TOP));
        session.start(browser,route,allBots,() -> {
            ready = true;
            progress.setIndeterminate(false);
        }, () -> loginRequired("无法建立面板会话，请重新登录"));
    }

    private boolean active() {
        return !destroyed && !leaving && !activity.isFinishing() && !activity.isDestroyed();
    }

    void navigate(boolean dashboard) {
        if (!active() || !ready) return;
        browser.evaluateJavascript("typeof window.__elainaNavigate==='function' && !!window.__elainaNavigate("+dashboard+")",r -> {
            if (!active() || "true".equals(r)) return;
            if (dashboard) browser.loadUrl(session.routeUrl(""));
            else browser.reload();
        });
    }

    private void external(Uri uri) {
        if (!active() || paused || (prompt != null && prompt.isShowing())) return;
        if (!LinkActivity.open(activity,uri,Uri.parse(session.baseUrl).getHost()))
            Toast.makeText(activity,"此链接无法在应用内打开",Toast.LENGTH_SHORT).show();
    }

    private void problem(String detail) {
        if (!active() || (prompt != null && prompt.isShowing())) return;
        prompt = new AlertDialog.Builder(activity).setTitle("面板加载失败")
                .setMessage(detail + "\n" + session.baseUrl)
                .setPositiveButton("重试",(d,which) -> { if (active()) browser.loadUrl(entry); })
                .setNegativeButton("关闭",(d,which) -> leave())
                .setOnCancelListener(d -> leave()).show();
    }

    private void loginRequired(String text) {
        if (!active()) return;
        Toast.makeText(activity,text,Toast.LENGTH_SHORT).show();
        leaving = true;
        finishClose("");
    }

    private final class PanelClient extends WebViewClient {
        @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest r) {
            if (!active()) return true;
            if (!r.isForMainFrame()) return false;
            if ((session.baseUrl+"/web/__elaina_mobile/close").equals(r.getUrl().toString())) { leave(); return true; }
            if (session.allows(r.getUrl().toString())) return false;
            external(r.getUrl());
            return true;
        }
        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            String url = request.getUrl().toString();
            if (!destroyed && session.allows(url)) return PanelPrefix.intercept(activity.getAssets(),session,request);
            // Cookies ignore the port. Never send panel cookies to another service on this host.
            if (destroyed || request.isForMainFrame() || session.sameHost(url))
                return new WebResourceResponse("text/plain","utf-8",403,"Forbidden",Collections.emptyMap(),
                        new ByteArrayInputStream(new byte[0]));
            return null;
        }
        @Override public void onPageFinished(WebView v,String url) {
            if (!active() || !session.allows(url)) return;
            session.enhance(v);
            files.onPageFinished();
        }
        @Override public void doUpdateVisitedHistory(WebView v,String url,boolean reload) {
            if (!active() || !session.allows(url)) return;
            if ((session.prefix + "/web/login").equals(Uri.parse(url).getEncodedPath()))
                loginRequired("面板需要登录，请检查站点会话");
        }
        @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError error) {
            if (r.isForMainFrame()) problem(String.valueOf(error.getDescription()));
        }
        @Override public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse response) {
            if (r.isForMainFrame()) problem("HTTP " + response.getStatusCode() + "，请确认站点已部署 Web 面板");
        }
    }

    private final class Chrome extends WebChromeClient {
        @Override public void onReceivedTitle(WebView v,String caption) {
            if (!active() || !session.allows(v.getUrl())) return;
            String title = caption != null && caption.startsWith(TITLE_PREFIX)
                    ? caption.substring(TITLE_PREFIX.length()).trim() : "";
            listener.onTitle(title);
        }
        @Override public void onProgressChanged(WebView v,int value) {
            if (!active()) return;
            progress.setProgress(value);
            progress.setVisibility(value < 100 ? View.VISIBLE : View.INVISIBLE);
        }
        @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (!active() || !session.allows(v.getUrl())) return false;
            return files.onShowFileChooser(callback,params);
        }
        @Override public boolean onCreateWindow(WebView view, boolean dialog, boolean gesture, Message result) {
            if (!active() || !gesture || !session.allows(view.getUrl()) || popup != null) return false;
            // Resolve target=_blank in an unattached, script-free WebView and reuse the same slot.
            WebView child = new WebView(activity);
            popup = child;
            child.getSettings().setAllowFileAccess(false);
            child.getSettings().setAllowContentAccess(false);
            child.setWebViewClient(new WebViewClient() {
                @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                    Uri uri = request.getUrl();
                    if (active() && v == popup) {
                        if (session.allows(uri.toString())) browser.loadUrl(uri.toString());
                        else external(uri);
                        ui.post(() -> disposePopup(v));
                    }
                    return true;
                }
            });
            ((WebView.WebViewTransport)result.obj).setWebView(child);
            result.sendToTarget();
            ui.postDelayed(() -> disposePopup(child),5000);
            return true;
        }
    }

    private void disposePopup(WebView child) {
        if (child == null || child != popup) return;
        popup = null;
        child.destroy();
    }

    private void finishClose(String appid) {
        if (destroyed || notified) return;
        notified = true;
        // Let the WebView callback unwind before the owner detaches and destroys this host.
        ui.post(() -> { if (!destroyed) listener.onClose(appid); });
    }

    private void leave() {
        if (!active()) return;
        leaving = true;
        // Station-wide statistics must never switch the selected chat account.
        if (!ready || session.isStationStats() || !session.allows(browser.getUrl())) {
            finishClose("");
            return;
        }
        ui.postDelayed(() -> finishClose(""),600);
        browser.evaluateJavascript("typeof window.__elainaCurrent==='function'?window.__elainaCurrent():''",result -> {
            if (destroyed || notified) return;
            try {
                Object id = new JSONTokener(result).nextValue();
                if (id instanceof String && ((String)id).matches("[a-zA-Z0-9_-]{1,128}")) {
                    finishClose((String)id);
                    return;
                }
            } catch (Exception ignored) {}
            finishClose("");
        });
    }

    private boolean previousDocument() {
        // Initial redirects, repeated reloads and document.open() must not add a blank back step.
        WebBackForwardList history = browser.copyBackForwardList();
        int current = history.getCurrentIndex();
        for (int i = current - 1; i >= 0; i--) {
            String url = history.getItemAtIndex(i).getUrl();
            if (!session.allows(url) || url.equals(browser.getUrl()) ||
                    (session.prefix+"/web/login").equals(Uri.parse(url).getEncodedPath())) continue;
            browser.goBackOrForward(i-current);
            return true;
        }
        return false;
    }

    void requestExit(boolean close) {
        if (!active() || backTimeout != null) return;
        if (!ready || !session.allows(browser.getUrl())) { leave(); return; }
        // Only wait for the synchronous navigation check, never for a save or a user prompt.
        // A WebView that loses the callback must not permanently swallow every later back.
        Runnable timeout = () -> {
            backTimeout = null;
            listener.onStay();
            if (!active() || paused || !container.isAttachedToWindow() || (prompt != null && prompt.isShowing())) return;
            prompt = new AlertDialog.Builder(activity).setTitle("页面暂未响应")
                    .setMessage("关闭页面可能丢失未保存的修改。已提交的操作请稍后刷新确认结果。")
                    .setNegativeButton("继续等待", null)
                    .setPositiveButton("关闭页面", (dialog, which) -> leave()).show();
        };
        backTimeout = timeout;
        ui.postDelayed(timeout, 2500);
        browser.evaluateJavascript("typeof window.__elainaBack==='function' && window.__elainaBack("+close+")",result -> {
            if (backTimeout != timeout) return;
            ui.removeCallbacks(timeout);
            backTimeout = null;
            if (!active()) return;
            if ("true".equals(result) || (!close && previousDocument())) listener.onStay();
            else leave();
        });
    }

    boolean onActivityResult(int request, int result, Intent data) {
        return active() && files.onActivityResult(request,result,data);
    }
    void pause() { paused = true; if (!destroyed) browser.onPause(); }
    void resume() { paused = false; if (!destroyed) browser.onResume(); }
    void destroy() {
        if (destroyed) return;
        destroyed = true;
        ui.removeCallbacksAndMessages(null);
        if (prompt != null) prompt.dismiss();
        disposePopup(popup);
        files.destroy();
        browser.stopLoading();
        container.removeView(browser);
        container.removeView(progress);
        browser.destroy();
        session.close();
    }
}
