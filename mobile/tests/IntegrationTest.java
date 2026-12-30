package cn.elaina.client;

import android.app.Activity;
import android.app.Instrumentation;
import android.os.Bundle;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

/** Runs in the test APK itself. Only the optional statusbar phase creates a visible task. */
public final class IntegrationTest extends Instrumentation {
    private static final String FIRST = "100001";
    private static final String SECOND = "100002";
    private static final String MARKER = "仅测试站点一可见 🌙";
    private SiteClient client;
    private String phase;
    private boolean screenshots;
    private int checked;
    private EmbeddedSmoke windowTest;

    @Override public void onCreate(Bundle args) {
        super.onCreate(args);
        phase = args.getString("phase");
        screenshots = "yes".equals(args.getString("screenshots"));
        start();
    }

    @Override public void callActivityOnCreate(Activity activity, Bundle savedState) {
        super.callActivityOnCreate(activity, savedState);
        // Block remote avatars before the first WebView navigation can complete.
        if (windowTest != null && activity instanceof MainActivity)
            windowTest.bind((MainActivity)activity);
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        StringBuilder measurements = new StringBuilder();
        try {
            client = new SiteClient(getTargetContext());
            if ("login".equals(phase)) loginAndChoose();
            else if ("statusbar".equals(phase)) {
                windowTest = new EmbeddedSmoke(this);
                checked = windowTest.runStatusBar(screenshots, measurements);
            }
            else if ("embedded".equals(phase)) checked = new EmbeddedSmoke(this).run(screenshots);
            else if ("resume".equals(phase)) resumeAndRemove();
            else if ("webview".equals(phase)) checked = new WebViewSmoke(this, client).run(screenshots);
            else if ("panel".equals(phase)) checked = new PanelSmoke(this, client).run();
            else if ("links".equals(phase)) checked = new LinkSmoke(this).run(screenshots);
            else throw new AssertionError("Missing test phase");
            result.putString("stream", "PASS " + phase + " checks=" + checked + " pid=" + android.os.Process.myPid() + measurements + "\n");
            finish(Activity.RESULT_OK, result);
        } catch (Throwable t) {
            result.putString("stream", "FAIL " + phase + "\n" + Log.getStackTraceString(t));
            finish(Activity.RESULT_CANCELED, result);
        }
    }

    private static JSONObject fields(Object... values) throws Exception {
        JSONObject result = new JSONObject();
        for (int i = 0; i < values.length; i += 2) result.put((String) values[i], values[i + 1]);
        return result;
    }

    private void check(boolean ok, String what) {
        if (!ok) throw new AssertionError(what);
        ++checked;
    }

    private JSONObject call(String op, JSONObject args) throws Exception {
        JSONObject response = new JSONObject(client.call(op, args.toString()));
        check(response.getBoolean("ok"), op + " " + args.optString("path") + ": " + response.optString("message"));
        return response.getJSONObject("data");
    }

    private void expectError(String op, JSONObject args, int code) throws Exception {
        JSONObject response = new JSONObject(client.call(op, args.toString()));
        check(!response.getBoolean("ok") && response.getInt("status") == code, op + " expected " + code + ", got " + response.optInt("status"));
    }

    private JSONObject api(String id, String path, Object... values) throws Exception {
        JSONObject args = fields("id", id, "path", "/api/" + path);
        if (values.length > 0) args.put("body", fields(values));
        return call("request", args);
    }

    private void choose(String id, String appid) throws Exception {
        check(appid.equals(call("choose", fields("id", id, "appid", appid)).getString("appid")), "Selected bot");
    }

    private JSONObject chat(String id, String appid, String type) throws Exception {
        JSONObject row = api(id, "message/chats", "type", type, "appid", appid, "page", 1, "page_size", 100)
                .getJSONArray("chats").getJSONObject(0);
        check(appid.equals(row.getString("appid")), "Chat belongs to the selected bot");
        return row;
    }

    private JSONObject history(String id, String type, String chatId, String cursor) throws Exception {
        return api(id, "message/history", "appid", FIRST, "chat_type", type, "chat_id", chatId,
                "cursor", cursor, "limit", 3, "include_raw", false);
    }

    private void attachmentLimits(String site, String group) throws Exception {
        int limit = 20 * 1024 * 1024;
        java.io.File sample = java.io.File.createTempFile("media-limit-", ".bin", getTargetContext().getCacheDir());
        android.net.Uri uri = android.net.Uri.fromFile(sample);
        try (java.io.RandomAccessFile file = new java.io.RandomAccessFile(sample, "rw")) {
            file.setLength(limit);
            for (int kind = 1; kind <= 4; kind++) {
                JSONObject result = api(site, "message/send", "appid", FIRST, "chat_type", "group", "chat_id", group,
                        "msg_type", "media", "content", "附件大小测试", "media_file_type", kind, "file_token", MediaPicker.issue(uri));
                check(result.getInt("bytes") == limit && result.getInt("kind") == kind, "20 MiB uploaded for type " + kind);
            }
            // Bypass picker metadata to exercise the actual stream limit.
            file.setLength(limit + 1L);
            JSONObject body = fields("appid", FIRST, "chat_type", "group", "chat_id", group,
                    "msg_type", "media", "content", "附件大小测试", "media_file_type", 4, "file_token", MediaPicker.issue(uri));
            JSONObject result = new JSONObject(client.call("request", fields("id", site, "path", "/api/message/send", "body", body).toString()));
            check(!result.getBoolean("ok") && result.getInt("status") == 413
                    && result.getString("message").contains("20 MB"), "Reject one byte above 20 MiB");
        } finally {
            sample.delete();
        }
    }

    private void loginAndChoose() throws Exception {
        String base = "127.0.0.1:15200";
        check("http://127.0.0.1:5200".equals(SiteClient.normalize("127.0.0.1")), "Default port");
        check("https://example.org/panel".equals(SiteClient.normalize("https://example.org/panel/web/")), "Proxy prefix");
        expectError("login", fields("url", base, "password", "incorrect"), 401);
        check(call("sites", fields()).getJSONArray("sites").length() == 0, "Failed login not stored");
        JSONObject first = call("login", fields("url", base + "/web/", "password", "mobile-demo", "name", "主站"));
        String a = first.getString("id");
        check(first.getBoolean("authenticated") && ("http://" + base).equals(first.getString("url")), "Normalized login");
        check("主站测试".equals(call("rename", fields("id", a, "name", "主站测试")).getString("name")), "Site label");
        JSONArray bots = api(a, "bots").getJSONArray("bots");
        check(bots.length() == 2 && FIRST.equals(bots.getJSONObject(0).getString("appid"))
                && SECOND.equals(bots.getJSONObject(1).getString("appid")), "Two bots");
        choose(a, FIRST);
        JSONObject group = chat(a, FIRST, "group");
        String gid = group.getString("chat_id");
        attachmentLimits(a, gid);
        String user = chat(a, FIRST, "user").getString("chat_id");
        check(!history(a, "user", user, "").getString("last_msg_id").isEmpty(), "Private history");
        String path = api(a, "database/list").getJSONArray("databases").getJSONObject(0).getString("path");
        JSONObject friend = api(a, "database/query", "path", path, "table", "members", "page_size", 200)
                .getJSONArray("rows").getJSONObject(0);
        check(user.equals(friend.getString("user_id")), "Friend directory");
        check(api(a, "message/nicknames", "user_ids", new JSONArray().put(user)).getJSONObject("nicknames").has(user), "Nickname");
        check(gid.equals(api(a, "database/query", "path", path, "table", "groups_users").getJSONArray("rows")
                .getJSONObject(0).getString("group_id")), "Group directory");
        check(api(a, "message/group-members", "group_id", gid).getJSONArray("members").length() > 0, "Group members");
        check(api(a, "message/group-announces", "group_id", gid, "limit", 1).getJSONArray("announces").length() == 1, "Announcement");
        check(api(a, "logs/recent?type=lifecycle&appid=" + FIRST).getJSONArray("lifecycle").length() > 0, "Lifecycle feed");
        check(api(a, "system/info").getInt("bots_count") == 2, "Host information");
        int firstCount = api(a, "statistics/core?appid=" + FIRST).getJSONObject("summary").getInt("total_messages");
        int stationCount = api(a, "statistics/core?appid=").getJSONObject("summary").getInt("total_messages");
        check(api(a, "statistics/events?appid=").has("friend_add_count"), "Station events");
        check(api(a, "statistics/events?appid=" + FIRST).has("group_join_count"), "Selected bot events");
        check(api(a, "statistics/totals?appid=").has("total_users"), "Station totals");
        check(api(a, "statistics/hourly?appid=").getJSONArray("yesterday_hourly_distribution").length() == 24, "Station hours");
        check(api(a, "statistics/top?appid=").has("top_groups"), "Station rankings");
        for (int days : new int[]{7,14,30}) {
            JSONArray totals = api(a, "statistics/chart?appid=&days=" + days).getJSONArray("msg_total");
            check(totals.length() == days && totals.getInt(days-1) == stationCount, "Station trend " + days);
            JSONArray selectedTotals = api(a, "statistics/chart?appid=" + FIRST + "&days=" + days).getJSONArray("msg_total");
            check(selectedTotals.length() == days && selectedTotals.getInt(days-1) == firstCount, "Selected bot trend " + days);
        }
        check(api(a, "statistics/chart?appid=" + FIRST).getJSONArray("msg_total").length() == 7, "Seven day chart");
        check(api(a, "statistics/hourly?appid=" + FIRST).getJSONArray("today_hourly_distribution").length() == 24, "Hourly chart");
        check(api(a, "statistics/top?appid=" + FIRST).has("top_commands"), "Commands");
        JSONObject latest = history(a, "group", gid, "");
        check(latest.getBoolean("has_more"), "Older messages available");
        JSONObject previous = history(a, "group", gid, latest.getString("next_cursor"));
        check(previous.getJSONArray("messages").getJSONObject(2).getInt("id")
                < latest.getJSONArray("messages").getJSONObject(0).getInt("id"), "History cursor");
        api(a, "message/send", "appid", FIRST, "chat_type", "group", "chat_id", gid,
                "msg_type", "text", "content", MARKER, "msg_id", latest.getString("last_msg_id"));
        JSONObject sent = history(a, "group", gid, "").getJSONArray("messages").getJSONObject(2);
        check(sent.getBoolean("is_self") && MARKER.equals(sent.getString("content")), "Message round trip");
        choose(a, SECOND);
        check(!gid.equals(chat(a, SECOND, "group").getString("chat_id")), "Bot switch");
        int secondCount = api(a, "statistics/core?appid=" + SECOND).getJSONObject("summary").getInt("total_messages");
        check(secondCount != firstCount && firstCount + secondCount == stationCount, "Aggregate combines both bots");
        expectError("request", fields("id", a, "path", "/api/statistics/chart?appid=" + FIRST), 403);
        expectError("request", fields("id", a, "path", "/api/statistics/chart"), 403);
        for (String invalid : new String[]{"chart?appid=" + FIRST + "&days=14", "chart?appid=&days=31",
                "core?appid=&days=7", "chart?appid=&days=30&appid=" + SECOND, "events?appid=all"})
            expectError("request", fields("id", a, "path", "/api/statistics/" + invalid), 403);
        expectError("request", fields("id", a, "path", "/api/message/chats", "body", fields("appid", FIRST, "type", "group")), 409);
        String b = call("login", fields("url", "http://127.0.0.1:15201", "password", "mobile-demo")).getString("id");
        check(!a.equals(b), "Distinct site IDs");
        choose(b, FIRST);
        JSONObject other = chat(b, FIRST, "group");
        check(gid.equals(other.getString("chat_id")) && !MARKER.equals(other.getString("last_content")), "Shared appid isolated by site");
        check(api(b, "statistics/core?appid=" + FIRST).getJSONObject("summary").getInt("total_messages") != firstCount, "Site statistics");
        check(api(b, "statistics/core?appid=").getJSONObject("summary").getInt("total_messages") != stationCount, "Station totals isolated by site");
    }

    private void resumeAndRemove() throws Exception {
        JSONObject state = call("sites", fields());
        JSONArray sites = state.getJSONArray("sites");
        check(sites.length() == 2 && !state.toString().contains("mobile-demo") && !state.toString().contains("sealed"), "Site metadata");
        String a = sites.getJSONObject(0).getString("id");
        String b = sites.getJSONObject(1).getString("id");
        check("主站测试".equals(sites.getJSONObject(0).getString("name")), "Site label persisted");
        check(b.equals(state.getString("active")) && sites.getJSONObject(1).getBoolean("authenticated"), "Active site restored");
        check(chat(b, FIRST, "group").getString("nickname").startsWith("星海"), "Second session restored");
        check(SECOND.equals(call("select", fields("id", a)).getString("appid")), "First selection restored");
        chat(a, SECOND, "user");
        choose(a, FIRST);
        check(MARKER.equals(chat(a, FIRST, "group").getString("last_content")), "First session restored");
        check(b.equals(call("remove", fields("id", a)).getString("active")), "Remaining site active");
        expectError("select", fields("id", a), 404);
        check(!MARKER.equals(chat(b, FIRST, "group").getString("last_content")), "Remaining site still authenticated");
        JSONObject empty = call("remove", fields("id", b));
        check(empty.getJSONArray("sites").length() == 0 && empty.getString("active").isEmpty(), "Signed out");
    }
}
