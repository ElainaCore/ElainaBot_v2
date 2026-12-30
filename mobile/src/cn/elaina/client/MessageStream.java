package cn.elaina.client;

import android.os.Handler;
import android.os.Looper;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.util.ArrayDeque;
import java.util.concurrent.ExecutorService;
import org.json.JSONArray;
import org.json.JSONObject;
import static java.nio.charset.StandardCharsets.UTF_8;

/** Foreground-only subscription to the station's existing panel event stream. */
final class MessageStream {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final WebView view;
    private final SiteClient client;
    private final ExecutorService workers;
    private String site = "", appid = "";
    private int ticket, retry;
    private boolean paused, closed;
    private volatile Subscription current;
    private final Runnable reconnect = this::start;

    MessageStream(WebView view, SiteClient client, ExecutorService workers) {
        this.view = view;
        this.client = client;
        this.workers = workers;
        view.addJavascriptInterface(this,"ElainaMessages");
    }

    @JavascriptInterface public void watch(String site, String appid, int ticket) {
        main.post(() -> {
            if (closed) return;
            stop();
            this.site = site;
            this.appid = appid;
            this.ticket = ticket;
            retry = 0;
            start();
        });
    }

    void pause() { paused = true; stop(); }
    void resume() { paused = false; start(); }
    void close() {
        closed = true;
        stop();
        view.removeJavascriptInterface("ElainaMessages");
    }

    private void start() {
        if (closed || paused || site.isEmpty() || appid.isEmpty() || current != null) return;
        current = new Subscription();
        workers.execute(current);
    }

    private void stop() {
        main.removeCallbacks(reconnect);
        Subscription old = current;
        current = null;
        if (old != null) {
            if (!closed) signal(false);
            HttpURLConnection c = old.connection;
            if (c != null) workers.execute(c::disconnect);
        }
    }

    private void signal(boolean connected) {
        view.evaluateJavascript("window.receiveMessages && window.receiveMessages("+ticket+","+connected+")",null);
    }

    private final class Subscription implements Runnable {
        final String id = site, bot = appid;
        final ArrayDeque<JSONObject> pending = new ArrayDeque<>();
        int queuedChars;
        volatile HttpURLConnection connection;

        @Override public void run() {
            try {
                if (current != this) return;
                connection = client.messageStream(id,bot);
                if (current != this || connection.getResponseCode()!=200 ||
                        !String.valueOf(connection.getContentType()).startsWith("text/event-stream")) return;
                // The framework writes one JSON packet per data line and a heartbeat every 25 s.
                try (InputStreamReader reader = new InputStreamReader(connection.getInputStream(),UTF_8)) {
                    char[] block = new char[8192];
                    StringBuilder line = new StringBuilder();
                    int n;
                    while (current == this && (n=reader.read(block))!=-1) {
                        for (int i=0; i<n; i++) {
                            if (block[i]=='\n') {
                                if (line.length()<=262144 && line.indexOf("data:")==0) accept(line.substring(5));
                                line.setLength(0);
                            } else if (line.length()<=262144) line.append(block[i]);
                        }
                    }
                }
            } catch (Exception ignored) {
                // History polling also works with offline or older stations and buffering proxies.
            } finally {
                if (connection != null) connection.disconnect();
                main.post(() -> {
                    if (current != this) return;
                    deliver();
                    signal(false);
                    current = null;
                    main.postDelayed(reconnect,Math.min(30000,1000 << Math.min(5,retry++)));
                });
            }
        }

        private void accept(String json) {
            try {
                JSONObject event = new JSONObject(json);
                if ("init".equals(event.optString("type"))) {
                    main.post(() -> { if (current==this) signal(true); });
                    return;
                }
                if (!"new_log".equals(event.optString("type"))) return;
                JSONObject data = event.getJSONObject("data");
                if (!"message".equals(data.optString("log_type")) || !bot.equals(data.optString("appid"))) return;
                // Never forward framework, console, or other robots' logs to the local page.
                synchronized (pending) {
                    if (pending.size()>=100 || queuedChars+json.length()>524288) return;
                    if (pending.isEmpty()) main.postDelayed(this::deliver,40);
                    queuedChars+=json.length();
                    pending.addLast(data);
                }
            } catch (org.json.JSONException ignored) { /* Skip malformed events. */ }
        }

        private void deliver() {
            if (current != this) return;
            JSONArray batch = new JSONArray();
            synchronized (pending) {
                while (!pending.isEmpty()) batch.put(pending.removeFirst());
                queuedChars=0;
            }
            if (batch.length()==0) return;
            retry = 0;
            String json = JSONObject.quote(batch.toString()).replace("\u2028","\\u2028").replace("\u2029","\\u2029");
            view.evaluateJavascript("window.receiveMessages && window.receiveMessages("+ticket+","+json+")",null);
        }
    }
}
