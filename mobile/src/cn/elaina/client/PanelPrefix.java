package cn.elaina.client;

import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.content.res.AssetManager;
import android.text.TextUtils;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;
import java.util.zip.GZIPInputStream;

import static java.nio.charset.StandardCharsets.UTF_8;

/** Adapt the shipped Vue build's root paths when a reverse proxy mounts Elaina under a directory. */
final class PanelPrefix {
    private static final Pattern PAGE = Pattern.compile("/web/(?:index\\.html|login|logs|plugins|database|"
            + "openapi|messages|statistics|market|config|update|custom/[\\p{L}\\p{N}._~-]{1,200})?/?");
    private static final Pattern SCRIPT = Pattern.compile("/web/assets/(?:index|ws|Layout|Login|Config|"
            + "Market|Update|Messages|MessageContent|messageVoice\\.worker)\\.js");

    private static final Pattern MOBILE = Pattern.compile("/web/(?:plugins|tools|platform|market|custom/[\\p{L}\\p{N}._~-]{1,200})/?");
    private static final String ASSETS = "/web/__elaina_mobile/";
    private static final String EXTENSION = "/api/web-pages/";

    // Serve the packaged phone controllers at the station's origin. Only the browser owns the
    // HttpOnly login cookie, even for file pickers, multipart requests and custom documents.
    private static WebResourceResponse mobile(AssetManager assets,PanelSession session,String route) {
        Map<String,String> headers = new HashMap<>();
        headers.put("Cache-Control","no-store");
        headers.put("Referrer-Policy","no-referrer");
        headers.put("X-Content-Type-Options","nosniff");
        try {
            if (route.startsWith(ASSETS)) {
                String file = route.substring(ASSETS.length());
                if (!file.matches("icons\\.js|panel(?:-[a-z]+)?\\.(css|js)")) return null;
                return new WebResourceResponse(file.endsWith(".js")?"application/javascript":"text/css",
                        "utf-8",200,"OK",headers,assets.open(file));
            }
            String name = route.substring(5).replaceFirst("/$","");
            String root = TextUtils.htmlEncode(session.prefix + ASSETS);
            String kind = name.startsWith("custom/") ? "custom" : name;
            String html = "<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
                    + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
                    + "<title>Elaina</title><link rel=\"stylesheet\" href=\"" + root + "panel.css\">"
                    + ("custom".equals(kind) ? "" : "<link rel=\"stylesheet\" href=\"" + root + "panel-" + kind + ".css\">")
                    + "<body data-site=\"" + TextUtils.htmlEncode(session.name) + "\" data-prefix=\""
                    + TextUtils.htmlEncode(session.prefix) + "\" data-appid=\"" + TextUtils.htmlEncode(session.appid)
                    + "\" data-route=\"" + TextUtils.htmlEncode(name) + "\"><main id=\"views\"></main>"
                    + "<div id=\"notice\" role=\"status\" hidden></div><script src=\"" + root + "icons.js\"></script>"
                    + ("platform".equals(kind) ? "<script src=\"" + root + "panel-qr.js\"></script><script src=\""
                        + root + "panel-targets.js\"></script>" : "")
                    + ("custom".equals(kind) ? "" : "<script src=\"" + root + "panel-" + kind + ".js\"></script>")
                    + "<script src=\"" + root + "panel.js\"></script></body></html>";
            return new WebResourceResponse("text/html","utf-8",200,"OK",headers,new ByteArrayInputStream(html.getBytes(UTF_8)));
        } catch (IOException e) {
            return new WebResourceResponse("text/plain","utf-8",404,"Missing asset",headers,new ByteArrayInputStream(new byte[0]));
        }
    }

    static WebResourceResponse intercept(AssetManager assets, PanelSession session, WebResourceRequest request) {
        String prefix = session.prefix;
        if (!"GET".equals(request.getMethod())) return null;
        String url = request.getUrl().toString();
        if (!session.allows(url)) return null;
        String path = request.getUrl().getEncodedPath().substring(prefix.length());
        String route = android.net.Uri.decode(path);
        // A reload or history navigation uses the extension's real document URL.
        // Leave fetches for the original HTML and all plugin APIs to WebView.
        if (request.isForMainFrame() && route.startsWith(EXTENSION))
            route = "/web/custom/" + route.substring(EXTENSION.length());
        if (route.startsWith(ASSETS) || (request.isForMainFrame() && MOBILE.matcher(route).matches()))
            return mobile(assets,session,route);
        if (prefix.isEmpty()) return null;
        boolean html = request.isForMainFrame() && PAGE.matcher(android.net.Uri.decode(path)).matches();
        if (!html && !SCRIPT.matcher(path).matches()) return null;

        // These static files are public in web/setup.py. Do not forward cookies, authorization,
        // request headers or redirects. WebView handles all APIs, uploads and plugin documents.
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(15000);
            conn.setUseCaches(false);
            conn.setRequestProperty("Accept-Encoding", "identity");
            if (conn.getResponseCode() != 200) throw new IOException();
            String mime = String.valueOf(conn.getContentType()).split(";", 2)[0].trim().toLowerCase(Locale.ROOT);
            if (html ? !mime.equals("text/html") : !mime.matches("(application|text)/(java|ecma)script"))
                throw new IOException();
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            try (InputStream raw = conn.getInputStream();
                 InputStream in = "gzip".equalsIgnoreCase(conn.getContentEncoding()) ? new GZIPInputStream(raw) : raw) {
                byte[] chunk = new byte[16384];
                int n;
                while ((n = in.read(chunk)) != -1) {
                    if (bytes.size() + n > 2 * 1024 * 1024) throw new IOException();
                    bytes.write(chunk, 0, n);
                }
            }
            String source = bytes.toString("UTF-8");
            if (html) {
                if (source.contains("src=\"/web/assets/index.js")) {
                    source = source.replace("src=\"/web/", "src=\"" + prefix + "/web/")
                            .replace("href=\"/web/", "href=\"" + prefix + "/web/");
                }
            } else {
                // Vue history, Vite preload paths, icons, workers and WASM.
                if (!source.contains("\"" + prefix + "/web/"))
                    source = source.replace("\"/web/", "\"" + prefix + "/web/");
                // Axios handles the whole API, including custom-page iframe and QR base URLs.
                if (path.equals("/web/assets/index.js") && source.contains("\"/api/auth/check\""))
                    source = source.replace("baseURL:\"\"", "baseURL:\"" + prefix + "\"");
                // These requests bypass Axios.
                source = source.replace("location.host}/ws/panel", "location.host}" + prefix + "/ws/panel")
                        .replace("location.origin}/api/sse/panel", "location.origin}" + prefix + "/api/sse/panel")
                        .replace("EventSource(\"/api/update/", "EventSource(\"" + prefix + "/api/update/")
                        .replace("location.origin+\"/api/media/", "location.origin+\"" + prefix + "/api/media/")
                        .replace("new URL(r,window.location.origin)", "new URL(\"" + prefix + "\"+r,window.location.origin)");
            }
            Map<String,String> headers = new HashMap<>();
            headers.put("Cache-Control", "no-store");
            for (String key : new String[]{"Content-Security-Policy","X-Content-Type-Options","Referrer-Policy",
                    "X-Frame-Options","Permissions-Policy","Cross-Origin-Opener-Policy","Cross-Origin-Embedder-Policy",
                    "Cross-Origin-Resource-Policy"}) {
                String value = conn.getHeaderField(key);
                if (value != null) headers.put(key,value);
            }
            return new WebResourceResponse(mime,"utf-8",200,"OK",headers,new ByteArrayInputStream(source.getBytes(UTF_8)));
        } catch (IOException e) {
            return new WebResourceResponse("text/plain","utf-8",502,"Panel asset unavailable",
                    null,new ByteArrayInputStream("无法加载子目录面板资源".getBytes(UTF_8)));
        } finally {
            if (conn != null) conn.disconnect();
        }
    }
}
