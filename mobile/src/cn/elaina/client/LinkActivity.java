package cn.elaina.client;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayInputStream;
import java.net.URI;
import java.util.Collections;

/** Web links have a native toolbar and their own WebView, with no app bridge. */
public class LinkActivity extends Activity {
    // WebView's data directory is process-wide. Only this activity runs in :links.
    public static final class Isolated extends LinkActivity {
        private static boolean initialized;
        @Override protected void onCreate(Bundle state) {
            if (!initialized && Build.VERSION.SDK_INT >= 28) {
                WebView.setDataDirectorySuffix("links");
                initialized = true;
            }
            super.onCreate(state);
        }
    }

    private static final String PROTECTED_HOST = "protectedHost";
    private String protectedHost;
    private WebView browser;
    private BackSwipeLayout screen;
    private TextView title, domain, error;
    private ProgressBar progress;

    private static boolean allowed(Uri uri,String blocked) {
        if (uri == null || uri.toString().length() > 8192 ||
                !("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()))) return false;
        try {
            URI target = URI.create(uri.toString());
            String host = target.getHost();
            if (host == null || target.getRawUserInfo() != null || target.getPort() > 65535) return false;
            if (host.endsWith(".")) host = host.substring(0,host.length()-1);
            return !host.equalsIgnoreCase(MainActivity.HOST) && !host.equalsIgnoreCase(blocked);
        } catch (IllegalArgumentException invalid) { return false; }
    }

    static Intent intent(Context context,Uri uri,String stationHost) {
        boolean separate = Build.VERSION.SDK_INT >= 28;
        // On Android 8 WebViews share one cookie store. A panel's cookies must
        // never travel to another port or path on its host in the link viewer.
        String blocked = separate ? null : stationHost;
        if (!allowed(uri,blocked)) return null;
        Intent intent = new Intent(context,separate ? Isolated.class : LinkActivity.class).setData(uri);
        if (blocked != null) intent.putExtra(PROTECTED_HOST,blocked);
        return intent;
    }

    static boolean open(Activity owner,Uri uri,String stationHost) {
        Intent target = intent(owner,uri,stationHost);
        if (target == null || owner.isFinishing() || owner.isDestroyed()) return false;
        try {
            owner.startActivity(target);
            return true;
        } catch (RuntimeException unavailable) { return false; }
    }

    @Override @SuppressLint("SetJavaScriptEnabled")
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Uri link = getIntent().getData();
        protectedHost = getIntent().getStringExtra(PROTECTED_HOST);
        if (!allowed(link,protectedHost)) { finish(); return; }
        browser = new WebView(this);
        browser.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings settings = browser.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        // Follow target="_blank" in the current web history.
        settings.setSupportMultipleWindows(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        CookieManager.getInstance().setAcceptThirdPartyCookies(browser,false);
        buildScreen();
        browser.setWebViewClient(new Client());
        browser.setWebChromeClient(new WebChromeClient() {
            @Override public void onReceivedTitle(WebView view,String caption) {
                if (view == browser && caption != null && !caption.isEmpty() && !caption.equals(view.getUrl()))
                    title.setText(caption);
            }
            @Override public void onProgressChanged(WebView view,int value) {
                progress.setProgress(value);
                progress.setVisibility(value<100 ? View.VISIBLE : View.INVISIBLE);
            }
        });
        browser.setDownloadListener((url,ua,disposition,mime,size) ->
                Toast.makeText(this,"当前网页不支持直接下载文件",Toast.LENGTH_SHORT).show());
        domain.setText(link.getEncodedAuthority());
        if (saved == null || browser.restoreState(saved) == null) browser.loadUrl(link.toString());
    }

    private final class Client extends WebViewClient {
        @Override public boolean shouldOverrideUrlLoading(WebView view,WebResourceRequest request) {
            if (!request.isForMainFrame() || allowed(request.getUrl(),protectedHost)) return false;
            if (request.hasGesture())
                Toast.makeText(LinkActivity.this,"此链接无法在应用内打开",Toast.LENGTH_SHORT).show();
            return true;
        }
        @Override public WebResourceResponse shouldInterceptRequest(WebView view,WebResourceRequest request) {
            Uri uri = request.getUrl();
            if ((request.isForMainFrame() || protectedHost != null) && !allowed(uri,protectedHost))
                return new WebResourceResponse("text/plain","utf-8",403,"Forbidden",
                        Collections.emptyMap(),new ByteArrayInputStream(new byte[0]));
            return null;
        }
        @Override public void onPageStarted(WebView view,String url,Bitmap favicon) {
            error.setVisibility(View.GONE);
            title.setText("网页");
            domain.setText(Uri.parse(url).getEncodedAuthority());
        }
        @Override public void doUpdateVisitedHistory(WebView view,String url,boolean reload) {
            Uri uri = Uri.parse(url);
            if (allowed(uri,protectedHost)) domain.setText(uri.getEncodedAuthority());
            screen.revealDestination();
        }
        @Override public void onPageCommitVisible(WebView view,String url) { screen.revealDestination(); }
        @Override public void onReceivedError(WebView view,WebResourceRequest request,WebResourceError cause) {
            if (request.isForMainFrame()) showError("网页加载失败，请检查网络");
        }
        @Override public void onReceivedHttpError(WebView view,WebResourceRequest request,WebResourceResponse response) {
            if (request.isForMainFrame()) showError("网页暂时无法访问（" + response.getStatusCode() + "）");
        }
    }

    private void showError(String message) {
        screen.revealDestination();
        error.setText(message + "\n点此重新加载");
        error.setVisibility(View.VISIBLE);
    }

    private int dp(int value) { return Math.round(value * getResources().getDisplayMetrics().density); }
    private TextView label(int size,int color) {
        TextView t = new TextView(this);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        t.setTextSize(size);
        t.setTextColor(color);
        return t;
    }

    private void buildScreen() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xffeff3ff);
        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.addView(tool("返回",v -> onBackPressed()));
        LinearLayout captions = new LinearLayout(this);
        captions.setOrientation(LinearLayout.VERTICAL);
        title = label(16,0xff14181f);
        title.setText("网页");
        domain = label(12,0xff61728e);
        domain.setTextDirection(View.TEXT_DIRECTION_LTR);
        domain.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        captions.addView(title);
        captions.addView(domain);
        bar.addView(captions,new LinearLayout.LayoutParams(0,-2,1));
        bar.addView(tool("刷新",v -> browser.reload()));
        bar.addView(tool("关闭",v -> finish()));
        root.addView(bar,-1,dp(54));
        FrameLayout page = new FrameLayout(this);
        page.addView(browser,-1,-1);
        error = new TextView(this);
        error.setBackgroundColor(0xfff5f7fc);
        error.setGravity(Gravity.CENTER);
        error.setTextColor(0xff51637d);
        error.setLineSpacing(dp(10),1);
        error.setVisibility(View.GONE);
        error.setOnClickListener(v -> browser.reload());
        page.addView(error,-1,-1);
        progress = new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);
        page.addView(progress,-1,dp(2));
        root.addView(page,new LinearLayout.LayoutParams(-1,0,1));
        screen = new BackSwipeLayout(this);
        screen.addView(root,new FrameLayout.LayoutParams(-1,-1));
        screen.setBackAction(this::onBackPressed);
        setContentView(screen);
    }

    private View tool(String name,View.OnClickListener click) {
        View button = new View(this) {
            private final Paint ink = new Paint(Paint.ANTI_ALIAS_FLAG);
            @Override protected void onDraw(Canvas c) {
                ink.setStyle(Paint.Style.STROKE);
                ink.setStrokeWidth(2);
                ink.setStrokeCap(Paint.Cap.ROUND);
                ink.setColor(isPressed() ? 0xff009bfa : 0xff14181f);
                c.scale(getWidth()/46f,getHeight()/46f);
                c.translate(11,11);
                switch (name) {
                    case "返回":
                        c.drawLine(15,3,6,12,ink); c.drawLine(6,12,15,21,ink); break;
                    case "关闭":
                        c.drawLine(5,5,19,19,ink); c.drawLine(5,19,19,5,ink); break;
                    default:
                        c.drawArc(3,3,21,21,20,300,false,ink);
                        c.drawLine(19,1,19,7,ink); c.drawLine(19,7,13,7,ink);
                }
            }
        };
        button.setContentDescription(name);
        button.setFocusable(true);
        button.setLayoutParams(new LinearLayout.LayoutParams(dp(46),dp(46)));
        button.setOnClickListener(click);
        return button;
    }

    @Override public void onBackPressed() {
        if (browser != null && browser.canGoBack()) browser.goBack();
        else finish();
    }
    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        if (browser != null) browser.saveState(state);
    }
    @Override protected void onResume() {
        super.onResume();
        if (browser != null) browser.onResume();
    }
    @Override protected void onPause() {
        if (browser != null) browser.onPause();
        super.onPause();
    }
    @Override protected void onDestroy() {
        if (browser != null) {
            ((ViewGroup)browser.getParent()).removeView(browser);
            browser.stopLoading();
            browser.destroy();
            browser = null;
        }
        super.onDestroy();
    }
}
