package cn.elaina.client;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import android.util.LruCache;
import android.webkit.WebResourceResponse;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpCookie;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URL;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.util.Arrays;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import javax.net.ssl.SSLException;

import static java.nio.charset.StandardCharsets.UTF_8;

/** Only public site metadata and explicitly allowed panel responses cross the WebView bridge. */
final class SiteClient {
    private static final String LOGIN = "/api/auth/login";
    private static final String LOGOUT = "/api/auth/logout";
    private static final String SEND = "/api/message/send";
    private static final Pattern STATS = Pattern.compile(
        "/api/statistics/(core|events|chart|top|totals|hourly)\\?appid=([a-zA-Z0-9_-]{0,128})(?:&days=(7|14|30))?");
    private static final String ALIAS = "elaina.client.sessions.v1";
    private static final int MAX_MEDIA = MediaPicker.MAX_BYTES;
    // Serialize preference updates across activity recreation, never across HTTP calls.
    private static final Object LOCK = new Object();
    private final Context context;
    private final SharedPreferences prefs;
    // Voice and video share a single bounded preview cache until history supplies the station URL.
    private final LruCache<String,byte[]> previews = new LruCache<String,byte[]>(MAX_MEDIA) {
        @Override protected int sizeOf(String key, byte[] value) { return value.length; }
    };

    SiteClient(Context context) {
        this.context = context.getApplicationContext();
        prefs = this.context.getSharedPreferences("sites", Context.MODE_PRIVATE);
    }

    String call(String action, String argsJson) {
        try {
            JSONObject args = new JSONObject(argsJson == null || argsJson.isEmpty() ? "{}" : argsJson);
            Object data;
            switch (action) {
                case "login": data = login(args); break;
                case "request": data = request(args); break;
                case "remove": data = remove(args.getString("id")); break;
                case "select":
                case "rename":
                case "choose":
                case "sites": data = local(action, args); break;
                default: throw new Failure(400, "不支持的操作");
            }
            return new JSONObject().put("ok", true).put("data", data).toString();
        } catch (Failure e) {
            return error(e.status, e.getMessage());
        } catch (SocketTimeoutException e) {
            return error(0, "连接超时，请检查站点地址和网络");
        } catch (SSLException e) {
            return error(0, "HTTPS 连接失败，请检查站点证书或协议");
        } catch (IOException e) {
            return error(0, "无法连接站点，请检查网络、地址和端口");
        } catch (JSONException | IllegalArgumentException e) {
            return error(400, "请求参数格式错误");
        } catch (Exception e) {
            return error(500, "无法处理请求，请重新登录或重试");
        }
    }

    private static final class Failure extends Exception {
        final int status;
        Failure(int status, String reason) { super(reason); this.status = status; }
    }

    private static String error(int status, String message) {
        return "{\"ok\":false,\"status\":" + status + ",\"message\":" + JSONObject.quote(message) + "}";
    }

    static String normalize(String input) throws Failure {
        try {
            String raw = input.trim();
            boolean bare = !raw.contains("://");
            if (bare) {
                String host = raw.split("/", 2)[0];
                if (!host.startsWith("[") && host.indexOf(':') != host.lastIndexOf(':'))
                    raw = "[" + host + "]" + raw.substring(host.length());
                raw = "http://" + raw;
            }
            URI uri = new URI(raw);
            String scheme = uri.getScheme().toLowerCase(Locale.ROOT);
            if (!scheme.equals("http") && !scheme.equals("https")) throw new IllegalArgumentException();
            String host = uri.getHost();
            int port = uri.getPort();
            if (host == null || host.contains("%") || uri.getRawAuthority().endsWith(":")
                    || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null
                    || port == 0 || port > 65535) throw new IllegalArgumentException();
            if (bare && port < 0) port = 5200;
            if (port == (scheme.equals("https") ? 443 : 80)) port = -1;
            String path = uri.getPath().replaceFirst("/+$", "");
            if (!path.matches("[\\p{L}\\p{N}._~/-]*") || path.contains("//") || dotSegment(path))
                throw new IllegalArgumentException();
            if (path.endsWith("/web")) path = path.substring(0, path.length() - 4);
            return new URI(scheme, null, host.toLowerCase(Locale.ROOT), port, path, null, null).toASCIIString();
        } catch (Exception e) {
            throw new Failure(400, "请输入有效的 IP、主机名或完整站点地址");
        }
    }

    private static boolean dotSegment(String path) {
        for (String part : path.split("/"))
            if (part.equals(".") || part.equals("..")) return true;
        return false;
    }

    private JSONObject state() throws JSONException {
        return new JSONObject(prefs.getString("state", "{\"sites\":[],\"active\":\"\"}"));
    }

    private void save(JSONObject state) throws Failure {
        if (!prefs.edit().putString("state", state.toString()).commit())
            throw new Failure(500, "站点保存失败，请检查可用存储空间");
    }

    private static JSONObject site(JSONArray sites, String id) throws JSONException, Failure {
        for (int i = 0; i < sites.length(); i++) {
            JSONObject s = sites.getJSONObject(i);
            if (s.getString("id").equals(id)) return s;
        }
        throw new Failure(404, "站点已移除");
    }

    private JSONObject snapshot(String id) throws Exception {
        synchronized (LOCK) { return site(state().getJSONArray("sites"), id); }
    }

    private JSONObject activeSite(String id) throws Exception {
        synchronized (LOCK) {
            JSONObject state = state();
            if (!id.equals(state.getString("active"))) throw new Failure(409, "当前站点已切换");
            return site(state.getJSONArray("sites"),id);
        }
    }

    HttpURLConnection messageStream(String id, String appid) throws Exception {
        JSONObject selected = activeSite(id);
        if (appid.isEmpty() || !appid.equals(selected.optString("appid"))) throw new Failure(409, "机器人已切换");
        HttpURLConnection c = connection(selected.getString("url") + "/api/sse/panel",cookie(selected),40000);
        c.setRequestProperty("Accept","text/event-stream");
        return c;
    }

    // The session stays native. The local HTML only passes a saved site ID and a panel route.
    PanelSession panel(String id) throws Exception {
        JSONObject selected = activeSite(id);
        return new PanelSession(selected.getString("url"), selected.getString("name"),
                selected.optString("appid"), cookie(selected));
    }

    private static boolean authenticated(JSONObject s) {
        return s.has("sealed") && s.optLong("expires") > System.currentTimeMillis();
    }

    private static JSONObject describe(JSONObject s) throws JSONException {
        return new JSONObject().put("id", s.getString("id")).put("name", s.getString("name"))
                .put("url", s.getString("url")).put("appid", s.optString("appid"))
                .put("authenticated", authenticated(s));
    }

    private static JSONObject list(JSONObject state) throws JSONException {
        JSONArray sites = state.getJSONArray("sites"), result = new JSONArray();
        for (int i = 0; i < sites.length(); i++) result.put(describe(sites.getJSONObject(i)));
        return new JSONObject().put("sites", result).put("active", state.getString("active"));
    }

    private JSONObject local(String action, JSONObject args) throws Exception {
        synchronized (LOCK) {
            JSONObject state = state();
            if ("sites".equals(action)) return list(state);
            String id = args.getString("id");
            JSONObject s = site(state.getJSONArray("sites"), id);
            if ("select".equals(action)) {
                state.put("active", id);
            } else if ("rename".equals(action)) {
                String name = args.getString("name").trim();
                if (name.isEmpty() || name.length() > 32) throw new Failure(400, "站点名称应在 1 至 32 个字符之间");
                s.put("name",name);
            } else {
                String appid = args.getString("appid");
                if (!appid.matches("[a-zA-Z0-9_-]{0,128}")) throw new Failure(400, "机器人 ID 无效");
                s.put("appid", appid);
            }
            save(state);
            return describe(s);
        }
    }

    private JSONObject login(JSONObject args) throws Exception {
        String url = normalize(args.getString("url"));
        String password = args.getString("password");
        if (password.isEmpty()) throw new Failure(400, "请输入站点密钥");
        HttpCookie session = (HttpCookie) exchange(url, LOGIN, null, new JSONObject().put("password", password));
        long ttl = session.getMaxAge();
        if (ttl < 0 || ttl > 604800L) ttl = 604800L;
        synchronized (LOCK) {
            JSONObject state = state(), s = null;
            JSONArray sites = state.getJSONArray("sites");
            for (int i = 0; i < sites.length(); i++) {
                JSONObject old = sites.getJSONObject(i);
                if (url.equals(old.getString("url"))) { s = old; break; }
            }
            if (s == null) {
                s = new JSONObject().put("id", UUID.randomUUID().toString()).put("url", url);
                sites.put(s);
            }
            String name = args.optString("name").trim();
            if (name.isEmpty()) name = s.optString("name", url.substring(url.indexOf("://") + 3));
            s.put("name", name).put("expires", System.currentTimeMillis() + ttl * 1000L);
            s.put("sealed", seal(s, session.getName() + "=" + session.getValue()));
            save(state.put("active", s.getString("id")));
            return describe(s);
        }
    }

    private JSONObject remove(String id) throws Exception {
        JSONObject removed;
        synchronized (LOCK) {
            JSONObject state = state();
            JSONArray sites = state.getJSONArray("sites");
            removed = site(sites, id);
            for (int i = 0; i < sites.length(); i++) {
                if (sites.getJSONObject(i) == removed) { sites.remove(i); break; }
            }
            if (id.equals(state.getString("active")))
                state.put("active", sites.length() == 0 ? "" : sites.getJSONObject(0).getString("id"));
            save(state);
        }
        try {
            if (authenticated(removed))
                exchange(removed.getString("url"), LOGOUT, cookie(removed), new JSONObject());
        } catch (Exception ignored) { /* Local removal also works offline. */ }
        synchronized (LOCK) { return list(state()); }
    }

    // An old in-flight request must never clear a newly issued session.
    private void expire(JSONObject old) throws Exception {
        synchronized (LOCK) {
            JSONObject state = state();
            JSONArray sites = state.getJSONArray("sites");
            for (int i = 0; i < sites.length(); i++) {
                JSONObject s = sites.getJSONObject(i);
                if (s.getString("id").equals(old.getString("id")) && s.optString("sealed").equals(old.optString("sealed"))) {
                    s.remove("sealed");
                    s.remove("expires");
                    save(state);
                    break;
                }
            }
        }
    }

    private static SecretKey key() throws GeneralSecurityException, IOException {
        synchronized (LOCK) {
            KeyStore store = KeyStore.getInstance("AndroidKeyStore");
            store.load(null);
            SecretKey existing = (SecretKey) store.getKey(ALIAS, null);
            if (existing != null) return existing;
            KeyGenerator gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
            gen.init(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256).build());
            return gen.generateKey();
        }
    }

    private static byte[] binding(JSONObject s) throws JSONException {
        return (s.getString("id") + "\n" + s.getString("url")).getBytes(UTF_8);
    }

    private static String seal(JSONObject s, String token) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key());
        cipher.updateAAD(binding(s));
        return Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP) + "."
                + Base64.encodeToString(cipher.doFinal(token.getBytes(UTF_8)), Base64.NO_WRAP);
    }

    private static String cookie(JSONObject s) throws Failure {
        if (authenticated(s)) {
            try {
                String[] parts = s.getString("sealed").split("\\.", 2);
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)));
                cipher.updateAAD(binding(s));
                return new String(cipher.doFinal(Base64.decode(parts[1], Base64.NO_WRAP)), UTF_8);
            } catch (Exception ignored) { /* Device key lost or invalidated. */ }
        }
        throw new Failure(401, "登录已过期，请重新登录站点");
    }

    private Object request(JSONObject args) throws Exception {
        JSONObject s = snapshot(args.getString("id"));
        String path = args.getString("path");
        JSONObject body = args.isNull("body") ? null : args.getJSONObject("body");
        validate(path, body, s.optString("appid"));
        try {
            return exchange(s.getString("url"), path, cookie(s), body);
        } catch (Failure e) {
            if (e.status == 401) expire(s);
            throw e;
        }
    }

    private static void only(JSONObject body, String... allowed) throws Failure {
        List<String> keys = Arrays.asList(allowed);
        for (Iterator<String> it = body.keys(); it.hasNext(); )
            if (!keys.contains(it.next())) throw new Failure(400, "不支持的参数");
    }

    private static void messageTarget(JSONObject body, String field) throws Exception {
        String id = body.getString(field);
        if (!id.matches("[A-Za-z0-9_.=+~-]{1,256}") || id.equals(".") || id.equals(".."))
            throw new Failure(400, "无效的会话或成员 ID");
    }

    private static boolean mediaUrl(String value) {
        try {
            URI uri = URI.create(value);
            return ("https".equalsIgnoreCase(uri.getScheme()) || "http".equalsIgnoreCase(uri.getScheme()))
                    && uri.getHost() != null && uri.getRawUserInfo() == null
                    && !uri.getRawAuthority().endsWith(":") && uri.getPort() != 0 && uri.getPort() <= 65535;
        } catch (IllegalArgumentException invalid) { return false; }
    }

    private static boolean statistics(String path, String appid) {
        Matcher parts = STATS.matcher(path);
        // The framework treats an explicit empty appid as this station's running bots.
        return parts.matches() && (parts.group(2).isEmpty() || parts.group(2).equals(appid))
                && (parts.group(3) == null || "chart".equals(parts.group(1)));
    }

    private static void validate(String path, JSONObject body, String appid) throws Exception {
        if (body == null) {
            if (path.equals("/api/bots") || path.equals("/api/system/info") || path.equals("/api/database/list")
                    || path.equals("/api/web-pages")
                    || (!appid.isEmpty() && (path.equals("/api/message/remarks")
                        || path.equals("/api/message/group-info/auto-refresh")))
                    || statistics(path, appid)
                    || (!appid.isEmpty() && path.equals("/api/logs/recent?type=lifecycle&appid=" + appid))) return;
            throw new Failure(403, "不支持的读取接口");
        }
        if (appid.isEmpty() || !appid.equals(body.optString("appid", appid)))
            throw new Failure(409, "请重新选择当前机器人");
        if (path.equals("/api/database/query")) {
            only(body, "path", "table", "page", "page_size", "order_by", "order_dir", "appid");
            String db = body.getString("path");
            int page = body.has("page") ? body.getInt("page") : 1;
            int size = body.has("page_size") ? body.getInt("page_size") : 50;
            if (!db.endsWith("/" + appid + "/data.db") || db.contains("\\") || dotSegment(db)
                    || !body.getString("table").matches("members|groups_users")
                    || page < 1 || page > 1000000 || size < 1 || size > 200
                    || !body.optString("order_by").matches("[a-zA-Z_0-9]{0,64}")
                    || !body.optString("order_dir", "DESC").matches("(?i)asc|desc"))
                throw new Failure(400, "联系人查询参数不正确");
            body.put("page", page).put("page_size", size);
            return;
        }
        body.put("appid", appid);
        switch (path) {
            case "/api/message/nickname":
            case "/api/message/user-groups":
                only(body, "appid", "user_id");
                messageTarget(body, "user_id");
                return;
            case "/api/message/group-roles":
                only(body, "appid", "group_id", "user_ids");
                messageTarget(body, "group_id");
                if (body.has("user_ids") && body.getJSONArray("user_ids").length() > 500)
                    throw new Failure(400, "一次最多查询 500 个成员");
                return;
            case "/api/message/group-blacklist":
                only(body, "appid", "group_id", "cursor");
                messageTarget(body, "group_id");
                return;
            case "/api/message/group-member/unmute":
            case "/api/message/group-member/remove":
            case "/api/message/group-member/blacklist":
            case "/api/message/group-member/unblacklist":
                only(body, "appid", "group_id", "user_id");
                messageTarget(body, "group_id");
                messageTarget(body, "user_id");
                return;
            case "/api/message/group-member/mute":
                only(body, "appid", "group_id", "user_id", "minutes");
                messageTarget(body, "group_id");
                messageTarget(body, "user_id");
                int minutes = body.getInt("minutes");
                if (minutes < 1 || minutes > 43200 || minutes != body.getDouble("minutes"))
                    throw new Failure(400, "禁言时长为 1 至 43200 分钟");
                return;
            case "/api/message/recall":
                only(body, "appid", "chat_type", "chat_id", "message_id");
                messageTarget(body, "chat_id");
                if (!body.getString("chat_type").matches("group|user") || body.getString("message_id").isEmpty())
                    throw new Failure(400, "请选择要撤回的消息");
                return;
            case "/api/message/remarks":
                only(body, "appid", "group_id", "group_qq", "remark");
                messageTarget(body, "group_id");
                if (!body.getString("group_qq").matches("|[0-9]{5,15}") || body.getString("remark").length() > 128)
                    throw new Failure(400, "请检查群号和备注");
                return;
            case "/api/message/remarks/delete":
                only(body, "appid", "group_id");
                messageTarget(body, "group_id");
                return;
            case "/api/message/group-info/refresh":
                only(body, "appid", "group_id", "allow_left");
                messageTarget(body, "group_id");
                return;
            case "/api/message/group-info/auto-refresh":
                only(body, "appid", "enabled", "action");
                if (!(body.get("enabled") instanceof Boolean) || (body.has("action")
                        && (!body.getBoolean("enabled") || !body.getString("action").matches("resume|restart"))))
                    throw new Failure(400, "群资料更新参数不正确");
                return;
            case "/api/message/nicknames":
                only(body, "appid", "user_ids");
                if (body.getJSONArray("user_ids").length() > 500) throw new Failure(400, "一次最多查询 500 个昵称");
                return;
            case "/api/message/group-members":
                only(body, "appid", "group_id");
                return;
            case "/api/message/group-announces":
                only(body, "appid", "group_id", "cursor", "limit");
                return;
            case "/api/message/chats":
                only(body, "appid", "type", "search", "page", "page_size");
                return;
            case "/api/message/history":
                only(body, "appid", "chat_type", "chat_id", "limit", "cursor", "before_date", "include_raw", "date", "raw_id");
                if (body.has("raw_id") && (!body.getString("date").matches("[0-9]{4}-[0-9]{2}-[0-9]{2}") || body.getLong("raw_id") <= 0))
                    throw new Failure(400, "消息记录编号或日期不正确");
                return;
            case SEND:
                only(body, "appid", "chat_type", "chat_id", "msg_id", "msg_type", "content", "send_mode",
                        "file_token", "media_file_type", "message_reference_id", "quote_message_id",
                        "ark_template_id", "card_type");
                if (!body.getString("chat_type").matches("group|user") || body.getString("chat_id").trim().isEmpty())
                    throw new Failure(400, "请选择发送对象");
                if (!body.optString("send_mode", "default").matches("default|active|passive"))
                    throw new Failure(400, "不支持的发送方式");
                if (body.optString("msg_type", "text").matches("text|markdown|ark|card") && !body.has("file_token")) return;
                if ("media".equals(body.optString("msg_type")) && body.optString("media_file_type").matches("[1-4]")) {
                    if (body.has("file_token") || mediaUrl(body.optString("content"))) return;
                    throw new Failure(400, "请输入有效的 HTTP 或 HTTPS 媒体地址");
                }
                throw new Failure(400, "不支持的消息类型");
            default: throw new Failure(403, "不支持的请求接口");
        }
    }

    private static HttpURLConnection connection(String url, String session, int timeout) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(Math.min(8000, timeout));
        c.setReadTimeout(timeout);
        c.setUseCaches(false);
        if (session != null) c.setRequestProperty("Cookie", session);
        return c;
    }

    private static HttpCookie readSession(HttpURLConnection c) throws Failure {
        for (Map.Entry<String, List<String>> header : c.getHeaderFields().entrySet()) {
            if (!"Set-Cookie".equalsIgnoreCase(header.getKey())) continue;
            for (String value : header.getValue()) {
                try {
                    for (HttpCookie token : HttpCookie.parse(value)) {
                        if (token.getName().matches("elaina_session(_[A-Za-z0-9]+)?")
                                && token.getValue().matches("[a-zA-Z0-9_-]+") && token.getMaxAge() != 0) {
                            if (token.getSecure() && !"https".equals(c.getURL().getProtocol()))
                                throw new Failure(400, "请使用 HTTPS 登录此站点");
                            return token;
                        }
                    }
                } catch (IllegalArgumentException ignored) { /* Ignore unrelated cookies. */ }
            }
        }
        throw new Failure(502, "站点未返回有效的面板会话");
    }

    private Object exchange(String base, String path, String session, JSONObject body) throws Exception {
        boolean media = SEND.equals(path) && "media".equals(body.optString("msg_type"));
        HttpURLConnection c = connection(base + path, session, LOGOUT.equals(path) ? 2000 : media ? 60000 : 20000);
        try {
            c.setRequestProperty("Accept", "application/json");
            if (body != null) {
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                // A media URL is JSON for the station. Only a local picker token needs a file upload.
                if (media && body.has("file_token")) upload(c, base, body);
                else {
                    byte[] bytes = body.toString().getBytes(UTF_8);
                    c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    c.setFixedLengthStreamingMode(bytes.length);
                    try (OutputStream out = c.getOutputStream()) { out.write(bytes); }
                }
            }
            int status = c.getResponseCode();
            if (status >= 300 && status < 400) throw new Failure(status, "站点发生跳转，请直接填写最终地址");
            boolean failed = status < 200 || status >= 400;
            if (status == 401 && !LOGIN.equals(path)) throw new Failure(401, "登录已过期，请重新登录站点");
            ByteArrayOutputStream result = new ByteArrayOutputStream();
            try (InputStream in = failed ? c.getErrorStream() : c.getInputStream()) {
                if (in != null) copy(in, result, 12 * 1024 * 1024);
            }
            JSONObject json;
            try {
                json = new JSONObject(result.toString("UTF-8"));
            } catch (JSONException e) {
                throw new Failure(failed ? status : 502, "无法识别站点响应，请确认面板地址（HTTP " + status + "）");
            }
            // A manual group check can report a definite departure instead of a new snapshot.
            // Pass only the membership result and the panel's explanatory message.
            if (status == 409 && path.equals("/api/message/group-info/refresh")
                    && (json.optBoolean("left_group") || json.optBoolean("removed"))) {
                return new JSONObject().put("left_group",json.optBoolean("left_group"))
                    .put("removed",json.optBoolean("removed")).put("message",json.optString("message"));
            }
            if (failed || !json.optBoolean("success", true))
                throw new Failure(failed ? status : 400, json.optString("message", json.optString("error", "请求失败")));
            if (LOGIN.equals(path)) {
                if (!json.optBoolean("success")) throw new Failure(502, "请确认站点为 ElainaBot 面板");
                return readSession(c);
            }
            // The group role API returns the bot's privilege alongside the member map.
            if (path.equals("/api/message/group-roles"))
                return new JSONObject().put("members", json.getJSONObject("data"))
                    .put("bot_is_admin", json.optBoolean("bot_is_admin", false))
                    .put("bot_can_unmute", json.optBoolean("bot_can_unmute", false))
                    .put("bot_can_blacklist", json.optBoolean("bot_can_blacklist", false))
                    .put("bot_can_remove", json.optBoolean("bot_can_remove", false));
            return json.has("data") ? json.get("data") : json;
        } finally {
            c.disconnect();
        }
    }

    private static void copy(InputStream in, ByteArrayOutputStream out, int limit) throws IOException, Failure {
        byte[] buffer = new byte[16384];
        int total = 0, n;
        while ((n = in.read(buffer)) != -1) {
            total += n;
            if (total > limit) throw new Failure(413, limit == MAX_MEDIA ? MediaPicker.SIZE_ERROR : "站点返回的数据过大");
            out.write(buffer, 0, n);
        }
    }

    private static final class UploadBuffer extends ByteArrayOutputStream {
        byte[] media(int start) { return Arrays.copyOfRange(buf,start,count); }
    }

    private void upload(HttpURLConnection c, String base, JSONObject fields) throws Exception {
        String ticket = fields.getString("file_token");
        Uri uri = MediaPicker.take(ticket);
        fields.remove("file_token");
        if (uri == null) throw new Failure(400, "请重新选择文件");
        String filename = MediaPicker.name(context, uri);
        if (filename == null || filename.isEmpty()) filename = "file";
        filename = filename.replaceAll("[\\p{Cntrl}\"/\\\\]", "_");
        String boundary = "Elaina" + UUID.randomUUID().toString().replace("-", "");
        UploadBuffer bytes = new UploadBuffer();
        for (Iterator<String> it = fields.keys(); it.hasNext(); ) {
            String key = it.next();
            bytes.write(("--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + key
                    + "\"\r\n\r\n" + fields.optString(key) + "\r\n").getBytes(UTF_8));
        }
        bytes.write(("--" + boundary + "\r\nContent-Disposition: form-data; name=\"media\"; filename=\""
                + filename + "\"\r\nContent-Type: application/octet-stream\r\n\r\n").getBytes(UTF_8));
        int start = bytes.size();
        try (InputStream in = context.getContentResolver().openInputStream(uri)) {
            if (in == null) throw new Failure(400, "无法打开文件");
            copy(in, bytes, MAX_MEDIA);
        } catch (IOException | SecurityException e) {
            throw new Failure(400, "无法读取文件，请重新选择");
        }
        if (start == bytes.size()) throw new Failure(400, "不能发送空文件");
        int type = fields.optInt("media_file_type");
        if (type==2 || type==3)
            previews.put(base + (type==2 ? "/video/" : "/recorded/") + ticket, bytes.media(start));
        bytes.write(("\r\n--" + boundary + "--\r\n").getBytes(UTF_8));
        c.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
        c.setFixedLengthStreamingMode(bytes.size());
        try (OutputStream out = c.getOutputStream()) { bytes.writeTo(out); }
    }

    byte[] image(String id, String path) throws Exception {
        if (path == null || !path.matches("/api/media/[a-fA-F0-9]{32}\\.(png|jpg|jpeg|gif|webp)")) return null;
        return stationMedia(id,path);
    }

    byte[] voice(String id, String source) throws Exception {
        if (source.matches("/recorded/[a-f0-9-]{36}"))
            return previews.get(snapshot(id).getString("url") + source);
        if (source.matches("/api/media/[a-fA-F0-9]{32}\\.(silk|slk|wav|mp3|m4a|ogg|opus|amr|aac|3gp|flac)"))
            return stationMedia(id,source);
        if (source.length()>8192) return null;
        URI remote = new URI(source);
        if (!"https".equals(remote.getScheme()) || remote.getHost()==null || remote.getUserInfo()!=null ||
            remote.getPort()!=-1 || !MainActivity.imageHost(remote.getHost())) return null;
        // No site credentials or redirects on a QQ attachment.
        return readMedia(connection(remote.toASCIIString(),null,15000),null);
    }

    private HttpURLConnection mediaConnection(JSONObject s, String path) throws Exception {
        try {
            return connection(s.getString("url") + path, cookie(s), 15000);
        } catch (Failure e) {
            expire(s);
            throw e;
        }
    }

    WebResourceResponse video(String id, String path, String range) throws Exception {
        if (range!=null && !range.matches("bytes=[0-9]{1,18}-[0-9]{0,18}")) return null;
        JSONObject s = snapshot(id);
        if (path.matches("/video/[a-f0-9-]{36}"))
            return VideoStream.preview(previews.get(s.getString("url")+path),range);
        if (!path.matches("/api/media/[0-9a-fA-F]{32}\\.mp4")) return null;
        HttpURLConnection c = mediaConnection(s,path);
        WebResourceResponse response = null;
        try {
            if (range!=null) c.setRequestProperty("Range",range);
            c.setRequestProperty("Accept-Encoding","identity");
            int status = c.getResponseCode();
            if (status==401) expire(s);
            if (status==200 || status==206) response = VideoStream.station(c,status);
            return response;
        } finally {
            if (response==null) c.disconnect();
        }
    }

    private byte[] stationMedia(String id, String path) throws Exception {
        JSONObject s = snapshot(id);
        return readMedia(mediaConnection(s,path),s);
    }

    private byte[] readMedia(HttpURLConnection c, JSONObject s) throws Exception {
        try {
            int status = c.getResponseCode();
            if (status == 401 && s != null) expire(s);
            if (status != 200 || c.getContentLengthLong() > MAX_MEDIA) return null;
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) { copy(in, bytes, MAX_MEDIA); }
            return bytes.toByteArray();
        } finally {
            c.disconnect();
        }
    }
}
