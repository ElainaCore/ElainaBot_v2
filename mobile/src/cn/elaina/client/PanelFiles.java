package cn.elaina.client;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.Intent;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.util.Base64;
import android.webkit.CookieManager;
import android.webkit.MimeTypeMap;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient.FileChooserParams;
import android.webkit.WebView;
import android.widget.Toast;

import org.json.JSONObject;
import org.json.JSONTokener;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.LinkedHashSet;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/** Storage Access Framework integration for the panel, separate from the local chat bridge. */
final class PanelFiles {
    private static final int OPEN = 0x5041, SAVE = 0x5042;
    private static final int MAX_BYTES = 128 * 1024 * 1024, CHUNK = 192 * 1024;
    private final Activity activity;
    private final WebView view;
    private final PanelSession session;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private volatile boolean closed;
    private ValueCallback<Uri[]> chooser;
    private boolean multiple;
    private Download pending;
    private AlertDialog external;

    PanelFiles(Activity activity, WebView view, PanelSession session) {
        this.activity = activity;
        this.view = view;
        this.session = session;
        view.setDownloadListener((url, agent, disposition, type, size) -> {
            if (!trusted()) return;
            if (url != null && url.startsWith("blob:")) {
                // A standard download listener cannot read a renderer-owned object URL.
                if (pending == null) toast("请使用面板内的导出按钮保存文件");
                return;
            }
            if (pending != null) { toast("请先完成当前下载"); return; }
            offer(new Download(0, url, URLUtil.guessFileName(url, disposition, type), type, size));
        });
    }

    private boolean trusted() {
        return !closed && !activity.isFinishing() && view.getUrl() != null && session.allows(view.getUrl());
    }

    private void toast(String message) {
        if (!closed) Toast.makeText(activity, message, Toast.LENGTH_SHORT).show();
    }

    boolean onShowFileChooser(ValueCallback<Uri[]> callback, FileChooserParams params) {
        if (!trusted() || chooser != null || pending != null || params.getMode() == FileChooserParams.MODE_SAVE) {
            callback.onReceiveValue(null);
            if (trusted()) toast("请先完成当前文件操作");
            return true;
        }
        chooser = callback;
        multiple = params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE;
        Intent open = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
        open.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple);
        LinkedHashSet<String> types = new LinkedHashSet<>();
        boolean any = false;
        for (String accept : params.getAcceptTypes()) {
            for (String raw : accept.split(",")) {
                String type = raw.trim().toLowerCase(Locale.ROOT);
                // Many providers report .py, .zip and .json as application/octet-stream.
                if (type.startsWith(".") || "*/*".equals(type)) any = true;
                else if (type.contains("/")) types.add(type);
            }
        }
        open.setType(!any && types.size() == 1 ? types.iterator().next() : "*/*");
        if (!any && types.size() > 1) open.putExtra(Intent.EXTRA_MIME_TYPES, types.toArray(new String[0]));
        try { activity.startActivityForResult(open, OPEN); }
        catch (RuntimeException e) {
            chooser = null;
            callback.onReceiveValue(null);
            toast("没有可用的文件选择器");
        }
        return true;
    }

    private boolean document(Uri uri) {
        return uri != null && "content".equals(uri.getScheme()) && uri.getAuthority() != null
                && !uri.getAuthority().startsWith(activity.getPackageName() + ".");
    }

    boolean onActivityResult(int request, int result, Intent data) {
        boolean ok = result == Activity.RESULT_OK && data != null && trusted();
        if (request == OPEN) {
            ValueCallback<Uri[]> callback = chooser;
            chooser = null;
            if (callback == null) return true;
            LinkedHashSet<Uri> files = new LinkedHashSet<>();
            if (ok) {
                if (document(data.getData())) files.add(data.getData());
                ClipData clip = data.getClipData();
                if (clip != null) for (int i = 0; i < clip.getItemCount() && (multiple || files.isEmpty()); i++) {
                    Uri uri = clip.getItemAt(i).getUri();
                    if (document(uri)) files.add(uri);
                }
            }
            callback.onReceiveValue(files.isEmpty() ? null : files.toArray(new Uri[0]));
            return true;
        }
        if (request != SAVE) return false;
        Download task = pending;
        if (task == null) return true;
        if (!ok || !document(data.getData())) { finish(task, null); return true; }
        Uri target = data.getData();
        String cookie = !task.blob() && session.allows(task.url)
                ? CookieManager.getInstance().getCookie(task.url) : null;
        io.execute(() -> {
            String message = "已保存 " + task.name;
            try (OutputStream out = activity.getContentResolver().openOutputStream(target, "wt")) {
                if (out == null) throw new IOException();
                if (task.blob()) writeBlob(task, out);
                else download(task, cookie, out);
            } catch (Exception e) {
                message = "保存失败，请检查文件大小、存储空间或登录状态后重试";
            }
            String resultMessage = message;
            ui.post(() -> finish(task, resultMessage));
        });
        return true;
    }

    private static final class Download {
        final long id, size;
        final String name, type, url;
        Download(long id, String url, String filename, String mime, long size) {
            this.id = id;
            this.url = url == null ? "" : url;
            this.size = size;
            String safe = filename == null ? "" : filename.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim();
            name = safe.isEmpty() || safe.matches("\\.+") ? "Elaina-export" : safe;
            String clean = mime == null ? "" : mime.split(";", 2)[0].trim();
            if (clean.isEmpty() || "application/octet-stream".equals(clean)) {
                String ext = name.substring(name.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT);
                clean = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
            }
            type = clean != null && clean.matches("[\\w.+-]+/[\\w.+-]+") ? clean : "application/octet-stream";
        }
        boolean blob() { return url.isEmpty(); }
    }

    private void offer(Download task) {
        pending = task;
        if (task.size > MAX_BYTES) { finish(task, "单个下载文件不能超过 128 MiB"); return; }
        if (!task.blob()) {
            Uri uri = Uri.parse(task.url);
            String host = uri.getHost();
            if (host == null || uri.getUserInfo() != null || task.url.contains("\\") ||
                    !("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()))) {
                finish(task,"不支持此下载链接");
                return;
            }
            if (!session.allows(task.url)) {
                if (!"https".equals(uri.getScheme())) { finish(task, "外部下载仅支持 HTTPS"); return; }
                external = new AlertDialog.Builder(activity).setTitle("下载外部文件")
                        .setMessage(host + "\n" + task.name)
                        .setNegativeButton("取消", (d, w) -> finish(task, null))
                        .setPositiveButton("选择保存位置", (d, w) -> saveAs(task))
                        .setOnCancelListener(d -> finish(task, null)).show();
                return;
            }
        }
        saveAs(task);
    }

    private void saveAs(Download task) {
        if (!trusted()) { finish(task, null); return; }
        try {
            activity.startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE).setType(task.type)
                    .putExtra(Intent.EXTRA_TITLE, task.name), SAVE);
        } catch (RuntimeException e) { finish(task, "不能打开系统保存窗口"); }
    }

    private void download(Download task, String cookie, OutputStream out) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(task.url).openConnection();
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setConnectTimeout(10000);
        c.setReadTimeout(30000);
        if (cookie != null && !cookie.isEmpty()) c.setRequestProperty("Cookie", cookie);
        try {
            if (c.getResponseCode() != 200 || c.getContentLengthLong() > MAX_BYTES) throw new IOException();
            try (InputStream in = c.getInputStream()) {
                byte[] buffer = new byte[32768];
                int count = 0, n;
                while ((n = in.read(buffer)) != -1) {
                    if (closed || (count += n) > MAX_BYTES) throw new IOException();
                    out.write(buffer, 0, n);
                }
            }
        } finally { c.disconnect(); }
    }

    // The panel clicks detached anchors and immediately revokes their object URLs.
    // Retain the selected Blob in its own renderer. No JavaScript interface is exposed.
    private static final String INSTALL =
            "(()=>{if(window.__elainaFiles)return;let job=null,seq=Date.now();const blobs=new Map();"
            + "const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);"
            + "URL.createObjectURL=b=>{const u=create(b);if(b instanceof Blob)blobs.set(u,b);return u};"
            + "URL.revokeObjectURL=u=>{blobs.delete(u);revoke(u)};"
            + "function read(j){const r=new FileReader(),part=j.b.slice(j.pos,j.pos+" + CHUNK + ");"
            + "j.pos+=part.size;r.onload=()=>j.chunk=r.result.split(',')[1];"
            + "r.onerror=()=>j.failed=true;r.readAsDataURL(part)}"
            + "function capture(a){const u=a.href;if(!u)return false;"
            + "const local=u.startsWith('blob:');"
            + "if(!local&&(!(a.hasAttribute('download')||a.classList.contains('message-file'))"
            + "||!/^https?:/.test(u)))return false;"
            + "if(job)return true;"
            + "const j=job={id:++seq,pos:0,name:a.download||'',url:local?'':u};"
            + "if(!local){j.name=j.name||a.pathname.split('/').pop();return true}"
            + "function ready(b){j.b=b;if(b.size>0&&b.size<=" + MAX_BYTES + ")read(j)}"
            + "if(blobs.has(u))ready(blobs.get(u));else fetch(u).then(r=>r.blob()).then(ready).catch(()=>j.failed=true);"
            + "return true}"
            + "const click=HTMLAnchorElement.prototype.click;"
            + "HTMLAnchorElement.prototype.click=function(){if(!capture(this))return click.call(this)};"
            + "document.addEventListener('click',e=>{const a=e.target.closest&&e.target.closest('a');"
            + "if(a&&capture(a)){e.preventDefault();e.stopImmediatePropagation()}},true);"
            + "window.__elainaFiles={peek(){const j=job;if(!j||(!j.b&&!j.url&&!j.failed))return null;"
            + "return {id:j.id,name:j.name,url:j.url,size:j.b?j.b.size:-1,type:j.b?j.b.type:'',failed:!!j.failed}},"
            + "take(id){const j=job;if(!j||j.id!==id||j.failed)return '';if(!j.chunk)return null;"
            + "const c=j.chunk;j.chunk=null;if(j.pos<j.b.size)read(j);return c},"
            + "clear(id){if(job&&job.id===id)job=null}}})()";
    private static final String FILES = "window.__elainaFiles&&window.__elainaFiles.";

    void onPageFinished() {
        if (!trusted()) return;
        view.evaluateJavascript(INSTALL, null);
        pollLater();
    }

    private void pollLater() {
        ui.removeCallbacks(poll);
        if (!closed && pending == null) ui.postDelayed(poll, 850);
    }

    private final Runnable poll = this::pollNow;

    private void pollNow() {
        if (!trusted() || pending != null) return;
        if (chooser != null || !view.isShown()) { pollLater(); return; }
        view.evaluateJavascript(FILES + "peek()", raw -> {
            if (pending != null || !trusted()) return;
            try {
                if (raw != null && raw.startsWith("{") && raw.length() < 32768) {
                    JSONObject j = new JSONObject(raw);
                    Download task = new Download(j.getLong("id"), j.optString("url"), j.optString("name"),
                            j.optString("type"), j.getLong("size"));
                    if (j.optBoolean("failed") || (task.blob() && task.size < 0)) {
                        pending = task;
                        finish(task, "导出文件读取失败");
                    } else offer(task);
                }
            } catch (Exception ignored) { /* The page may have changed while evaluating. */ }
            pollLater();
        });
    }

    private void writeBlob(Download task, OutputStream out) throws Exception {
        for (long left = task.size; left > 0;) {
            CompletableFuture<String> result = new CompletableFuture<>();
            ui.post(() -> readChunk(task, result));
            String encoded = result.get(15, TimeUnit.SECONDS);
            if (encoded == null || encoded.length() > CHUNK * 4 / 3) throw new IOException();
            byte[] bytes = Base64.decode(encoded, Base64.DEFAULT);
            if (bytes.length != Math.min(left, CHUNK)) throw new IOException();
            out.write(bytes);
            left -= bytes.length;
        }
    }

    private void readChunk(Download task, CompletableFuture<String> result) {
        if (!trusted() || task != pending) { result.complete(null); return; }
        view.evaluateJavascript(FILES + "take(" + task.id + ")", raw -> {
            if ("null".equals(raw)) ui.postDelayed(() -> readChunk(task, result), 25);
            else try {
                Object data = new JSONTokener(raw).nextValue();
                result.complete(data instanceof String ? (String)data : null);
            } catch (Exception e) { result.complete(null); }
        });
    }

    private void finish(Download task, String message) {
        if (pending != task) return;
        pending = null;
        external = null;
        if (task.id != 0 && trusted()) view.evaluateJavascript(FILES + "clear(" + task.id + ")", null);
        if (message != null) toast(message);
        pollLater();
    }

    void destroy() {
        closed = true;
        ui.removeCallbacksAndMessages(null);
        view.setDownloadListener(null);
        io.shutdownNow();
        if (external != null) external.dismiss();
        if (chooser != null) chooser.onReceiveValue(null);
        chooser = null;
        pending = null;
    }
}
